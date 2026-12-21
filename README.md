# llm-inference-stack

A self-hosted LLM API on Kubernetes. Sign up, get an API key, and chat with small open models running on CPU. The workers scale up and down with load.

![Architecture: gateway, Redis job queues, autoscaled model workers, metrics sidecars and a dashboard](docs/images/architecture.svg)

## Features

- Runs its own models: SmolLM2 (135M and 360M) and Qwen2.5 (0.5B) on CPU with Hugging Face `transformers`. No external inference API.
- Sign-up page and API keys, each key tied to one model. Keys are stored as SHA-256 hashes and passwords with scrypt.
- Conversations with memory. The gateway keeps the history in Redis, and other users can't read it.
- One Redis job queue per model, so any gateway pod can take any request and any worker for that model can answer it.
- A Kubernetes HPA per model adds worker pods under load. On scale-down a worker finishes its current reply before exiting, so no requests are dropped.
- A metrics sidecar in every pod and a live dashboard: queue depth, latency, tokens/s, CPU and memory per pod, and CSV export.
- A chat page for trying a key in the browser, plus a load test and an end-to-end API check that need nothing but Python.

![What happens on one chat request](docs/images/request-flow.svg)

## Setup

With Docker Compose (no Kubernetes or autoscaling). The first build downloads torch and the three models, about 3.4 GB, and the three workers use about 5 GB of RAM.

```bash
git clone https://github.com/h1tenM/llm-inference-stack.git
cd llm-inference-stack
docker compose up --build -d
```

Open http://localhost:8000, sign up and create a key. Then chat at http://localhost:8000/chat, or:

```bash
curl localhost:8000/v1/chat -H "Authorization: Bearer sk-..." \
  -H "Content-Type: application/json" -d '{"message": "What is a Kubernetes pod?"}'
```

Send the `conversation_id` from the reply with your next message to continue the conversation. The dashboard is at http://localhost:8001. To use other ports, set `GATEWAY_PORT` and `DASHBOARD_PORT`.

On Kubernetes (any cluster with metrics-server; [SETUP.md](SETUP.md) builds one on a GCP VM with kubeadm):

```bash
DOCKERHUB_USER=<you> scripts/build_and_push.sh   # build and push the images, set their tags in k8s/
kubectl apply -f k8s/
```

The gateway is on port 30080 of the node and the dashboard on 30090. Each worker takes a full CPU core, so letting every model scale to its maximum needs about 12 vCPUs.

To test it:

```bash
python3 scripts/test_api_key.py sk-... --url http://<node>:30080         # 9 end-to-end checks
python3 loadtest/loadtest.py --key sk-... --url http://<node>:30080 --users 12   # watch the HPA add workers
```

This is a class project: plain HTTP, no rate limits, and no login on the dashboard. Don't expose it to the internet as is.

---

More in [docs/DESIGN.md](docs/DESIGN.md) (architecture, API, configuration), [SETUP.md](SETUP.md) (VM and cluster) and [scripts/TESTING.md](scripts/TESTING.md).

Built by Hiten Malhotra and Jay Shi as a final project for a cloud computing course. MIT License.
