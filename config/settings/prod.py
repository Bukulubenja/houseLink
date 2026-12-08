from django.core.exceptions import ImproperlyConfigured

from .base import *  # noqa: F403
from .base import CACHES, DATABASES, PII_HASH_KEY, SECRET_KEY, SECURE_CSP, env

if len(SECRET_KEY) < 50:
    raise ImproperlyConfigured("DJANGO_SECRET_KEY must be a random value of 50+ characters.")
if len(PII_HASH_KEY) < 32:
    raise ImproperlyConfigured("PII_HASH_KEY must be set to a random value of 32+ characters.")
if SECRET_KEY == PII_HASH_KEY:
    raise ImproperlyConfigured("PII_HASH_KEY must differ from DJANGO_SECRET_KEY.")
if not DATABASES["default"]["ENGINE"].endswith("postgresql"):
    raise ImproperlyConfigured("Production requires PostgreSQL (DATABASE_URL=postgres://...).")

if "redis" not in CACHES["default"]["BACKEND"].lower():
    # Rate limits (sign-in codes, chat, payment prompts) must be shared by every worker.
    raise ImproperlyConfigured("Production requires a shared Redis cache (CACHE_URL=redis://...).")

DEBUG = False
DATABASES["default"]["CONN_MAX_AGE"] = env.int("DB_CONN_MAX_AGE", default=60)
DATABASES["default"]["CONN_HEALTH_CHECKS"] = True

# --- HTTPS ------------------------------------------------------------------
SECURE_SSL_REDIRECT = env.bool("SECURE_SSL_REDIRECT", default=True)
SECURE_REDIRECT_EXEMPT = [r"^healthz/$"]
if env.bool("BEHIND_TLS_PROXY", default=True):
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    # Without this every user appears to share the proxy's IP and one rate-limit bucket.
    NUM_PROXIES = env.int("NUM_PROXIES", default=1)
SECURE_HSTS_SECONDS = 60 * 60 * 24 * 365
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True

# --- Celery / SMS -----------------------------------------------------------
CELERY_BROKER_URL = env("CELERY_BROKER_URL")
SMS_BACKEND = env("SMS_BACKEND", default="apps.core.sms.AfricasTalkingBackend")
# Production sends real SMS unless sandbox is asked for explicitly: the sandbox never
# reaches real phones, so defaulting to it silently breaks customer sign-in.
AFRICASTALKING_SANDBOX = env.bool("AFRICASTALKING_SANDBOX", default=False)
if SMS_BACKEND in {"apps.core.sms.ConsoleBackend", "apps.core.sms.LocmemBackend"}:
    raise ImproperlyConfigured("Console/locmem SMS backends would log sign-in codes in production.")

# --- Payments ---------------------------------------------------------------
PAYMENT_PROVIDER = env("PAYMENT_PROVIDER", default="manual")
if PAYMENT_PROVIDER == "dev":
    raise ImproperlyConfigured("The dev payment provider simulates payments; never in production.")
if PAYMENT_PROVIDER == "manual" and not env("PAYMENT_MERCHANT_NUMBER", default=""):
    raise ImproperlyConfigured("Manual payments need PAYMENT_MERCHANT_NUMBER.")
if PAYMENT_PROVIDER not in {"manual", "yo"} and len(env("PAYMENT_WEBHOOK_SECRET", default="")) < 32:
    raise ImproperlyConfigured("PAYMENT_WEBHOOK_SECRET must be 32+ random characters.")
if PAYMENT_PROVIDER == "yo":
    _yo_missing = [
        name for name in ("YO_API_USERNAME", "YO_API_PASSWORD") if not env(name, default="")
    ]
    if not (env("YO_PUBLIC_CERT", default="") or env("YO_PUBLIC_CERT_PATH", default="")):
        _yo_missing.append("YO_PUBLIC_CERT (or YO_PUBLIC_CERT_PATH)")
    if _yo_missing:
        raise ImproperlyConfigured(f"Yo! payments need {', '.join(_yo_missing)}.")
    if not env("YO_NOTIFICATION_URL", default="").startswith("https://"):
        raise ImproperlyConfigured("YO_NOTIFICATION_URL must be the public https webhook URL.")
    if any("sandbox" in url for url in env.list("YO_API_URLS", default=["sandbox"])):
        raise ImproperlyConfigured("Set YO_API_URLS to the Yo! production servers.")

# --- Object storage: one bucket for listing photos, a private one for ID docs ---
# Each bucket may have its own keys (Railway buckets do); the private bucket falls back to
# the shared ones. Buckets that can't serve public files (Railway) set
# S3_PUBLIC_SIGNED_URLS=true, so photo links are signed and expire.
_endpoint = env("S3_ENDPOINT_URL", default=None)
_public_signed = env.bool("S3_PUBLIC_SIGNED_URLS", default=False)
_s3_common = {
    "endpoint_url": _endpoint,
    "region_name": env("S3_REGION", default="auto"),
    "file_overwrite": False,
}
STORAGES = {
    "default": {
        "BACKEND": "storages.backends.s3.S3Storage",
        "OPTIONS": {
            **_s3_common,
            "bucket_name": env("S3_PUBLIC_BUCKET"),
            "access_key": env("S3_ACCESS_KEY_ID"),
            "secret_key": env("S3_SECRET_ACCESS_KEY"),
            "querystring_auth": _public_signed,
            "querystring_expire": env.int("S3_PUBLIC_URL_SECONDS", default=12 * 3600),
        },
    },
    "private": {
        "BACKEND": "storages.backends.s3.S3Storage",
        "OPTIONS": {
            **_s3_common,
            "endpoint_url": env("S3_PRIVATE_ENDPOINT_URL", default=_endpoint),
            "bucket_name": env("S3_PRIVATE_BUCKET"),
            "access_key": env("S3_PRIVATE_ACCESS_KEY_ID", default=env("S3_ACCESS_KEY_ID")),
            "secret_key": env("S3_PRIVATE_SECRET_ACCESS_KEY", default=env("S3_SECRET_ACCESS_KEY")),
            "default_acl": "private",
            "querystring_auth": True,
            "querystring_expire": 300,  # signed links live 5 minutes
        },
    },
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}

# Photos are served from the bucket's own address, so the CSP must allow it.
if _endpoint:
    from urllib.parse import urlsplit

    _host = urlsplit(_endpoint).netloc
    SECURE_CSP = {
        **SECURE_CSP,
        "img-src": [*SECURE_CSP["img-src"], f"https://{_host}", f"https://*.{_host}"],
    }

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"plain": {"format": "%(asctime)s %(levelname)s %(name)s %(message)s"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "plain"}},
    "root": {"handlers": ["console"], "level": "INFO"},
    "loggers": {"django.security": {"level": "WARNING", "propagate": True}},
}
