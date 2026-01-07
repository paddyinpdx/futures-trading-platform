# apps/api/Dockerfile
FROM python:3.11-slim

# Install system dependencies for audio (ffmpeg) and database
RUN apt-get update && apt-get install -y ffmpeg curl wget espeak libpq-dev && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# 1. Install dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 2. Copy application code
COPY main.py .
COPY brokers/ ./brokers/
COPY core/ ./core/
COPY domain/ ./domain/
COPY handlers/ ./handlers/
COPY options/ ./options/
COPY repositories/ ./repositories/
COPY routers/ ./routers/
COPY schedulers/ ./schedulers/
COPY schemas/ ./schemas/
COPY services/ ./services/
COPY simulation/ ./simulation/
COPY utils/ ./utils/
COPY data/ ./data/

ENV PHONEMIZER_ESPEAK_VOICE "en-us"

# Expose ports for HTTP and WebSocket
EXPOSE 8000
EXPOSE 8001

# Command to run the service
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]