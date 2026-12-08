"""Staff two-step sign-in with an authenticator app (TOTP, RFC 6238), via django-otp.

The first time, a staff member scans a QR code and confirms one code; after that each
sign-in needs a current code. A lost phone is reset by a superuser in the admin
(OTP devices) or with `manage.py reset_staff_two_step <phone>`.
"""

import base64
from io import BytesIO

import qrcode
import qrcode.image.svg
from django.conf import settings
from django_otp import login as otp_login
from django_otp.plugins.otp_totp.models import TOTPDevice

from apps.accounts.models import User
from apps.audit.services import record
from apps.core import ratelimit

DEVICE_NAME = "Authenticator app"
FIFTEEN_MINUTES = 15 * 60


class TwoStepError(Exception):
    pass


def confirmed_device(user: User) -> TOTPDevice | None:
    return TOTPDevice.objects.filter(user=user, confirmed=True).first()


def pending_device(user: User) -> TOTPDevice:
    """The device being set up: reused until confirmed, so reloading the page keeps the
    same QR code."""
    device = TOTPDevice.objects.filter(user=user, confirmed=False).first()
    return device or TOTPDevice.objects.create(user=user, name=DEVICE_NAME, confirmed=False)


def secret_for_display(device: TOTPDevice) -> str:
    raw = base64.b32encode(device.bin_key).decode().rstrip("=")
    return " ".join(raw[i : i + 4] for i in range(0, len(raw), 4))


def qr_data_uri(device: TOTPDevice) -> str:
    """The otpauth:// URL as an SVG QR code in a data: URI (the CSP allows data: images)."""
    image = qrcode.make(device.config_url, image_factory=qrcode.image.svg.SvgPathImage)
    buffer = BytesIO()
    image.save(buffer)
    return "data:image/svg+xml;base64," + base64.b64encode(buffer.getvalue()).decode()


def verify(request: object, user: User, token: str) -> None:
    """Check `token` against the user's confirmed device, or confirm the pending one.
    Marks the session verified on success; raises TwoStepError otherwise."""
    if not ratelimit.allow(
        f"two-step:{user.pk}", settings.STAFF_TWO_STEP_TRIES_PER_15_MIN, FIFTEEN_MINUTES
    ):
        raise TwoStepError("Too many tries. Wait 15 minutes and try again.")
    token = "".join(token.split())
    device = confirmed_device(user)
    setting_up = device is None
    if setting_up:
        device = pending_device(user)
    if not token.isdigit() or not device.verify_token(token):
        record(actor=user, action="two_step.failed", target=user)
        raise TwoStepError("That code isn't right. Check the time on your phone and try again.")
    if setting_up:
        device.confirmed = True
        device.save(update_fields=["confirmed"])
        record(actor=user, action="two_step.enrolled", target=user)
    otp_login(request, device)
    record(actor=user, action="two_step.verified", target=user)


def reset(*, user: User, actor: User | None) -> int:
    deleted, _ = TOTPDevice.objects.filter(user=user).delete()
    record(actor=actor, action="two_step.reset", target=user, evidence={"devices": deleted})
    return deleted
