#!/usr/bin/env bash
# Build our four images, push them to Docker Hub, and point k8s/*.yaml at them.
#
#   scripts/build_and_push.sh             build + push + update the image tags in k8s/*.yaml
#   NO_PUSH=1 scripts/build_and_push.sh   build only
#
# Env:
#   DOCKERHUB_USER   Docker Hub account to push to (required). Run `docker login` first.
#   TAG              image tag (default: the git short SHA, plus "-dirty" if there are
#                    uncommitted changes, so a tag always says which code is inside)
#
# Images are built for linux/amd64, which is what a GCP VM runs. Building on an amd64
# machine is fastest; on an Apple Silicon Mac it works too, but runs under emulation.
set -euo pipefail
cd "$(dirname "$0")/.."

USER_NAME=${DOCKERHUB_USER:?set DOCKERHUB_USER to your Docker Hub username}
if [ -z "${TAG:-}" ]; then
  TAG=$(git rev-parse --short HEAD)
  [ -z "$(git status --porcelain)" ] || TAG="$TAG-dirty"
fi

for name in gateway sidecar dashboard worker; do
  image="$USER_NAME/llm-$name:$TAG"
  echo "=== $image"
  docker build --platform linux/amd64 -f "$name/Dockerfile" -t "$image" .
  if [ -z "${NO_PUSH:-}" ]; then
    docker push "$image"
  fi
done

# Point every manifest at the images just built.
# (-i.bak works with both GNU sed on Linux and BSD sed on macOS.)
sed -i.bak -E "s#image: [^ ]+/llm-(gateway|worker|sidecar|dashboard):[^ ]+#image: $USER_NAME/llm-\1:$TAG#" k8s/*.yaml
rm -f k8s/*.yaml.bak
echo
echo "k8s/*.yaml now use $USER_NAME/llm-*:$TAG"
echo "Deploy with: kubectl apply -f k8s/"
