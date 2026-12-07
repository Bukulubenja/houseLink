from django.http import HttpRequest, HttpResponse, StreamingHttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_GET

from apps.audit.services import record
from apps.core.roles import Role, role_required

from . import revenue


@role_required(Role.FINANCE)
@require_GET
def revenue_report(request: HttpRequest) -> HttpResponse:
    months = revenue.by_month()
    return render(
        request,
        "ops/revenue.html",
        {
            "summary": revenue.summary(),
            "months": months,
            "months_total": revenue.total_of(months),
            "this_month": timezone.localdate().strftime("%Y-%m"),
        },
    )


@role_required(Role.FINANCE)
@require_GET
def revenue_csv(request: HttpRequest) -> HttpResponse:
    """Every payment and paid refund, or one month's with ?month=YYYY-MM. Audited."""
    month = revenue.parse_month(request.GET.get("month", ""))
    label = month.strftime("%Y-%m") if month else "all"
    record(
        actor=request.user,
        action="revenue.exported",
        target=request.user,
        evidence={"month": label},
    )
    response = StreamingHttpResponse(revenue.csv_lines(month), content_type="text/csv")
    response["Content-Disposition"] = f'attachment; filename="revenue-{label}.csv"'
    response["Cache-Control"] = "no-store"
    return response
