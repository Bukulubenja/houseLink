"""Security guards added in the December 2026 audit: body size, staff login throttling,
staff session length, sign-in code guessing limits, Permissions-Policy."""

import pytest
from django.conf import settings
from django.test import override_settings

from apps.accounts import services as accounts
from apps.accounts.models import OneTimeCode
from apps.chat import services as chat
from apps.core.roles import Role

pytestmark = pytest.mark.django_db
ADMIN_LOGIN = f"/{settings.ADMIN_URL}login/"


# --- Request body size ------------------------------------------------------------------


def test_oversized_body_is_refused_before_parsing(client):
    response = client.post(
        "/",
        data="x",
        content_type="text/plain",
        CONTENT_LENGTH=str(settings.MAX_REQUEST_BODY_BYTES + 1),
    )
    assert response.status_code == 413


def test_garbage_content_length_is_refused(client):
    response = client.post("/", data="x", content_type="text/plain", CONTENT_LENGTH="lots")
    assert response.status_code == 400


def test_normal_post_passes_the_guard(client):
    # Reaches the view (405: the home page is GET-only), not the guard.
    assert client.post("/", data={"a": "b"}).status_code == 405


# --- Headers ------------------------------------------------------------------------------


def test_permissions_policy_header_is_set(client):
    response = client.get("/healthz/")
    assert "camera=(self)" in response["Permissions-Policy"]
    assert "geolocation=()" in response["Permissions-Policy"]


# --- Staff (admin) sign-in ----------------------------------------------------------------


@override_settings(ADMIN_LOGIN_PER_USER_PER_HOUR=3, ADMIN_LOGIN_PER_IP_PER_HOUR=100)
def test_admin_login_is_throttled_per_username(client):
    for _ in range(3):
        response = client.post(ADMIN_LOGIN, {"username": "+256701999999", "password": "wrong"})
        assert response.status_code == 200
    response = client.post(ADMIN_LOGIN, {"username": "+256701999999", "password": "wrong"})
    assert response.status_code == 429


@override_settings(ADMIN_LOGIN_PER_USER_PER_HOUR=100, ADMIN_LOGIN_PER_IP_PER_HOUR=2)
def test_admin_login_is_throttled_per_ip(client):
    for n in range(2):
        client.post(ADMIN_LOGIN, {"username": f"+25670199999{n}", "password": "wrong"})
    response = client.post(ADMIN_LOGIN, {"username": "+256701999998", "password": "wrong"})
    assert response.status_code == 429


def test_staff_session_ends_after_a_working_day(client, make_staff):
    staff = make_staff(Role.FINANCE)
    response = client.post(
        ADMIN_LOGIN, {"username": staff.phone, "password": "a-long-staff-password"}
    )
    assert response.status_code == 302
    assert client.session.get_expiry_age() == settings.STAFF_SESSION_SECONDS


def test_customer_session_keeps_the_default_length(client, customer):
    client.force_login(customer)
    assert client.session.get_expiry_age() == settings.SESSION_COOKIE_AGE


# --- Sign-in code guessing --------------------------------------------------------------


@override_settings(OTP_CHECKS_PER_PHONE_PER_DAY=3)
def test_code_checks_are_capped_per_phone_per_day(phone):
    accounts.request_login_code(phone)
    for _ in range(3):
        with pytest.raises(accounts.SignInError):
            accounts.check_code(phone, OneTimeCode.Purpose.LOGIN, "000000")
    with pytest.raises(accounts.SignInError, match="Too many attempts"):
        accounts.check_code(phone, OneTimeCode.Purpose.LOGIN, "000000")


@override_settings(OTP_CHECKS_PER_IP_PER_HOUR=2)
def test_code_step_is_capped_per_ip(client, phone):
    client.post("/accounts/sign-in/", {"phone": phone})
    for _ in range(2):
        client.post("/accounts/sign-in/code/", {"code": "000000"})
    response = client.post("/accounts/sign-in/code/", {"code": "000000"})
    assert b"Too many attempts" in response.content


# --- Chat throttling applies to customers, not support staff --------------------------------


@override_settings()
def test_support_staff_are_not_throttled(customer, make_staff, monkeypatch):
    monkeypatch.setattr(chat, "MESSAGES_PER_HOUR", 2)
    conversation = chat.start(customer=customer, body="Hello")
    agent = make_staff(Role.BOOKINGS)
    for n in range(5):
        chat.post(user=agent, conversation=conversation, body=f"Reply {n}")
    assert conversation.messages.count() == 6


def test_customers_are_still_throttled(customer, monkeypatch):
    monkeypatch.setattr(chat, "MESSAGES_PER_HOUR", 2)
    conversation = chat.start(customer=customer, body="Hello")
    chat.post(user=customer, conversation=conversation, body="Two")
    with pytest.raises(chat.ChatError, match="a lot of messages"):
        chat.post(user=customer, conversation=conversation, body="Three")


# --- One public address ---------------------------------------------------------------------

CANONICAL = override_settings(
    CANONICAL_HOST="houselink.online",
    ALLOWED_HOSTS=["houselink.online", "www.houselink.online", "old.up.railway.app"],
)


@CANONICAL
@pytest.mark.parametrize("host", ["www.houselink.online", "old.up.railway.app"])
def test_other_addresses_redirect_to_the_canonical_one(client, host):
    response = client.get("/homes/?area=Ntinda", HTTP_HOST=host)
    assert response.status_code == 301
    assert response["Location"] == "https://houselink.online/homes/?area=Ntinda"


@CANONICAL
def test_canonical_address_is_served(client):
    assert client.get("/healthz/", HTTP_HOST="houselink.online").status_code == 200
    assert client.get("/", HTTP_HOST="houselink.online").status_code == 200


@CANONICAL
def test_webhook_and_health_check_are_never_redirected(client):
    assert client.get("/healthz/", HTTP_HOST="old.up.railway.app").status_code == 200
    webhook = client.post(
        "/payments/webhook/", data="x", content_type="text/plain", HTTP_HOST="old.up.railway.app"
    )
    assert webhook.status_code != 301


def test_no_redirect_without_a_canonical_host(client):
    assert client.get("/").status_code == 200
