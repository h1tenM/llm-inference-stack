# Setup: GCP VM + Kubernetes

How to run the whole stack on one GCP Compute Engine VM, with Docker and a single-node Kubernetes cluster (kubeadm). Steps 1–5 create the VM and run **on your laptop** (Mac or Windows). From step 6 on, everything runs **on the VM**, and any Ubuntu amd64 machine works the same way.

> **Windows note:** use **PowerShell**. Multi-line commands below use `\` at the end of a line. In PowerShell, replace it with a backtick `` ` ``, or put the whole command on one line.

---

## 1. Install the Google Cloud CLI (`gcloud`)

**Mac**
```bash
brew install --cask gcloud-cli
```
If that cask name doesn't exist, use the installer from https://cloud.google.com/sdk/docs/install instead (download the macOS archive, unpack it, run `./google-cloud-sdk/install.sh`, then open a new terminal).

**Windows**
Download and run `GoogleCloudSDKInstaller.exe` from https://cloud.google.com/sdk/docs/install. Leave "Run `gcloud init`" checked at the end.

**Both**
```bash
gcloud init                 # log in with your Google account, pick or create a project, default zone us-central1-a
gcloud services enable compute.googleapis.com
```
Your project needs a billing account linked (Console → Billing) before you can create a VM.

## 2. Create the VM

```bash
gcloud compute instances create llm-dev \
  --zone=us-central1-a \
  --machine-type=e2-standard-4 \
  --image-family=ubuntu-2404-lts-amd64 --image-project=ubuntu-os-cloud \
  --boot-disk-size=50GB --boot-disk-type=pd-balanced \
  --tags=llm-node
```

- `e2-standard-4` (4 vCPU, 16 GB) is plenty for development. To watch the autoscaler use all its workers, resize it later (step 11).
- 50 GB of disk leaves room for the worker image, which is big (torch plus three models).

Open the two ports the services use (gateway 30080, dashboard 30090), **only to your own IP**. The app has no HTTPS, no rate limits and no login on the dashboard, so don't open it to the whole internet:
```bash
gcloud compute firewall-rules create llm-allow-nodeports \
  --network=default --allow=tcp:30080,tcp:30090 \
  --target-tags=llm-node --source-ranges=<YOUR_IP>/32
```
`curl -s https://ifconfig.me` prints your IP. SSH (port 22) is already allowed by the default network.

## 3. Make the external IP permanent

By default the VM gets a new IP every time it starts, which breaks your SSH config. Keep the current IP:
```bash
gcloud compute instances describe llm-dev --zone=us-central1-a \
  --format="get(networkInterfaces[0].accessConfigs[0].natIP)"
# copy the IP it prints, then:
gcloud compute addresses create llm-dev-ip --region=us-central1 --addresses=<THAT_IP>
```
A reserved IP is billed until you release it (step 12).

## 4. SSH key

Make a key just for this VM. Replace `yourname` with a lowercase username; it becomes your Linux user on the VM.

**Mac**
```bash
ssh-keygen -t ed25519 -f ~/.ssh/gcp_llm -C yourname
cat ~/.ssh/gcp_llm.pub
```
**Windows (PowerShell)**
```powershell
ssh-keygen -t ed25519 -f $HOME\.ssh\gcp_llm -C yourname
Get-Content $HOME\.ssh\gcp_llm.pub
```
(Windows 10 and 11 already include `ssh`. If `ssh-keygen` isn't found: Settings → System → Optional features → add "OpenSSH Client".)

Add the public key to the VM: **GCP Console → Compute Engine → VM instances → `llm-dev` → Edit → Security and access → SSH Keys → Add item.** Paste the whole `.pub` line, then click **Save**.

## 5. Connect

Add this to your SSH config file. On Mac it's `~/.ssh/config`; on Windows it's `C:\Users\<you>\.ssh\config` (create the file if it doesn't exist, with no file extension).

```
Host llm-dev
    HostName <STATIC_IP>
    User yourname
    IdentityFile ~/.ssh/gcp_llm
```
On Windows, use `IdentityFile C:\Users\<you>\.ssh\gcp_llm`.

Test it: `ssh llm-dev` should log you in.

To edit code on the VM from VS Code, install the **Remote - SSH** extension, then `Cmd/Ctrl+Shift+P` → **Remote-SSH: Connect to Host…** → `llm-dev` → **Linux**. The terminal (`` Ctrl+` ``) is then a VM shell, and the **Ports** tab can forward the Docker Compose ports (8000, 8001) to your laptop.

---

## 6. Basics on the VM

```bash
sudo apt-get update && sudo apt-get install -y git python3
git clone https://github.com/h1tenM/llm-inference-stack.git
cd llm-inference-stack
```

## 7. Docker

```bash
curl -fsSL https://get.docker.com | sh
sudo usermod -aG docker $USER
# then log out and back in (or reconnect VS Code) so the group change applies
docker run --rm hello-world
docker login           # your Docker Hub account, for pushing the images (step 10)
```

## 8. Kubernetes (single node, kubeadm)

Install Docker **first** (step 7). Docker installs containerd, and here we configure that same containerd for Kubernetes.

```bash
# 8a. Kernel settings Kubernetes needs
cat <<EOF | sudo tee /etc/modules-load.d/k8s.conf
overlay
br_netfilter
EOF
sudo modprobe overlay && sudo modprobe br_netfilter
cat <<EOF | sudo tee /etc/sysctl.d/k8s.conf
net.bridge.bridge-nf-call-iptables  = 1
net.bridge.bridge-nf-call-ip6tables = 1
net.ipv4.ip_forward                 = 1
EOF
sudo sysctl --system

# 8b. Point containerd at Kubernetes (Docker's default config turns off the part Kubernetes uses)
containerd config default | sudo tee /etc/containerd/config.toml > /dev/null
sudo sed -i 's/SystemdCgroup = false/SystemdCgroup = true/' /etc/containerd/config.toml
grep SystemdCgroup /etc/containerd/config.toml     # must say: true
sudo systemctl restart containerd

# 8c. kubeadm, kubelet, kubectl (we used v1.37, the stable release in Dec 2026)
K8S=v1.37
sudo apt-get install -y apt-transport-https ca-certificates curl gpg
sudo mkdir -p -m 755 /etc/apt/keyrings
curl -fsSL https://pkgs.k8s.io/core:/stable:/$K8S/deb/Release.key | sudo gpg --dearmor -o /etc/apt/keyrings/kubernetes-apt-keyring.gpg
echo "deb [signed-by=/etc/apt/keyrings/kubernetes-apt-keyring.gpg] https://pkgs.k8s.io/core:/stable:/$K8S/deb/ /" | sudo tee /etc/apt/sources.list.d/kubernetes.list
sudo apt-get update && sudo apt-get install -y kubelet kubeadm kubectl
sudo apt-mark hold kubelet kubeadm kubectl

# 8d. Create the cluster
sudo kubeadm init --pod-network-cidr=10.244.0.0/16
mkdir -p $HOME/.kube
sudo cp /etc/kubernetes/admin.conf $HOME/.kube/config
sudo chown $(id -u):$(id -g) $HOME/.kube/config

# 8e. Pod network (Flannel)
kubectl apply -f https://github.com/flannel-io/flannel/releases/latest/download/kube-flannel.yml

# 8f. Single node: allow pods to run on the control-plane node
kubectl taint nodes --all node-role.kubernetes.io/control-plane-

# 8g. metrics-server (the HPA needs it). The extra flag is needed on kubeadm clusters.
kubectl apply -f https://github.com/kubernetes-sigs/metrics-server/releases/latest/download/components.yaml
kubectl patch deployment metrics-server -n kube-system --type=json \
  -p='[{"op":"add","path":"/spec/template/spec/containers/0/args/-","value":"--kubelet-insecure-tls"}]'
```

**Check it worked** (give it a minute):
```bash
kubectl get nodes              # STATUS should be Ready
kubectl get pods -A            # everything Running
kubectl top nodes              # shows CPU/memory (metrics-server works)
```

## 9. Run it with Docker Compose (optional)

Compose runs the same system without Kubernetes and the autoscaler. It's the quickest way to try the app or work on the code. From the repo root:
```bash
docker compose up --build -d      # Redis, gateway, one worker per model, sidecars, dashboard (rebuild after code changes)
docker compose ps                 # all should be "Up"
docker compose logs -f gateway    # watch logs (Ctrl+C to stop watching)
docker compose exec redis redis-cli   # look inside Redis
docker compose down               # stop; data stays in the redis-data volume
```
The first build takes a few minutes: the worker image downloads torch and the three models' weights (~3.4 GB). The three workers together use about 5 GB of RAM and, while generating, one CPU core each.

The gateway is on http://localhost:8000 and the dashboard on http://localhost:8001. To use other ports, set `GATEWAY_PORT` and `DASHBOARD_PORT` (in the shell or a `.env` file). Sign up, create an API key, and try it:
```bash
KEY=sk-...   # the key the page showed you
curl -s localhost:8000/v1/chat -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" -d '{"message": "hello"}'
```
The containers have `restart: unless-stopped`, so they come back by themselves after the VM restarts.

Stop Compose (`docker compose stop`) before deploying to Kubernetes on the same machine, or the two compete for CPU and RAM. More checks, including the load test, are in [scripts/TESTING.md](scripts/TESTING.md).

## 10. Build and push the images

Kubernetes pulls four images: gateway, worker, sidecar and dashboard (`docs/DESIGN.md` §6 lists what's in each). One script builds them for `linux/amd64`, pushes them to your Docker Hub account, and writes the new tag into `k8s/*.yaml`:
```bash
docker login
DOCKERHUB_USER=<your-dockerhub-user> scripts/build_and_push.sh   # tag = git short SHA, plus "-dirty" if you have uncommitted changes
```
`NO_PUSH=1` only builds. Every Dockerfile copies `shared/`, so building by hand works from the repo root with `-f`:
```bash
docker build -f gateway/Dockerfile -t <your-dockerhub-user>/llm-gateway:$TAG .
```

**Shortcut without pushing** (single node only): build with Docker, copy the image into Kubernetes' containerd, and set `imagePullPolicy: IfNotPresent` in the manifest.
```bash
docker save <your-dockerhub-user>/llm-gateway:$TAG | sudo ctr -n k8s.io images import -
```

## 11. Deploy to Kubernetes

```bash
kubectl apply -f k8s/
kubectl get pods -n llm -w   # Ctrl+C once everything is Running and READY
```
The first time, pulling the worker image (~2 GB) takes a couple of minutes. You should end up with:

```
dashboard-...                1/1   Running
gateway-...  (two of them)   2/2   Running     # gateway + metrics sidecar
redis-...                    1/1   Running
worker-qwen2-5-0-5b-...      2/2   Running     # worker + metrics sidecar
worker-smollm2-135m-...      2/2   Running
worker-smollm2-360m-...      2/2   Running
```

The gateway (key page, API and `/chat`) is at `http://<STATIC_IP>:30080`, the dashboard at `http://<STATIC_IP>:30090`. `kubectl get hpa -n llm` should show `cpu: 0%/60%` for each worker after a minute (`<unknown>` means metrics-server isn't ready yet).

The chat page's "Live metrics" link comes from `DASHBOARD_URL` in `k8s/config.yaml`: `":30090"` means "same host, port 30090". If you change the dashboard's `nodePort` in `k8s/dashboard.yaml`, change it there too, or set a full URL.

**Make the VM big enough to autoscale.** Each worker pod uses one whole CPU core, and Kubernetes only starts a pod if a core is free:

| What | CPU |
|---|---|
| Kubernetes itself (API server, etcd, DNS, metrics-server, Flannel) | ~1 |
| Gateway ×2, Redis, dashboard, sidecars | ~0.5 |
| One worker per model, always on (3 models) | 3 |
| Room to scale: `smollm2-135m` up to 6 pods, the other two up to 2 each | +7 |
| **Total** | **~11.5** |

An `e2-standard-4` fits only about 2 workers (the rest stay `Pending`). Resize to `e2-standard-16` (16 vCPU, 64 GB) from your laptop:
```bash
gcloud compute instances stop llm-dev --zone=us-central1-a
gcloud compute instances set-machine-type llm-dev --zone=us-central1-a --machine-type=e2-standard-16
gcloud compute instances start llm-dev --zone=us-central1-a
```
The static IP stays the same and the cluster comes back by itself. If the resize fails with a quota error (new projects get about 24 vCPUs per region), use `e2-standard-8` and lower `maxReplicas` in `k8s/worker-smollm2-135m.yaml` to 3. Then run the load test in [scripts/TESTING.md](scripts/TESTING.md) §5 and watch the workers scale.

## 12. Day-to-day and cleanup

```bash
# from your laptop
gcloud compute instances start llm-dev --zone=us-central1-a
gcloud compute instances stop  llm-dev --zone=us-central1-a     # stop when you're done; disk is still billed, compute isn't
```

To remove the app but keep accounts and keys (Redis saves them in `/var/lib/llm-redis` on the VM):
```bash
kubectl delete -f k8s/
sudo rm -rf /var/lib/llm-redis     # only if you also want to delete all accounts, keys and conversations
```

When you're completely done, delete the VM and release the IP, or both keep costing money:
```bash
gcloud compute instances delete llm-dev --zone=us-central1-a
gcloud compute addresses delete llm-dev-ip --region=us-central1
gcloud compute firewall-rules delete llm-allow-nodeports
```

## Troubleshooting

| Symptom | Fix |
|---|---|
| `Permission denied (publickey)` | The username in `~/.ssh/config` must match the `-C yourname` from step 4. Check the key is saved on the VM (step 4, Console). |
| VS Code connects but hangs on "Setting up SSH host" | Check `ssh llm-dev` works in a plain terminal first. Then **Remote-SSH: Kill VS Code Server on Host** and retry. |
| SSH stopped working after restarting the VM | The IP changed. Do step 3 and update `HostName`. |
| `docker: permission denied` | You didn't log out and back in after `usermod -aG docker`. |
| `kubeadm init` complains about the container runtime | Redo step 8b and confirm `SystemdCgroup = true`. |
| Pod stuck in `ImagePullBackOff` | `kubectl describe pod -n llm <pod>`. If the image is `your-dockerhub-user/...:build-first`, you haven't run `scripts/build_and_push.sh` yet (step 10). Otherwise: a wrong tag, the image isn't public, or the VM can't reach Docker Hub. |
| Pod `exec format error` | The image was built for `arm64` (a plain `docker build` on an Apple Silicon Mac). Use `scripts/build_and_push.sh`, which builds for `amd64`. |
| A worker pod stays `Pending` | `kubectl describe pod -n llm <pod>` says "Insufficient cpu": the VM is too small. Resize (step 11) or lower `maxReplicas`. |
| `kubectl top` says metrics not available | Wait 1–2 minutes. Check the `--kubelet-insecure-tls` patch in step 8g was applied. |
| HPA shows `<unknown>` for CPU | metrics-server isn't ready yet, or the pod spec has no `resources.requests.cpu`. |
| Load test shows `504` errors | More users than the workers can serve in 120 s. Use fewer `--users` or a higher `maxReplicas`. |
| Dashboard shows no pods | `kubectl logs -n llm deploy/gateway -c metrics-sidecar` (look for Redis errors). |
| Can't reach `:30080` from the laptop | On the VM, does `curl localhost:30080/healthz` work? Then it's the firewall rule (is your IP still the same?) or the VM's `llm-node` tag (step 2). |
| Everything is broken | `kubectl delete -f k8s/ && kubectl apply -f k8s/`. Accounts and keys survive (Redis data is in `/var/lib/llm-redis` on the VM). |
