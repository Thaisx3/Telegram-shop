# Stage 1: Build dependencies
FROM python:3.15-slim AS builder

RUN apt-get update && apt-get install -y \
    build-essential \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build
COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt

# Stage 2: Runtime
FROM python:3.15-slim

RUN apt-get update && apt-get install -y \
    libpq5 \
    gosu \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Copy installed Python packages from builder
COPY --from=builder /install /usr/local

WORKDIR /app

# Copy application code
COPY . /app

# Create directories
RUN mkdir -p /app/logs /app/data
RUN useradd --create-home --uid 10001 app && chown -R app:app /app

COPY docker-entrypoint.sh /usr/local/bin/
RUN chmod +x /usr/local/bin/docker-entrypoint.sh

ENV PYTHONUNBUFFERED=1
ENV PYTHONPATH=/app
EXPOSE 10000

ENTRYPOINT ["docker-entrypoint.sh"]
CMD ["python", "run.py"]
