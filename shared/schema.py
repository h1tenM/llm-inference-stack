"""Shared contracts: Redis key names, the Job and Result models, and limits.

Both the gateway and the worker import this file. Any change here must also go in
docs/DESIGN.md section 4.

TODO: add the metric event models (request, job, pod) when the sidecar is built.
"""

from typing import Literal

from pydantic import BaseModel

# ---- Models --------------------------------------------------------------

# Models users can pick for an API key: public name -> Hugging Face model ID.
# Each model needs workers running it: a worker's MODEL env var is one of these
# names, and it takes jobs only from that model's queue.
# We run only the smallest usable chat model to keep CPU and memory costs low.
# To add one later, e.g. "smollm2-360m": "HuggingFaceTB/SmolLM2-360M-Instruct",
# add a line here and deploy workers for it.
MODELS = {
    "smollm2-135m": "HuggingFaceTB/SmolLM2-135M-Instruct",
}
DEFAULT_MODEL = "smollm2-135m"


# ---- Limits --------------------------------------------------------------

MAX_KEYS_PER_USER = 20
SESSION_TTL_S = 7 * 24 * 3600   # log in once a week
CONV_TTL_S = 24 * 3600          # a conversation is deleted 24 h after its last message
CONV_MAX_MESSAGES = 50          # only the newest 50 messages of a conversation are kept
LOCK_TTL_S = 130                # longer than the gateway's 120 s wait
RESULT_TTL_S = 300              # an unread result is deleted after 5 min
MAX_PROMPT_TOKENS = 1024        # the worker trims history to fit this
DEFAULT_MAX_NEW_TOKENS = 128
MAX_NEW_TOKENS = 256
SYSTEM_PROMPT = "You are a helpful assistant."


# ---- Job and result ------------------------------------------------------

class Message(BaseModel):
    role: Literal["system", "user", "assistant"]
    content: str


class Job(BaseModel):
    """Gateway -> queue:jobs:{model} -> worker."""
    job_id: str
    conversation_id: str
    model: str                 # a key of MODELS; the worker errors if it isn't its model
    messages: list[Message]    # system prompt + full stored history + the new user message
    max_new_tokens: int
    enqueued_at: float         # unix time, seconds
    deadline: float            # the worker skips the job if it's past this


class Result(BaseModel):
    """Worker -> result:{job_id} -> gateway."""
    job_id: str
    status: Literal["ok", "error"]
    reply: str = ""
    error: str | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    worker: str                # pod name
    queue_ms: int = 0
    inference_ms: int = 0


# ---- Redis keys ----------------------------------------------------------

# Users and login sessions (gateway only)
def user_key(username: str) -> str:
    """Hash: password_hash, created_at."""
    return f"user:{username}"


def session_key(token: str) -> str:
    """String: the username this login session belongs to. Expires after SESSION_TTL_S."""
    return f"session:{token}"


# API keys. Redis never stores the key itself, only its SHA-256 hash (the "key ID").
def apikey_key(key_id: str) -> str:
    """Hash: user, name, model, preview ("sk-abcd...wxyz"), created_at."""
    return f"apikey:{key_id}"


def user_keys_key(username: str) -> str:
    """Set: the key IDs this user owns."""
    return f"user:{username}:keys"


# Conversations. Each one belongs to a user (any of that user's keys can use it).
def conv_owner_key(conv_id: str) -> str:
    """String: the username that owns the conversation. Expires with the messages."""
    return f"conv:{conv_id}:owner"


def conv_msgs_key(conv_id: str) -> str:
    """List of Message JSON, oldest first. Expires CONV_TTL_S after the last reply."""
    return f"conv:{conv_id}:msgs"


def conv_lock_key(conv_id: str) -> str:
    """String: exists while a request for the conversation is in flight."""
    return f"conv:{conv_id}:lock"


# Queue and results
def queue_key(model: str) -> str:
    """List of Job JSON waiting for a worker running that model. Gateway LPUSH, worker BRPOP."""
    return f"queue:jobs:{model}"


def result_key(job_id: str) -> str:
    """List holding the one Result JSON for that job. Worker LPUSH, gateway BLPOP."""
    return f"result:{job_id}"
