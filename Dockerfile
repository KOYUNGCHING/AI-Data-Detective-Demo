FROM node:22-alpine AS frontend-build

WORKDIR /frontend
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
ENV VITE_DEMO_MODE=1
RUN npm run build


FROM python:3.12-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080 \
    ADD_DATA_DIR=/data \
    ADD_AUTH_MODE=local \
    ADD_ALLOW_SIGNUP=0 \
    ADD_QUEUE_BACKEND=inline \
    ADD_SANDBOX_MODE=disabled \
    ADD_LLM_PROVIDER=none \
    ADD_MAX_UPLOAD_MB=10 \
    ADD_SQL_ROW_LIMIT=2000 \
    ADD_SQL_MEMORY_LIMIT=384MB \
    ADD_EDA_SAMPLE_SIZE=5000 \
    ADD_EDA_MAX_CHARTS=8 \
    ADD_ML_MAX_WORKERS=1 \
    ADD_MAX_JOBS_PER_WORKSPACE=1 \
    ADD_JOB_TIMEOUT_S=600 \
    OMP_NUM_THREADS=1 \
    OPENBLAS_NUM_THREADS=1 \
    MKL_NUM_THREADS=1 \
    NUMEXPR_NUM_THREADS=1 \
    MALLOC_ARENA_MAX=2

RUN apt-get update \
    && apt-get install -y --no-install-recommends chromium fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*

COPY backend/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY backend/app ./app
COPY --from=frontend-build /frontend/dist ./frontend-dist

RUN useradd --create-home --uid 10001 appuser \
    && mkdir -p /data \
    && chown -R appuser:appuser /app /data

USER appuser
EXPOSE 8080

CMD ["sh", "-c", "uvicorn app.demo:app --host 0.0.0.0 --port ${PORT:-8080} --proxy-headers --forwarded-allow-ips '*' "]
