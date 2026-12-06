#!/usr/bin/env bash
# Build our four images, push them to Docker Hub, and point k8s/*.yaml at them.
#
#   scripts/build_and_push.sh             build + push + update the image tags in k8s/*.yaml
#   NO_PUSH=1 scripts/build_and_push.sh   build only
#
# Env:
#   DOCKERHUB_USER   Docker Hub account to push to (default: h1tenm). Run `docker login` first.
#   TAG              image tag (default: the git short SHA, plus "-dirty" if there are
#                    uncommitted changes, so a tag always says which code is inside)
#
# Run it on the VM: images are built for linux/amd64, which is what the VM runs
# (a Mac would build arm64 images by default, and those fail with "exec format error").
set -euo pipefail
cd "$(dirname "$0")/.."

USER_NAME=${DOCKERHUB_USER:-h1tenm}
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
sed -i -E "s#image: [^ ]+/llm-(gateway|worker|sidecar|dashboard):[^ ]+#image: $USER_NAME/llm-\1:$TAG#" k8s/*.yaml
echo
echo "k8s/*.yaml now use $USER_NAME/llm-*:$TAG"
echo "Deploy with: kubectl apply -f k8s/"
