"""Staff two-step sign-in (authenticator app)."""

import pytest
from django.conf import settings
from django.core.management import call_command
from django.test import override_settings
from django.urls import reverse
from django_otp.oath import totp
from django_otp.plugins.otp_totp.models import TOTPDevice

from apps.audit.models import AuditEvent
from apps.core.roles import Role

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("two_step_on")]
TWO_STEP = reverse("accounts:two_step")
FINANCE = reverse("ops:finance")


@pytest.fixture
def two_step_on():
    with override_settings(STAFF_TWO_STEP_REQUIRED=True):
        yield


@pytest.fixture
def staff(make_staff):
    return make_staff(Role.FINANCE)


def code_for(device: TOTPDevice) -> str:
    return str(totp(device.bin_key, step=device.step, t0=device.t0, digits=device.digits)).zfill(
        device.digits
    )


def _enrol(client, staff) -> TOTPDevice:
    client.force_login(staff)
    client.get(TWO_STEP)
    device = TOTPDevice.objects.get(user=staff)
    client.post(TWO_STEP, {"code": code_for(device), "next": FINANCE})
    device.refresh_from_db()
    return device


def test_staff_without_two_step_cannot_reach_staff_pages(client, staff):
    client.force_login(staff)
    response = client.get(FINANCE)
    assert response.status_code == 302
    assert response.url.startswith(TWO_STEP)
    admin = client.get(reverse("admin:index"))
    assert admin.url.startswith(TWO_STEP)


def test_blocked_for_posts_too(client, staff):
    client.force_login(staff)
    response = client.post(reverse("ops:record_payment"), {})
    assert response.status_code == 302
    assert response.url.startswith(TWO_STEP)


def test_first_visit_shows_setup_qr_code_and_key(client, staff):
    client.force_login(staff)
    page = client.get(TWO_STEP)
    assert page.status_code == 200
    assert b"data:image/svg+xml;base64," in page.content
    assert b"Set up two-step sign-in" in page.content
    assert page["Cache-Control"] == "no-store"
    device = TOTPDevice.objects.get(user=staff)
    assert not device.confirmed
    client.get(TWO_STEP)  # reloading keeps the same pending device and QR code
    assert TOTPDevice.objects.filter(user=staff).count() == 1


def test_confirming_a_code_turns_it_on_and_opens_staff_pages(client, staff):
    client.force_login(staff)
    client.get(TWO_STEP)
    device = TOTPDevice.objects.get(user=staff)
    response = client.post(TWO_STEP, {"code": code_for(device), "next": FINANCE})
    assert response.status_code == 302
    assert response.url == FINANCE
    device.refresh_from_db()
    assert device.confirmed
    assert client.get(FINANCE).status_code == 200
    assert AuditEvent.objects.filter(action="two_step.enrolled").exists()


def test_wrong_code_is_refused_and_audited(client, staff):
    client.force_login(staff)
    client.get(TWO_STEP)
    response = client.post(TWO_STEP, {"code": "000000"})
    assert b"isn&#x27;t right" in response.content
    assert not TOTPDevice.objects.get(user=staff).confirmed
    assert client.get(FINANCE).status_code == 302
    assert AuditEvent.objects.filter(action="two_step.failed").exists()


def test_next_sign_in_asks_for_a_code_without_showing_the_qr(client, staff):
    _enrol(client, staff)
    client.logout()
    client.force_login(staff)
    page = client.get(TWO_STEP)
    assert b"Enter your sign-in code" in page.content
    assert b"data:image/svg+xml" not in page.content
    assert client.get(FINANCE).status_code == 302


def test_tries_are_limited(client, staff):
    client.force_login(staff)
    for _ in range(settings.STAFF_TWO_STEP_TRIES_PER_15_MIN):
        client.post(TWO_STEP, {"code": "000000"})
    device = TOTPDevice.objects.get(user=staff)
    response = client.post(TWO_STEP, {"code": code_for(device)})  # right code, too late
    assert b"Too many tries" in response.content
    assert not TOTPDevice.objects.get(user=staff).confirmed


def test_external_next_is_ignored(client, staff):
    client.force_login(staff)
    client.get(TWO_STEP)
    device = TOTPDevice.objects.get(user=staff)
    response = client.post(TWO_STEP, {"code": code_for(device), "next": "https://evil.example/"})
    assert response.url == "/"


def test_customers_are_not_affected(client, customer):
    client.force_login(customer)
    assert client.get(reverse("listings:saved")).status_code == 200
    assert client.get(TWO_STEP).status_code == 302  # not for customers


def test_sign_out_and_health_check_stay_reachable(client, staff):
    client.force_login(staff)
    assert client.get("/healthz/").status_code == 200
    assert client.post(reverse("accounts:logout")).status_code == 302


def test_password_sign_in_leads_to_the_code_step(client, staff):
    response = client.post(
        reverse("admin:login"),
        {"username": staff.phone, "password": "a-long-staff-password"},
        follow=True,
    )
    assert response.redirect_chain[-1][0].startswith(TWO_STEP)


def test_reset_command_removes_the_authenticator(client, staff, capsys):
    _enrol(client, staff)
    call_command("reset_staff_two_step", staff.phone)
    assert not TOTPDevice.objects.filter(user=staff).exists()
    assert "Removed 1" in capsys.readouterr().out
    assert AuditEvent.objects.filter(action="two_step.reset").exists()


def test_reset_command_unknown_phone(staff):
    from django.core.management.base import CommandError

    with pytest.raises(CommandError):
        call_command("reset_staff_two_step", "+256700000001")
