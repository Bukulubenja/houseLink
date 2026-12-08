import logging

from django.conf import settings
from django.db import DatabaseError, connection, transaction
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from apps.listings import saved, selectors
from apps.listings.models import Property

logger = logging.getLogger(__name__)


FEATURED_HOMES = 4
# Monthly-rent ceilings for the home-page search: a single room and a family house sit in very
# different bands, so renters pick a budget before anything else.
BUDGETS = (300_000, 500_000, 1_000_000, 2_000_000, 4_000_000)


@require_GET
def home(request: HttpRequest) -> HttpResponse:
    return render(
        request,
        "core/home.html",
        {
            "featured": selectors.search(selectors.SearchFilters())[:FEATURED_HOMES],
            "kinds": Property.Kind.choices,
            "service_areas": settings.SERVICE_AREAS,
            "viewing_fee": settings.VIEWING_FEE_UGX,
            "saved_ids": saved.saved_ids(request.user),
            "budgets": BUDGETS,
            "refund_cutoff_hours": settings.CANCELLATION_REFUND_CUTOFF_HOURS,
        },
    )


@transaction.non_atomic_requests  # must answer 503 even when a transaction can't open
@never_cache
@require_GET
def healthz(request: HttpRequest) -> JsonResponse:
    """Liveness + database check for the load balancer. Reveals no internals."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
    except DatabaseError:
        logger.exception("Health check: database unavailable")
        return JsonResponse({"status": "unavailable"}, status=503)
    return JsonResponse({"status": "ok"})


def _policy_context() -> dict[str, object]:
    """The numbers the policies quote come from settings, so the pages can't drift from
    what the site actually does."""
    return {
        "viewing_fee": settings.VIEWING_FEE_UGX,
        "refund_cutoff_hours": settings.CANCELLATION_REFUND_CUTOFF_HOURS,
        "payment_window_hours": settings.PAYMENT_WINDOW_HOURS,
        "payment_close_hours": settings.PAYMENT_CLOSE_BEFORE_START_HOURS,
        "max_open": settings.MAX_OPEN_REQUESTS_PER_CUSTOMER,
        "selfie_days": settings.IDENTITY_SELFIE_RETENTION_DAYS,
        "recheck_days": settings.LISTING_RECHECK_DAYS,
        "support_phone": settings.SUPPORT_PHONE,
        "updated": "8 December 2026",
    }


@require_GET
def terms(request: HttpRequest) -> HttpResponse:
    return render(request, "core/terms.html", _policy_context())


@require_GET
def privacy(request: HttpRequest) -> HttpResponse:
    return render(request, "core/privacy.html", _policy_context())


@require_GET
def refunds(request: HttpRequest) -> HttpResponse:
    return render(request, "core/refunds.html", _policy_context())
