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
