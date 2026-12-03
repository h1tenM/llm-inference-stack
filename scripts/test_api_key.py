"""Check that an API key works against the gateway, end to end.

Uses only the Python standard library, so it runs anywhere (the VM, a Mac, Windows)
without installing anything. On Windows, type `python` instead of `python3`.

    python3 scripts/test_api_key.py sk-...                             # gateway on localhost:8000
    python3 scripts/test_api_key.py sk-... --url http://<VM_IP>:30080  # gateway on Kubernetes
    API_KEY=sk-... python3 scripts/test_api_key.py

    --other-key sk-...   a key from a DIFFERENT user: checks it can't read this key's conversation
    --keep               keep the test conversation instead of deleting it at the end

Checks, in order:
  1. the gateway is up (GET /healthz)
  2. a made-up key is rejected (401)
  3. the key can start a conversation (POST /v1/chat)
  4. the key can continue it, and the worker gets the earlier messages
  5. the history is stored (GET /v1/conversations/{id})
  6. with --other-key: another user's key gets 404 on the conversation
  7. the conversation can be deleted, and is gone afterwards (404)

Exits with 0 if every check passed, 1 otherwise.
"""

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

TIMEOUT_S = 130   # a bit longer than the gateway's 120 s wait for a worker

failures = 0
checks = 0


def call(base: str, method: str, path: str, key: str | None = None, body: dict | None = None):
    """Send one request. Returns (status code, parsed JSON body, or the raw text if it isn't JSON)."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method)
    if key:
        req.add_header("Authorization", f"Bearer {key}")
    if data:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
            status, raw = resp.status, resp.read()
    except urllib.error.HTTPError as e:   # 4xx and 5xx still have a status and a body
        status, raw = e.code, e.read()
    try:
        return status, json.loads(raw) if raw else None
    except ValueError:
        return status, raw.decode(errors="replace")


def report(ok: bool, name: str, detail: str = "") -> bool:
    global failures, checks
    checks += 1
    if not ok:
        failures += 1
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))
    return ok


def why(status: int, body) -> str:
    """Short explanation of a response, for the report line."""
    if isinstance(body, dict) and "detail" in body:
        return f"{status}: {body['detail']}"
    return str(status)


def short(text: str, n: int = 90) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 3] + "..."


def main() -> int:
    parser = argparse.ArgumentParser(description="Check that an API key works against the gateway.")
    parser.add_argument("key", nargs="?", default=os.environ.get("API_KEY"),
                        help="the API key (sk-...); defaults to $API_KEY")
    parser.add_argument("--url", default=os.environ.get("GATEWAY_URL", "http://localhost:8000"),
                        help="gateway base URL; defaults to $GATEWAY_URL or http://localhost:8000")
    parser.add_argument("--other-key", help="a key from a different user; it must not see this key's conversation")
    parser.add_argument("--keep", action="store_true", help="don't delete the test conversation at the end")
    args = parser.parse_args()
    if not args.key:
        parser.error("give an API key, or set API_KEY")

    base = args.url.rstrip("/")
    print(f"Gateway {base}, key {args.key[:7]}...\n")

    # 1. Is the gateway up?
    try:
        status, _ = call(base, "GET", "/healthz")
    except OSError as e:   # connection refused, unknown host, timeout
        report(False, "gateway is reachable", str(e))
        return 1
    if not report(status == 200, "gateway is up", f"GET /healthz -> {status}"):
        return 1

    # 2. A made-up key must be rejected.
    status, body = call(base, "POST", "/v1/chat", key="sk-not-a-real-key", body={"message": "hi"})
    report(status == 401, "a made-up key is rejected", why(status, body))

    # 3. Start a new conversation (no conversation_id).
    status, first = call(base, "POST", "/v1/chat", key=args.key, body={"message": "Hi! My name is Sam."})
    if not report(status == 200, "key can start a conversation", why(status, first)):
        print("\nThe key doesn't work, so the other checks were skipped.")
        return 1
    conv = first["conversation_id"]
    print(f"      conversation {conv}")
    print(f"      model {first['model']}, worker {first['worker']}, {first['latency_ms']} ms")
    print(f"      reply: {short(first['reply'])}")

    # 4. Continue it. The worker should get the earlier messages, so the prompt grows.
    status, second = call(base, "POST", "/v1/chat", key=args.key,
                          body={"conversation_id": conv, "message": "What is my name?"})
    if report(status == 200, "key can continue the conversation", why(status, second)):
        print(f"      reply: {short(second['reply'])}")
        grew = second["prompt_tokens"] > first["prompt_tokens"]
        report(grew, "worker got the earlier messages",
               f"prompt tokens {first['prompt_tokens']} -> {second['prompt_tokens']}")

    # 5. The history is stored: 2 user messages and 2 replies (fewer if step 4 failed).
    status, history = call(base, "GET", f"/v1/conversations/{conv}", key=args.key)
    if status == 200:
        roles = [m["role"] for m in history["messages"]]
        report(roles == ["user", "assistant", "user", "assistant"]
               and history["messages"][0]["content"] == "Hi! My name is Sam.",
               "history is stored", f"{len(roles)} messages: {', '.join(roles)}")
    else:
        report(False, "history is stored", why(status, history))

    # 6. Another user's key must not see it (404, not 403, so it can't tell it exists).
    if args.other_key:
        status, body = call(base, "GET", f"/v1/conversations/{conv}", key=args.other_key)
        report(status == 404, "another user's key can't read it",
               "200: is --other-key a key of the same user?" if status == 200 else why(status, body))

    # 7. Delete it, then it's gone.
    if args.keep:
        print(f"\nKept conversation {conv}.")
    else:
        status, body = call(base, "DELETE", f"/v1/conversations/{conv}", key=args.key)
        report(status == 204, "conversation can be deleted", why(status, body))
        status, body = call(base, "GET", f"/v1/conversations/{conv}", key=args.key)
        report(status == 404, "deleted conversation is gone", why(status, body))

    print()
    print(f"All {checks} checks passed." if failures == 0 else f"{failures} of {checks} checks failed.")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
