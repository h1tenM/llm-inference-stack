# llm-inference-stack

Self-hosted LLM inference service: FastAPI gateway + Redis job queue + autoscaled CPU model workers on Kubernetes (kubeadm) on GCP Compute Engine. Users sign up on a web page, create API keys (each tied to one model), and chat over HTTP.

- [docs/DESIGN.md](docs/DESIGN.md): architecture, contracts, Docker images, work split, plan
- [SETUP.md](SETUP.md): gcloud, VM, VS Code Remote-SSH, Docker, Kubernetes, running locally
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

For now replies come from a fake worker that echoes your message. The real model worker is next.
