"""The gateway's one Redis connection pool, shared by all routes."""

import os

import redis.asyncio as redis

REDIS_URL = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
REQUEST_TIMEOUT_S = int(os.environ.get("REQUEST_TIMEOUT_S", "120"))   # how long a chat waits for a worker

# redis-py 8 gives up on a socket read after 5 s by default. The chat handler blocks on
# BLPOP for up to REQUEST_TIMEOUT_S waiting for the worker's reply, so reads must be
# allowed to wait a bit longer than that.
r = redis.from_url(REDIS_URL, decode_responses=True, socket_timeout=REQUEST_TIMEOUT_S + 10)
