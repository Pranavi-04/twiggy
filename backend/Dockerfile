# Built from the repo root (see docker-compose.yml): the web app and the API ship as one image.

FROM node:24-alpine AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_PROJECT_ENVIRONMENT=/opt/venv
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-dev
ENV PATH="/opt/venv/bin:$PATH"

COPY backend/ ./
COPY --from=web /web/dist /app/web_dist
ENV WEB_DIST_DIR=/app/web_dist
EXPOSE 8000
# Migrate, load the dataset (an idempotent upsert), then serve on $PORT (Railway sets it).
# --proxy-headers so the app sees https and the client IP behind the host's proxy.
CMD ["sh", "-c", "alembic upgrade head && python -m app.seed.load_dataset && exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
