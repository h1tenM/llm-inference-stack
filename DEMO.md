# Demo day

How to get from "VMs exist" to a live demo: the whole system on Kubernetes on one GCP VM, the API and key page at `http://<VM_IP>:30080`, the dashboard at `http://<VM_IP>:30090`, and a load test that makes the workers scale up and back down.

Before you start, the VM should have finished [SETUP.md](SETUP.md) steps 1–8: Kubernetes running, the firewall rule for ports 30080 and 30090, and a static IP. `<VM_IP>` below is that static IP. Steps 1–2 are for the day before; 3–5 are for demo day.

## 1. The day before: make the VM big enough

Each worker pod uses one whole CPU core while it generates (that's what the HPA measures), and Kubernetes only starts a pod if the core is free. The demo needs:

| What | CPU |
|---|---|
| Kubernetes itself (API server, etcd, DNS, metrics-server, Flannel) | ~1 |
| Gateway ×2, Redis, dashboard, sidecars | ~0.5 |
| One worker per model, always on (3 models) | 3 |
| Room to scale: `smollm2-135m` up to 6 pods, the other two up to 2 each | +7 |
| **Total** | **~11.5** |

An `e2-standard-4` (4 vCPU) only fits about 2 workers, so **resize to `e2-standard-16`** (16 vCPU, 64 GB, roughly $0.55/hour while running). From your laptop:

```bash
gcloud compute instances stop llm-dev --zone=us-central1-a
gcloud compute instances set-machine-type llm-dev --zone=us-central1-a --machine-type=e2-standard-16
gcloud compute instances start llm-dev --zone=us-central1-a
```

The static IP stays the same and the cluster comes back by itself. If the resize fails with a quota error (new projects get about 24 vCPUs per region), use `e2-standard-8` and lower `maxReplicas` in `k8s/worker-smollm2-135m.yaml` to 3.

Check on the VM:

```bash
kubectl get nodes                                   # Ready
kubectl describe node | grep -A1 Allocatable        # cpu: 16
```

## 2. The day before: deploy and do a dry run

On the VM:

```bash
cd ~/llm-inference-stack && git pull
docker compose down          # if the Compose stack is running, it would compete for CPU and RAM
kubectl apply -f k8s/
# On llm-dev two workers were parked at 0 pods for testing on 4 vCPUs. An HPA does nothing while its
# Deployment is at 0, and `apply` doesn't change the pod count, so bring them back by hand:
kubectl scale deploy -n llm worker-smollm2-135m worker-smollm2-360m worker-qwen2-5-0-5b --replicas=1
kubectl get pods -n llm -w   # Ctrl+C once everything is Running and READY
```

The first time, pulling the worker image (~2 GB download) takes a couple of minutes. You should end up with:

```
dashboard-...                1/1   Running
gateway-...  (two of them)   2/2   Running     # gateway + metrics sidecar
redis-...                    1/1   Running
worker-qwen2-5-0-5b-...      2/2   Running     # worker + metrics sidecar
worker-smollm2-135m-...      2/2   Running
worker-smollm2-360m-...      2/2   Running
```

Then `kubectl get hpa -n llm` should show `cpu: 0%/60%` for each worker HPA after a minute or so (`<unknown>` means metrics-server isn't ready yet; wait).

**Make the accounts and keys you'll use in the demo** (they're kept in Redis on the VM's disk, so they survive restarts and redeploys):

1. Open `http://<VM_IP>:30080` on your laptop, sign up (e.g. `demo` / a password you'll remember).
2. Create three keys, one per model: `smollm2-135m`, `smollm2-360m`, `qwen2.5-0.5b`. Save them in a text file; each is shown only once.
3. Sign up a second user (e.g. `other`) with one key, to show that users can't read each other's conversations.

**Smoke test** from your laptop (Python 3, nothing to install; on Windows type `python` instead of `python3`):

```bash
GW=http://<VM_IP>:30080
python3 scripts/test_api_key.py <135m key> --url $GW --other-key <other user's key>   # 9 PASS
python3 scripts/test_api_key.py <qwen key> --url $GW
```

Open the dashboard at `http://<VM_IP>:30090`: the Pods table lists 2 gateways and 3 workers.

**Dry-run the load test** (section 4, step 5) once, so you've seen it scale on this VM.

## 3. Demo day: before you present

```bash
gcloud compute instances start llm-dev --zone=us-central1-a     # if it was stopped
```

On the VM:

```bash
kubectl get pods -n llm          # all Running and READY
kubectl get hpa -n llm           # every worker HPA at 1 replica, cpu 0%/60%
# optional: clear the dry run's numbers so the dashboard starts from zero (accounts and keys stay)
kubectl exec -n llm deploy/redis -- redis-cli DEL metrics:events metrics:pods metrics:totals
```

Have these open:
- the key page `http://<VM_IP>:30080` (logged in as `demo`)
- the chat UI `http://<VM_IP>:30080/chat`
- the dashboard `http://<VM_IP>:30090`
- terminal 1 on the VM: `watch -n 2 kubectl get hpa,pods -n llm`
- terminal 2 (laptop or VM) for the load test (and backup curl commands), with your keys in variables:
  ```bash
  GW=http://<VM_IP>:30080
  K135=sk-...   K360=sk-...   KQWEN=sk-...   KOTHER=sk-...
  ```

## 4. The demo (about 10 minutes)

1. **Architecture.** Show the diagram in [docs/DESIGN.md](docs/DESIGN.md) §2: gateway → Redis queue per model → worker pods, a metrics sidecar in every pod, the dashboard, the HPA.

2. **Keys and models.** On the key page, create a key and pick a model. The full key is shown once; Redis stores only its hash.

3. *A conversation with memory (`/chat`).* Open `http://<VM_IP>:30080/chat` (or click *Chat* from the top bar):
   - Paste `$KQWEN` into the API key box—the header chip and live `/v1/models` list confirm which model the key is scoped to.
   - Click one of the example prompts or type `"Hi! My name is Sam and I study cloud computing."` Point out the wait timer and the `"Answered by <pod> (<model>)"` footer plus the session stats strip (tokens/sec, latency, worker pod).
   - Send a follow-up (`"What is my name and what do I study?"`) to show multi-turn memory—the model is stateless, so the client/gateway sends stored conversation history on each turn.
   - Click *New chat* and ask again to show a fresh `conversation_id` starts with zero history, or paste an invalid key to show the `401` JSON payload under *How this page talks to the API*.
   - *(Optional terminal/isolation check via curl, or if testing user isolation:)*
     ```bash
     curl -s $GW/v1/conversations/<id> -H "Authorization: Bearer $KOTHER"   # another user: 404
     ```

4. **The dashboard.** Tiles, the Models table (one queue and one worker each), the Pods table (CPU about 0% when idle), recent activity.

5. **Autoscaling.** Start the load test on the fastest model:
   ```bash
   python3 loadtest/loadtest.py --key $K135 --url $GW --users 12 --duration 240
   ```
   What happens, and what to point at:
   - 12 users but 1 worker: jobs pile up in `queue:jobs:smollm2-135m` (dashboard: *Queued jobs*), the worker's CPU sits near 100% (Pods table), and latency climbs (p95 chart).
   - The HPA sees CPU over 60% and adds pods: 1 → 2 → 4 → 6, a step every 15–30 s. New pods are ready about 10 s after they start, because the model is already inside the image. Watch terminal 1 and the *Worker pods by model* chart.
   - With more workers the queue drains, "workers answering" in the load test output goes up, and latency comes back down.
   - Only `smollm2-135m` scales; the other models' workers stay at 1, because each model has its own queue and its own HPA.

6. **Scaling back down.** When the load test ends (or Ctrl+C), CPU drops, and after about 60 s the HPA removes pods back down to 1. A removed worker gets `SIGTERM`, finishes the job it's working on, then exits, so the load test summary shows **0 failed** even though pods were removed mid-test.

7. **Data for the report.** Download `http://<VM_IP>:30090/export/events.csv` and `/export/pods.csv`; the load test also wrote `loadtest-<time>.csv` in the folder you ran it from.

## 5. If something goes wrong

| Symptom | Check / fix |
|---|---|
| `/chat` returns 404 | `gateway` is running an older image tag without `/chat`; check `kubectl get deploy gateway -n llm -o wide` and apply the tag containing `gateway/static/chat.html`. |
| A worker pod stays `Pending` | `kubectl describe pod -n llm <pod>` says "Insufficient cpu": the VM is too small. Resize (step 1) or lower `maxReplicas`. |
| `ImagePullBackOff` | `kubectl describe pod -n llm <pod>`: wrong image tag in `k8s/*.yaml`, or the VM can't reach Docker Hub. |
| HPA shows `<unknown>` | metrics-server isn't ready: wait a minute; `kubectl top pods -n llm` should work. |
| Load test shows `504` errors | More users than the workers can serve in 120 s. Use fewer `--users` or a higher `maxReplicas`. |
| Dashboard shows no pods | `kubectl logs -n llm deploy/gateway -c metrics-sidecar` (look for Redis errors). |
| Can't open `:30080` from the laptop | On the VM, `curl localhost:30080/healthz` works? Then it's the firewall rule or the VM's `llm-node` tag (SETUP.md step 2). |
| Everything is broken | `kubectl delete -f k8s/ && kubectl apply -f k8s/`. Keys and accounts survive (Redis data is in `/var/lib/llm-redis` on the VM). |

**Plan B, no Kubernetes:** `docker compose up -d` on the VM runs the same system without the autoscaling, on ports 8000 (gateway) and 8001 (dashboard). To reach those from a laptop, use VS Code's Ports tab, or open them in the firewall:
`gcloud compute firewall-rules create llm-allow-compose --network=default --allow=tcp:8000,tcp:8001 --target-tags=llm-node`.

**Why one big VM and not two nodes?** Joining the teammate's VM as a second Kubernetes node needs both VMs in the same GCP project and VPC network (pods on different nodes talk over internal IPs), firewall rules between them, and `kubeadm join`. One bigger VM skips all of that and gives the same demo.

## 6. After the demo

```bash
kubectl delete -f k8s/                     # remove everything (keeps the Redis data on disk)
sudo rm -rf /var/lib/llm-redis             # only if you also want to delete all accounts and keys
```

From the laptop, shrink the VM back (or just stop it):

```bash
gcloud compute instances stop llm-dev --zone=us-central1-a
gcloud compute instances set-machine-type llm-dev --zone=us-central1-a --machine-type=e2-standard-4
```
