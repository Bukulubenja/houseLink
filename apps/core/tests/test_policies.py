import pytest
from django.test import override_settings
from django.urls import reverse

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("name", "heading"),
    [
        ("core:terms", b"Terms of service"),
        ("core:privacy", b"Privacy notice"),
        ("core:refunds", b"Refund policy"),
    ],
)
def test_policy_pages_load_for_everyone(client, name, heading):
    response = client.get(reverse(name))
    assert response.status_code == 200
    assert heading in response.content
    assert b"Urban Refugee Youth Network" in response.content


@override_settings(VIEWING_FEE_UGX=50_000, CANCELLATION_REFUND_CUTOFF_HOURS=4)
def test_policies_quote_the_live_settings(client):
    refunds = client.get(reverse("core:refunds")).content
    assert b"UGX 50,000" in refunds
    assert b"at least 4 hours before" in refunds
    assert b"UGX 50,000" in client.get(reverse("core:terms")).content


@override_settings(IDENTITY_SELFIE_RETENTION_DAYS=90)
def test_privacy_states_the_selfie_retention(client):
    assert b"deleted 90 days after" in client.get(reverse("core:privacy")).content


@override_settings(SUPPORT_PHONE="+256772000111")
def test_support_phone_shown_when_set(client):
    assert b"+256772000111" in client.get(reverse("core:refunds")).content


@override_settings(SUPPORT_PHONE="")
def test_no_empty_phone_when_unset(client):
    page = client.get(reverse("core:refunds")).content
    assert b"call or WhatsApp" not in page


def test_footer_links_every_page(client):
    page = client.get("/").content
    for name in ("core:terms", "core:privacy", "core:refunds"):
        assert reverse(name).encode() in page


def test_sign_in_page_mentions_terms(client):
    page = client.get(reverse("accounts:login")).content
    assert reverse("core:terms").encode() in page
    assert reverse("core:privacy").encode() in page


def test_brand_is_house_link(client):
    page = client.get("/").content
    assert b"House Link" in page
    assert b"Crib Link" not in page
