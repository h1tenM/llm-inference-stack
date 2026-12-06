# Metrics sidecar. Build from the repo root, so shared/ is included:
#   docker build -f sidecar/Dockerfile -t <dockerhub-user>/llm-sidecar:$(git rev-parse --short HEAD) .
FROM python:3.12-slim

WORKDIR /app
ENV PYTHONUNBUFFERED=1

COPY sidecar/requirements.txt sidecar/requirements.txt
RUN pip install --no-cache-dir -r sidecar/requirements.txt

COPY shared/ shared/
COPY sidecar/ sidecar/

CMD ["python", "-m", "sidecar.sidecar"]
