# Stage 1: Build clean frontend bundle from lockfile
FROM node:24-slim AS frontend-builder

WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# Stage 2: Minimal API runtime (non-root, zero dev tools/secrets/caches)
FROM python:3.12-slim-bookworm AS api
ARG SENTINEL_RELEASE_SHA=unknown
ENV SENTINEL_RELEASE_SHA=${SENTINEL_RELEASE_SHA}

ENV DEBIAN_FRONTEND=noninteractive
ENV PYTHONUNBUFFERED=1
ENV PYTHONDONTWRITEBYTECODE=1
ENV PORT=7860
ENV SENTINEL_SHARED_DEPLOYMENT=1 SENTINEL_REQUIRE_ISOLATION=1

RUN useradd -m -u 1000 appuser
USER appuser
ENV HOME=/home/appuser
ENV PATH="/home/appuser/.local/bin:${PATH}"

WORKDIR /home/appuser/app

COPY --chown=appuser:appuser requirements.txt ./
RUN pip install --no-cache-dir --user -r requirements.txt

COPY --chown=appuser:appuser backend/ ./backend/
COPY --chown=appuser:appuser app.py README.md ./
COPY --chown=appuser:appuser --from=frontend-builder /app/frontend/dist ./frontend/dist

EXPOSE 7860

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.getenv(\"PORT\",\"7860\")}/health', timeout=3)" || exit 1

CMD ["sh", "-c", "uvicorn backend.server.server:app --host 0.0.0.0 --port ${PORT:-7860}"]
