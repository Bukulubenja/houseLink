from datetime import timedelta

import pytest
from django.core.management import call_command
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from apps.bookings import services as bookings
from apps.bookings.models import Appointment
from apps.bookings.services import BookingError
from apps.listings.models import Property, SavedProperty

pytestmark = pytest.mark.django_db


def a_sample() -> Property:
    return Property.objects.filter(is_sample=True).first()


def test_creates_labelled_samples_with_static_photos():
    call_command("seed_demo")
    samples = Property.objects.filter(is_sample=True)
    assert samples.count() == 6
    home = samples.first()
    assert home.photos.count() >= 3
    assert all(p.url.startswith("/static/demo/") for p in home.photos.all())
    assert "not a real home" in home.description
    assert home.latest_approved_verification is None  # samples are never "inspected"


def test_rerun_replaces_samples():
    call_command("seed_demo")
    first = set(Property.objects.values_list("pk", flat=True))
    call_command("seed_demo")
    assert Property.objects.count() == 6
    assert first.isdisjoint(Property.objects.values_list("pk", flat=True))


def test_samples_are_never_bookable(make_customer):
    call_command("seed_demo")
    sample = a_sample()
    assert not sample.is_bookable
    assert not Property.objects.bookable().filter(is_sample=True).exists()
    with pytest.raises(BookingError):
        bookings.request_viewing(
            customer=make_customer(),
            prop=sample,
            preferred_start=(timezone.now() + timedelta(days=2)).replace(hour=11, minute=0),
        )
    assert not Appointment.objects.exists()


def test_booking_page_refuses_samples(client, make_customer):
    call_command("seed_demo")
    client.force_login(make_customer())
    response = client.get(reverse("bookings:request", args=[a_sample().pk]))
    assert response.status_code == 404


def test_samples_cannot_be_saved(client, make_customer):
    call_command("seed_demo")
    client.force_login(make_customer())
    response = client.post(reverse("listings:toggle_saved", args=[a_sample().pk]))
    assert response.status_code == 404
    assert not SavedProperty.objects.exists()


@override_settings(SHOW_SAMPLE_LISTINGS=False)
def test_samples_hidden_when_switched_off(client):
    call_command("seed_demo")
    sample = a_sample()
    assert sample.title.encode() not in client.get(reverse("listings:list")).content
    assert sample.title.encode() not in client.get(reverse("core:home")).content
    assert client.get(reverse("listings:detail", args=[sample.pk])).status_code == 404


@override_settings(SHOW_SAMPLE_LISTINGS=True)
def test_samples_shown_and_labelled_when_no_real_home_is_live(client):
    call_command("seed_demo")
    sample = a_sample()
    listing = client.get(reverse("listings:list")).content
    assert sample.title.encode() in listing
    assert b"Sample listing" in listing
    assert b"can&#x27;t be booked" in listing or b"can't be booked" in listing

    detail = client.get(reverse("listings:detail", args=[sample.pk])).content
    assert b"This is a sample listing" in detail
    assert reverse("bookings:request", args=[sample.pk]).encode() not in detail
    assert b"What we checked" not in detail
    assert reverse("listings:toggle_saved", args=[sample.pk]).encode() not in detail


@override_settings(SHOW_SAMPLE_LISTINGS=True)
def test_samples_not_counted_as_active_homes():
    from apps.ops import metrics

    call_command("seed_demo")
    active = next(m for m in metrics.weekly() if m.label == "Active verified properties")
    assert active.value == "0"


@override_settings(DEBUG=False)
def test_live_rerun_never_deletes_bookings(make_customer, published_property):
    call_command("seed_demo")
    appointment = bookings.request_viewing(
        customer=make_customer(),
        prop=published_property,
        preferred_start=(timezone.now() + timedelta(days=2)).replace(hour=11, minute=0),
    )
    call_command("seed_demo")
    assert Appointment.objects.filter(pk=appointment.pk).exists()


@override_settings(SHOW_SAMPLE_LISTINGS=True)
def test_samples_disappear_once_a_real_home_is_live(published_property):
    """Samples are a fallback: the first real, inspected home replaces them everywhere."""
    from apps.listings.models import Property, samples_active

    call_command("seed_demo")
    assert samples_active() is False
    shown = Property.objects.shown()
    assert shown.filter(is_sample=True).count() == 0
    assert published_property in shown
