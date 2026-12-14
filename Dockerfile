FROM python:3.13-alpine@sha256:2d9aefe2fef018a7eb2c13064c89c71929800fd2e5dccdbf52ea5da5bb8d929a
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 INBOX_DATA_DIR=/data
WORKDIR /srv
COPY requirements.txt .
RUN apk add --no-cache antiword poppler-utils && pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY docs ./docs
COPY skill ./skill
LABEL org.opencontainers.image.source="https://github.com/mrlo/artifact-inbox" org.opencontainers.image.licenses="MIT"
USER 1000:1000
EXPOSE 8000
CMD ["uvicorn", "app.server:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--proxy-headers", "--forwarded-allow-ips", "*"]
