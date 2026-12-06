# Real worker: CPU-only torch + transformers, with every model in shared/schema.py MODELS
# downloaded at build time. One image serves all models; the MODEL env var picks one.
# Build from the repo root, so shared/ is included:
#   docker build -f worker/Dockerfile -t <dockerhub-user>/llm-worker:$(git rev-parse --short HEAD) .
FROM python:3.12-slim

WORKDIR /app
ENV PYTHONUNBUFFERED=1 HF_HOME=/models

# CPU-only torch. The default torch from PyPI bundles CUDA and is several GB bigger.
RUN pip install --no-cache-dir torch==2.15.0 --index-url https://download.pytorch.org/whl/cpu
COPY worker/requirements.txt worker/requirements.txt
RUN pip install --no-cache-dir -r worker/requirements.txt

# Model weights, baked into the image. This layer is rebuilt only when the model
# catalog (shared/schema.py) or the download script changes.
COPY shared/__init__.py shared/schema.py shared/
COPY worker/download_models.py worker/download_models.py
RUN python -m worker.download_models

# From here on the worker never contacts huggingface.co.
ENV HF_HUB_OFFLINE=1
COPY shared/ shared/
COPY worker/ worker/

CMD ["python", "-m", "worker.worker"]
