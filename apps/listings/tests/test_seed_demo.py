import pytest
from django.core.management import CommandError, call_command
from django.test import override_settings

from apps.listings.models import Property

pytestmark = pytest.mark.django_db


def test_refuses_without_debug():
    with override_settings(DEBUG=False), pytest.raises(CommandError, match="DEBUG"):
        call_command("seed_demo")
    assert not Property.objects.exists()


@override_settings(DEBUG=True)
def test_creates_bookable_demo_listings_and_replaces_them_on_rerun():
    call_command("seed_demo")
    first = set(Property.objects.values_list("pk", flat=True))
    assert len(first) == 6
    assert Property.objects.bookable().count() == 6
    home = Property.objects.bookable().first()
    assert home.photos.count() >= 3
    assert "not a real home" in home.description
    assert home.latest_approved_verification is not None

    call_command("seed_demo")
    assert Property.objects.count() == 6
    assert first.isdisjoint(Property.objects.values_list("pk", flat=True))


@override_settings(DEBUG=True)
def test_rerun_clears_local_test_bookings_on_demo_listings(make_customer):
    from datetime import timedelta

    from django.utils import timezone

    from apps.bookings import services as bookings
    from apps.bookings.models import Appointment

    call_command("seed_demo")
    bookings.request_viewing(
        customer=make_customer(),
        prop=Property.objects.bookable().first(),
        preferred_start=(timezone.now() + timedelta(days=2)).replace(hour=11, minute=0),
    )
    assert Appointment.objects.count() == 1

    call_command("seed_demo")
    assert Appointment.objects.count() == 0
    assert Property.objects.count() == 6
