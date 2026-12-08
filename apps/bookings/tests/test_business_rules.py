"""Business rules found missing or untested in the December 2026 audit."""

from datetime import timedelta

import pytest
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from apps.bookings import services
from apps.bookings.models import Appointment
from apps.listings.models import Property
from apps.listings.services import change_availability, expire_overdue_listings
from apps.payments import services as payments
from apps.payments.models import Payment, Refund
from conftest import in_hours

pytestmark = pytest.mark.django_db
Status = Appointment.Status


def _move(appointment: Appointment, *, hours: float) -> Appointment:
    Appointment.objects.filter(pk=appointment.pk).update(scheduled_start=in_hours(hours))
    appointment.refresh_from_db()
    return appointment


# --- Refund cutoff ------------------------------------------------------------------


def test_refund_due_just_inside_the_cutoff(booked):
    _move(booked, hours=3 + 1 / 60)
    assert services.refund_due_on_customer_cancel(booked)


def test_no_refund_just_past_the_cutoff(booked):
    _move(booked, hours=3 - 1 / 60)
    assert not services.refund_due_on_customer_cancel(booked)


def test_cancelling_after_the_cutoff_keeps_the_fee(booked, customer):
    _move(booked, hours=2)
    services.cancel_by_customer(customer=customer, appointment=booked)
    booked.refresh_from_db()
    assert booked.status == Status.CANCELLED
    assert not Refund.objects.exists()


# --- No cancelling a viewing that has already happened --------------------------------


def test_customer_cannot_cancel_after_the_viewing_started(booked, customer):
    _move(booked, hours=-1)
    with pytest.raises(services.BookingError, match="can no longer be cancelled"):
        services.cancel_by_customer(customer=customer, appointment=booked)
    booked.refresh_from_db()
    assert booked.status == Status.BOOKED
    assert not booked.customer_can_cancel


def test_cancel_button_hidden_after_start(client, booked, customer):
    _move(booked, hours=-1)
    client.force_login(customer)
    page = client.get(reverse("bookings:detail", args=[booked.pk]))
    assert b"Cancel this viewing" not in page.content


@override_settings(MAX_OPEN_REQUESTS_PER_CUSTOMER=1)
def test_past_booked_viewing_does_not_block_new_requests(booked, customer):
    _move(booked, hours=-5)  # broker hasn't filed the report yet
    again = services.request_viewing(
        customer=customer, prop=booked.property, preferred_start=in_hours(30)
    )
    assert again.status == Status.REQUESTED


@override_settings(MAX_OPEN_REQUESTS_PER_CUSTOMER=1)
def test_upcoming_booked_viewing_still_counts(booked, customer):
    with pytest.raises(services.BookingError):
        services.request_viewing(
            customer=customer, prop=booked.property, preferred_start=in_hours(30)
        )


def test_duplicate_request_does_not_use_up_the_daily_limit(requested, customer):
    with override_settings(VIEWING_REQUESTS_PER_DAY=1):
        for _ in range(3):
            with pytest.raises(services.BookingError, match="already have an open viewing"):
                services.request_viewing(
                    customer=customer, prop=requested.property, preferred_start=in_hours(30)
                )


# --- Listing taken down while viewings are in flight -----------------------------------


def test_marking_rented_cancels_and_refunds_a_paid_booking(
    booked, acquirer, sms_outbox, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        change_availability(actor=acquirer, prop=booked.property, action="rented", reason="Let")
    booked.refresh_from_db()
    assert booked.status == Status.CANCELLED
    assert booked.closed_reason == Appointment.CancelReason.PROPERTY_UNAVAILABLE
    assert Refund.objects.get().payment.appointment_id == booked.pk
    assert any("refunded" in m.body for m in sms_outbox if m.to == booked.customer.phone)


def test_pausing_cancels_an_unpaid_slot_without_refund(awaiting_payment, acquirer):
    change_availability(actor=acquirer, prop=awaiting_payment.property, action="pause", reason="x")
    awaiting_payment.refresh_from_db()
    assert awaiting_payment.status == Status.CANCELLED
    assert not Refund.objects.exists()


def test_expiry_closes_unpaid_slots_but_keeps_paid_bookings(
    booked, awaiting_payment, make_customer, coordinator, make_broker
):
    # A second customer's unpaid slot on the same home.
    other = services.request_viewing(
        customer=make_customer(), prop=booked.property, preferred_start=in_hours(40)
    )
    other = services.confirm(
        actor=coordinator, appointment=other, scheduled_start=in_hours(40), broker=make_broker()
    )
    Property.objects.filter(pk=booked.property_id).update(
        recheck_due_at=timezone.now() - timedelta(minutes=1)
    )
    assert expire_overdue_listings() == 1
    booked.refresh_from_db()
    other.refresh_from_db()
    assert booked.status == Status.BOOKED  # paid while the listing was verified
    assert other.status == Status.CANCELLED


def test_payment_for_a_home_taken_down_is_refunded(awaiting_payment, finance_user):
    # Bypass the cascade to simulate the race: listing paused while the payment was in flight.
    Property.objects.filter(pk=awaiting_payment.property_id).update(status=Property.Status.PAUSED)
    payments.record_manual_payment(
        actor=finance_user,
        appointment=awaiting_payment,
        provider_txn_id="MPLATE1",
        amount_ugx=awaiting_payment.fee_ugx,
    )
    awaiting_payment.refresh_from_db()
    assert awaiting_payment.status == Status.AWAITING_PAYMENT
    assert Refund.objects.get().amount_ugx == awaiting_payment.fee_ugx


def test_checkout_refused_for_a_home_taken_down(awaiting_payment, customer):
    Property.objects.filter(pk=awaiting_payment.property_id).update(status=Property.Status.RENTED)
    with pytest.raises(payments.PaymentError, match="no longer available"):
        payments.start_checkout(customer=customer, appointment=awaiting_payment)


def test_sample_listing_cannot_be_requested(published_property, customer):
    Property.objects.filter(pk=published_property.pk).update(is_sample=True)
    published_property.refresh_from_db()
    with pytest.raises(services.BookingError):
        services.request_viewing(
            customer=customer, prop=published_property, preferred_start=in_hours(30)
        )


# --- Slot release while a phone prompt is being approved ---------------------------------


def _overdue_with_prompt(appointment: Appointment, *, prompt_age_minutes: int) -> None:
    Appointment.objects.filter(pk=appointment.pk).update(
        payment_due_at=timezone.now() - timedelta(minutes=1)
    )
    payment = Payment.objects.create(
        appointment=appointment, provider="yo", amount_ugx=appointment.fee_ugx
    )
    Payment.objects.filter(pk=payment.pk).update(
        created_at=timezone.now() - timedelta(minutes=prompt_age_minutes)
    )


def test_lapse_waits_for_a_fresh_prompt(awaiting_payment):
    _overdue_with_prompt(awaiting_payment, prompt_age_minutes=5)
    assert services.lapse_unpaid_appointments() == 0
    awaiting_payment.refresh_from_db()
    assert awaiting_payment.status == Status.AWAITING_PAYMENT


def test_lapse_releases_after_the_grace_period(awaiting_payment):
    _overdue_with_prompt(awaiting_payment, prompt_age_minutes=30)
    assert services.lapse_unpaid_appointments() == 1
    awaiting_payment.refresh_from_db()
    assert awaiting_payment.status == Status.LAPSED


# --- Reminders ------------------------------------------------------------------------


def test_no_reminder_for_a_cancelled_viewing(booked, sms_outbox):
    _move(booked, hours=2)
    Appointment.objects.filter(pk=booked.pk).update(status=Status.CANCELLED)
    sms_outbox.clear()
    services.send_reminders()
    assert not [m for m in sms_outbox if "reminder" in m.body]


# --- Paying inside the no-refund window is spelled out ------------------------------------


def test_payment_page_warns_when_inside_the_no_refund_window(client, awaiting_payment, customer):
    _move(awaiting_payment, hours=2.5)
    client.force_login(customer)
    page = client.get(reverse("bookings:detail", args=[awaiting_payment.pk]))
    assert b"the fee isn" in page.content


def test_payment_page_has_no_warning_well_ahead(client, awaiting_payment, customer):
    client.force_login(customer)
    page = client.get(reverse("bookings:detail", args=[awaiting_payment.pk]))
    assert b"the fee isn" not in page.content


# --- Staff moving a paid viewing keeps the customer's refund right ------------------------


def test_staff_moving_a_paid_viewing_keeps_refund_right(booked, coordinator, broker, customer):
    services.reschedule(
        actor=coordinator, appointment=booked, scheduled_start=in_hours(30), broker=broker
    )
    booked.refresh_from_db()
    assert booked.staff_moved_at is not None
    _move(booked, hours=1)  # now well inside the usual no-refund window
    assert services.refund_due_on_customer_cancel(booked)
    services.cancel_by_customer(customer=customer, appointment=booked)
    assert Refund.objects.get().payment.appointment_id == booked.pk


def test_moved_customer_is_told_about_the_refund(
    booked, coordinator, broker, sms_outbox, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        services.reschedule(
            actor=coordinator, appointment=booked, scheduled_start=in_hours(30), broker=broker
        )
    assert any("full refund" in m.body for m in sms_outbox if m.to == booked.customer.phone)


def test_moving_an_unpaid_slot_changes_no_refund_rule(awaiting_payment, coordinator, broker):
    services.reschedule(
        actor=coordinator, appointment=awaiting_payment, scheduled_start=in_hours(30), broker=broker
    )
    awaiting_payment.refresh_from_db()
    assert awaiting_payment.staff_moved_at is None


def test_swapping_only_the_broker_keeps_the_usual_rule(booked, coordinator, make_broker):
    services.reschedule(
        actor=coordinator,
        appointment=booked,
        scheduled_start=booked.scheduled_start,
        broker=make_broker("Other Broker"),
    )
    booked.refresh_from_db()
    assert booked.staff_moved_at is None


# --- A landlord banned for fraud loses their live listings ------------------------------------


def test_banned_landlord_listings_come_down_and_bookings_are_refunded(
    booked, property_contact, make_staff
):
    from apps.accounts.models import User
    from apps.landlords import services as landlords
    from apps.landlords.models import LandlordProfile

    landlord = User.objects.create_user("+256701555555")
    profile = LandlordProfile.objects.create(user=landlord, nin_hash="f" * 64, nin_last4="1234")
    property_contact.landlord_profile = profile
    property_contact.save(update_fields=["landlord_profile"])

    landlords._ban(landlord, profile, make_staff())

    booked.refresh_from_db()
    booked.property.refresh_from_db()
    assert booked.property.status == Property.Status.PAUSED
    assert booked.status == Status.CANCELLED
    assert Refund.objects.get().payment.appointment_id == booked.pk


def test_other_landlords_are_untouched(booked, make_staff):
    from apps.accounts.models import User
    from apps.landlords import services as landlords
    from apps.landlords.models import LandlordProfile

    stranger = User.objects.create_user("+256701555556")
    profile = LandlordProfile.objects.create(user=stranger, nin_hash="e" * 64, nin_last4="9999")
    landlords._ban(stranger, profile, make_staff())
    booked.refresh_from_db()
    assert booked.status == Status.BOOKED
