# Isolated Python execution service (SRS §14 / §46.2). Receives code + one Parquet file per request.
FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt httpx
# Only the sandbox package is needed; the runner never gets the metadata DB, datasets or secrets.
COPY app/__init__.py app/__init__.py
COPY app/core app/core
COPY app/sandbox app/sandbox
RUN chmod -R a+rX /app && useradd --create-home --uid 10001 sandbox
USER sandbox
EXPOSE 8100
CMD ["uvicorn", "app.sandbox.service:app", "--host", "0.0.0.0", "--port", "8100", "--workers", "1"]
