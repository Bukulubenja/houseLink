# House Link

**Find a home. View it with confidence.** A managed rental-viewing service in Kampala (pilot:
Ntinda). House Link staff inspect and publish rental homes; customers request a viewing, pay a
viewing fee once the time is confirmed, and a House Link broker goes to the viewing with them.

- How it works and why: [ARCHITECTURE.md](ARCHITECTURE.md)
- Business source: `Crib_Link_Complete_Business_Marketing_and_Lean_Operations_Plan.pdf` (13 Nov 2026)

## Run locally (Windows, no Docker needed)

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements-dev.txt
.venv\Scripts\python manage.py migrate
.venv\Scripts\python manage.py runserver
```

Customers and brokers sign in at http://127.0.0.1:8000/accounts/sign-in/ with a Ugandan mobile
number (e.g. `0772123456`). The 6-digit code appears in the **runserver console**, because dev
prints SMS instead of sending it.

Staff sign in with a password through the admin login, then work at http://127.0.0.1:8000/ops/.

```powershell
.venv\Scripts\python manage.py createsuperuser
```

A superuser holds every role, but still can't approve a listing they sourced or inspected. To
try the full flow, create staff users in the admin, tick **Staff status**, and put them in the
role groups (`acquisition`, `verification`, `listing_approval`, `bookings`, `finance`):

1. **Acquisition**: `/ops/listings/` → new contact → new property → add photos.
2. **Verification**: open the listing → record the inspection checklist.
3. **Listing approval** (a different person): approve. The home appears at `/homes/`.
4. **Bookings**: `/ops/brokers/` → onboard a broker.
5. **Customer** (phone sign-in): open the home → request a viewing.
6. **Bookings**: `/ops/bookings/` → confirm a time and a broker.
7. **Finance**: `/ops/finance/` → record the mobile-money transaction for the booking
   reference. Alternatively, set `PAYMENT_PROVIDER=dev` in `.env` and pay through the
   simulated checkout.
8. **Broker** (phone sign-in): `/broker/` → check in → file the report.

## Checks (same as CI)

```powershell
.venv\Scripts\ruff check . ; .venv\Scripts\ruff format --check .
.venv\Scripts\python -m pytest            # fails under 80% coverage
.venv\Scripts\python manage.py makemigrations --check --dry-run
.venv\Scripts\pip-audit -r requirements.txt
```

Locally the tests run on SQLite with an in-memory cache. CI runs them on PostgreSQL and Redis,
which also exercises the audit-log database trigger and the row locks.

## Deploying to Railway

One `Dockerfile` builds the image for every service. Railway no longer accepts new
`railway.json` config paths (Config as Code is deprecated), so each service's settings live on
the service itself:

| Service | Source | Settings |
|---|---|---|
| **Postgres** | Railway database | — |
| **Redis** | Railway database | — |
| **web** | this repo | pre-deploy `python manage.py migrate --noinput`, health check `/healthz/`, uses the Dockerfile's gunicorn command |
| **worker** | this repo | start command `celery -A config worker --beat --schedule /tmp/celerybeat-schedule --loglevel INFO --concurrency 2`, no health check |

Both restart on failure. The worker runs the beat schedule (reminders, lapsing unpaid slots,
polling Yo! payments), so run exactly one worker.

Variables on both **web** and **worker**:

```
DJANGO_SECRET_KEY=<50+ random chars>      # python -c "import secrets; print(secrets.token_urlsafe(50))"
PII_HASH_KEY=<a different 50+ random chars>
DATABASE_URL=${{Postgres.DATABASE_URL}}
CELERY_BROKER_URL=${{Redis.REDIS_URL}}
CACHE_URL=${{Redis.REDIS_URL}}
DJANGO_ALLOWED_HOSTS=${{web.RAILWAY_PUBLIC_DOMAIN}},healthcheck.railway.app
DJANGO_CSRF_TRUSTED_ORIGINS=https://${{web.RAILWAY_PUBLIC_DOMAIN}}
S3_ENDPOINT_URL=...  S3_ACCESS_KEY_ID=...  S3_SECRET_ACCESS_KEY=...
S3_PUBLIC_BUCKET=...  S3_PRIVATE_BUCKET=...
AFRICASTALKING_USERNAME=...  AFRICASTALKING_API_KEY=...  AFRICASTALKING_SANDBOX=False
PAYMENT_PROVIDER=manual  PAYMENT_MERCHANT_NUMBER=07XXXXXXXX
```

`healthcheck.railway.app` must be in `DJANGO_ALLOWED_HOSTS` or Railway's health check is
refused. Production refuses to start if a required value is missing (see
`config/settings/prod.py`). Create the first staff account with
`python manage.py createsuperuser` inside the web service (`railway ssh --service web`).
