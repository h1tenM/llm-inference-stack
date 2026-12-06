"""Metrics sidecar: a second container next to the gateway or a worker, in the same pod.

It does two things:
1. Tails the app's events file (/shared/events.jsonl, on an emptyDir volume both
   containers mount) and pushes every new line to the Redis list metrics:events.
   It also adds them up in the hash metrics:totals (all-time counters).
2. Every 5 s, measures the app's CPU and memory with psutil and pushes a PodSample to
   metrics:pods. The pod spec sets shareProcessNamespace: true, so the sidecar can see
   the app's processes. It counts every process except its own and the pod's "pause".

It must never crash or slow the app down: if Redis is down it keeps retrying, and lines
not yet shipped stay in the file until it can. The read position is saved next to the
events file, so a restarted sidecar doesn't ship lines twice.

On SIGTERM (pod shutting down) it keeps running until the app has exited, so the events
of a worker's last job still get shipped, then exits.

Env: REDIS_URL, ROLE (gateway or worker), MODEL (workers only), EVENTS_FILE,
HOSTNAME (the pod name; Kubernetes sets it).
"""

import json
import os
import signal
import time
from collections import Counter
from pathlib import Path

import psutil
import redis

from shared import schema
from shared.schema import PodSample

REDIS_URL = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
ROLE = os.environ.get("ROLE", "worker")
MODEL = os.environ.get("MODEL") or None
POD = os.environ.get("HOSTNAME", "unknown-pod")
EVENTS_FILE = Path(os.environ.get("EVENTS_FILE", schema.EVENTS_FILE))
OFFSET_FILE = EVENTS_FILE.with_name(EVENTS_FILE.name + ".offset")
TICK_S = 0.5                 # how often to look for new event lines
MAX_READ = 1_000_000         # at most 1 MB of events per tick

stopping = False


def on_sigterm(signum, frame):
    global stopping
    stopping = True
    print("SIGTERM: shipping until the app exits", flush=True)


# ---- 1. Events -----------------------------------------------------------

def read_offset() -> int:
    try:
        return int(OFFSET_FILE.read_text())
    except (OSError, ValueError):
        return 0


def ship_events(r: redis.Redis, offset: int) -> int:
    """Push the complete lines written after byte `offset`. Returns the new offset."""
    try:
        size = EVENTS_FILE.stat().st_size
    except FileNotFoundError:
        return 0                     # the app hasn't written anything yet
    if size < offset:                # the file was replaced or truncated: start over
        offset = 0
    if size == offset:
        return offset
    with EVENTS_FILE.open("rb") as f:
        f.seek(offset)
        data = f.read(min(size - offset, MAX_READ))
    end = data.rfind(b"\n")
    if end < 0:
        return offset                # only half a line so far; wait for the rest

    lines, totals = [], Counter()
    for line in data[:end].decode(errors="replace").splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue                 # skip a garbled line rather than get stuck on it
        lines.append(line)
        if event.get("type") == "request":
            totals["requests"] += 1
            totals["errors"] += event.get("status", 0) >= 500
        elif event.get("type") == "job":
            totals["jobs"] += 1
            totals["tokens_in"] += event.get("prompt_tokens", 0)
            totals["tokens_out"] += event.get("completion_tokens", 0)

    with r.pipeline() as pipe:       # one transaction: all of it lands, or none of it
        if lines:
            pipe.lpush(schema.METRICS_EVENTS_KEY, *lines)    # newest ends up first
            pipe.ltrim(schema.METRICS_EVENTS_KEY, 0, schema.METRICS_MAX_ITEMS - 1)
        for field, n in totals.items():
            if n:
                pipe.hincrby(schema.METRICS_TOTALS_KEY, field, n)
        pipe.execute()

    offset += end + 1
    OFFSET_FILE.write_text(str(offset))
    return offset


# ---- 2. CPU and memory ---------------------------------------------------

class AppProcesses:
    """The app's processes in this pod: everything except the sidecar and "pause"."""

    def __init__(self):
        self.procs: dict[int, psutil.Process] = {}

    def sample(self) -> tuple[float, float, int]:
        """Returns (cpu_percent, mem_mb, process_count). CPU is the use since the last
        call, where 100 means one full core."""
        alive = {}
        cpu = mem = 0.0
        for p in psutil.process_iter(["name"]):
            if p.pid == os.getpid() or p.info["name"] == "pause":
                continue
            proc = self.procs.get(p.pid, p)
            try:
                cpu += proc.cpu_percent(None)   # 0.0 the first time a process is seen
                mem += proc.memory_info().rss
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
            alive[p.pid] = proc
        self.procs = alive
        return cpu, mem / 2**20, len(alive)


def push_sample(r: redis.Redis, cpu: float, mem_mb: float) -> None:
    sample = PodSample(ts=time.time(), pod=POD, role=ROLE, model=MODEL,
                       cpu_percent=round(cpu, 1), mem_mb=round(mem_mb, 1))
    with r.pipeline() as pipe:
        pipe.lpush(schema.METRICS_PODS_KEY, sample.model_dump_json())
        pipe.ltrim(schema.METRICS_PODS_KEY, 0, schema.METRICS_MAX_ITEMS - 1)
        pipe.execute()


# ---- Main loop -----------------------------------------------------------

def main() -> None:
    signal.signal(signal.SIGTERM, on_sigterm)
    r = redis.from_url(REDIS_URL, decode_responses=True, socket_timeout=5, socket_connect_timeout=5)
    offset = read_offset()
    app = AppProcesses()
    next_sample = 0.0
    print(f"{POD}: sidecar for {ROLE}{' ' + MODEL if MODEL else ''}, tailing {EVENTS_FILE} "
          f"from byte {offset}", flush=True)

    while True:
        try:
            offset = ship_events(r, offset)
            if stopping:
                if app.sample()[2] == 0:          # the app has exited
                    offset = ship_events(r, offset)
                    print("app exited, events shipped; exiting", flush=True)
                    return
            elif time.time() >= next_sample:
                next_sample = time.time() + schema.POD_SAMPLE_INTERVAL_S
                cpu, mem_mb, _ = app.sample()
                push_sample(r, cpu, mem_mb)
        except redis.RedisError as e:
            print(f"Redis unavailable ({e}); retrying in 2 s", flush=True)
            time.sleep(2)
        except Exception as e:                    # never crash; log and keep going
            print(f"sidecar error: {e!r}; retrying in 2 s", flush=True)
            time.sleep(2)
        time.sleep(TICK_S)


if __name__ == "__main__":
    main()
