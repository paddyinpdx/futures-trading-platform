# apps/api/Dockerfile
FROM python:3.13-slim

ARG SKIP_TTS_MODELS=false

# System deps: always needed
RUN apt-get update && apt-get install -y curl libpq-dev && rm -rf /var/lib/apt/lists/*

# Conditional TTS system deps (espeak, ffmpeg only for Kokoro)
RUN if [ "$SKIP_TTS_MODELS" != "true" ]; then \
      apt-get update && apt-get install -y ffmpeg espeak && rm -rf /var/lib/apt/lists/*; \
    fi

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Conditional Kokoro TTS packages (~200MB savings when skipped)
RUN if [ "$SKIP_TTS_MODELS" != "true" ]; then \
      pip install --no-cache-dir kokoro-onnx onnxruntime; \
    fi

# Always install boto3 for Polly (lightweight)
RUN pip install --no-cache-dir boto3

COPY . .

ENV PHONEMIZER_ESPEAK_VOICE="en-us"

EXPOSE 8000 8001
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
