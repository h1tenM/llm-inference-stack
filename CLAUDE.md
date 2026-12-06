# CLAUDE.md

Context for Claude Code sessions on this repo. Read this first, then `docs/DESIGN.md` (architecture and contracts) and `SETUP.md` (VM and cluster setup).

## Project in one paragraph

A class project by two students: a small **self-hosted LLM hosting service**. A user gets an API key from a web page and sends chat messages over HTTP with a conversation ID. The **gateway** (FastAPI) stores conversation history in **Redis**, puts each request on a Redis **job queue**, and waits for the result. **Worker pods** run a tiny model on CPU with Hugging Face `transformers`. A **Kubernetes HPA** scales the workers on CPU. A **metrics sidecar** in every gateway and worker pod ships request, token, and CPU/memory metrics to Redis, and a small **dashboard** web app shows them on a separate port. Everything runs on **vanilla Kubernetes (kubeadm) on plain GCP Compute Engine VMs**.

## Where things stand

As of 2026-12-06:

- **VM:** one VM (`llm-dev`, e2-standard-4, static IP 34.56.117.112) has completed SETUP.md through step 8: Docker 29, kubeadm/kubelet/kubectl v1.37.3, Flannel, metrics-server, control-plane taint removed. The other teammate's VM is not confirmed yet.
- **All pieces are written and tested end to end** (2026-12-06), in Compose and on the VM's Kubernetes:
  - **Gateway:** accounts, API keys, the chat API, and request metric events.
  - **Worker** (`worker/worker.py`, transformers): three models (`smollm2-135m`, `smollm2-360m`, `qwen2.5-0.5b`). The fake worker shares `worker/jobloop.py` with it.
  - **Metrics:** the sidecar ships events from `/shared/events.jsonl` to Redis (`shared/metrics.py`); the dashboard reads them.
  - **Load test:** `loadtest/loadtest.py`.
  - **Kubernetes:** manifests in `k8s/`, one worker Deployment and HPA per model.
- **Images** are on Docker Hub as `h1tenm/llm-{gateway,worker,sidecar,dashboard}:03628e8-dirty`, pushed by `scripts/build_and_push.sh`, which also writes the tag into `k8s/*.yaml`. Rebuild and push after committing, so the tag names a real commit.
- **Kubernetes test on llm-dev:** all 9 key checks pass through NodePort 30080 (also reachable on the external IP).
  - The HPA scaled `smollm2-135m` from 1 to 2 pods under load and back to 1 about 60 s after the load stopped.
  - A busy worker deleted mid-test finished its job first: 57 requests, 0 failed.
  - Only about 2 workers fit on 4 vCPUs, so `worker-smollm2-360m` and `worker-qwen2-5-0-5b` are scaled to 0 there for now; `kubectl scale ... --replicas=1` brings one back.
  - Compose is stopped (`docker compose stop`, volumes kept) so it doesn't compete with Kubernetes.
- **Demo:** `DEMO.md`: resize to e2-standard-16, `kubectl apply -f k8s/`, demo script, troubleshooting. Test guide: `scripts/TESTING.md`.
- **Benchmarks (1 core):** 135m about 11 tok/s, 360m about 5.5, qwen about 4.5. RAM per worker: about 0.9, 1.8 and 2.4 GB.
- **Key check:** `python3 scripts/test_api_key.py sk-... [--url ...] [--other-key ...]` runs 9 PASS/FAIL checks against a gateway (standard library only, so it runs on the laptops too).
- **Renamed 2026-12-03** from `chindian-infrence` to `llm-inference-stack` (files, GitHub repo `h1tenM/llm-inference-stack`, Compose project). GitHub redirects the old URL. Older clones should run `git remote set-url origin https://github.com/h1tenM/llm-inference-stack.git`.
- **On GitHub:** PRs #1–#4 (shared, gateway, fake worker + Compose, key test script) are merged into `main`. The work above (worker, sidecar, dashboard, k8s, load test, demo docs) is not committed yet.
- Update this section as milestones land.

## Context from the planning conversation

- **Course background:** GCP (mostly Compute Engine), basic networking, Docker, Kubernetes (Deployments, Services, HPA), publishing Docker images, and some SDN/OpenFlow/POX. **Grading is lenient.** Don't shoehorn in course topics that don't serve the project (no SDN component).
- **Timeline:** about 5 days, no hard deadlines. Most code can be AI-generated. The goal is a **working end-to-end product**, not polish.
- **Team:** two people, each with **their own GCP VM** (budget is not a concern). One develops from **VS Code on a Mac**, the other from **VS Code on Windows**, both via **Remote-SSH** into their VM. Code is shared through GitHub.
- **Work split** (who is A or B isn't decided yet):
  - **Person A:** gateway, API-key web page, conversations, metrics dashboard
  - **Person B:** worker and model, metrics sidecar, Redis and k8s manifests, HPA, load test
  - The contracts in `docs/DESIGN.md` §4 are the boundary between the halves.
- **Languages:** both are comfortable in Python. They use FastAPI; neither has used Redis before but they're fine with it.

## Decisions already made (don't relitigate without the user)

| Decision | Reason |
|---|---|
| Vanilla Kubernetes via **kubeadm**, single node to start | User asked for "just Kubernetes". k3s was proposed and declined. |
| **No GKE, no KEDA, no GPUs, no Cloud Run** | Keep it simple, plain Compute Engine only. |
| **No Ollama / vLLM / llama.cpp server** | User explicitly doesn't want to wrap another serving API ("abstraction hell"). |
| **`transformers` + CPU-only torch, run in our own worker** | Self-hosting is the point. The hosted HF Inference API is not used. |
| Model `HuggingFaceTB/SmolLM2-135M-Instruct` by default | Smallest usable chat model. Upgrade to 360M or Qwen2.5-0.5B only if the replies are unusable. A worker's `MODEL` env var picks it from the catalog. |
| **Each API key is tied to one model** from the `MODELS` catalog in `shared/schema.py`: `smollm2-135m`, `smollm2-360m`, `qwen2.5-0.5b`. | Decided 2026-12-03: user wants an OpenRouter-like model choice per key. On 2026-12-06 the user picked the two extra models. More models = one catalog line + a worker Deployment/HPA in `k8s/` + a Compose worker. |
| **One job queue per model** (`queue:jobs:{model}`); a worker only takes jobs from its own model's queue | Follows from per-key models: a worker can't serve a job for a model it hasn't loaded. |
| **Conversations are owned by the user** (`conv:{id}:owner`), not by a key | Decided 2026-12-03 by the user. Any of a user's keys can continue a conversation; deleting a key keeps history; other users get `404`. |
| **Plain HTTP request/response**, no WebSockets | One message equals one request. SSE streaming is a stretch goal. |
| **No HTTPS** | Not needed for the class. |
| Services exposed via **NodePort** on the VM's external IP: gateway `30080`, dashboard `30090` | No ingress controller to install. |
| **Redis for everything**: keys, history, queue, results, metrics | One stateful component. |
| Gateway waits with `BLPOP result:{job_id}` (not pub/sub) | Pub/sub can lose a result published before the gateway subscribes. |
| **HPA on CPU**, workers handle one job at a time | Works with stock metrics-server. A queue-depth autoscaler is a stretch goal. |
| **Metrics sidecar + simple dashboard**, no Grafana/Prometheus | User asked for a sidecar and a simple web page on a different port. The app writes JSONL to a shared `emptyDir`; the sidecar ships it to Redis and samples CPU/memory with psutil (`shareProcessNamespace: true`). |
| Users **sign up / log in** (username + scrypt password, session token in Redis + cookie) and manage their own API keys on the web page. Still no rate limit, no billing. | Changed 2026-12-03: user asked for a login page and key management "sort of like an OpenRouter clone". Originally keys had no login. |
| Redis uses a `hostPath` volume | kubeadm has no default storage class. |

## Conventions

- Python 3.12, FastAPI, `redis` (redis-py, use `redis.asyncio` in FastAPI apps), Pydantic v2.
- **`shared/schema.py` is the single source of truth** for Job, Result, and metric event models and Redis key names. Both gateway and worker import it. Any contract change goes in both `shared/schema.py` and `docs/DESIGN.md` §4.
- Config comes from env vars (via a ConfigMap in k8s): `REDIS_URL`, `REQUEST_TIMEOUT_S`, and for workers `MODEL` (a name from `MODELS` in `shared/schema.py`, e.g. `smollm2-135m`; the Hugging Face ID is looked up there). Fixed limits (prompt tokens, history length, TTLs) are constants in `shared/schema.py`.
- k8s namespace `llm`. Manifests go in `k8s/`.
- Docker images: `<dockerhub-user>/llm-{gateway,worker,sidecar,dashboard}`, tagged with the git short SHA, never `latest`. Every Dockerfile copies `shared/`, so build from the repo root: `docker build -f gateway/Dockerfile .`. The full list is in `docs/DESIGN.md` §6.
- Keep things simple and readable. This is a class project; prefer the obvious solution over the clever one.

## Gotchas to remember

- **Build images on the VM (`amd64`).** Images built on an Apple Silicon Mac are `arm64` and fail with `exec format error`.
- Worker must call `torch.set_num_threads(1)` (matching its CPU limit), or pods compete for every core.
- Worker must handle `SIGTERM` gracefully (finish the current job, then exit; `terminationGracePeriodSeconds: 120`), or HPA scale-down drops in-flight requests.
- Download the model weights during `docker build` so pods start fast and offline.
- Install CPU-only torch from `https://download.pytorch.org/whl/cpu`, or the image balloons with CUDA.
- HPA needs `resources.requests.cpu` on the worker container, and metrics-server patched with `--kubelet-insecure-tls` on kubeadm.
- Single-node kubeadm: remove the control-plane taint, or nothing schedules.
- With `shareProcessNamespace: true`, the sidecar sees the app's processes. Measure the app's CPU, not the sidecar's own.
- History is written only after a successful reply. A per-conversation lock (`conv:{id}:lock`) prevents interleaved writes (returns `409`).
- The model is stateless: every job carries the stored history (newest 50 messages, 24 h TTL), and the worker trims it to 1024 prompt tokens. See `docs/DESIGN.md` §3 "How conversation memory works".
- **redis-py 8 times out socket reads after 5 s by default.** Any blocking command that waits longer (the gateway's `BLPOP` waits up to 120 s) needs `socket_timeout` raised; see `gateway/db.py`. Symptom: `500` with `TimeoutError: Timeout reading from redis` on replies slower than 5 s.
- In Compose, the sidecars share their app's PID namespace (`pid: "service:<app>"`). Recreating only the app (`docker compose up --build -d gateway`) kills its sidecar (exit 137); run a plain `docker compose up -d` afterwards to reattach it. Unshipped events wait in the events file, so nothing is lost.
- In shell one-liners, `pkill -f "uvicorn gateway..."` also matches the shell running the command and kills it. Use Compose, or stop processes by PID.

## User preferences

- Wants things **realistic and simple**. Push back on over-engineering.
- Docs should be **human-readable**. `docs/DESIGN.md` and `SETUP.md` are the project's source of truth.
- Don't commit or push unless asked.
- **No AI attribution anywhere in the repo:** no `Co-Authored-By: Claude` trailer in commits, no "Generated with Claude Code" line in PR descriptions or comments, no credit lines in files.
