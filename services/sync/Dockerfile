# Build context is ./services (see docker-compose.yml)
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY sync/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY sync/*.py ./
CMD ["python", "main.py"]
