# Metrics dashboard. Build from the repo root, so shared/ is included:
#   docker build -f dashboard/Dockerfile -t <dockerhub-user>/llm-dashboard:$(git rev-parse --short HEAD) .
FROM python:3.12-slim

WORKDIR /app

COPY dashboard/requirements.txt dashboard/requirements.txt
RUN pip install --no-cache-dir -r dashboard/requirements.txt

COPY shared/ shared/
COPY dashboard/ dashboard/

EXPOSE 8000
CMD ["uvicorn", "dashboard.app:app", "--host", "0.0.0.0", "--port", "8000"]
