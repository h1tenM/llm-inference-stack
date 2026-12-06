# llm-inference-stack

Self-hosted LLM inference service: FastAPI gateway + Redis job queue + autoscaled CPU model workers on Kubernetes (kubeadm) on GCP Compute Engine. Users sign up on a web page, create API keys (each tied to one model), and chat over HTTP.

Three small models run on CPU with Hugging Face `transformers`: `smollm2-135m`, `smollm2-360m`, `qwen2.5-0.5b`. A metrics sidecar in every pod feeds a live dashboard on its own port.

- [docs/DESIGN.md](docs/DESIGN.md): architecture, contracts, Docker images, work split, plan
- [SETUP.md](SETUP.md): gcloud, VM, VS Code Remote-SSH, Docker, Kubernetes, running locally, pushing images
- [DEMO.md](DEMO.md): demo day, from a bigger VM to watching the workers autoscale
- [scripts/TESTING.md](scripts/TESTING.md): how to test everything, including the load test
- [CLAUDE.md](CLAUDE.md): context for Claude Code sessions

## Run it locally

```bash
docker compose up --build -d
```

Then open http://localhost:8000 (on the VM: forward port 8000 in VS Code's Ports tab), sign up, create a key, and:

```bash
curl -s localhost:8000/v1/chat -H "Authorization: Bearer sk-..." \
  -H "Content-Type: application/json" -d '{"message": "hello"}'
```

To check a key end to end (bad key rejected, chat, follow-up, stored history, delete), run `python3 scripts/test_api_key.py sk-...`. Add `--url http://<VM_IP>:30080` for the Kubernetes deployment, and `--other-key` with another user's key to check they can't read the conversation. It needs only the Python standard library.

The dashboard is at http://localhost:8001. The first reply from each model takes a few seconds; `smollm2-135m` is the fastest.

## Run it on Kubernetes

```bash
scripts/build_and_push.sh     # build + push the images to Docker Hub, set their tag in k8s/*.yaml
kubectl apply -f k8s/
```

Gateway at `http://<VM_IP>:30080`, dashboard at `http://<VM_IP>:30090`. Load test: `python3 loadtest/loadtest.py --key sk-... --url http://<VM_IP>:30080`.
