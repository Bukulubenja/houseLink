import csv
import io
from datetime import date, datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.core.roles import Role
from apps.ops import revenue
from apps.payments.models import Payment, Refund

pytestmark = pytest.mark.django_db
NOW = timezone.make_aware(datetime(2026, 12, 15, 12, 0))


def local(year: int, month: int, day: int, hour: int = 12) -> datetime:
    return timezone.make_aware(datetime(year, month, day, hour))


@pytest.fixture
def ledger(booked):
    """booked's own payment (44,000 UGX) plus dated extras on the same appointment."""
    original = Payment.objects.get()
    Payment.objects.filter(pk=original.pk).update(confirmed_at=local(2026, 12, 2))

    def paid(when: datetime, amount: int, received: int | None = None, txn: str = "") -> Payment:
        return Payment.objects.create(
            appointment=booked,
            provider="yo",
            amount_ugx=amount,
            amount_received_ugx=received,
            status=Payment.Status.SUCCEEDED,
            confirmed_at=when,
            provider_txn_id=txn or f"MTN{when:%m%d%H}{amount}",
        )

    nov = paid(local(2026, 11, 20), 44_000)
    paid(local(2026, 11, 30, 23), 44_000)  # 23:00 Kampala is 20:00 UTC: still November
    paid(local(2026, 1, 5), 44_000)
    paid(local(2025, 12, 31), 44_000)  # last year: all time only
    paid(local(2026, 12, 3), 44_000, received=40_000, txn="=HYPERLINK(evil)")
    Payment.objects.create(  # pending and failed attempts never count
        appointment=booked, provider="yo", amount_ugx=44_000, confirmed_at=local(2026, 12, 4)
    )
    Refund.objects.create(
        payment=nov,
        amount_ugx=44_000,
        reason="Cancelled",
        status=Refund.Status.PAID,
        paid_at=local(2026, 12, 5),
        payout_ref="-RF1",
    )
    Refund.objects.create(  # requested but not paid out: not yet money out
        payment=original, amount_ugx=44_000, reason="Pending"
    )
    return booked


def test_summary_periods(ledger):
    by_label = {p.label: p for p in revenue.summary(now=NOW)}

    this_month = by_label["This month"]
    assert (this_month.payments, this_month.collected_ugx) == (2, 84_000)  # 40k actually received
    assert this_month.refunded_ugx == 44_000
    assert this_month.net_ugx == 40_000

    assert by_label["Last month"].collected_ugx == 88_000
    assert by_label["Last month"].refunded_ugx == 0
    assert by_label["2026 so far"].collected_ugx == 84_000 + 88_000 + 44_000
    assert by_label["All time"].payments == 6
    assert by_label["All time"].net_ugx == 6 * 44_000 - 4_000 - 44_000


def test_by_month_has_twelve_months_newest_first_including_empty(ledger):
    months = revenue.by_month(now=NOW)
    assert len(months) == 12
    assert months[0].label == "December 2026"
    assert months[-1].label == "January 2026"
    assert months[1].collected_ugx == 88_000  # November, incl. the 23:00 local payment
    assert months[-1].payments == 1
    assert months[5].payments == 0  # July: empty but listed
    total = revenue.total_of(months)
    assert total.collected_ugx == 84_000 + 88_000 + 44_000
    assert total.refunded_ugx == 44_000


def test_month_arithmetic_crosses_years():
    start = revenue.month_start(date(2026, 1, 20))
    assert revenue.add_months(start, -1).date() == date(2025, 12, 1)
    assert revenue.add_months(start, 12).date() == date(2027, 1, 1)
    assert revenue.parse_month("2026-02") == date(2026, 2, 1)
    assert revenue.parse_month("feb") is None
    assert revenue.parse_month(None) is None


def _csv(response) -> list[list[str]]:
    body = b"".join(response.streaming_content).decode()
    return list(csv.reader(io.StringIO(body)))


def test_csv_export_rows_and_injection_guard(client, finance_user, ledger):
    client.force_login(finance_user)
    response = client.get(reverse("ops:revenue_csv"), {"month": "2026-12"})
    assert response["Content-Disposition"] == 'attachment; filename="revenue-2026-12.csv"'
    rows = _csv(response)
    assert rows[0] == list(revenue.CSV_HEADER)
    kinds = [(r[1], r[4]) for r in rows[1:]]
    assert kinds == [("Payment", "44000"), ("Payment", "40000"), ("Refund", "-44000")]
    assert rows[2][6] == "'=HYPERLINK(evil)"  # formula neutralised
    assert rows[3][6] == "'-RF1"
    assert AuditEvent.objects.filter(action="revenue.exported").exists()


def test_csv_export_all_time(client, finance_user, ledger):
    client.force_login(finance_user)
    response = client.get(reverse("ops:revenue_csv"), {"month": "bogus"})
    assert response["Content-Disposition"].endswith('filename="revenue-all.csv"')
    rows = _csv(response)
    assert len(rows) == 1 + 6 + 1
    assert rows[1][0].startswith("2025-12-31")


def test_revenue_page_for_finance_only(client, finance_user, make_staff, ledger):
    client.force_login(finance_user)
    page = client.get(reverse("ops:revenue"))
    assert page.status_code == 200
    assert b"This month" in page.content and b"Last 12 months" in page.content
    assert b"Revenue report" in client.get(reverse("ops:finance")).content

    client.force_login(make_staff(Role.BOOKINGS))
    assert client.get(reverse("ops:revenue")).status_code == 404
    assert client.get(reverse("ops:revenue_csv")).status_code == 404


def test_revenue_requires_login(client):
    assert client.get(reverse("ops:revenue")).status_code == 302
