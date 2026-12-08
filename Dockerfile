# Production image: one image runs the web server, and (with another start command)
# the Celery worker + beat. Railway builds it from this file (see railway.json).
FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    DJANGO_SETTINGS_MODULE=config.settings.prod

WORKDIR /app
RUN useradd --create-home --uid 1000 app

# pg_dump for the nightly backup (apps/core/backups.py). Must match the server's major
# version (Railway Postgres 18), so it comes from the PostgreSQL project's apt repository.
ARG PG_MAJOR=18
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl \
    && install -d /usr/share/postgresql-common/pgdg \
    && curl -fsSL -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc \
        https://www.postgresql.org/media/keys/ACCC4CF8.asc \
    && . /etc/os-release \
    && echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc] https://apt.postgresql.org/pub/repos/apt ${VERSION_CODENAME}-pgdg main" \
        > /etc/apt/sources.list.d/pgdg.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends "postgresql-client-${PG_MAJOR}" \
    && apt-get purge -y curl && apt-get autoremove -y \
    && rm -rf /var/lib/apt/lists/* \
    && pg_dump --version

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY --chown=app:app . .

# collectstatic needs production settings to import; these throwaway values exist only
# for this build step and never reach the running container.
RUN DJANGO_SECRET_KEY=build-only-not-a-secret-0123456789abcdefghijklmnopqrstuvwxyz \
    PII_HASH_KEY=build-only-not-a-pii-key-abcdefghijklmnop \
    DATABASE_URL=postgres://build:build@localhost:5432/build \
    CELERY_BROKER_URL=redis://localhost:6379/0 \
    CACHE_URL=rediscache://localhost:6379/1 \
    S3_ACCESS_KEY_ID=build S3_SECRET_ACCESS_KEY=build \
    S3_PUBLIC_BUCKET=build S3_PRIVATE_BUCKET=build \
    PAYMENT_MERCHANT_NUMBER=0700000000 \
    python manage.py collectstatic --noinput

USER app
EXPOSE 8000
CMD gunicorn config.wsgi --bind 0.0.0.0:${PORT:-8000} --workers ${WEB_CONCURRENCY:-2} --access-logfile - --forwarded-allow-ips="*"
