FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && groupadd -g 10001 phone && useradd -u 10001 -g phone -M phone
RUN mkdir -p /data && touch /data/.volume-initialized && chown -R 10001:10001 /data
COPY phone_manager ./phone_manager
ARG APP_VERSION=dev
RUN printf '%s\n' "$APP_VERSION" > /app/phone_manager/VERSION
USER 10001:10001
CMD ["gunicorn", "--bind", "0.0.0.0:8080", "--workers", "1", "--threads", "4", "--timeout", "30", "--limit-request-line", "2048", "--limit-request-fields", "40", "--limit-request-field_size", "4096", "phone_manager.web:create_app()"]
