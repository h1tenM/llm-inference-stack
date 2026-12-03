# llm-inference-stack: Design Doc

This is our source of truth. If we change a decision or a contract, we update this file in the same commit.

---

## 1. What we're building

A small self-hosted LLM service, running on our own Kubernetes cluster on a GCP VM.

1. A user opens our web page and gets an **API key**.
2. They send chat messages to our HTTP API with the key and a **conversation ID**.
3. We store the **conversation history** in Redis, so they only send the new message each time.
4. Each request becomes a **job on a queue**. **Worker pods** take jobs, run a tiny model on CPU, and send back the reply.
5. **Kubernetes autoscaling (HPA)** adds worker pods when load goes up and removes them when it drops.
6. A **metrics sidecar** in every pod records requests, tokens in and out, and CPU/memory usage. A small **dashboard** on its own port shows it all live.

**Not doing:** GPUs, GKE, KEDA, k3s, Ollama, vLLM, the hosted Hugging Face API, HTTPS, Grafana or Prometheus, real user accounts, billing. The model will be dumb, and that's fine; the project is the infrastructure around it.

---

## 2. Architecture

```mermaid
flowchart LR
    C[Client / curl / browser] -->|"http://VM_IP:30080"| GW
    D[Us, watching] -->|"http://VM_IP:30090"| DASH

    subgraph k8s [Kubernetes cluster on GCP VM]
        GW[Gateway pods<br/>FastAPI + sidecar]
        R[(Redis)]
        W[Worker pods<br/>model + sidecar<br/>scaled by HPA]
        DASH[Metrics dashboard<br/>FastAPI]
        GW <-->|queue, history, keys| R
        W <-->|take jobs, return results| R
        GW -.sidecar pushes events.-> R
        W -.sidecar pushes events.-> R
        DASH -->|reads metrics| R
    end
```

| Piece | What it is | Count |
|---|---|---|
| **Gateway** | FastAPI app. Web page for API keys, the chat API, conversation storage, puts jobs on the queue and waits for results. | 2 pods |
| **Redis** | Stock `redis:7` image. Holds keys, conversations, the job queue, results, and metrics. | 1 pod |
| **Worker** | Python loop: take a job, run the model with `transformers` on CPU, push the result. | 1–6 pods (HPA) |
| **Metrics sidecar** | Small container added to every gateway and worker pod. Ships that pod's events and CPU/memory samples to Redis. | 1 per pod |
| **Dashboard** | FastAPI app that reads metrics from Redis and serves a live HTML page plus JSON. | 1 pod |

Both public services are exposed as **NodePort** services on the VM's external IP: gateway on **30080**, dashboard on **30090**. Plain HTTP.

### Why it's built this way

- **Plain HTTP request/response, no WebSockets.** One chat message equals one request. If we want streaming later, we use Server-Sent Events on the same endpoint.
- **Redis for everything.** It's one stateful thing to run instead of a database plus a queue plus a metrics store.
- **The gateway waits on a per-job result list (`BLPOP result:{job_id}`), not pub/sub.** With pub/sub, a result published before the gateway subscribes is lost. A list just waits until someone reads it.
- **The HPA scales on CPU.** Each worker handles one job at a time, using ~100% CPU while generating and ~0% while idle, so average CPU tells us roughly how many workers are busy. This works with stock Kubernetes and metrics-server; nothing extra to install.
- **Vanilla Kubernetes via `kubeadm`**, single node to start. We can join a second VM as a worker node later if there's time.

---

## 3. What happens on one chat request

1. The client sends `POST /v1/chat` with `Authorization: Bearer <key>` and `{conversation_id, message}`.
2. The gateway hashes the key and looks up `apikey:{hash}`. That gives the **user** and the **model**. Unknown key: `401`.
3. If a `conversation_id` was sent, the gateway checks that `conv:{id}:owner` is this user (else `404`). If not, it creates a new conversation owned by this user.
4. The gateway takes a **lock** on the conversation (`SET conv:{id}:lock NX EX 130`). If a request for this conversation is already in flight, it returns `409`.
5. The gateway loads the stored history, builds a job (system prompt + history + new message, plus the key's model), and does `LPUSH queue:jobs:{model}`.
6. The gateway waits on `BLPOP result:{job_id}` for up to **120 s**.
7. A worker running that model does `BRPOP queue:jobs:{model}`, trims the history to fit the model's prompt limit (planned for `worker.py`; see below), generates a reply, and does `LPUSH result:{job_id}`.
8. The gateway gets the result, appends the user message and the reply to the history, releases the lock, and returns the reply.
9. Both pods write an event line (request on the gateway, job on the worker). Their sidecars ship those to Redis, and the dashboard picks them up.

History is only saved **after** a successful reply. If something fails, the client can resend the same message. If the 120 s timeout hits, the client gets `504`. A worker that later pops that expired job skips it.

### How conversation memory works

The model itself remembers nothing between requests. Every job carries the conversation so far, and the model reads it from scratch each time.

- **Stored history (gateway, Redis):** `conv:{id}:msgs` keeps the newest **50 messages** of a conversation. It's deleted **24 h after the last reply**. `GET /v1/conversations/{id}` returns it.
- **Prompt window (worker, planned):** the gateway sends the whole stored history in every job. The real `worker.py` (not written yet) will count tokens with the model's tokenizer and, if system prompt + history + new message is over **1024 tokens** (`MAX_PROMPT_TOKENS`), drop the oldest user/assistant turns until it fits, always keeping the system prompt and the new message. Only the prompt is trimmed, not the stored history. (SmolLM2 supports up to 8k tokens, but on one CPU core long prompts are slow.) `fake_worker.py` doesn't trim; it just echoes.
- **Across conversations:** nothing is shared. Each conversation is independent, even for the same user. There's no long-term memory.
- **Ownership:** a conversation belongs to the **user**, not to a key. See the next section.

### Users, API keys, models and conversations

Four separate things are involved in every chat request. It helps to keep them apart:

| Concept | What it is | Where it lives | What it decides |
|---|---|---|---|
| **User** | an account (username + password) | `user:{username}` | who owns keys and conversations |
| **API key** | a secret `sk-...` that belongs to one user | `apikey:{sha256(key)}` | *which user* is calling, and *which model* to use |
| **Model** | a name from `MODELS` in `shared/schema.py` | a field on the key | which queue the job goes to, so which workers answer |
| **Conversation** | a list of messages with an ID | `conv:{id}:owner`, `conv:{id}:msgs` | the history sent with each request |

The hierarchy:

```
user "alice"
├── API keys  (user:alice:keys → apikey:{hash})
│   ├── "laptop"  → model smollm2-135m
│   └── "script"  → model smollm2-135m   (each key has exactly one model)
└── conversations  (conv:{id}:owner = "alice")
    ├── conv 3f2a...  messages: user, assistant, user, assistant, ...
    └── conv 9c41...  messages: ...
```

Keys and conversations are both owned by the **user**, side by side. **A conversation is never linked to a key.** Nothing in Redis records which key created a conversation or which key sent a message. That's what makes everything below work.

#### How a key leads to a user and a model

Every `/v1/...` request goes through `api_key()` in `gateway/chat.py`:

1. It reads the `Authorization: Bearer sk-...` header. A missing header, or one that doesn't start with `Bearer `, gets `401`.
2. `keys.lookup()` hashes the key with SHA-256 and reads `HGETALL apikey:{hash}`. No such hash means `401`.
3. The hash holds `user`, `name`, `model`, `preview` and `created_at`. The handlers use **`user`** for ownership and **`model`** for routing.

This lookup happens on **every request**; nothing is cached. So:
- If a key's model is changed on the web page (`POST /keys/{key_id}/edit`), the very next request uses the new model.
- If a key is deleted, its next request gets `401`.
- If the key's model has been removed from `MODELS`, `chat()` returns `400` and asks you to edit the key.

The login cookie from the web pages is **not** accepted by `/v1/...`; only API keys are.

#### Creating and continuing conversations

In `chat()`:

- **No `conversation_id` in the body:** the gateway makes a new ID with `uuid4()` and sets `conv:{id}:owner = <user>` with a 24 h TTL. The ID comes back in the response.
- **A `conversation_id` in the body:** `check_owner()` reads `conv:{id}:owner`. If it isn't this request's user, the response is `404`. Clients can't choose their own IDs: an ID the gateway never created doesn't have an owner, so it gets `404`.

One key can start as many independent conversations as you want: every request without a `conversation_id` starts a new one. They share nothing. **There's no endpoint to list a user's conversations**, so the client has to keep the IDs it gets back.

```bash
# Two independent conversations with the same key
curl -s $GW/v1/chat -H "Authorization: Bearer $KEY_LAPTOP" -H "Content-Type: application/json" \
  -d '{"message": "What is a pod?"}'            # → "conversation_id": "3f2a..."
curl -s $GW/v1/chat -H "Authorization: Bearer $KEY_LAPTOP" -H "Content-Type: application/json" \
  -d '{"message": "What is Redis?"}'            # → "conversation_id": "9c41..."  (new, empty history)

# Continue the first one
curl -s $GW/v1/chat -H "Authorization: Bearer $KEY_LAPTOP" -H "Content-Type: application/json" \
  -d '{"conversation_id": "3f2a...", "message": "Explain it simpler."}'
```

#### Using another key on the same conversation (and switching models)

Because `check_owner()` compares the conversation's owner with the **key's user**, not with the key itself, **any key of the same user** can continue the conversation:

```bash
# Alice's other key continues the conversation her laptop key started
curl -s $GW/v1/chat -H "Authorization: Bearer $KEY_SCRIPT" -H "Content-Type: application/json" \
  -d '{"conversation_id": "3f2a...", "message": "And what is a Deployment?"}'
```

The job gets the stored history plus the new message, and `model` is taken from **the key used for this request**. So switching to a key with a different model switches the model for this and later replies, and keeps the whole history. Editing a key's model does the same thing. The response's `model` field shows which model answered.

Things to know:
- **Today this can't actually change the model:** `MODELS` has only `smollm2-135m`, so every key has that model. The code needs no change when a second model is added.
- **The stored history doesn't record which model wrote each reply.** Messages are only `{"role", "content"}`. The new model sees earlier replies from another model as plain `assistant` messages.
- **The lock is per conversation, not per key.** If two of Alice's keys send to the same conversation at the same moment, the second gets `409`.
- **Deleting a key doesn't affect conversations.** They belong to the user, so her other keys can continue them.

#### How other users are kept out

`check_owner()` runs before anything else in `chat()` (when an ID is given), `get_conversation()` and `delete_conversation()`. Its only test is `GET conv:{id}:owner == the key's user`. All of these get the same `404 Unknown conversation`:

- another user's conversation,
- a conversation that was deleted or has expired,
- an ID that never existed.

It's `404` rather than `403` on purpose, so a caller can't find out whether someone else's conversation exists. Bob's key on Alice's conversation:

```bash
curl -s $GW/v1/conversations/3f2a... -H "Authorization: Bearer $KEY_BOB"
# {"detail":"Unknown conversation."}   (404)
```

Conversation IDs are random UUIDs, but they're **not** what keeps others out; the owner check is. Knowing an ID doesn't give you access.

#### What Redis stores for one conversation

| Key | Written by | Contents | TTL |
|---|---|---|---|
| `conv:{id}:owner` | `chat()`, when it creates the conversation | the username | set to 24 h when created; reset to 24 h after each successful reply |
| `conv:{id}:msgs` | `chat()`, after a successful reply | JSON `{"role", "content"}` messages, oldest first; `RPUSH` the user message and the reply together, then `LTRIM` to the newest 50 | reset to 24 h after each successful reply |
| `conv:{id}:lock` | `chat()`, while a request is in flight | `"1"` | 130 s (longer than the 120 s wait); deleted in a `finally` block when the request ends, whatever the outcome |

The system prompt isn't stored. `chat()` adds it to the front of every job.

#### The lifecycle of a conversation

1. **Created** by `POST /v1/chat` without an ID: only `conv:{id}:owner` exists, with a 24 h TTL.
2. **Each message:** `chat()` takes the lock (`SET NX EX 130`, or `409`), reads `conv:{id}:msgs`, queues the job on `queue:jobs:{model}`, and waits up to 120 s for `result:{job_id}`.
   - **Success:** one Redis transaction appends both messages, trims to 50, and resets the 24 h TTL on both `msgs` and `owner`.
   - **Failure** (`502` worker error, `504` timeout): nothing is written to the history and the TTLs aren't reset, so the client can resend. If this was the conversation's **first** request, the owner key stays (with no messages) until it expires, and because error responses don't include the conversation ID, the client won't see it. Its next request without an ID starts a fresh conversation.
   - The lock is released either way.
3. **Read:** `GET /v1/conversations/{id}` (owner check, then `LRANGE`). Reading doesn't reset the TTL.
4. **Ends** in one of two ways:
   - **Deleted:** `DELETE /v1/conversations/{id}` checks the owner, refuses with `409` if the lock exists, then deletes `msgs` and `owner` (`204`).
   - **Expired:** 24 h after the last successful reply (or 24 h after creation, if it never got one), Redis drops both keys by itself.

   Either way, later requests with that ID get `404`.

---

## 4. Contracts (agree on these first; both halves code against them)

These live in code in `shared/schema.py` as Pydantic models, so both sides import the same definitions.

### 4.1 HTTP API (gateway, port 30080)

| Endpoint | Body | Returns |
|---|---|---|
| `GET /` | | redirects to `/keys` if logged in, else `/login` |
| `GET`/`POST /signup` | form fields `username`, `password` | creates the account, logs in, redirects to `/keys` |
| `GET`/`POST /login` | form fields `username`, `password` | sets a `session` cookie, redirects to `/keys` |
| `POST /logout` | | deletes the session, redirects to `/login` |
| `GET /keys` | | HTML page listing the user's API keys (login required) |
| `POST /keys` | form fields `name`, `model` | creates a key; the page shows the full key **once** |
| `POST /keys/{key_id}/edit` | form fields `name`, `model` | renames the key or changes its model |
| `POST /keys/{key_id}/delete` | | deletes the key |
| `GET /v1/models` | | `{"models": [{"id", "hf_model"}]}` |
| `POST /v1/chat` | `{"conversation_id"?: str, "message": str, "max_new_tokens"?: int}` | `{"conversation_id", "model", "reply", "prompt_tokens", "completion_tokens", "worker", "latency_ms"}` |
| `GET /v1/conversations/{id}` | | `{"conversation_id", "messages": [{"role", "content"}]}` |
| `DELETE /v1/conversations/{id}` | | `204` |
| `GET /healthz` | | `200` (used by Kubernetes probes) |

The `/v1/...` endpoints need `Authorization: Bearer <key>`; the web pages use the login cookie instead. If you leave out `conversation_id`, a new conversation is created and its ID comes back in the response. `message` is 1–4000 characters. `max_new_tokens` defaults to 128 and is capped at 256. The model comes from the key, not the request.

**Errors:** `400` the key's model is no longer in `MODELS` · `401` missing or unknown key · `404` unknown conversation, or someone else's · `409` conversation already busy · `422` invalid body · `502` the worker reported an error · `504` timed out waiting for a worker.

```bash
# first message: starts a conversation
curl -s http://$VM_IP:30080/v1/chat -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" -d '{"message": "What is a Kubernetes pod?"}'

# follow-up: reuse the conversation_id from the response above
curl -s http://$VM_IP:30080/v1/chat -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" -d '{"conversation_id": "<id>", "message": "Explain it simpler."}'
```

Users sign up with a username and password on the web page, then manage their API keys there. Passwords are hashed with scrypt; a login is a random session token in Redis plus an HttpOnly cookie. This is still not serious security (no HTTPS, no rate limits).

**API keys** look like `sk-<random>`. Each user can have up to 20. **Each key is tied to exactly one model**, picked from the catalog in `shared/schema.py` (`MODELS`), and the chat API uses that model. The full key is shown once when it's created; Redis stores only its SHA-256 hash (the key ID) and a preview like `sk-abcd...wxyz`.

**Models:** to keep costs low we run only `smollm2-135m` (`HuggingFaceTB/SmolLM2-135M-Instruct`). Adding a model means adding a line to `MODELS` and running workers for it.

### 4.2 Redis keys

| Key | Type | Contents |
|---|---|---|
| `user:{username}` | hash | `password_hash` (scrypt), `created_at` |
| `session:{token}` | string | the username for that login. Expires after 7 days. |
| `apikey:{key_id}` | hash | `user`, `name`, `model`, `preview`, `created_at`. `key_id` is the SHA-256 hex of the key. |
| `user:{username}:keys` | set | the key IDs the user owns |
| `conv:{id}:owner` | string | the username that owns the conversation. Expires with the messages. |
| `conv:{id}:msgs` | list of JSON | `{"role": "user"/"assistant", "content": "..."}`, oldest first, newest 50 kept. Expires 24 h after last use. |
| `conv:{id}:lock` | string | exists while a request for that conversation is in flight (auto-expires in 130 s) |
| `queue:jobs:{model}` | list | jobs waiting for a worker running that model, e.g. `queue:jobs:smollm2-135m` |
| `result:{job_id}` | list | the one result for that job (expires after 5 min) |
| `metrics:events` | list of JSON | request and job events, newest first, trimmed to 20,000 |
| `metrics:pods` | list of JSON | CPU/memory samples, newest first, trimmed to 20,000 |

### 4.3 Job and result

```jsonc
// Job: gateway → queue:jobs:{model} → worker
{
  "job_id": "uuid",
  "conversation_id": "uuid",
  "model": "smollm2-135m",        // from the API key; worker errors if it isn't the model it runs
  "messages": [
    {"role": "system", "content": "You are a helpful assistant."},
    {"role": "user", "content": "What is a Kubernetes pod?"}
  ],
  "max_new_tokens": 128,
  "enqueued_at": 1764720000.12,   // unix time, seconds
  "deadline": 1764720120.12       // worker skips the job if it's past this
}

// Result: worker → result:{job_id} → gateway
{
  "job_id": "uuid",
  "status": "ok",                 // or "error"
  "reply": "A pod is the smallest deployable unit...",
  "error": null,
  "prompt_tokens": 31,
  "completion_tokens": 48,
  "worker": "worker-5c9f8-x2k4q", // pod name
  "queue_ms": 640,
  "inference_ms": 3900
}
```

The **worker** handles trimming history, because it has the tokenizer. It keeps the system message and drops the oldest turns until the prompt is at most 1024 tokens.

### 4.4 Metrics events

The app container (gateway or worker) appends **one JSON line per event** to `/shared/events.jsonl`. That's all the app does for metrics; it never talks to the metrics system directly.

```jsonc
// written by the gateway, one per HTTP request
{"type": "request", "ts": 1764720004.5, "pod": "gateway-7d4-abc", "endpoint": "/v1/chat",
 "status": 200, "latency_ms": 4560, "key_name": "hiten", "conversation_id": "uuid"}

// written by the worker, one per job
{"type": "job", "ts": 1764720004.4, "pod": "worker-5c9f8-x2k4q", "job_id": "uuid", "status": "ok",
 "prompt_tokens": 31, "completion_tokens": 48, "queue_ms": 640, "inference_ms": 3900, "tokens_per_sec": 12.3}

// written by the sidecar itself, every 5 seconds
{"type": "pod", "ts": 1764720005.0, "pod": "worker-5c9f8-x2k4q", "role": "worker",
 "cpu_percent": 98.2, "mem_mb": 1040}
```

---

## 5. The pieces in more detail

### Worker

- **Start from `worker/fake_worker.py`.** It already has the whole job loop: `BRPOP` from its model's queue, skip expired jobs, reject jobs for another model, push the result, finish the current job on `SIGTERM`. `worker.py` replaces `make_reply()` with real generation (load the model once at startup, trim to 1024 prompt tokens, `apply_chat_template`, `generate`).
- **Model:** `smollm2-135m` = `HuggingFaceTB/SmolLM2-135M-Instruct` (tiny, has a chat template, ~1 GB RAM). The worker's `MODEL` env var is a name from `MODELS` in `shared/schema.py`; the worker looks up the Hugging Face ID there. If the replies are too bad for the demo, add `SmolLM2-360M-Instruct` or `Qwen2.5-0.5B-Instruct` to the catalog.
- **Use the `transformers` library directly** with CPU-only torch (`pip install torch --index-url https://download.pytorch.org/whl/cpu`). This keeps the image to ~1.5 GB instead of 5+ GB.
- **Download the model weights during `docker build`**, so new pods start without downloading anything.
- **Set `torch.set_num_threads(1)`** to match the 1-CPU limit. Otherwise every pod tries to use every core on the node, and they all slow down.
- **On `SIGTERM`** (which the HPA sends when it scales down), finish the current job, then exit. Set `terminationGracePeriodSeconds: 120`. Otherwise scaling down kills requests that are in progress.
- **Resources:** request and limit of 1 CPU and 1.5–2 Gi memory per pod.
- **First thing to do:** measure tokens/sec on one CPU. The timeout and the max-replicas number depend on it.

### Metrics sidecar

One small Python image, added as a second container to **both** the gateway and worker Deployments.

- The two containers in a pod share an `emptyDir` volume mounted at `/shared`. The app writes `events.jsonl` there.
- The sidecar tails that file and pushes each new line into the Redis list `metrics:events`.
- Every 5 seconds it measures CPU % and memory of the app's processes with `psutil` and pushes a `pod` sample to `metrics:pods`. This only works if the pod spec has `shareProcessNamespace: true`, which lets the sidecar see the app's processes.
- If Redis is down, the sidecar retries. It must never crash or slow down the app.

### Dashboard (port 30090)

A FastAPI app with no build step and no JavaScript framework. One HTML page that auto-refreshes every few seconds and shows:

- **Right now:** jobs waiting in the queue (`LLEN queue:jobs:{model}` for each model), and live pods (any pod with a sample in the last 15 s), each with its CPU % and memory
- **Last 5 minutes:** requests per minute, average and p95 latency, error count, tokens in and out, average tokens/sec
- **Totals:** requests, tokens in, tokens out
- **Recent activity:** a table of the last 50 requests and jobs

Plus `GET /api/summary` (JSON), and `GET /export.csv` so we can make graphs for the report. A line chart of replicas and latency over time (Chart.js from a CDN) is nice to have.

### Redis

A plain Deployment with one replica. It saves data to a `hostPath` folder on the VM, so restarting the pod doesn't wipe conversations. kubeadm has no default storage class, and this avoids setting one up.

---

## 6. Kubernetes layout

Everything goes in the namespace `llm`. Manifests live in `k8s/`.

| Kind | Name | Notes |
|---|---|---|
| Deployment | `gateway` | 2 replicas, containers: `gateway` + `metrics-sidecar` |
| Service (NodePort) | `gateway` | port 8000 → nodePort **30080** |
| Deployment | `worker` | containers: `worker` + `metrics-sidecar`; no Service, because workers only talk out to Redis |
| HorizontalPodAutoscaler | `worker` | CPU target 60%, min 1, max 6 (the max depends on VM size) |
| Deployment | `redis` | 1 replica, `hostPath` volume |
| Service (ClusterIP) | `redis` | port 6379, reachable in-cluster as `redis` |
| Deployment | `dashboard` | 1 replica |
| Service (NodePort) | `dashboard` | port 8000 → nodePort **30090** |
| ConfigMap | `llm-config` | `REDIS_URL`, `REQUEST_TIMEOUT_S`, `MODEL`, etc. |

### Docker images

We push four images of our own to Docker Hub. Each one contains its own folder plus `shared/`, so **build from the repo root** with `-f <folder>/Dockerfile .`.

| Image | Dockerfile | Code inside | Base and heavy parts | Size |
|---|---|---|---|---|
| `<user>/llm-gateway` | `gateway/Dockerfile` | `gateway/` (FastAPI app, templates, CSS), `shared/` | `python:3.12-slim` + FastAPI, redis-py | ~260 MB |
| `<user>/llm-worker` | `worker/Dockerfile` | `worker/worker.py`, `shared/` | `python:3.12-slim` + CPU-only torch, transformers, **model weights downloaded at build time** | ~1.5 GB |
| `<user>/llm-sidecar` | `sidecar/Dockerfile` | `sidecar/sidecar.py`, `shared/` | `python:3.12-slim` + redis-py, psutil | ~150 MB |
| `<user>/llm-dashboard` | `dashboard/Dockerfile` | `dashboard/`, `shared/` | `python:3.12-slim` + FastAPI, redis-py | ~200 MB |

- **Not pushed:** Redis uses the official `redis:7` image. The fake worker (`worker/Dockerfile.fake`) is only for Docker Compose.
- **Tags:** the git short hash (`git rev-parse --short HEAD`), never `latest`, so Kubernetes actually pulls new versions. The tag goes in the `k8s/*.yaml` manifests.
- **Local run:** `docker-compose.yml` builds the same Dockerfiles and runs everything except Kubernetes and the HPA. Right now: Redis, gateway, fake worker.

> **Mac gotcha:** Macs with Apple Silicon build `arm64` images, which won't run on the `amd64` VM. Build images **on the VM** (we work there through VS Code anyway). If you do build on the Mac, use `docker buildx build --platform linux/amd64`.

**VM size:** one VM can only fit about `vCPUs − 1` worker pods. An `e2-standard-4` fits about 3, enough for development. For the autoscaling demo, resize to `e2-standard-8` (about 6–7 workers). See [SETUP.md](../SETUP.md).

---

## 7. Repo layout

```
llm-inference-stack/
├── CLAUDE.md               context for Claude Code sessions
├── SETUP.md                GCP SDK, VM, VS Code Remote-SSH, Docker, Kubernetes install
├── docs/DESIGN.md          this file
├── shared/schema.py        model catalog, limits, Job/Result models, Redis key names (metric events: TODO)
├── gateway/                app.py (web pages), auth.py, keys.py, chat.py (/v1 API), db.py, templates/, static/, Dockerfile
├── worker/                 fake_worker.py + Dockerfile.fake (echo replies, no model); later worker.py, bench.py, Dockerfile
├── sidecar/                sidecar.py + Dockerfile
├── dashboard/              FastAPI app + Dockerfile
├── k8s/                    all manifests
├── loadtest/               script that fires concurrent chats and records latency
├── scripts/test_api_key.py checks that an API key works end to end (standard library only)
└── docker-compose.yml      everything (minus Kubernetes and the HPA) for a local run
```

---

## 8. Who does what

The contracts in section 4 are the boundary between our halves. `fake_worker.py` lets the gateway be built and tested before the model works. Pushing a job into Redis by hand lets the worker be tested before the gateway exists.

| Person A: Gateway & Dashboard | Person B: Worker & Platform |
|---|---|
| Gateway API, key page, conversations, lock, timeout | Worker, model, benchmark, SIGTERM handling |
| Gateway writes request events | Worker writes job events |
| Metrics dashboard | Metrics sidecar |
| Gateway + dashboard Dockerfiles and manifests | Worker + sidecar + Redis Dockerfiles and manifests, HPA |
| | Load test script |

**Both of us:** set up our own VM with [SETUP.md](../SETUP.md), write `shared/schema.py` together on day 1, and run integration and the demo together.

## 9. Rough plan (about 5 days, no hard deadlines)

Most of the code can be generated. The time goes into getting things running and fixing integration problems.

1. **Day 1:** Both VMs set up (VS Code connected, Docker and Kubernetes running). `shared/schema.py` agreed. `docker-compose.yml` running the gateway against `fake_worker`.
2. **Day 2:** Gateway feature-complete against the fake worker. Real worker generating replies, benchmark numbers in.
3. **Day 3:** Everything running on Kubernetes on one VM: gateway, Redis, workers, NodePort reachable from our laptops. HPA in place.
4. **Day 4:** Sidecar and dashboard working end to end. Load test showing workers scaling up and back down.
5. **Day 5:** Buffer for bugs. Stretch goals if things are calm. Rehearse the demo.

**Stretch goals (only after day 4 works):** streaming replies via SSE; joining a second VM as a worker node; a custom autoscaler that scales on queue length instead of CPU.

**Demo:** start with 1 worker, open the dashboard, run the load test, and watch the queue grow and workers get added up to the max with latency recovering. Stop the load and watch workers scale back down without dropping in-flight requests. Then show a multi-turn conversation where the model remembers earlier messages.

## 10. Decide as we go

- **Model size:** decide after the benchmark (135M vs 360M vs 0.5B).
- **Streaming:** only if day 4 finishes early.
- **Single node vs. adding a second node:** single node unless we have spare time.
