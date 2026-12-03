"""Fake worker: the real worker's job loop, but it echoes instead of running a model.

Lets the gateway be built and tested without torch or model weights.
worker.py can reuse this loop and replace make_reply() with real generation.

Env: REDIS_URL, MODEL (a key of schema.MODELS), FAKE_DELAY_S (pretend inference time).
"""

import os
import signal
import time

import redis

from shared import schema
from shared.schema import Job, Result

REDIS_URL = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
MODEL = os.environ.get("MODEL", schema.DEFAULT_MODEL)
FAKE_DELAY_S = float(os.environ.get("FAKE_DELAY_S", "1"))
POD = os.environ.get("HOSTNAME", "fake-worker")   # Kubernetes sets HOSTNAME to the pod name

stopping = False


def on_sigterm(signum, frame):
    # Kubernetes sends SIGTERM on scale-down. Finish the current job, then exit.
    global stopping
    stopping = True
    print("SIGTERM: finishing the current job, then exiting", flush=True)


def make_reply(job: Job) -> tuple[str, int, int]:
    """Returns (reply, prompt_tokens, completion_tokens). Tokens are faked as word counts."""
    time.sleep(FAKE_DELAY_S)
    earlier = len(job.messages) - 2   # minus the system prompt and the new message
    reply = (f"[fake {MODEL}] You said: {job.messages[-1].content!r}. "
             f"I can see {earlier} earlier messages in this conversation.")
    prompt_tokens = sum(len(m.content.split()) for m in job.messages)
    return reply, prompt_tokens, len(reply.split())


def handle(job: Job, popped_at: float) -> Result:
    queue_ms = int((popped_at - job.enqueued_at) * 1000)
    if job.model != MODEL:
        return Result(job_id=job.job_id, status="error", worker=POD, queue_ms=queue_ms,
                      error=f"this worker runs {MODEL}, not {job.model}")
    try:
        reply, prompt_tokens, completion_tokens = make_reply(job)
    except Exception as e:  # never let one bad job kill the worker
        return Result(job_id=job.job_id, status="error", worker=POD, queue_ms=queue_ms, error=str(e))
    return Result(job_id=job.job_id, status="ok", reply=reply, worker=POD,
                  prompt_tokens=prompt_tokens, completion_tokens=completion_tokens,
                  queue_ms=queue_ms, inference_ms=int((time.time() - popped_at) * 1000))


def main():
    signal.signal(signal.SIGTERM, on_sigterm)
    r = redis.from_url(REDIS_URL, decode_responses=True)
    queue = schema.queue_key(MODEL)
    print(f"{POD}: waiting for jobs on {queue}", flush=True)

    while not stopping:
        try:
            # Short timeout so we notice SIGTERM within 2 s when idle.
            item = r.brpop([queue], timeout=2)
        except redis.ConnectionError:
            print("Redis unavailable, retrying in 2 s", flush=True)
            time.sleep(2)
            continue
        if item is None:
            continue

        popped_at = time.time()
        job = Job.model_validate_json(item[1])
        if popped_at > job.deadline:
            print(f"skipping expired job {job.job_id}", flush=True)   # the gateway already gave up
            continue

        result = handle(job, popped_at)
        key = schema.result_key(job.job_id)
        r.lpush(key, result.model_dump_json())
        r.expire(key, schema.RESULT_TTL_S)
        print(f"job {job.job_id} {result.status} in {result.inference_ms} ms", flush=True)

    print("exiting", flush=True)


if __name__ == "__main__":
    main()
