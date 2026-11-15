# Build context is ./services (see docker-compose.yml)
FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY rag/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY common ./common
COPY rag/*.py ./
ENV PYTHONPATH=/app
EXPOSE 8000
CMD ["uvicorn", "main:app", "--app-dir", "/app", "--host", "0.0.0.0", "--port", "8000"]
