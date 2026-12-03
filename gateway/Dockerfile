# Build from the repo root, so shared/ is included:
#   docker build -f gateway/Dockerfile -t <dockerhub-user>/llm-gateway:$(git rev-parse --short HEAD) .
FROM python:3.12-slim

WORKDIR /app

COPY gateway/requirements.txt gateway/requirements.txt
RUN pip install --no-cache-dir -r gateway/requirements.txt

COPY shared/ shared/
COPY gateway/ gateway/

EXPOSE 8000
CMD ["uvicorn", "gateway.app:app", "--host", "0.0.0.0", "--port", "8000"]
