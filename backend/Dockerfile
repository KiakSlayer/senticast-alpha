# Senticast Backend — Phase 1
#
# CPU build for development. For GPU inference (FinBERT via Celery),
# replace base image with nvidia/cuda:12.8.0-cudnn9-runtime-ubuntu22.04
# and install torch with the +cu128 index URL.

FROM python:3.11-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
        libpq-dev \
        gcc \
        curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Download spaCy model at build time so the container is self-contained
RUN python -m spacy download en_core_web_sm

COPY . .

EXPOSE 8000

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
