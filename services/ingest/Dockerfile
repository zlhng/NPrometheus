# Build context is ./services (see docker-compose.yml)
FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY ingest/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY common ./common
COPY ingest/*.py ./
CMD ["python", "main.py"]
