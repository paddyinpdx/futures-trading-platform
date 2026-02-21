FROM python:3.13-slim

WORKDIR /app

# Install dependencies
COPY health/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy shared package
COPY shared /app/shared

# Copy application code
COPY health /app/

# Run as non-root user
RUN useradd -m appuser && chown -R appuser:appuser /app
USER appuser

CMD ["python", "main.py"]
