"""Load test: many simulated users chatting at once, to make the workers scale up.

    python3 loadtest/loadtest.py --key sk-...                                  # gateway on localhost:8000
    python3 loadtest/loadtest.py --key sk-... --url http://<VM_IP>:30080 --users 12 --duration 240

Each simulated user starts a conversation, sends a few follow-ups in it (--turns), then
starts a new one, sending the next message as soon as the reply arrives. With more
users than worker pods, jobs pile up in the queue, the workers' CPU stays at 100%, and
the HPA adds pods. Stop the test and they scale back down.

Give --key more than once (keys for different models) to spread users across models.
Prints a progress line every 10 s and a summary at the end, and writes one CSV row per
request (for graphs in the report). Uses only the Python standard library.
"""

import argparse
import csv
import json
import os
import random
import threading
import time
import urllib.error
import urllib.request
from collections import Counter

PROMPTS = [
    "What is a Kubernetes pod?",
    "Explain what a load balancer does.",
    "Give me three tips for writing clean Python code.",
    "What is the difference between a process and a thread?",
    "Why do we use Docker containers?",
    "What is Redis used for?",
    "Explain horizontal scaling in simple terms.",
    "What does an API gateway do?",
    "Write a haiku about the cloud.",
    "What is a hash function?",
    "How does HTTP differ from HTTPS?",
    "What is a message queue?",
]
FOLLOW_UPS = ["Can you explain that more simply?", "Give me an example.", "Why does that matter?",
              "Summarize that in one sentence."]

results: list[dict] = []
results_lock = threading.Lock()
stop = threading.Event()


def chat(url: str, key: str, body: dict) -> tuple[int, dict]:
    req = urllib.request.Request(url + "/v1/chat", data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=130) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read())
        except ValueError:
            return e.code, {}


def simulated_user(n: int, url: str, key: str, turns: int, max_new_tokens: int, end: float) -> None:
    rng = random.Random(n)
    conv = None
    turn = 0
    while not stop.is_set() and time.time() < end:
        if turn == 0:
            conv, message = None, rng.choice(PROMPTS)
        else:
            message = rng.choice(FOLLOW_UPS)
        body = {"message": message, "max_new_tokens": max_new_tokens}
        if conv:
            body["conversation_id"] = conv
        started = time.time()
        try:
            status, data = chat(url, key, body)
        except OSError as e:   # connection refused, timeout
            status, data = 0, {"detail": str(e)}
        row = {"start": round(started, 3), "user": n, "status": status,
               "latency_ms": int((time.time() - started) * 1000), "model": data.get("model", ""),
               "worker": data.get("worker", ""), "prompt_tokens": data.get("prompt_tokens", 0),
               "completion_tokens": data.get("completion_tokens", 0),
               "error": "" if status == 200 else str(data.get("detail", ""))[:100]}
        with results_lock:
            results.append(row)
        if status == 200:
            conv = data["conversation_id"]
            turn = (turn + 1) % turns
        else:
            turn = 0
            if status == 0:
                time.sleep(1)


def percentile(values: list[int], p: float) -> int:
    if not values:
        return 0
    values = sorted(values)
    return values[min(len(values) - 1, int(p * len(values)))]


def snapshot(since: float) -> list[dict]:
    with results_lock:
        return [r for r in results if r["start"] + r["latency_ms"] / 1000 >= since]


def progress(started: float, end: float) -> None:
    while not stop.wait(10):
        now = time.time()
        recent = snapshot(now - 30)
        ok = [r for r in recent if r["status"] == 200]
        with results_lock:
            done, failed = len(results), sum(1 for r in results if r["status"] != 200)
        print(f"[{now - started:5.0f} s] {done} done ({failed} failed) | last 30 s: "
              f"{len(recent) * 2} req/min, p50 {percentile([r['latency_ms'] for r in ok], 0.5) / 1000:.1f} s, "
              f"p95 {percentile([r['latency_ms'] for r in ok], 0.95) / 1000:.1f} s, "
              f"{len({r['worker'] for r in ok})} workers answering", flush=True)
        if now >= end:
            return


def main() -> None:
    parser = argparse.ArgumentParser(description="Simulate many users chatting at once.")
    parser.add_argument("--key", action="append", help="API key (sk-...); repeat to spread users across keys/models")
    parser.add_argument("--url", default=os.environ.get("GATEWAY_URL", "http://localhost:8000"))
    parser.add_argument("--users", type=int, default=8, help="simulated users chatting at the same time (default 8)")
    parser.add_argument("--duration", type=int, default=180, help="seconds to keep sending (default 180)")
    parser.add_argument("--turns", type=int, default=3, help="messages per conversation before starting a new one")
    parser.add_argument("--max-new-tokens", type=int, default=64, help="reply length limit per request (default 64)")
    parser.add_argument("--csv", default=f"loadtest-{time.strftime('%Y%m%d-%H%M%S')}.csv", help="where to write every request")
    args = parser.parse_args()
    keys = args.key or ([os.environ["API_KEY"]] if os.environ.get("API_KEY") else None)
    if not keys:
        parser.error("give at least one --key, or set API_KEY")

    url = args.url.rstrip("/")
    started = time.time()
    end = started + args.duration
    print(f"{args.users} users for {args.duration} s against {url} with {len(keys)} key(s), "
          f"replies up to {args.max_new_tokens} tokens. Ctrl+C stops early.", flush=True)
    threads = [threading.Thread(target=simulated_user, daemon=True,
                                args=(n, url, keys[n % len(keys)], args.turns, args.max_new_tokens, end))
               for n in range(args.users)]
    for t in threads:
        t.start()
        time.sleep(0.2)   # stagger the start a little
    reporter = threading.Thread(target=progress, args=(started, end), daemon=True)
    reporter.start()
    try:
        for t in threads:
            t.join()
    except KeyboardInterrupt:
        print("\nstopping: summary of the requests finished so far", flush=True)
    stop.set()

    with results_lock:
        rows = list(results)
    elapsed = time.time() - started
    ok = [r for r in rows if r["status"] == 200]
    lat = [r["latency_ms"] for r in ok]
    print(f"\n{len(rows)} requests in {elapsed:.0f} s ({len(rows) / elapsed * 60:.1f}/min): {len(ok)} ok, "
          f"{len(rows) - len(ok)} failed {dict(Counter(r['status'] for r in rows if r['status'] != 200)) or ''}")
    if lat:
        print(f"latency: avg {sum(lat) / len(lat) / 1000:.1f} s, p50 {percentile(lat, 0.5) / 1000:.1f} s, "
              f"p95 {percentile(lat, 0.95) / 1000:.1f} s, max {max(lat) / 1000:.1f} s")
        print(f"tokens out: {sum(r['completion_tokens'] for r in ok)}; by model: "
              f"{dict(Counter(r['model'] for r in ok))}")
        print(f"workers that answered ({len({r['worker'] for r in ok})}): "
              f"{', '.join(sorted({r['worker'] for r in ok}))}")
    for error, n in Counter(r["error"] for r in rows if r["error"]).most_common(3):
        print(f"error x{n}: {error}")

    with open(args.csv, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=["start", "user", "status", "latency_ms", "model", "worker",
                                               "prompt_tokens", "completion_tokens", "error"])
        writer.writeheader()
        writer.writerows(rows)
    print(f"wrote {args.csv}")


if __name__ == "__main__":
    main()
