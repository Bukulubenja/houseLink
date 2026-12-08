"""Payment rules added or tightened in the December 2026 audit."""

import pytest
from django.core.exceptions import PermissionDenied
from django.test import override_settings
from django.urls import reverse

from apps.core.roles import Role
from apps.payments import services
from apps.payments.models import Payment, Refund, WebhookEvent
from apps.payments.tests.test_services import DEV, event, signed

pytestmark = pytest.mark.django_db


def _mismatch(appointment, recorder) -> Payment:
    return services.record_manual_payment(
        actor=recorder,
        appointment=appointment,
        provider_txn_id="ODD9",
        amount_ugx=40_000,
        amount_differs=True,
    )


def test_resolver_cannot_also_reconcile(awaiting_payment, finance_user, make_staff):
    payment = _mismatch(awaiting_payment, finance_user)
    resolver = make_staff(Role.FINANCE)
    services.resolve_mismatch(actor=resolver, payment=payment, accept=True, note="Agent fee")
    payment.refresh_from_db()
    assert payment.resolved_by == resolver

    with pytest.raises(PermissionDenied, match="recorded or resolved"):
        services.reconcile(actor=resolver, payment=payment, statement_ref="ST-1")
    with pytest.raises(PermissionDenied):
        services.reconcile(actor=finance_user, payment=payment, statement_ref="ST-1")

    third = make_staff(Role.FINANCE)
    services.reconcile(actor=third, payment=payment, statement_ref="ST-1")
    payment.refresh_from_db()
    assert payment.reconciled_by == third


def test_zero_received_refunds_zero_not_the_fee(booked):
    payment = Payment.objects.get(appointment=booked)
    Payment.objects.filter(pk=payment.pk).update(amount_received_ugx=0)
    payment.refresh_from_db()
    refund = services._create_refund(payment, actor=None, reason="test")
    assert refund is not None
    assert refund.amount_ugx == 0


def test_second_refund_for_one_payment_is_never_created(booked):
    payment = Payment.objects.get(appointment=booked)
    assert services._create_refund(payment, actor=None, reason="first") is not None
    assert services._create_refund(payment, actor=None, reason="again") is None
    assert Refund.objects.count() == 1


@pytest.mark.django_db(transaction=True)
@DEV
def test_money_for_unknown_reference_is_kept_and_shown_to_finance(
    client, awaiting_payment, customer, finance_user
):
    services.start_checkout(customer=customer, appointment=awaiting_payment)
    payment = Payment.objects.get()
    body, meta = signed(event(payment, id="evt_unknown", reference="PNOPE", amount=44_000))
    assert services.handle_webhook(body=body, meta=meta) == "unknown_reference"

    stored = WebhookEvent.objects.get(event_id="evt_unknown")
    assert stored.reference == "PNOPE"
    assert stored.succeeded is True
    assert stored.amount_ugx == 44_000
    assert stored.provider_txn_id == "MTN123"

    client.force_login(finance_user)
    page = client.get(reverse("ops:finance"))
    assert b"PNOPE" in page.content
    assert b"unknown reference" in page.content


@override_settings(PAYMENT_PROVIDER="dev")
def test_finance_page_needs_the_finance_role(client, customer):
    client.force_login(customer)
    assert client.get(reverse("ops:finance")).status_code == 404
