# apps/tts-service/Dockerfile
FROM python:3.11-slim

# NEW: Install system dependencies for audio (ffmpeg)
# This is required by pydub and soundfile to handle audio encoding/decoding
RUN apt-get update && apt-get install -y ffmpeg curl wget espeak libpq-dev && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# 1. Install dependencies
COPY requirements.txt .
# Use the simpler paths, relative to the context (apps/tts-service)
RUN pip install --no-cache-dir -r requirements.txt

# 2. Copy application code
COPY alert_parser.py .
COPY enrichment.py .
COPY logger.py .
COPY main.py .
COPY options_service.py .
COPY options_simulator.py .
COPY pre_init.py .
COPY schwab_auth.py .
COPY spx_options_provider.py .
COPY trading_engine.py .

ENV PHONEMIZER_ESPEAK_VOICE "en-us"

# Expose ports for HTTP and WebSocket
EXPOSE 8000
EXPOSE 8001

# Command to run the service
CMD ["sh", "-c", "python3 pre_init.py && uvicorn main:app --host 0.0.0.0 --port 8000"]