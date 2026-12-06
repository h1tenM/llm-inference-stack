# Setup: GCP VM + VS Code

Goal: each of us has our own GCP VM and edits code on it from VS Code on our laptop (Mac or Windows), with no browser SSH. The VM runs Docker and a single-node Kubernetes cluster.

Steps 1–5 run **on your laptop**. Steps 6–10 run **on the VM** (in the VS Code terminal once you're connected).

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

- `e2-standard-4` (4 vCPU, 16 GB) is plenty for development. Resize it for the load-test demo (step 11).
- 50 GB of disk leaves room for torch-based Docker images, which are big.

Open the two ports our services use (gateway 30080, dashboard 30090):
```bash
gcloud compute firewall-rules create llm-allow-nodeports \
  --network=default --allow=tcp:30080,tcp:30090 \
  --target-tags=llm-node --source-ranges=0.0.0.0/0
```
SSH (port 22) is already allowed by the default network.

## 3. Make the external IP permanent

By default the VM gets a new IP every time it starts, which breaks your SSH config. Keep the current IP for good:
```bash
gcloud compute instances describe llm-dev --zone=us-central1-a \
  --format="get(networkInterfaces[0].accessConfigs[0].natIP)"
# copy the IP it prints, then:
gcloud compute addresses create llm-dev-ip --region=us-central1 --addresses=<THAT_IP>
```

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

## 5. Connect VS Code

Add this to your SSH config file. On Mac it's `~/.ssh/config`; on Windows it's `C:\Users\<you>\.ssh\config` (create the file if it doesn't exist, with no file extension).

**Mac**
```
Host llm-dev
    HostName <STATIC_IP>
    User yourname
    IdentityFile ~/.ssh/gcp_llm
```
**Windows**
```
Host llm-dev
    HostName <STATIC_IP>
    User yourname
    IdentityFile C:\Users\<you>\.ssh\gcp_llm
```

Test it from a terminal: `ssh llm-dev`. It should log you in. Type `exit`.

In VS Code:
1. Install the **Remote - SSH** extension (by Microsoft).
2. `Cmd/Ctrl+Shift+P` → **Remote-SSH: Connect to Host…** → `llm-dev` → platform **Linux**.
3. You're now on the VM. The terminal (`` Ctrl+` ``) is a VM shell, and **File → Open Folder** browses the VM's files.
4. Install the **Python** extension again on the remote side (VS Code will offer to).

---

## 6. Basics on the VM

```bash
sudo apt-get update && sudo apt-get install -y git python3-venv python3-pip gh
gh auth login          # pick GitHub.com → HTTPS → log in with browser/device code
gh repo clone <owner>/llm-inference-stack
cd llm-inference-stack
```

**Claude Code on the VM** (it reads `CLAUDE.md` automatically):
```bash
curl -fsSL https://claude.ai/install.sh | bash
claude
```

## 7. Docker

```bash
curl -fsSL https://get.docker.com | sh
sudo usermod -aG docker $USER
# then reconnect (close the VS Code remote window and reconnect) so the group change applies
docker run --rm hello-world
docker login           # Docker Hub account, for pushing our images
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

# 8c. kubeadm, kubelet, kubectl
# We both use v1.37 (stable as of Dec 2026) so our clusters match.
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

# 8f. Single node: allow our pods to run on the control-plane node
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

## 9. Running locally with Docker Compose

Before Kubernetes, run the app with Docker Compose. From the repo root:
```bash
docker compose up --build -d      # Redis, gateway, one worker per model, sidecars, dashboard (rebuild after code changes)
docker compose ps                 # all should be "Up"
docker compose logs -f gateway    # watch logs (Ctrl+C to stop watching)
docker compose exec redis redis-cli   # look inside Redis
docker compose down               # stop; data stays in the redis-data volume
```
The first build takes a few minutes: the worker image downloads torch and the three models' weights (~3.4 GB). The three workers together use about 5 GB of RAM and, while generating, one CPU core each.

Open the web page from your laptop: in VS Code, **Ports** tab (next to Terminal) → **Forward a Port** → `8000`, then browse to http://localhost:8000. The dashboard is on port `8001`. Sign up, create an API key, and try the API from the VM terminal:
```bash
KEY=sk-...   # the key the page showed you
curl -s localhost:8000/v1/chat -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" -d '{"message": "hello"}'
```
The containers have `restart: unless-stopped`, so they come back by themselves after the VM restarts (Docker starts at boot).

Stop Compose (`docker compose stop`) before deploying to Kubernetes on the same VM, or the two compete for CPU and RAM. More checks, including the load test, are in [scripts/TESTING.md](scripts/TESTING.md).

## 10. Getting our images into the cluster

The four images we push, and what's in each, are listed in `docs/DESIGN.md` §6. Every Dockerfile copies `shared/`, so **build from the repo root** with `-f`.

**Normal way (Docker Hub):** one script builds all four images, pushes them, and writes the new tag into `k8s/*.yaml`:
```bash
docker login                      # once, as h1tenm (or set DOCKERHUB_USER=<you> for your own account)
scripts/build_and_push.sh         # tag = git short SHA, plus "-dirty" if you have uncommitted changes
kubectl apply -f k8s/
```
`NO_PUSH=1 scripts/build_and_push.sh` only builds. The script does by hand what you'd otherwise type four times:
```bash
docker build -f gateway/Dockerfile -t h1tenm/llm-gateway:$TAG .
docker push h1tenm/llm-gateway:$TAG
```

**Shortcut without pushing** (single node only): build with Docker, then copy the image into Kubernetes' containerd. In the manifest, set `imagePullPolicy: IfNotPresent`.
```bash
docker save h1tenm/llm-gateway:$TAG | sudo ctr -n k8s.io images import -
```

## 11. Day-to-day

```bash
# from your laptop
gcloud compute instances start llm-dev --zone=us-central1-a
gcloud compute instances stop  llm-dev --zone=us-central1-a     # stop when you're done; disk is still billed, compute isn't
```

**Bigger VM for the autoscaling demo:** each worker pod needs a whole CPU, so an `e2-standard-4` fits only about 2. [DEMO.md](DEMO.md) step 1 resizes to `e2-standard-16`; the cluster comes back on its own after the restart. Check with `kubectl get nodes`.

**Testing each other's deployments:** hit `http://<their-static-ip>:30080` (API) and `:30090` (dashboard) from anywhere.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `Permission denied (publickey)` | The username in `~/.ssh/config` must match the `-C yourname` from step 4. Check the key is saved on the VM (step 4, Console). |
| VS Code connects but hangs on "Setting up SSH host" | Check `ssh llm-dev` works in a plain terminal first. Then **Remote-SSH: Kill VS Code Server on Host** and retry. |
| SSH stopped working after restarting the VM | The IP changed. Do step 3 and update `HostName`. |
| `docker: permission denied` | You didn't reconnect after `usermod -aG docker`. |
| `kubeadm init` complains about the container runtime | Redo step 8b and confirm `SystemdCgroup = true`. |
| Pod stuck in `ImagePullBackOff` | Wrong image name or tag, or you built on a Mac (`arm64`). Build on the VM. |
| Pod `exec format error` | Same thing: the image was built for `arm64`. |
| `kubectl top` says metrics not available | Wait 1–2 minutes. Check the `--kubelet-insecure-tls` patch in step 8g was applied. |
| HPA shows `<unknown>` for CPU | The pod spec has no `resources.requests.cpu`, or metrics-server isn't ready yet. |
| Can't reach `:30080` from the laptop | Check the firewall rule from step 2, that the VM has the `llm-node` tag, and `kubectl get svc -n llm`. |
