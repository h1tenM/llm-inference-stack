# chindian-infrence: Design Doc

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
2. The gateway checks that the key exists in Redis.
3. The gateway takes a **lock** on the conversation (`SET conv:{id}:lock NX EX 130`). If a request for this conversation is already in flight, it returns `409`.
4. The gateway loads the history, builds a job (history + new message), and does `LPUSH queue:jobs`.
5. The gateway waits on `BLPOP result:{job_id}` for up to **120 s**.
6. A worker does `BRPOP queue:jobs`, trims the history to fit the model's prompt limit, generates a reply, and does `LPUSH result:{job_id}`.
7. The gateway gets the result, appends the user message and the reply to the history, releases the lock, and returns the reply.
8. Both pods write an event line (request on the gateway, job on the worker). Their sidecars ship those to Redis, and the dashboard picks them up.

History is only saved **after** a successful reply. If something fails, the client can resend the same message. If the 120 s timeout hits, the client gets `504`. A worker that later pops that expired job skips it.

---

## 4. Contracts (agree on these first; both halves code against them)

These live in code in `shared/schema.py` as Pydantic models, so both sides import the same definitions.

### 4.1 HTTP API (gateway, port 30080)

| Endpoint | Body | Returns |
|---|---|---|
| `GET /` | | HTML page with a "get API key" form |
| `POST /keys` | form field `name` | the new API key |
| `POST /v1/chat` | `{"conversation_id"?: str, "message": str, "max_new_tokens"?: int}` | `{"conversation_id", "reply", "prompt_tokens", "completion_tokens", "worker", "latency_ms"}` |
| `GET /v1/conversations/{id}` | | `{"conversation_id", "messages": [{"role", "content"}]}` |
| `DELETE /v1/conversations/{id}` | | `204` |
| `GET /healthz` | | `200` (used by Kubernetes probes) |

If you leave out `conversation_id`, a new conversation is created and its ID comes back in the response. `max_new_tokens` defaults to 128 and is capped at 256.

**Errors:** `401` bad key · `404` unknown conversation · `409` conversation already busy · `504` timed out waiting for a worker.

```bash
# first message: starts a conversation
curl -s http://$VM_IP:30080/v1/chat -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" -d '{"message": "What is a Kubernetes pod?"}'

# follow-up: reuse the conversation_id from the response above
curl -s http://$VM_IP:30080/v1/chat -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" -d '{"conversation_id": "<id>", "message": "Explain it simpler."}'
```

API keys are not real security. They're random strings stored in Redis so we can tell users apart and attribute metrics.

### 4.2 Redis keys

| Key | Type | Contents |
|---|---|---|
| `apikey:{key}` | string | the name the user entered |
| `conv:{id}:msgs` | list of JSON | `{"role": "user"/"assistant", "content": "..."}`. Expires 24 h after last use. |
| `conv:{id}:lock` | string | exists while a request for that conversation is in flight (auto-expires in 130 s) |
| `queue:jobs` | list | jobs waiting for a worker |
| `result:{job_id}` | list | the one result for that job (expires after 5 min) |
| `metrics:events` | list of JSON | request and job events, newest first, trimmed to 20,000 |
| `metrics:pods` | list of JSON | CPU/memory samples, newest first, trimmed to 20,000 |

### 4.3 Job and result

```jsonc
// Job: gateway → queue:jobs → worker
{
  "job_id": "uuid",
  "conversation_id": "uuid",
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

- **Model:** `HuggingFaceTB/SmolLM2-135M-Instruct` (tiny, has a chat template, ~1 GB RAM). If the replies are too bad for the demo, switch to `SmolLM2-360M-Instruct` or `Qwen2.5-0.5B-Instruct`. The model is set by the `MODEL_ID` env var.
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

- **Right now:** jobs waiting in the queue (`LLEN queue:jobs`), and live pods (any pod with a sample in the last 15 s), each with its CPU % and memory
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
| ConfigMap | `llm-config` | `MODEL_ID`, timeouts, `REDIS_URL`, etc. |

**Images:** pushed to Docker Hub as `<user>/llm-gateway`, `llm-worker`, `llm-sidecar`, `llm-dashboard`. Tag them with the git commit hash, not `latest`, so Kubernetes actually pulls new versions.

> **Mac gotcha:** Macs with Apple Silicon build `arm64` images, which won't run on the `amd64` VM. Build images **on the VM** (we work there through VS Code anyway). If you do build on the Mac, use `docker buildx build --platform linux/amd64`.

**VM size:** one VM can only fit about `vCPUs − 1` worker pods. An `e2-standard-4` fits about 3, enough for development. For the autoscaling demo, resize to `e2-standard-8` (about 6–7 workers). See [SETUP.md](../SETUP.md).

---

## 7. Repo layout

```
chindian-infrence/
├── CLAUDE.md               context for Claude Code sessions
├── SETUP.md                GCP SDK, VM, VS Code Remote-SSH, Docker, Kubernetes install
├── docs/DESIGN.md          this file
├── shared/schema.py        Pydantic models for Job, Result, metric events; Redis key names
├── gateway/                FastAPI app + Dockerfile
├── worker/                 worker.py, fake_worker.py (instant echo replies, no model), bench.py, Dockerfile
├── sidecar/                sidecar.py + Dockerfile
├── dashboard/              FastAPI app + Dockerfile
├── k8s/                    all manifests
├── loadtest/               script that fires concurrent chats and records latency
└── docker-compose.yml      everything (minus HPA) for a quick local run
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
