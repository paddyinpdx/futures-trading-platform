# apps/api/Dockerfile
FROM python:3.13-slim

# System deps: always needed
RUN apt-get update && apt-get install -y curl libpq-dev && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# AWS Polly for TTS
RUN pip install --no-cache-dir boto3

COPY . .

EXPOSE 8000 8001
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
