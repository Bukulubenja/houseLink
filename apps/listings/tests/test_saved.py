import pytest
from django.urls import reverse

from apps.listings import saved
from apps.listings.models import Property, SavedProperty

pytestmark = pytest.mark.django_db
SAVED = reverse("listings:saved")


def toggle_url(prop):
    return reverse("listings:toggle_saved", args=[prop.pk])


def test_saving_needs_sign_in(client, published_property):
    response = client.post(toggle_url(published_property))
    assert response.status_code == 302
    assert reverse("accounts:login") in response["Location"]
    assert not SavedProperty.objects.exists()


def test_save_then_unsave(client, make_customer, published_property):
    user = make_customer()
    client.force_login(user)

    client.post(toggle_url(published_property))
    assert SavedProperty.objects.filter(user=user, property=published_property).exists()

    client.post(toggle_url(published_property))
    assert not SavedProperty.objects.filter(user=user).exists()


def test_get_cannot_toggle(client, make_customer, published_property):
    client.force_login(make_customer())
    assert client.get(toggle_url(published_property)).status_code == 405


def test_cannot_save_unpublished(client, make_customer, published_property):
    published_property.status = Property.Status.PAUSED
    published_property.save()
    client.force_login(make_customer())
    assert client.post(toggle_url(published_property)).status_code == 404
    assert not SavedProperty.objects.exists()


def test_unsave_still_works_after_listing_is_withdrawn(client, make_customer, published_property):
    user = make_customer()
    SavedProperty.objects.create(user=user, property=published_property)
    published_property.status = Property.Status.RENTED
    published_property.save()
    client.force_login(user)

    page = client.get(SAVED)
    assert b"No longer available" in page.content
    detail = reverse("listings:detail", args=[published_property.pk])
    assert f'href="{detail}"'.encode() not in page.content

    client.post(toggle_url(published_property))
    assert not SavedProperty.objects.exists()


def test_redirects_back_only_to_same_site(client, make_customer, published_property):
    client.force_login(make_customer())
    ok = client.post(toggle_url(published_property), {"next": "/homes/?area=Ntinda"})
    assert ok["Location"] == "/homes/?area=Ntinda"
    evil = client.post(toggle_url(published_property), {"next": "https://evil.example/"})
    assert evil["Location"] == reverse("listings:detail", args=[published_property.pk])


def test_saved_list_is_private_to_each_user(client, make_customer, published_property):
    owner, other = make_customer("Owner"), make_customer("Other")
    SavedProperty.objects.create(user=owner, property=published_property)

    client.force_login(other)
    assert published_property.title.encode() not in client.get(SAVED).content

    client.force_login(owner)
    assert published_property.title.encode() in client.get(SAVED).content


def test_saved_page_needs_sign_in(client):
    assert client.get(SAVED).status_code == 302


def test_saved_state_shows_on_cards_and_detail(client, make_customer, published_property):
    user = make_customer()
    SavedProperty.objects.create(user=user, property=published_property)
    client.force_login(user)
    assert b'aria-pressed="true"' in client.get(reverse("listings:list")).content
    detail = client.get(reverse("listings:detail", args=[published_property.pk]))
    assert b'aria-pressed="true"' in detail.content


def test_save_limit(client, make_customer, published_property, monkeypatch):
    monkeypatch.setattr(saved, "MAX_SAVED", 0)
    client.force_login(make_customer())
    response = client.post(toggle_url(published_property), follow=True)
    assert b"You can save up to 0 homes" in response.content
    assert not SavedProperty.objects.exists()


def test_home_shows_recent_homes_and_type_shortcuts(client, published_property):
    page = client.get(reverse("core:home"))
    assert published_property.title.encode() in page.content
    assert b"?kind=apartment" in page.content


def test_bedroom_chip_filters(client, published_property):
    url = reverse("listings:list")
    assert published_property.title.encode() in client.get(url + "?bedrooms=2").content
    assert published_property.title.encode() not in client.get(url + "?bedrooms=4").content
