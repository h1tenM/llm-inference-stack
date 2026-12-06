"""Metrics dashboard: one live page plus JSON and CSV, read straight from Redis.

    GET /                    the page (static/index.html; its script polls /api/summary every 3 s)
    GET /api/summary         everything the page shows, as JSON
    GET /export/events.csv   every request and job event still in Redis (newest 20,000), for the report
    GET /export/pods.csv     every CPU/memory sample still in Redis (newest 20,000)
    GET /healthz

The metrics get to Redis via the sidecars: see sidecar/sidecar.py and docs/DESIGN.md 4.4.
"""

import csv
import io
import json
import math
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path

import redis.asyncio as redis
from fastapi import FastAPI
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from shared import schema

REDIS_URL = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
HERE = Path(__file__).parent

STATS_S = 5 * 60      # the "last 5 minutes" numbers
CHART_S = 20 * 60     # the charts show the last 20 minutes...
BUCKET_S = 20         # ...in 20-second steps
CHUNK = 2000          # list items read from Redis per round trip

r = redis.from_url(REDIS_URL, decode_responses=True)


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    await r.aclose()


app = FastAPI(title="llm-inference-stack dashboard", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")


# ---- Reading the metrics -------------------------------------------------

async def read_since(key: str, since: float) -> list[dict]:
    """Items of a newest-first metrics list with ts >= since. Reads in chunks and stops
    at the first chunk that has nothing new enough (sidecars push in small batches, so
    the list is only roughly in time order)."""
    items, start = [], 0
    while True:
        chunk = await r.lrange(key, start, start + CHUNK - 1)
        fresh = 0
        for raw in chunk:
            try:
                item = json.loads(raw)
            except ValueError:
                continue
            if item.get("ts", 0) >= since:
                items.append(item)
                fresh += 1
        if len(chunk) < CHUNK or fresh == 0:
            return items
        start += CHUNK


async def read_all(key: str) -> list[dict]:
    """Every item in a metrics list, oldest first."""
    items = []
    for raw in reversed(await r.lrange(key, 0, -1)):
        try:
            items.append(json.loads(raw))
        except ValueError:
            pass
    return items


def p95(values: list[float]) -> float | None:
    if not values:
        return None
    values = sorted(values)
    return values[math.ceil(0.95 * len(values)) - 1]


def mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def rounded(x: float | None, digits: int = 0):
    return None if x is None else round(x, digits) if digits else round(x)


# ---- Routes --------------------------------------------------------------

@app.get("/")
async def index():
    return FileResponse(HERE / "static" / "index.html")


@app.get("/healthz")
async def healthz():
    await r.ping()
    return {"ok": True}


@app.get("/api/summary")
async def summary():
    now = time.time()
    events = await read_since(schema.METRICS_EVENTS_KEY, now - CHART_S)
    samples = await read_since(schema.METRICS_PODS_KEY, now - CHART_S)
    async with r.pipeline(transaction=False) as pipe:
        for model in schema.MODELS:
            pipe.llen(schema.queue_key(model))
        pipe.hgetall(schema.METRICS_TOTALS_KEY)
        *queue_lengths, totals = await pipe.execute()
    queues = dict(zip(schema.MODELS, queue_lengths))

    # Live pods: each pod's newest sample, if it's recent enough.
    latest: dict[str, dict] = {}
    for s in samples:
        if s["pod"] not in latest or s["ts"] > latest[s["pod"]]["ts"]:
            latest[s["pod"]] = s
    pods = sorted((s for s in latest.values() if now - s["ts"] <= schema.POD_LIVE_S),
                  key=lambda s: (s["role"], s.get("model") or "", s["pod"]))

    # The last 5 minutes.
    recent = [e for e in events if e["ts"] >= now - STATS_S]
    requests = [e for e in recent if e["type"] == "request"]
    chats = [e for e in requests if e["endpoint"] == "/v1/chat"]
    chat_ok_ms = [e["latency_ms"] for e in chats if e["status"] == 200]
    jobs = [e for e in recent if e["type"] == "job"]
    ok_jobs = [j for j in jobs if j["status"] == "ok"]

    models = []
    for model, hf_id in schema.MODELS.items():
        mine = [j for j in ok_jobs if j["model"] == model]
        models.append({
            "model": model, "hf_id": hf_id, "queued": queues[model],
            "pods": sum(1 for p in pods if p["role"] == "worker" and p.get("model") == model),
            "jobs": len(mine),
            "tokens_per_sec": rounded(mean([j["tokens_per_sec"] for j in mine]), 1),
            "p95_inference_ms": rounded(p95([j["inference_ms"] for j in mine])),
        })

    # Chart series over the last 20 minutes, in completed 20 s buckets (oldest first).
    n = CHART_S // BUCKET_S
    first = (int(now) // BUCKET_S - n) * BUCKET_S
    t = [first + i * BUCKET_S for i in range(n)]
    chat_buckets = [[] for _ in range(n)]
    pod_buckets = {m: [set() for _ in range(n)] for m in schema.MODELS}
    for e in events:
        i = int((e["ts"] - first) // BUCKET_S)
        if 0 <= i < n and e["type"] == "request" and e["endpoint"] == "/v1/chat":
            chat_buckets[i].append(e)
    for s in samples:
        i = int((s["ts"] - first) // BUCKET_S)
        if 0 <= i < n and s["role"] == "worker" and s.get("model") in pod_buckets:
            pod_buckets[s["model"]][i].add(s["pod"])

    return {
        "now": now,
        "models": models,
        "pods": [{"pod": p["pod"], "role": p["role"], "model": p.get("model"),
                  "cpu_percent": p["cpu_percent"], "mem_mb": p["mem_mb"],
                  "age_s": round(now - p["ts"], 1)} for p in pods],
        "last5m": {
            "chat_requests": len(chats),
            "requests_per_min": round(len(chats) / (STATS_S / 60), 1),
            "avg_latency_ms": rounded(mean(chat_ok_ms)),
            "p95_latency_ms": rounded(p95(chat_ok_ms)),
            "errors": sum(1 for e in requests if e["status"] >= 500),
            "client_errors": sum(1 for e in requests if 400 <= e["status"] < 500),
            "jobs": len(ok_jobs),
            "expired_jobs": sum(1 for j in jobs if j["status"] == "expired"),
            "tokens_in": sum(j["prompt_tokens"] for j in ok_jobs),
            "tokens_out": sum(j["completion_tokens"] for j in ok_jobs),
            "tokens_per_sec": rounded(mean([j["tokens_per_sec"] for j in ok_jobs]), 1),
        },
        "totals": {k: int(totals.get(k, 0)) for k in ("requests", "errors", "jobs", "tokens_in", "tokens_out")},
        "series": {
            "bucket_s": BUCKET_S,
            "t": t,
            "requests_per_min": [round(len(b) * 60 / BUCKET_S, 1) for b in chat_buckets],
            "p95_latency_s": [rounded(p95([e["latency_ms"] for e in b if e["status"] == 200]) / 1000, 2)
                              if any(e["status"] == 200 for e in b) else None for b in chat_buckets],
            "worker_pods": {m: [len(b) for b in buckets] for m, buckets in pod_buckets.items()},
        },
        "recent": sorted(events, key=lambda e: e["ts"], reverse=True)[:50],
    }


EVENT_COLUMNS = ["type", "ts", "time_utc", "pod", "model", "method", "endpoint", "status",
                 "latency_ms", "user", "key_name", "conversation_id", "job_id", "prompt_tokens",
                 "completion_tokens", "queue_ms", "inference_ms", "tokens_per_sec"]
POD_COLUMNS = ["ts", "time_utc", "pod", "role", "model", "cpu_percent", "mem_mb"]


def to_csv(items: list[dict], columns: list[str], filename: str) -> Response:
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=columns, extrasaction="ignore")
    writer.writeheader()
    for item in items:
        item["time_utc"] = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(item.get("ts", 0)))
        writer.writerow(item)
    return Response(out.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@app.get("/export/events.csv")
async def export_events():
    return to_csv(await read_all(schema.METRICS_EVENTS_KEY), EVENT_COLUMNS, "events.csv")


@app.get("/export/pods.csv")
async def export_pods():
    return to_csv(await read_all(schema.METRICS_PODS_KEY), POD_COLUMNS, "pods.csv")
