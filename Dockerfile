FROM node:22-alpine AS frontend-build
WORKDIR /web
COPY web/package*.json ./
RUN npm ci --no-audit --no-fund \
    && npm cache clean --force
COPY web/ ./
ARG VITE_API_BASE_URL=""
ENV VITE_API_BASE_URL="${VITE_API_BASE_URL}"
RUN npm run build

FROM python:3.12-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8000 \
    WEB_CONCURRENCY=1
WORKDIR /app
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/*
COPY pyproject.toml ./
COPY src/ ./src/
RUN python -m pip install --no-cache-dir .
COPY data/cache/faostat_nigeria_yields.json \
     data/cache/nigeria_adm1.geojson \
     data/cache/nigeria_adm1.metadata.json \
     data/cache/nigeria_weather.json \
     ./data/cache/
COPY artifacts/metrics.json artifacts/shap_summary.json ./artifacts/
COPY --from=frontend-build /web/dist/ ./web/dist/
EXPOSE 8000
CMD ["/bin/sh", "-c", "exec python -m uvicorn agropredict.api.main:app --host 0.0.0.0 --port \"${PORT:-8000}\" --workers \"${WEB_CONCURRENCY:-1}\""]
