# Testing

How to check that everything works, from a quick key check to the autoscaling test. The two test scripts (`scripts/test_api_key.py` and `loadtest/loadtest.py`) need only Python 3, so they also run on your laptop. On Windows, type `python` instead of `python3`.

Pick the gateway you're testing:

| Where | Gateway (key page, API, `/chat`) | Dashboard |
|---|---|---|
| Docker Compose | `http://localhost:8000` (or `$GATEWAY_PORT`) | `http://localhost:8001` (or `$DASHBOARD_PORT`) |
| Kubernetes, from the VM | `http://localhost:30080` | `http://localhost:30090` |
| Kubernetes, from anywhere | `http://<VM_IP>:30080` | `http://<VM_IP>:30090` |

The port goes right after the IP: `http://<VM_IP>:30080/`, not `http://<VM_IP>/:30080`. To open a Compose port on a VM from your laptop, forward it in VS Code's **Ports** tab or with `ssh -L 8000:localhost:8000 llm-dev`.

## 1. Get keys

Open the gateway in a browser, sign up, and create a key for each model you want to test (each key is tied to one model). For the "another user" check in section 2, sign up a second user too and create one key for them.

The quickest manual test is the chat page at `<gateway>/chat` (or **Chat** in the key page's top bar): paste a key and talk to its model. It shows which worker pod answered and how long it took, and *How this page talks to the API* shows the raw request and response.

```bash
GW=http://localhost:8000          # or one of the other gateway addresses above
K135=sk-...  K360=sk-...  KQWEN=sk-...  KOTHER=sk-...
```

## 2. Check a key end to end

```bash
python3 scripts/test_api_key.py $K135 --url $GW --other-key $KOTHER
```

It runs 9 checks and prints PASS or FAIL for each:

- the gateway is up (`/healthz`)
- a made-up key is rejected
- the key can start a conversation, then continue it
- the worker received the earlier messages
- the history is stored
- another user's key gets `404`
- the conversation can be deleted, and is gone afterwards

It deletes the conversation it made at the end; add `--keep` to keep it. Without `--other-key` it runs 8 checks.

Run it once per model: `$K360`, `$KQWEN`. The first reply from a model can take 5–25 s on one CPU core; `smollm2-135m` is the fastest.

## 3. Try the API by hand

```bash
curl -s $GW/v1/chat -H "Authorization: Bearer $KQWEN" -H "Content-Type: application/json" \
  -d '{"message": "My name is Sam. What is Kubernetes?"}'
curl -s $GW/v1/chat -H "Authorization: Bearer $KQWEN" -H "Content-Type: application/json" \
  -d '{"conversation_id": "<id from the first reply>", "message": "What is my name?"}'
curl -s $GW/v1/conversations/<id> -H "Authorization: Bearer $KQWEN"
curl -s $GW/v1/models
```

The reply also says which `worker` pod answered, `latency_ms`, and the token counts. For memory tests, use `qwen2.5-0.5b`: the SmolLM2 models get the history too, but often ignore it.

## 4. Check the metrics

Open the dashboard. After a few chats you should see:
- every pod in the **Pods** table (sampled every 5 s), with CPU near 100% on a worker while it generates and about 0% when idle
- your requests and jobs in **Recent activity** (they show up within a second)
- the token and latency numbers in the **Models** table

Raw data: `<dashboard>/api/summary`, `<dashboard>/export/events.csv` and `<dashboard>/export/pods.csv`.

If nothing shows up, look at the sidecar's log:

```bash
docker compose logs gateway-sidecar                          # Compose
kubectl logs -n llm deploy/gateway -c metrics-sidecar        # Kubernetes
```

## 5. Load test and autoscaling (Kubernetes)

```bash
python3 loadtest/loadtest.py --key $K135 --url $GW --users 12 --duration 240
```

Watch it in a second terminal on the VM:

```bash
watch -n 2 kubectl get hpa,pods -n llm
```

What to expect:

1. **0–30 s:** the one worker's CPU goes to 100%. Jobs wait in the queue (dashboard: *Queued jobs*).
2. **30–90 s:** the HPA adds pods, about one step every 15–30 s, up to its `maxReplicas`. A new pod is ready about 10 s after it starts, or about a minute if the node has to pull the image first.
3. **More pods:** the load test's "workers answering" count goes up and latency comes down.
4. **After the test ends:** about 60 s after CPU drops, the HPA removes pods back down to 1.
5. **The summary should say `0 failed`.**

Give `--key` more than once to spread users across models; each model has its own queue and its own HPA. Every request is also written to `loadtest-<time>.csv` for graphs.

A pod that stays `Pending` means the VM is out of CPU: each worker needs one whole core. On an `e2-standard-4` only about two workers fit. That's fine for testing, but scaling to every worker needs a bigger VM (see [SETUP.md](../SETUP.md) step 11).

**Graceful shutdown check:** during a load test, delete a busy worker:

```bash
kubectl delete pod -n llm <a worker pod>
```

It gets `SIGTERM`, finishes the job it's on, then exits. The load test should still say `0 failed`.

## 6. After changing code

**Compose:**

```bash
docker compose up --build -d
```

This rebuilds and restarts what changed. If you rebuild only some services, run a plain `docker compose up -d` afterwards so the metrics sidecars reattach.

**Kubernetes:**

```bash
DOCKERHUB_USER=<your-dockerhub-user> scripts/build_and_push.sh
kubectl apply -f k8s/
```

The script builds the four images, pushes them to Docker Hub as `<your-dockerhub-user>/llm-*:<git sha>`, and updates the tags in `k8s/*.yaml`. Run `docker login` first. Then rerun sections 2 and 4.

**Without a real model:** the fake worker echoes your message back instead of running a model, so you can work on the gateway, chat page or dashboard without building the 3.4 GB worker image. It serves the `smollm2-135m` queue, so use a `smollm2-135m` key:

```bash
docker compose --profile fake up --build -d redis gateway gateway-sidecar dashboard fake-worker fake-worker-sidecar
```

If the real workers are already running, `docker compose stop worker-smollm2-135m` first, or the two share that queue.
