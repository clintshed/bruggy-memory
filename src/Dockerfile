# bruggy-memory application image.
# Mirrors the bruggy-forever Docker convention; APP_VERSION is baked via
#   docker build --build-arg APP_VERSION=<sha>
FROM python:3.12-slim AS base

ARG APP_VERSION=0.0.0-dev
ENV APP_VERSION=${APP_VERSION} \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Install Python deps first for better layer caching.
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Copy the application source.
COPY src/ ./src/

# Runtime data (mounted as a named volume in compose).
RUN mkdir -p /app/data /app/staging /app/logs
VOLUME ["/app/data", "/app/staging", "/app/logs"]
ENV STAGING_DIR=/app/staging
ENV LOG_DIR=/app/logs

EXPOSE 8000

# Health check hits the API /health endpoint. Kept to a single logical line:
# python -c strips backslash-newlines, and a `try:` cannot follow a `;` inside
# one -c expression, so we use a bare conditional expression. Any failure
# (connection refused mid-startup, bad JSON, status != ok) raises or yields 1,
# which Docker treats as unhealthy.
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import urllib.request,json,sys; sys.exit(0 if json.load(urllib.request.urlopen('http://127.0.0.1:8000/health',timeout=4)).get('status')=='ok' else 1)"

# Default command serves the API + scheduler. Override in compose with a
# subcommand (pull, catch-up, health) or args if needed.
CMD ["python", "-m", "uvicorn", "api_server:app", "--host", "0.0.0.0", "--port", "8000"]
