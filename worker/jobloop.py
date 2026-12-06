"""The worker's job loop, shared by the real worker (worker.py) and the fake one.

    jobloop.run(model, make_reply)

- BRPOP from queue:jobs:{model}, so a worker only takes jobs for the model it runs.
  Any worker running that model can take any job; Redis gives each job to exactly one.
- Skip jobs that waited past their deadline (the gateway has already answered 504).
- Return an error result for a job meant for another model, or if make_reply() raises.
- Push the Result to result:{job_id}, where the gateway is waiting for it.
- Write one job event per job for the metrics sidecar.
- On SIGTERM (Kubernetes scale-down), finish the current job, then exit.
"""

import os
import signal
import time
from typing import Callable

import redis
from pydantic import ValidationError

from shared import metrics, schema
from shared.schema import Job, JobEvent, Result

REDIS_URL = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
POD = os.environ.get("HOSTNAME", "worker")   # Kubernetes sets HOSTNAME to the pod name

# make_reply(job) -> (reply, prompt_tokens, completion_tokens)
MakeReply = Callable[[Job], tuple[str, int, int]]

_stopping = False


def _on_sigterm(signum, frame):
    global _stopping
    _stopping = True
    print("SIGTERM: finishing the current job, then exiting", flush=True)


def handle(job: Job, model: str, make_reply: MakeReply, popped_at: float) -> Result:
    queue_ms = int((popped_at - job.enqueued_at) * 1000)
    if job.model != model:
        return Result(job_id=job.job_id, status="error", worker=POD, queue_ms=queue_ms,
                      error=f"this worker runs {model}, not {job.model}")
    try:
        reply, prompt_tokens, completion_tokens = make_reply(job)
    except Exception as e:  # one bad job must never kill the worker
        print(f"job {job.job_id} failed: {e!r}", flush=True)
        return Result(job_id=job.job_id, status="error", worker=POD, queue_ms=queue_ms, error=str(e))
    return Result(job_id=job.job_id, status="ok", reply=reply, worker=POD,
                  prompt_tokens=prompt_tokens, completion_tokens=completion_tokens,
                  queue_ms=queue_ms, inference_ms=int((time.time() - popped_at) * 1000))


def push_result(r: redis.Redis, result: Result) -> None:
    """Push the result where the gateway waits. Retries for ~30 s if Redis is briefly down."""
    key = schema.result_key(result.job_id)
    for _ in range(15):
        try:
            with r.pipeline() as pipe:
                pipe.lpush(key, result.model_dump_json())
                pipe.expire(key, schema.RESULT_TTL_S)
                pipe.execute()
            return
        except (redis.ConnectionError, redis.TimeoutError):
            time.sleep(2)
    print(f"gave up pushing the result of job {result.job_id}: Redis unavailable", flush=True)


def run(model: str, make_reply: MakeReply) -> None:
    signal.signal(signal.SIGTERM, _on_sigterm)
    r = redis.from_url(REDIS_URL, decode_responses=True)
    queue = schema.queue_key(model)
    print(f"{POD}: waiting for jobs on {queue}", flush=True)

    while not _stopping:
        try:
            # Short timeout, so we notice SIGTERM within 2 s when idle.
            item = r.brpop([queue], timeout=2)
        except (redis.ConnectionError, redis.TimeoutError):
            print("Redis unavailable, retrying in 2 s", flush=True)
            time.sleep(2)
            continue
        if item is None:
            continue

        popped_at = time.time()
        try:
            job = Job.model_validate_json(item[1])
        except ValidationError as e:
            print(f"skipping a malformed job: {e}", flush=True)   # no job_id to send an error to
            continue

        queue_ms = int((popped_at - job.enqueued_at) * 1000)
        if popped_at > job.deadline:
            print(f"skipping expired job {job.job_id} (waited {queue_ms} ms)", flush=True)
            metrics.emit(JobEvent(ts=popped_at, pod=POD, model=model, job_id=job.job_id,
                                  status="expired", queue_ms=queue_ms))
            continue

        result = handle(job, model, make_reply, popped_at)
        push_result(r, result)

        seconds = result.inference_ms / 1000
        tokens_per_sec = round(result.completion_tokens / seconds, 1) if seconds > 0 else 0.0
        metrics.emit(JobEvent(ts=time.time(), pod=POD, model=model, job_id=job.job_id,
                              status=result.status, prompt_tokens=result.prompt_tokens,
                              completion_tokens=result.completion_tokens, queue_ms=result.queue_ms,
                              inference_ms=result.inference_ms, tokens_per_sec=tokens_per_sec))
        print(f"job {job.job_id} {result.status}: {result.prompt_tokens} prompt + "
              f"{result.completion_tokens} new tokens, {result.inference_ms} ms "
              f"({tokens_per_sec} tok/s), queued {result.queue_ms} ms", flush=True)

    print("exiting", flush=True)
