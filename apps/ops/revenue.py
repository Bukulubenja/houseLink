"""Revenue for finance: money collected through the site, refunds paid out, and the net.

- Collected: successful payments, at the amount actually received, dated when confirmed.
- Refunded: refunds marked paid out, dated when paid.
- Months follow local time (TIME_ZONE, Africa/Kampala), not UTC.

Yo! fees are not known to the site: the Yo! statement shows what reached the account.
"""

import csv
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import date, datetime

from django.db.models import Count, F, Sum
from django.db.models.functions import Coalesce, TruncMonth
from django.utils import timezone

from apps.payments.models import Payment, Refund

MONTHS_SHOWN = 12
CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


@dataclass(frozen=True)
class Period:
    label: str
    payments: int
    collected_ugx: int
    refunded_ugx: int

    @property
    def net_ugx(self) -> int:
        return self.collected_ugx - self.refunded_ugx


def _collected() -> object:
    return Payment.objects.filter(status=Payment.Status.SUCCEEDED).annotate(
        received=Coalesce(F("amount_received_ugx"), F("amount_ugx"))
    )


def _paid_refunds() -> object:
    return Refund.objects.filter(status=Refund.Status.PAID)


def month_start(day: date) -> datetime:
    """Midnight on the 1st of `day`'s month, in local time."""
    return timezone.make_aware(datetime(day.year, day.month, 1))


def add_months(start: datetime, months: int) -> datetime:
    index = start.year * 12 + start.month - 1 + months
    return timezone.make_aware(datetime(index // 12, index % 12 + 1, 1))


def _period(label: str, start: datetime | None, end: datetime | None) -> Period:
    payments = _collected()
    refunds = _paid_refunds()
    if start is not None:
        payments = payments.filter(confirmed_at__gte=start)
        refunds = refunds.filter(paid_at__gte=start)
    if end is not None:
        payments = payments.filter(confirmed_at__lt=end)
        refunds = refunds.filter(paid_at__lt=end)
    totals = payments.aggregate(total=Sum("received"))
    return Period(
        label=label,
        payments=payments.count(),
        collected_ugx=totals["total"] or 0,
        refunded_ugx=refunds.aggregate(total=Sum("amount_ugx"))["total"] or 0,
    )


def summary(now: datetime | None = None) -> list[Period]:
    today = timezone.localdate(now or timezone.now())
    this_month = month_start(today)
    this_year = timezone.make_aware(datetime(today.year, 1, 1))
    return [
        _period("This month", this_month, None),
        _period("Last month", add_months(this_month, -1), this_month),
        _period(f"{today.year} so far", this_year, None),
        _period("All time", None, None),
    ]


def by_month(now: datetime | None = None, months: int = MONTHS_SHOWN) -> list[Period]:
    """The last `months` months, newest first, including months with nothing in them."""
    first = add_months(month_start(timezone.localdate(now or timezone.now())), 1 - months)
    collected = {
        row["month"].date(): row
        for row in _collected()
        .filter(confirmed_at__gte=first)
        .annotate(month=TruncMonth("confirmed_at"))
        .values("month")
        .annotate(total=Sum("received"), n=Count("id"))
    }
    refunded = {
        row["month"].date(): row["total"]
        for row in _paid_refunds()
        .filter(paid_at__gte=first)
        .annotate(month=TruncMonth("paid_at"))
        .values("month")
        .annotate(total=Sum("amount_ugx"))
    }
    periods = []
    for offset in range(months - 1, -1, -1):
        key = add_months(first, offset).date()
        row = collected.get(key, {})
        periods.append(
            Period(
                label=key.strftime("%B %Y"),
                payments=row.get("n") or 0,
                collected_ugx=row.get("total") or 0,
                refunded_ugx=refunded.get(key) or 0,
            )
        )
    return periods


# --- CSV export -----------------------------------------------------------------

CSV_HEADER = (
    "Date",
    "Type",
    "Payment reference",
    "Booking reference",
    "Amount (UGX)",
    "Method",
    "Provider / payout reference",
    "Reconciled",
    "Statement reference",
)


def safe_cell(value: object) -> object:
    """Stop spreadsheet apps treating a text cell as a formula (CSV injection). Numbers
    (e.g. a negative refund amount) are left as numbers."""
    if value is None:
        return ""
    if isinstance(value, str) and value.startswith(CSV_FORMULA_PREFIXES):
        return "'" + value
    return value


def _rows(start: datetime | None, end: datetime | None) -> list[tuple[datetime, tuple]]:
    payments = _collected().select_related("appointment")
    refunds = _paid_refunds().select_related("payment__appointment")
    if start is not None:
        payments = payments.filter(confirmed_at__gte=start, confirmed_at__lt=end)
        refunds = refunds.filter(paid_at__gte=start, paid_at__lt=end)
    rows = [
        (
            p.confirmed_at,
            (
                "Payment",
                p.reference,
                p.appointment.reference,
                p.received,
                p.provider,
                p.provider_txn_id or "",
                "yes" if p.reconciled_at else "no",
                p.statement_ref,
            ),
        )
        for p in payments
    ]
    rows += [
        (
            r.paid_at,
            (
                "Refund",
                r.payment.reference,
                r.payment.appointment.reference,
                -r.amount_ugx,
                r.payment.provider,
                r.payout_ref,
                "",
                "",
            ),
        )
        for r in refunds
    ]
    rows.sort(key=lambda row: row[0])
    return rows


def csv_lines(month: date | None = None) -> Iterator[str]:
    """CSV text, one line at a time: every payment and paid refund, or one month's."""
    start = month_start(month) if month else None
    end = add_months(start, 1) if start else None

    class _Line:
        def write(self, text: str) -> str:
            return text

    writer = csv.writer(_Line())
    yield writer.writerow(CSV_HEADER)
    for when, cells in _rows(start, end):
        stamp = timezone.localtime(when).strftime("%Y-%m-%d %H:%M")
        yield writer.writerow([stamp, *(safe_cell(c) for c in cells)])


def parse_month(raw: str) -> date | None:
    """'2026-12' -> date(2026, 12, 1); anything else -> None."""
    try:
        return datetime.strptime(raw, "%Y-%m").date()
    except (TypeError, ValueError):
        return None


def total_of(periods: Iterable[Period]) -> Period:
    periods = list(periods)
    return Period(
        label="Total",
        payments=sum(p.payments for p in periods),
        collected_ugx=sum(p.collected_ugx for p in periods),
        refunded_ugx=sum(p.refunded_ugx for p in periods),
    )
