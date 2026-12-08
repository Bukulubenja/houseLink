"""Search-engine setup: robots.txt, sitemap, canonical links, meta tags, noindex."""

import json
import re

import pytest
from django.conf import settings
from django.test import override_settings
from django.urls import reverse

from apps.listings.models import Property

pytestmark = pytest.mark.django_db
CANONICAL = override_settings(
    CANONICAL_HOST="houselink.online", ALLOWED_HOSTS=["houselink.online", "testserver"]
)


@CANONICAL
def test_robots_points_to_the_sitemap_and_hides_private_areas(client):
    body = client.get("/robots.txt", HTTP_HOST="houselink.online").content.decode()
    assert "Sitemap: https://houselink.online/sitemap.xml" in body
    for path in ("/accounts/", "/ops/", "/viewings/", "/payments/", "/messages/"):
        assert f"Disallow: {path}" in body
    assert settings.ADMIN_URL not in body  # never publish the private admin address


@CANONICAL
def test_sitemap_lists_public_pages_and_real_homes_only(client, published_property):
    sample = Property.objects.get(pk=published_property.pk)
    body = client.get("/sitemap.xml", HTTP_HOST="houselink.online").content.decode()
    assert "<loc>https://houselink.online/</loc>" in body
    assert "https://houselink.online/homes/" in body
    assert "https://houselink.online/terms/" in body
    assert f"/homes/{published_property.pk}/" in body
    assert "/accounts/" not in body

    Property.objects.filter(pk=sample.pk).update(is_sample=True)
    client.get("/")  # nothing cached between tests except the sitemap view cache
    from django.core.cache import cache

    cache.clear()
    body = client.get("/sitemap.xml", HTTP_HOST="houselink.online").content.decode()
    assert f"/homes/{published_property.pk}/" not in body


@CANONICAL
def test_pages_carry_description_canonical_and_social_tags(client):
    page = client.get("/homes/?area=Ntinda", HTTP_HOST="houselink.online").content.decode()
    assert '<link rel="canonical" href="https://houselink.online/homes/">' in page
    assert re.search(r'<meta name="description" content="[^"]{50,}">', page)
    assert 'property="og:image" content="https://houselink.online/static/' in page
    assert 'rel="icon"' in page


@CANONICAL
def test_home_page_has_valid_structured_data(client):
    page = client.get("/", HTTP_HOST="houselink.online").content.decode()
    raw = re.search(r'<script type="application/ld\+json">(.*?)</script>', page, re.S).group(1)
    data = json.loads(raw)
    types = {node["@type"] for node in data["@graph"]}
    assert types == {"Organization", "WebSite"}
    assert data["@graph"][0]["url"] == "https://houselink.online/"


def test_listing_page_describes_the_home(client, published_property):
    page = client.get(reverse("listings:detail", args=[published_property.pk])).content.decode()
    assert f"for rent in {published_property.area}" in page
    assert '<meta name="robots" content="noindex">' not in page


@override_settings(SHOW_SAMPLE_LISTINGS=True)
def test_sample_listing_pages_are_noindex(client, published_property):
    Property.objects.filter(pk=published_property.pk).update(is_sample=True)
    page = client.get(reverse("listings:detail", args=[published_property.pk])).content.decode()
    assert '<meta name="robots" content="noindex">' in page


def test_private_pages_send_noindex_header(client):
    assert client.get(reverse("accounts:login"))["X-Robots-Tag"] == "noindex, nofollow"
    assert client.get(f"/{settings.ADMIN_URL}login/")["X-Robots-Tag"] == "noindex, nofollow"


def test_public_pages_are_indexable(client):
    assert "X-Robots-Tag" not in client.get("/")
    assert "X-Robots-Tag" not in client.get("/homes/")


@override_settings(GOOGLE_SITE_VERIFICATION="abc123", BING_SITE_VERIFICATION="")
def test_search_console_verification_tag_when_configured(client):
    page = client.get("/").content.decode()
    assert '<meta name="google-site-verification" content="abc123">' in page
    assert "msvalidate.01" not in page


def test_no_verification_tag_by_default(client):
    assert b"google-site-verification" not in client.get("/").content


def test_key_search_phrases_appear_on_the_home_page(client):
    page = client.get("/").content.decode()
    for phrase in (
        "House Link",
        "Houses and rentals in Kampala, Uganda",
        "rentals in Uganda",
        "Houses for rent in Ntinda",
        "houses for rent in Kampala",
    ):
        assert phrase in page, phrase


def test_listing_list_title_targets_rentals(client):
    page = client.get(reverse("listings:list")).content.decode()
    assert "<title>Houses & rentals for rent in Ntinda, Kampala · House Link</title>" in page


def test_home_search_offers_area_type_and_budget(client):
    page = client.get("/").content.decode()
    assert 'name="area"' in page and 'name="kind"' in page and 'name="max_rent"' in page
    assert "Get started" not in page  # one primary action in the hero


def test_home_explains_what_the_fee_covers(client):
    page = client.get("/").content.decode()
    assert "viewing fee covers" in page
    assert reverse("core:refunds") in page


def test_budget_search_filters_by_max_rent(client, published_property):
    over = client.get(f"/homes/?max_rent={published_property.rent_ugx - 1}").content.decode()
    under = client.get(f"/homes/?max_rent={published_property.rent_ugx}").content.decode()
    assert published_property.title not in over
    assert published_property.title in under
