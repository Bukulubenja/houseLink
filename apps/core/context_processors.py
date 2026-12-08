from django.conf import settings
from django.http import HttpRequest

from apps.core.roles import roles_of
from apps.listings.models import samples_active


def seo(request: HttpRequest) -> dict[str, str]:
    """Absolute base URL for canonical links and social previews, plus verification codes."""
    host = settings.CANONICAL_HOST
    base = f"https://{host}" if host else request.build_absolute_uri("/").rstrip("/")
    return {
        "site_url": base,
        "canonical_url": f"{base}{request.path}",
        "google_site_verification": settings.GOOGLE_SITE_VERIFICATION,
        "bing_site_verification": settings.BING_SITE_VERIFICATION,
    }


def navigation(request: HttpRequest) -> dict[str, bool]:
    samples = {"show_samples": samples_active()}
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {"nav_is_broker": False, "nav_is_ops": False, **samples}
    broker = getattr(user, "broker_profile", None)
    return {
        **samples,
        "nav_is_broker": broker is not None and broker.is_active,
        "nav_is_ops": bool(roles_of(user)),
    }
