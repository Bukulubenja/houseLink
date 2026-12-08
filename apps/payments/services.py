"""Payments, refunds and reconciliation.

- An appointment becomes BOOKED only through `_apply_success`: a provider-signed webhook, or
  finance recording a transaction they can see on the merchant statement. Never a redirect.
- Money that arrives for a slot already released (or paid twice) is refunded automatically.
- Separation of duties: whoever recorded a manual payment cannot reconcile it, and whoever
  requested a refund cannot mark it paid.
"""

import logging
from datetime import datetime, timedelta

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from apps.accounts.models import User
from apps.audit.services import record
from apps.bookings import services as bookings
from apps.bookings.models import Appointment
from apps.core import ratelimit
from apps.core.crypto import sha256_hex
from apps.core.phone import mask_phone, normalize_phone
from apps.core.roles import Role, require_role
from apps.core.tasks import send_sms_task
from apps.listings.models import Property

from .models import Payment, Refund, WebhookEvent
from .providers import Checkout, ProviderEvent, WebhookError, get_provider

logger = logging.getLogger(__name__)

PStatus = Payment.Status
AStatus = Appointment.Status
CURRENCY = "UGX"


class PaymentError(Exception):
    """User-facing failure; str(error) is safe to display."""


def payment_instructions(appointment: Appointment) -> str:
    return get_provider().instructions(appointment.reference)


def start_checkout(*, customer: User, appointment: Appointment, payer_phone: str = "") -> Checkout:
    """`payer_phone` is for providers that prompt the payer's phone (Yo!); it defaults to
    the customer's own number."""
    provider = get_provider()
    if appointment.customer_id != customer.pk:
        raise PermissionDenied("Not your appointment.")
    if appointment.status != AStatus.AWAITING_PAYMENT:
        raise PaymentError("This viewing isn't waiting for payment.")
    if not Property.objects.get(pk=appointment.property_id).is_bookable:  # fresh, not cached
        raise PaymentError("This home is no longer available, so there's nothing to pay.")
    if not provider.has_checkout:
        return Checkout(None, provider.instructions(appointment.reference))
    if getattr(provider, "prompts_payer", False):
        return _prompt_payer(provider, customer, appointment, payer_phone)
    with transaction.atomic():
        payment = (
            Payment.objects.select_for_update()
            .filter(
                appointment=appointment,
                provider=provider.name,
                status=PStatus.PENDING,
                amount_ugx=appointment.fee_ugx,
            )
            .first()
        )
        if payment is None:
            payment = Payment.objects.create(
                appointment=appointment, provider=provider.name, amount_ugx=appointment.fee_ugx
            )
            record(actor=customer, action="payment.started", target=payment)
    return provider.checkout(payment)


def _prompt_payer(
    provider: object, customer: User, appointment: Appointment, payer_phone: str
) -> Checkout:
    """Each prompt is its own Payment with its own reference: if the payer approves two
    prompts, both payments land and the second is refunded instead of being lost."""
    try:
        e164 = normalize_phone(payer_phone or customer.phone)
    except ValidationError as exc:
        raise PaymentError(exc.messages[0]) from exc
    cooldown = timezone.now() - timedelta(seconds=settings.YO_PROMPT_COOLDOWN_SECONDS)
    day = 24 * 60 * 60
    if not (
        ratelimit.allow(
            f"pay-prompt-appt:{appointment.pk}", settings.YO_PROMPTS_PER_APPOINTMENT_PER_DAY, day
        )
        and ratelimit.allow(f"pay-prompt-num:{e164}", settings.YO_PROMPTS_PER_NUMBER_PER_DAY, day)
    ):
        raise PaymentError(
            "Too many payment prompts today. Please try tomorrow or contact support."
        )
    with transaction.atomic():
        locked = _lock_appointment(appointment.pk)
        if locked.status != AStatus.AWAITING_PAYMENT:
            raise PaymentError("This viewing isn't waiting for payment.")
        if Payment.objects.filter(
            appointment=locked,
            provider=provider.name,
            status=PStatus.PENDING,
            created_at__gte=cooldown,
        ).exists():
            raise PaymentError(
                "We've just sent a payment prompt. Check your phone, or try again in a "
                "couple of minutes."
            )
        payment = Payment.objects.create(
            appointment=locked, provider=provider.name, amount_ugx=locked.fee_ugx
        )
        record(actor=customer, action="payment.started", target=payment)

    # Outside the transaction: never hold row locks across a network call.
    from .yo import FAILED, YoUnavailable

    try:
        result = provider.request_deposit(
            payment,
            msisdn=e164.lstrip("+"),
            narrative=f"Viewing fee for {appointment.reference}",
        )
    except YoUnavailable:
        # The prompt may still have gone out; the poller will find out.
        return Checkout(None, _prompt_sent_message(e164))
    if result.provider_ref:
        Payment.objects.filter(pk=payment.pk).update(provider_ref=result.provider_ref)
    if result.state == FAILED:
        _mark_failed(payment.pk)
        raise PaymentError(
            "The payment request didn't go through. Check the number is registered for "
            "mobile money and try again."
        )
    return Checkout(None, _prompt_sent_message(e164))


def _prompt_sent_message(e164: str) -> str:
    return (
        f"We've sent a payment prompt to {mask_phone(e164)}. Approve it with your "
        "mobile-money PIN. This page updates once the payment is confirmed."
    )


def _mark_failed(payment_pk: object) -> None:
    with transaction.atomic():
        payment = Payment.objects.select_for_update().get(pk=payment_pk)
        if payment.status == PStatus.PENDING:
            payment.status = PStatus.FAILED
            payment.save(update_fields=["status", "updated_at"])
            record(actor=None, action="payment.failed", target=payment)


def _lock_appointment(appointment_id: object) -> Appointment:
    """Lock order everywhere: Appointment first, then Payment/Refund (avoids deadlocks with
    cancellations, which lock the appointment and then request a refund)."""
    return (
        Appointment.objects.select_for_update(of=("self",))
        .select_related("customer")
        .get(pk=appointment_id)
    )


def _apply_success(
    payment: Payment, *, amount_ugx: int, provider_txn_id: str, actor: User | None
) -> Payment:
    """Inside a transaction, with the appointment and then `payment` locked."""
    if payment.status in {PStatus.SUCCEEDED, PStatus.MISMATCH}:
        return payment
    payment.provider_txn_id = provider_txn_id
    payment.amount_received_ugx = amount_ugx
    payment.confirmed_at = timezone.now()
    if amount_ugx != payment.amount_ugx:
        payment.status = PStatus.MISMATCH
        payment.save()
        record(
            actor=actor,
            action="payment.mismatch",
            target=payment,
            evidence={"expected": payment.amount_ugx, "received": amount_ugx},
        )
        logger.warning("Payment %s amount mismatch", payment.reference)
        return payment
    payment.status = PStatus.SUCCEEDED
    payment.save()
    record(
        actor=actor,
        action="payment.succeeded",
        target=payment,
        evidence={"provider": payment.provider, "txn": provider_txn_id, "amount": amount_ugx},
    )
    _book_or_refund(payment)
    return payment


def _book_or_refund(payment: Payment) -> None:
    if not bookings.mark_paid(appointment=payment.appointment):
        # The recorder counts as the requester, so they can't also pay the refund out.
        _create_refund(
            payment,
            actor=payment.recorded_by,
            reason="Paid after the slot was released or already paid",
        )


def handle_webhook(*, body: bytes, meta: dict) -> str:
    """Verify, de-duplicate and apply one provider event. Returns an outcome label."""
    provider = get_provider()
    event: ProviderEvent = provider.parse_webhook(body, meta)  # raises WebhookError
    if event.currency != CURRENCY:
        raise WebhookError("Unexpected currency.")
    with transaction.atomic():
        try:
            with transaction.atomic():
                stored = WebhookEvent.objects.create(
                    provider=provider.name,
                    event_id=event.event_id,
                    body_sha256=sha256_hex(body),
                    outcome="received",
                    reference=event.reference[:64],
                    succeeded=event.succeeded,
                    amount_ugx=event.amount_ugx,
                    provider_txn_id=(event.provider_txn_id or "")[:64],
                )
        except IntegrityError:
            return "duplicate"

        # Our reference normally; a Yo! failure notice may quote Yo!'s own reference instead.
        found = (
            Payment.objects.filter(provider=provider.name)
            .filter(Q(reference=event.reference) | Q(provider_ref=event.reference))
            .first()
        )
        if found is None:
            outcome = "unknown_reference"
            logger.warning("Webhook for unknown payment reference")
        else:
            _lock_appointment(found.appointment_id)
            payment = Payment.objects.select_for_update().get(pk=found.pk)
            outcome = _apply_event(payment, event)
        stored.outcome = outcome
        stored.save(update_fields=["outcome"])
    return outcome


def _apply_event(payment: Payment, event: ProviderEvent) -> str:
    if event.succeeded:
        try:
            with transaction.atomic():
                payment = _apply_success(
                    payment,
                    amount_ugx=event.amount_ugx,
                    provider_txn_id=event.provider_txn_id,
                    actor=None,
                )
        except IntegrityError:
            logger.warning("Webhook repeated an already-recorded provider transaction")
            return "duplicate_txn"
        return payment.status
    if payment.status == PStatus.PENDING:
        payment.status = PStatus.FAILED
        payment.save(update_fields=["status", "updated_at"])
        record(actor=None, action="payment.failed", target=payment)
        return "failed"
    return "ignored"


def poll_pending_payments(*, now: datetime | None = None) -> dict[str, int]:
    """Ask the provider about pending payments whose notification hasn't arrived. Runs
    from Celery beat. A provider without `check_status` has nothing to poll."""
    provider = get_provider()
    if not hasattr(provider, "check_status"):
        return {}
    from .yo import PENDING, SUCCEEDED, YoUnavailable

    now = now or timezone.now()
    due = Payment.objects.filter(
        provider=provider.name,
        status=PStatus.PENDING,
        created_at__lte=now - timedelta(seconds=settings.YO_POLL_AFTER_SECONDS),
        created_at__gte=now - timedelta(hours=settings.YO_POLL_MAX_AGE_HOURS),
    ).order_by("created_at")
    counts: dict[str, int] = {}
    for payment in due.iterator():
        try:
            result = provider.check_status(payment)
        except YoUnavailable:
            outcome = "unavailable"
        else:
            if result.provider_ref and not payment.provider_ref:
                Payment.objects.filter(pk=payment.pk).update(provider_ref=result.provider_ref)
            if result.state == PENDING:
                outcome = "pending"
            elif result.state == SUCCEEDED and result.currency != CURRENCY:
                logger.warning("Payment %s settled in an unexpected currency", payment.reference)
                outcome = "bad_currency"
            else:
                outcome = _apply_polled(payment, result, succeeded=result.state == SUCCEEDED)
        counts[outcome] = counts.get(outcome, 0) + 1
    return counts


def _apply_polled(payment: Payment, result: object, *, succeeded: bool) -> str:
    event = ProviderEvent(
        event_id="",
        reference=payment.reference,
        succeeded=succeeded,
        amount_ugx=result.amount_ugx or 0,
        currency=CURRENCY,
        provider_txn_id=result.provider_txn_id,
    )
    with transaction.atomic():
        _lock_appointment(payment.appointment_id)
        locked = Payment.objects.select_for_update().get(pk=payment.pk)
        if locked.status != PStatus.PENDING:
            return "already_settled"  # a notification got there first
        return _apply_event(locked, event)


def record_manual_payment(
    *,
    actor: User,
    appointment: Appointment,
    provider_txn_id: str,
    amount_ugx: int,
    amount_differs: bool = False,
) -> Payment:
    """Finance saw this transaction on the merchant statement, quoting the reference.

    An amount other than the fee is refused unless `amount_differs` confirms the customer
    really paid that; it is then held as MISMATCH for a second person to settle."""
    require_role(actor, Role.FINANCE)
    provider_txn_id = provider_txn_id.strip()
    if not provider_txn_id:
        raise PaymentError("Enter the provider's transaction ID.")
    if appointment.fee_ugx is None:
        raise PaymentError("This viewing was never confirmed, so no fee is due.")
    if amount_ugx != appointment.fee_ugx and not amount_differs:
        raise PaymentError(
            f"The fee is UGX {appointment.fee_ugx:,}. If the statement really shows a "
            "different amount, tick 'amount differs' to record it for review."
        )
    try:
        with transaction.atomic():
            _lock_appointment(appointment.pk)
            payment = Payment.objects.create(
                appointment=appointment,
                provider="manual",
                amount_ugx=appointment.fee_ugx,
                recorded_by=actor,
            )
            payment = Payment.objects.select_for_update().get(pk=payment.pk)
            return _apply_success(
                payment, amount_ugx=amount_ugx, provider_txn_id=provider_txn_id, actor=actor
            )
    except IntegrityError as exc:
        raise PaymentError("That transaction ID has already been recorded.") from exc


def resolve_mismatch(*, actor: User, payment: Payment, accept: bool, note: str) -> Payment:
    """A second finance person settles a payment whose amount differed from the fee:
    accept it as the fee (books the viewing) or refund what was received."""
    require_role(actor, Role.FINANCE)
    if not note.strip():
        raise PaymentError("Say why.")
    with transaction.atomic():
        _lock_appointment(payment.appointment_id)
        payment = Payment.objects.select_for_update().get(pk=payment.pk)
        if payment.status != PStatus.MISMATCH:
            raise PaymentError("This payment has no amount mismatch to resolve.")
        if payment.recorded_by_id == actor.pk:
            raise PermissionDenied("Someone else must resolve a payment you recorded.")
        payment.status = PStatus.SUCCEEDED
        payment.resolved_by = actor
        payment.save(update_fields=["status", "resolved_by", "updated_at"])
        record(
            actor=actor,
            action="payment.mismatch_accepted" if accept else "payment.mismatch_refunded",
            target=payment,
            evidence={"note": note, "received": payment.amount_received_ugx},
        )
        if accept:
            _book_or_refund(payment)
        else:
            _create_refund(payment, actor=actor, reason=f"Wrong amount paid: {note}")
    return payment


def _create_refund(payment: Payment, *, actor: User | None, reason: str) -> Refund | None:
    if Refund.objects.filter(payment=payment).exists():
        return None
    refund = Refund.objects.create(
        payment=payment,
        amount_ugx=(
            payment.amount_received_ugx
            if payment.amount_received_ugx is not None
            else payment.amount_ugx
        ),
        reason=reason,
        requested_by=actor,
    )
    record(actor=actor, action="refund.requested", target=refund, evidence={"reason": reason})
    return refund


def request_refund(*, appointment: Appointment, actor: User | None, reason: str) -> Refund | None:
    """Refund the appointment's successful payment, if any. Called by bookings, which has
    already locked the appointment."""
    payment = (
        Payment.objects.select_for_update(of=("self",))
        .filter(appointment=appointment, status=PStatus.SUCCEEDED, refund__isnull=True)
        .order_by("confirmed_at")
        .first()
    )
    if payment is None:
        return None
    return _create_refund(payment, actor=actor, reason=reason)


def mark_refund_paid(*, actor: User, refund: Refund, payout_ref: str) -> Refund:
    require_role(actor, Role.FINANCE)
    if not payout_ref.strip():
        raise PaymentError("Enter the payout transaction reference.")
    with transaction.atomic():
        current = Refund.objects.select_related("payment").get(pk=refund.pk)
        appointment = _lock_appointment(current.payment.appointment_id)
        refund = (
            Refund.objects.select_for_update(of=("self",))
            .select_related("payment")
            .get(pk=refund.pk)
        )
        if refund.status != Refund.Status.REQUESTED:
            raise PaymentError("This refund is already paid.")
        if actor.pk in {refund.requested_by_id, refund.payment.recorded_by_id}:
            raise PermissionDenied(
                "Someone else must pay out a refund you requested or whose payment you recorded."
            )
        refund.status = Refund.Status.PAID
        refund.paid_by = actor
        refund.paid_at = timezone.now()
        refund.payout_ref = payout_ref.strip()
        refund.save()
        record(
            actor=actor, action="refund.paid", target=refund, evidence={"payout_ref": payout_ref}
        )
        body = (
            f"House Link: UGX {refund.amount_ugx:,} for {appointment.reference} has been "
            f"refunded (ref {refund.payout_ref})."
        )
        phone = appointment.customer.phone
        transaction.on_commit(lambda: send_sms_task.delay(phone, body))
    return refund


def reconcile(*, actor: User, payment: Payment, statement_ref: str) -> Payment:
    require_role(actor, Role.FINANCE)
    if not statement_ref.strip():
        raise PaymentError("Enter the statement line reference.")
    with transaction.atomic():
        payment = Payment.objects.select_for_update().get(pk=payment.pk)
        if payment.status != PStatus.SUCCEEDED:
            raise PaymentError("Only successful payments are reconciled.")
        if payment.reconciled_at is not None:
            raise PaymentError("Already reconciled.")
        if actor.pk in (payment.recorded_by_id, payment.resolved_by_id):
            raise PermissionDenied(
                "Someone else must reconcile a payment you recorded or resolved."
            )
        payment.reconciled_at = timezone.now()
        payment.reconciled_by = actor
        payment.statement_ref = statement_ref.strip()
        payment.save()
        record(
            actor=actor,
            action="payment.reconciled",
            target=payment,
            evidence={"statement_ref": payment.statement_ref},
        )
    return payment
