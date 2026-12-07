from decimal import Decimal

import pytest
from django.urls import reverse

from apps.listings import services
from apps.listings.models import AMENITIES, APPROX_JITTER_METRES, approximate

pytestmark = pytest.mark.django_db
EXACT = (Decimal("0.354321"), Decimal("32.617654"))


def test_approximate_stays_close_but_coarse():
    for _ in range(200):
        lat, lng = approximate(*EXACT)
        assert lat.as_tuple().exponent == -3 and lng.as_tuple().exponent == -3
        metres = float(max(abs(lat - EXACT[0]), abs(lng - EXACT[1]))) * 111_000
        assert metres <= APPROX_JITTER_METRES + 80  # jitter plus rounding


def test_create_stores_exact_privately_and_approx_publicly(acquirer, property_contact, details):
    prop = services.create_property(
        actor=acquirer,
        contact=property_contact,
        details=details(latitude=EXACT[0], longitude=EXACT[1], features=["parking", "pool"]),
    )
    assert (prop.latitude, prop.longitude) == EXACT
    assert prop.approx_latitude is not None
    assert prop.feature_labels == [AMENITIES["parking"], AMENITIES["pool"]]


def test_editing_location_moves_the_circle_and_clearing_removes_it(
    acquirer, property_contact, details
):
    prop = services.create_property(
        actor=acquirer,
        contact=property_contact,
        details=details(latitude=EXACT[0], longitude=EXACT[1]),
    )
    services.update_property(
        actor=acquirer,
        prop=prop,
        details=details(latitude=Decimal("0.4"), longitude=Decimal("32.6")),
    )
    prop.refresh_from_db()
    assert abs(prop.approx_latitude - Decimal("0.4")) < Decimal("0.01")
    services.update_property(actor=acquirer, prop=prop, details=details())
    prop.refresh_from_db()
    assert prop.approx_latitude is None and prop.latitude is None


def _with_location(prop):
    prop.latitude, prop.longitude = EXACT
    prop.refresh_approx_location()
    prop.features = ["parking", "water_tank", "not-a-real-key"]
    prop.save()
    return prop


def test_pages_never_show_the_exact_location(client, published_property):
    prop = _with_location(published_property)
    for url in (reverse("listings:map"), reverse("listings:detail", args=[prop.pk])):
        html = client.get(url).content.decode()
        assert "0.354321" not in html and "32.617654" not in html
    assert (
        str(prop.approx_latitude)
        in client.get(reverse("listings:detail", args=[prop.pk])).content.decode()
    )


def test_map_lists_homes_and_escapes_titles(client, published_property):
    prop = _with_location(published_property)
    prop.title = "</script><script>alert(1)</script>"
    prop.save()
    html = client.get(reverse("listings:map")).content.decode()
    assert "<script>alert(1)</script>" not in html
    assert reverse("listings:detail", args=[prop.pk]) in html


def test_detail_shows_features_share_and_ask(client, published_property):
    prop = _with_location(published_property)
    html = client.get(reverse("listings:detail", args=[prop.pk])).content.decode()
    assert "Key features" in html and AMENITIES["water_tank"] in html
    assert "not-a-real-key" not in html
    assert "wa.me" in html
    assert f"{reverse('chat:new')}?home={prop.pk}" in html


def test_form_needs_both_coordinates():
    from apps.listings.forms import PropertyForm

    form = PropertyForm(
        data={
            "title": "x",
            "area": "Ntinda",
            "location_hint": "x",
            "directions": "x",
            "kind": "house",
            "rent_ugx": 1,
            "bedrooms": 1,
            "bathrooms": 1,
            "latitude": "0.35",
        }
    )
    assert not form.is_valid()
    assert "both latitude and longitude" in str(form.errors)
