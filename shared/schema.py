"""Shared contracts: Redis key names, the Job, Result and metric event models, and limits.

The gateway, worker, sidecar and dashboard all import this file. Any change here must
also go in docs/DESIGN.md section 4.
"""

from typing import Literal

from pydantic import BaseModel

# ---- Models --------------------------------------------------------------

# Models users can pick for an API key: public name -> Hugging Face model ID.
# Each model needs workers running it: a worker's MODEL env var is one of these
# names, and it takes jobs only from that model's queue.
# All three are small, ungated, Apache-2.0 chat models that run on one CPU core.
# The worker image downloads every model listed here at build time.
# To add one: add a line here, rebuild the worker image, and deploy workers for it
# (a k8s/worker-*.yaml file and a docker-compose.yml service).
MODELS = {
    "smollm2-135m": "HuggingFaceTB/SmolLM2-135M-Instruct",   # ~0.6 GB RAM, fastest
    "smollm2-360m": "HuggingFaceTB/SmolLM2-360M-Instruct",   # ~1.5 GB RAM
    "qwen2.5-0.5b": "Qwen/Qwen2.5-0.5B-Instruct",            # ~2 GB RAM, best replies, slowest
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


# ---- Metrics -------------------------------------------------------------
# The gateway and worker append one JSON line per event to EVENTS_FILE, a file on an
# emptyDir volume shared with the metrics sidecar. The sidecar ships each line to
# Redis and adds its own CPU/memory samples. The dashboard reads them from Redis.

EVENTS_FILE = "/shared/events.jsonl"   # override with the EVENTS_FILE env var
METRICS_MAX_ITEMS = 20_000             # metrics:events and metrics:pods are trimmed to this
POD_SAMPLE_INTERVAL_S = 5              # how often the sidecar samples CPU/memory
POD_LIVE_S = 15                        # a pod with no sample for this long counts as gone

METRICS_EVENTS_KEY = "metrics:events"  # list of RequestEvent/JobEvent JSON, newest first
METRICS_PODS_KEY = "metrics:pods"      # list of PodSample JSON, newest first
METRICS_TOTALS_KEY = "metrics:totals"  # hash: requests, errors, jobs, tokens_in, tokens_out (all time)


class RequestEvent(BaseModel):
    """Written by the gateway, one per /v1/... HTTP request."""
    type: Literal["request"] = "request"
    ts: float                          # unix time the request finished
    pod: str
    method: str
    endpoint: str                      # route template, e.g. /v1/conversations/{conv_id}
    status: int
    latency_ms: int
    user: str | None = None            # None if the API key was missing or unknown
    key_name: str | None = None
    model: str | None = None
    conversation_id: str | None = None


class JobEvent(BaseModel):
    """Written by the worker, one per job it takes off the queue."""
    type: Literal["job"] = "job"
    ts: float
    pod: str
    model: str
    job_id: str
    status: Literal["ok", "error", "expired"]   # expired: waited past its deadline, skipped
    prompt_tokens: int = 0
    completion_tokens: int = 0
    queue_ms: int = 0
    inference_ms: int = 0
    tokens_per_sec: float = 0.0


class PodSample(BaseModel):
    """Written by the sidecar itself every POD_SAMPLE_INTERVAL_S seconds."""
    type: Literal["pod"] = "pod"
    ts: float
    pod: str
    role: Literal["gateway", "worker"]
    model: str | None = None           # workers only
    cpu_percent: float                 # of one core: 100 = one full core
    mem_mb: float
