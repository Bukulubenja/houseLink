import pytest
from django.urls import reverse

from apps.listings.models import SavedProperty

pytestmark = pytest.mark.django_db
PROFILE = reverse("accounts:profile")


def test_profile_needs_sign_in(client):
    assert client.get(PROFILE).status_code == 302


def test_profile_shows_counts_and_masked_phone(client, make_customer, published_property):
    user = make_customer("Isha Manzoor")
    SavedProperty.objects.create(user=user, property=published_property)
    client.force_login(user)
    html = client.get(PROFILE).content.decode()
    assert "Isha Manzoor" in html and "IM" in html
    assert user.phone not in html  # masked
    assert "Phone verified" in html


def test_profile_updates_name(client, make_customer):
    user = make_customer("Old")
    client.force_login(user)
    client.post(PROFILE, {"full_name": "  New   Name "})
    user.refresh_from_db()
    assert user.full_name == "New Name"
    assert client.post(PROFILE, {"full_name": "   "}).status_code == 200
    user.refresh_from_db()
    assert user.full_name == "New Name"


def test_home_greets_signed_in_user(client, make_customer):
    client.force_login(make_customer("Isha Manzoor"))
    assert "Hello, Isha" in client.get(reverse("core:home")).content.decode()
