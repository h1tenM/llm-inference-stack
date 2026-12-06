"""Fake worker: the real job loop, but it echoes instead of running a model.

Lets the gateway be built and tested without torch or model weights.
It uses the same job loop as worker.py (worker/jobloop.py), only make_reply() differs.

Env: REDIS_URL, MODEL (a key of schema.MODELS), FAKE_DELAY_S (pretend inference time).
"""

import os
import time

from shared import schema
from shared.schema import Job
from worker import jobloop

MODEL = os.environ.get("MODEL", schema.DEFAULT_MODEL)
FAKE_DELAY_S = float(os.environ.get("FAKE_DELAY_S", "1"))


def make_reply(job: Job) -> tuple[str, int, int]:
    """Returns (reply, prompt_tokens, completion_tokens). Tokens are faked as word counts."""
    time.sleep(FAKE_DELAY_S)
    earlier = len(job.messages) - 2   # minus the system prompt and the new message
    reply = (f"[fake {MODEL}] You said: {job.messages[-1].content!r}. "
             f"I can see {earlier} earlier messages in this conversation.")
    prompt_tokens = sum(len(m.content.split()) for m in job.messages)
    return reply, prompt_tokens, len(reply.split())


if __name__ == "__main__":
    jobloop.run(MODEL, make_reply)
