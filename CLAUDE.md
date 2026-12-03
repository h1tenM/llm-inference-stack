# CLAUDE.md

Context for Claude Code sessions on this repo. Read this first, then `docs/DESIGN.md` (architecture and contracts) and `SETUP.md` (VM and cluster setup).

## Project in one paragraph

A class project by two students: a small **self-hosted LLM hosting service**. A user gets an API key from a web page and sends chat messages over HTTP with a conversation ID. The **gateway** (FastAPI) stores conversation history in **Redis**, puts each request on a Redis **job queue**, and waits for the result. **Worker pods** run a tiny model on CPU with Hugging Face `transformers`. A **Kubernetes HPA** scales the workers on CPU. A **metrics sidecar** in every gateway and worker pod ships request, token, and CPU/memory metrics to Redis, and a small **dashboard** web app shows them on a separate port. Everything runs on **vanilla Kubernetes (kubeadm) on plain GCP Compute Engine VMs**.

## Where things stand

- As of 2026-12-02 the repo contains **only docs** (`CLAUDE.md`, `SETUP.md`, `docs/DESIGN.md`, `README.md`). No code yet.
- The next step is day 1 of the plan in `docs/DESIGN.md` §9: set up the VMs per `SETUP.md`, write `shared/schema.py`, and get a `docker-compose.yml` running the gateway against `worker/fake_worker.py`.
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
| Model `HuggingFaceTB/SmolLM2-135M-Instruct` by default | Smallest usable chat model. Upgrade to 360M or Qwen2.5-0.5B only if the replies are unusable. Set via the `MODEL_ID` env var. |
| **Plain HTTP request/response**, no WebSockets | One message equals one request. SSE streaming is a stretch goal. |
| **No HTTPS** | Not needed for the class. |
| Services exposed via **NodePort** on the VM's external IP: gateway `30080`, dashboard `30090` | No ingress controller to install. |
| **Redis for everything**: keys, history, queue, results, metrics | One stateful component. |
| Gateway waits with `BLPOP result:{job_id}` (not pub/sub) | Pub/sub can lose a result published before the gateway subscribes. |
| **HPA on CPU**, workers handle one job at a time | Works with stock metrics-server. A queue-depth autoscaler is a stretch goal. |
| **Metrics sidecar + simple dashboard**, no Grafana/Prometheus | User asked for a sidecar and a simple web page on a different port. The app writes JSONL to a shared `emptyDir`; the sidecar ships it to Redis and samples CPU/memory with psutil (`shareProcessNamespace: true`). |
| API keys are minimal (random string in Redis, no login, no rate limit) | User said authentication and billing can be ignored for now. |
| Redis uses a `hostPath` volume | kubeadm has no default storage class. |

## Conventions

- Python 3.12, FastAPI, `redis` (redis-py, use `redis.asyncio` in FastAPI apps), Pydantic v2.
- **`shared/schema.py` is the single source of truth** for Job, Result, and metric event models and Redis key names. Both gateway and worker import it. Any contract change goes in both `shared/schema.py` and `docs/DESIGN.md` §4.
- Config comes from env vars (via a ConfigMap in k8s): `REDIS_URL`, `MODEL_ID`, `REQUEST_TIMEOUT_S`, `MAX_PROMPT_TOKENS`, etc.
- k8s namespace `llm`. Manifests go in `k8s/`.
- Docker images: `<dockerhub-user>/llm-{gateway,worker,sidecar,dashboard}`, tagged with the git short SHA, never `latest`.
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

## User preferences

- Wants things **realistic and simple**. Push back on over-engineering.
- Docs should be **human-readable**. `docs/DESIGN.md` and `SETUP.md` are the project's source of truth.
- Don't commit or push unless asked.
