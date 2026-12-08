"""Yo! Payments provider, against fake Yo! replies and a locally generated signing key."""

import base64
from datetime import timedelta
from urllib.parse import urlencode

import pytest
import requests
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from defusedxml import ElementTree as SafeET
from django.core.exceptions import ImproperlyConfigured
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from apps.bookings.models import Appointment
from apps.payments import services, yo
from apps.payments.models import Payment, Refund, WebhookEvent
from apps.payments.providers import WebhookError

pytestmark = pytest.mark.django_db
WEBHOOK = reverse("payments:webhook")
YO_REF = "YO-TXN-0001"


# --- fixtures -----------------------------------------------------------------


@pytest.fixture(scope="module")
def signing_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def yo_settings(settings, tmp_path, signing_key):
    pem = signing_key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    cert = tmp_path / "yo.pem"
    cert.write_bytes(pem)
    yo._load_public_key.cache_clear()
    settings.PAYMENT_PROVIDER = "yo"
    settings.YO_API_USERNAME = "test-user"
    settings.YO_API_PASSWORD = "test-pass"
    settings.YO_API_URLS = ["https://yo-1.invalid/task.php", "https://yo-2.invalid/task.php"]
    settings.YO_PUBLIC_CERT = ""
    settings.YO_PUBLIC_CERT_PATH = str(cert)
    settings.YO_NOTIFICATION_URL = "https://example.test/payments/webhook/"
    yield settings
    yo._load_public_key.cache_clear()


class FakeYo:
    """Stands in for requests.post: records each call and replays queued replies."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, bytes]] = []
        self.replies: list[object] = []

    def queue(self, *replies: object) -> None:
        self.replies.extend(replies)

    def __call__(self, url: str, data: bytes, headers: dict, timeout: float) -> object:
        self.calls.append((url, data))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return FakeReply(reply)

    def sent(self, index: int = -1) -> dict[str, str]:
        request = SafeET.fromstring(self.calls[index][1]).find("Request")
        return {child.tag: child.text or "" for child in request}


class FakeReply:
    def __init__(self, fields: dict[str, str]) -> None:
        body = "".join(f"<{k}>{v}</{k}>" for k, v in fields.items())
        self.content = (
            f'<?xml version="1.0" encoding="UTF-8"?><AutoCreate><Response>{body}'
            "</Response></AutoCreate>"
        ).encode()

    def raise_for_status(self) -> None:
        return None


@pytest.fixture
def fake_yo(monkeypatch) -> FakeYo:
    fake = FakeYo()
    monkeypatch.setattr(yo.requests, "post", fake)
    return fake


PENDING_REPLY = {
    "Status": "OK",
    "StatusCode": "1",
    "TransactionStatus": "PENDING",
    "TransactionReference": YO_REF,
}


def succeeded_reply(amount: int) -> dict[str, str]:
    return {
        "Status": "OK",
        "StatusCode": "0",
        "TransactionStatus": "SUCCEEDED",
        "TransactionReference": YO_REF,
        "MNOTransactionReferenceId": "330192910,,,PROMO OFFER",
        "Amount": str(amount),
        "CurrencyCode": "UGX-MTNMM",
    }


def sign(key: rsa.RSAPrivateKey, message: str) -> str:
    signature = key.sign(message.encode(), padding.PKCS1v15(), hashes.SHA1())  # noqa: S303
    return base64.b64encode(signature).decode()


def ipn_body(
    key: rsa.RSAPrivateKey, *, external_ref: str, amount: int, tamper: dict | None = None
) -> bytes:
    """A correctly signed IPN; `tamper` then changes fields after signing."""
    form = {
        "date_time": "2026-12-04 10:00:00",
        "amount": str(amount),
        "narrative": "Viewing fee",
        "network_ref": "330192910",
        "external_ref": external_ref,
        "msisdn": "256772000001",
        "payer_names": "Brian Okello",
        "payer_email": "",
    }
    form["signature"] = sign(key, "".join(form[name] for name in yo.IPN_SIGNED_FIELDS))
    form.update(tamper or {})
    return urlencode(form).encode()


def failure_body(key: rsa.RSAPrivateKey, reference: str) -> bytes:
    init = "2026-12-04 10:00:00"
    return urlencode(
        {
            "failed_transaction_reference": reference,
            "transaction_init_date": init,
            "verification": sign(key, reference + init),
        }
    ).encode()


def post_form(client, body: bytes):
    return client.post(WEBHOOK, data=body, content_type="application/x-www-form-urlencoded")


def start(customer, appointment, phone: str = "") -> Payment:
    services.start_checkout(customer=customer, appointment=appointment, payer_phone=phone)
    return Payment.objects.filter(appointment=appointment).latest("created_at")


# --- starting a payment -------------------------------------------------------


def test_checkout_sends_pull_deposit_and_stores_yo_reference(
    yo_settings, fake_yo, customer, awaiting_payment
):
    fake_yo.queue(PENDING_REPLY)
    payment = start(customer, awaiting_payment)

    sent = fake_yo.sent()
    assert sent["Method"] == "acdepositfunds"
    assert sent["APIUsername"] == "test-user"
    assert sent["NonBlocking"] == "TRUE"
    assert sent["Amount"] == str(awaiting_payment.fee_ugx)
    assert sent["Account"] == customer.phone.lstrip("+")
    assert sent["ExternalReference"] == payment.reference
    assert sent["InstantNotificationUrl"] == yo_settings.YO_NOTIFICATION_URL
    assert payment.provider == "yo"
    assert payment.status == Payment.Status.PENDING
    assert payment.provider_ref == YO_REF


def test_checkout_prompts_another_number_when_given(
    fake_yo, yo_settings, customer, awaiting_payment
):
    fake_yo.queue(PENDING_REPLY)
    start(customer, awaiting_payment, phone="0701 234567")
    assert fake_yo.sent()["Account"] == "256701234567"


def test_checkout_rejects_bad_number_without_calling_yo(
    fake_yo, yo_settings, customer, awaiting_payment
):
    with pytest.raises(services.PaymentError):
        start(customer, awaiting_payment, phone="12")
    assert fake_yo.calls == []
    assert not Payment.objects.exists()


def test_refused_deposit_marks_payment_failed(fake_yo, yo_settings, customer, awaiting_payment):
    fake_yo.queue(
        {
            "Status": "ERROR",
            "StatusCode": "-22",
            "StatusMessage": "Account not registered",
            "TransactionStatus": "FAILED",
        }
    )
    with pytest.raises(services.PaymentError):
        start(customer, awaiting_payment)
    assert Payment.objects.get().status == Payment.Status.FAILED


def test_indeterminate_deposit_stays_pending(fake_yo, yo_settings, customer, awaiting_payment):
    fake_yo.queue(
        {
            "Status": "ERROR",
            "StatusCode": "21",
            "TransactionStatus": "INDETERMINATE",
            "TransactionReference": YO_REF,
        }
    )
    payment = start(customer, awaiting_payment)
    assert payment.status == Payment.Status.PENDING
    assert payment.provider_ref == YO_REF


def test_read_timeout_does_not_prompt_twice(fake_yo, yo_settings, customer, awaiting_payment):
    """After a read timeout the payer may already have the prompt: no second server."""
    fake_yo.queue(requests.ReadTimeout())
    payment = start(customer, awaiting_payment)
    assert len(fake_yo.calls) == 1
    assert payment.status == Payment.Status.PENDING
    assert payment.provider_ref == ""


def test_connect_timeout_fails_over_to_second_server(
    fake_yo, yo_settings, customer, awaiting_payment
):
    fake_yo.queue(requests.ConnectTimeout(), PENDING_REPLY)
    start(customer, awaiting_payment)
    assert [url for url, _ in fake_yo.calls] == yo_settings.YO_API_URLS


def test_second_prompt_inside_cooldown_is_refused(fake_yo, yo_settings, customer, awaiting_payment):
    fake_yo.queue(PENDING_REPLY)
    start(customer, awaiting_payment)
    with pytest.raises(services.PaymentError, match="just sent"):
        start(customer, awaiting_payment)
    assert len(fake_yo.calls) == 1


def test_new_prompt_after_cooldown_is_a_new_payment(
    fake_yo, yo_settings, customer, awaiting_payment
):
    fake_yo.queue(PENDING_REPLY, {**PENDING_REPLY, "TransactionReference": "YO-TXN-0002"})
    first = start(customer, awaiting_payment)
    Payment.objects.filter(pk=first.pk).update(created_at=timezone.now() - timedelta(minutes=5))
    second = start(customer, awaiting_payment)
    assert second.pk != first.pk
    assert second.reference != first.reference


def test_request_xml_escapes_values_and_never_logs_password(
    fake_yo, yo_settings, customer, awaiting_payment, caplog
):
    yo_settings.YO_API_PASSWORD = "p<&>ss"
    fake_yo.queue(requests.ConnectionError())
    start(customer, awaiting_payment)
    assert fake_yo.sent()["APIPassword"] == "p<&>ss"
    assert "p<&>ss" not in caplog.text


# --- notifications ------------------------------------------------------------


def test_signed_ipn_books_the_viewing(
    client, fake_yo, yo_settings, signing_key, customer, awaiting_payment
):
    fake_yo.queue(PENDING_REPLY)
    payment = start(customer, awaiting_payment)

    body = ipn_body(signing_key, external_ref=payment.reference, amount=payment.amount_ugx)
    response = post_form(client, body)

    assert response.status_code == 200
    payment.refresh_from_db()
    awaiting_payment.refresh_from_db()
    assert payment.status == Payment.Status.SUCCEEDED
    assert payment.provider_txn_id == "330192910"
    assert awaiting_payment.status == Appointment.Status.BOOKED


def test_repeated_ipn_is_acknowledged_once(
    client, fake_yo, yo_settings, signing_key, customer, awaiting_payment
):
    fake_yo.queue(PENDING_REPLY)
    payment = start(customer, awaiting_payment)
    body = ipn_body(signing_key, external_ref=payment.reference, amount=payment.amount_ugx)
    post_form(client, body)
    again = post_form(client, body)
    assert again.status_code == 200
    assert again.content == b"duplicate"
    assert WebhookEvent.objects.count() == 1


@pytest.mark.parametrize(
    "tamper",
    [
        {"amount": "1"},
        {"external_ref": "POTHER0000"},
        {"signature": "bm90IGEgc2lnbmF0dXJl"},
        {"signature": "%%%"},
        {"signature": ""},
    ],
)
def test_tampered_or_unsigned_ipn_is_rejected(
    client, fake_yo, yo_settings, signing_key, customer, awaiting_payment, tamper
):
    fake_yo.queue(PENDING_REPLY)
    payment = start(customer, awaiting_payment)
    body = ipn_body(
        signing_key, external_ref=payment.reference, amount=payment.amount_ugx, tamper=tamper
    )
    assert post_form(client, body).status_code == 400
    payment.refresh_from_db()
    assert payment.status == Payment.Status.PENDING


def test_ipn_signed_by_another_key_is_rejected(
    client, fake_yo, yo_settings, customer, awaiting_payment
):
    fake_yo.queue(PENDING_REPLY)
    payment = start(customer, awaiting_payment)
    impostor = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    body = ipn_body(impostor, external_ref=payment.reference, amount=payment.amount_ugx)
    assert post_form(client, body).status_code == 400


def test_ipn_for_wrong_amount_is_held_as_mismatch(
    client, fake_yo, yo_settings, signing_key, customer, awaiting_payment
):
    fake_yo.queue(PENDING_REPLY)
    payment = start(customer, awaiting_payment)
    post_form(client, ipn_body(signing_key, external_ref=payment.reference, amount=1000))
    payment.refresh_from_db()
    awaiting_payment.refresh_from_db()
    assert payment.status == Payment.Status.MISMATCH
    assert awaiting_payment.status == Appointment.Status.AWAITING_PAYMENT


@pytest.mark.parametrize("which", ["ours", "yo"])
def test_signed_failure_notice_fails_the_payment(
    client, fake_yo, yo_settings, signing_key, customer, awaiting_payment, which
):
    fake_yo.queue(PENDING_REPLY)
    payment = start(customer, awaiting_payment)
    reference = payment.reference if which == "ours" else YO_REF
    assert post_form(client, failure_body(signing_key, reference)).status_code == 200
    payment.refresh_from_db()
    assert payment.status == Payment.Status.FAILED


def test_late_ipn_after_failure_still_books(
    client, fake_yo, yo_settings, signing_key, customer, awaiting_payment
):
    """Money that arrives after a failure notice is never lost."""
    fake_yo.queue(PENDING_REPLY)
    payment = start(customer, awaiting_payment)
    post_form(client, failure_body(signing_key, payment.reference))
    post_form(
        client, ipn_body(signing_key, external_ref=payment.reference, amount=payment.amount_ugx)
    )
    payment.refresh_from_db()
    assert payment.status == Payment.Status.SUCCEEDED


def test_paying_two_prompts_refunds_the_second(
    client, fake_yo, yo_settings, signing_key, customer, awaiting_payment
):
    fake_yo.queue(PENDING_REPLY, {**PENDING_REPLY, "TransactionReference": "YO-TXN-0002"})
    first = start(customer, awaiting_payment)
    Payment.objects.filter(pk=first.pk).update(created_at=timezone.now() - timedelta(minutes=5))
    second = start(customer, awaiting_payment)
    for payment, network_ref in ((first, "111"), (second, "222")):
        body = ipn_body_with_ref(signing_key, payment, network_ref)
        assert post_form(client, body).status_code == 200
    assert Refund.objects.get().payment == second


def ipn_body_with_ref(key: rsa.RSAPrivateKey, payment: Payment, network_ref: str) -> bytes:
    form = {
        "date_time": "2026-12-04 10:00:00",
        "amount": str(payment.amount_ugx),
        "narrative": "Viewing fee",
        "network_ref": network_ref,
        "external_ref": payment.reference,
        "msisdn": "256772000001",
    }
    form["signature"] = sign(key, "".join(form[name] for name in yo.IPN_SIGNED_FIELDS))
    return urlencode(form).encode()


def test_unsigned_failure_notice_is_rejected(yo_settings):
    with pytest.raises(WebhookError):
        yo.YoProvider().parse_webhook(
            urlencode({"failed_transaction_reference": "P123"}).encode(), {}
        )


# --- polling ------------------------------------------------------------------


def age(payment: Payment, **delta) -> None:
    Payment.objects.filter(pk=payment.pk).update(created_at=timezone.now() - timedelta(**delta))


def test_poll_books_a_payment_whose_ipn_never_came(
    fake_yo, yo_settings, customer, awaiting_payment
):
    fake_yo.queue(PENDING_REPLY)
    payment = start(customer, awaiting_payment)
    age(payment, minutes=3)
    fake_yo.queue(succeeded_reply(payment.amount_ugx))

    assert services.poll_pending_payments() == {"succeeded": 1}
    sent = fake_yo.sent()
    assert sent["Method"] == "actransactioncheckstatus"
    assert sent["TransactionReference"] == YO_REF
    payment.refresh_from_db()
    awaiting_payment.refresh_from_db()
    assert payment.provider_txn_id == "330192910"
    assert awaiting_payment.status == Appointment.Status.BOOKED


def test_poll_uses_our_reference_when_yo_reference_unknown(
    fake_yo, yo_settings, customer, awaiting_payment
):
    fake_yo.queue(requests.ReadTimeout())
    payment = start(customer, awaiting_payment)
    age(payment, minutes=3)
    fake_yo.queue(PENDING_REPLY)

    assert services.poll_pending_payments() == {"pending": 1}
    assert fake_yo.sent()["PrivateTransactionReference"] == payment.reference
    payment.refresh_from_db()
    assert payment.provider_ref == YO_REF


def test_poll_marks_failed_and_skips_fresh_and_stale(
    fake_yo, yo_settings, customer, awaiting_payment
):
    fake_yo.queue(PENDING_REPLY)
    payment = start(customer, awaiting_payment)
    assert services.poll_pending_payments() == {}  # too fresh: give the IPN a chance

    age(payment, minutes=3)
    fake_yo.queue({"Status": "ERROR", "StatusCode": "-1", "TransactionStatus": "FAILED"})
    assert services.poll_pending_payments() == {"failed": 1}

    Payment.objects.filter(pk=payment.pk).update(status=Payment.Status.PENDING)
    age(payment, hours=49)
    assert services.poll_pending_payments() == {}


def test_poll_survives_yo_being_down(fake_yo, yo_settings, customer, awaiting_payment):
    fake_yo.queue(PENDING_REPLY)
    payment = start(customer, awaiting_payment)
    age(payment, minutes=3)
    fake_yo.queue(requests.ConnectionError(), requests.ConnectionError())  # both servers
    assert services.poll_pending_payments() == {"unavailable": 1}
    payment.refresh_from_db()
    assert payment.status == Payment.Status.PENDING


def test_poll_refuses_foreign_currency(fake_yo, yo_settings, customer, awaiting_payment):
    fake_yo.queue(PENDING_REPLY)
    payment = start(customer, awaiting_payment)
    age(payment, minutes=3)
    fake_yo.queue({**succeeded_reply(payment.amount_ugx), "CurrencyCode": "KES-MPESA"})
    assert services.poll_pending_payments() == {"bad_currency": 1}


def test_poll_is_a_no_op_for_manual_payments(settings):
    settings.PAYMENT_PROVIDER = "manual"
    assert services.poll_pending_payments() == {}


# --- parsing --------------------------------------------------------------------


def test_unreadable_reply_is_unavailable():
    with pytest.raises(yo.YoUnavailable):
        yo.parse_response(b"<html>gateway error</html>")
    with pytest.raises(yo.YoUnavailable):
        yo.parse_response(b"not xml")


def test_amounts_must_be_whole_shillings():
    assert yo.whole_ugx("44000.00") == 44000
    for bad in ("44000.5", "abc", "-1"):
        with pytest.raises(WebhookError):
            yo.whole_ugx(bad)


# --- customer pages ---------------------------------------------------------------


def test_pay_page_shows_number_field_and_waiting_state(
    client, fake_yo, yo_settings, customer, awaiting_payment
):
    client.force_login(customer)
    detail = reverse("bookings:detail", args=[awaiting_payment.pk])
    assert b'name="payer_phone"' in client.get(detail).content

    fake_yo.queue(PENDING_REPLY)
    response = client.post(
        reverse("bookings:pay", args=[awaiting_payment.pk]), {"payer_phone": ""}, follow=True
    )
    assert b"Approve it with your" in response.content
    assert b'http-equiv="refresh"' in response.content


@override_settings(PAYMENT_PROVIDER="manual")
def test_manual_pay_page_has_no_number_field(client, customer, awaiting_payment):
    client.force_login(customer)
    detail = reverse("bookings:detail", args=[awaiting_payment.pk])
    assert b'name="payer_phone"' not in client.get(detail).content


@pytest.mark.parametrize("escaped", [False, True])
def test_public_key_can_come_from_pem_text(
    client, fake_yo, yo_settings, signing_key, customer, awaiting_payment, escaped
):
    """Hosts without files (Railway) pass the PEM in YO_PUBLIC_CERT, possibly with
    literal backslash-n sequences instead of newlines."""
    pem = (
        signing_key.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )
    yo_settings.YO_PUBLIC_CERT = pem.replace("\n", "\\n") if escaped else pem
    yo_settings.YO_PUBLIC_CERT_PATH = "/nonexistent.pem"
    fake_yo.queue(PENDING_REPLY)
    payment = start(customer, awaiting_payment)
    body = ipn_body(signing_key, external_ref=payment.reference, amount=payment.amount_ugx)
    assert post_form(client, body).status_code == 200


def test_missing_public_key_is_a_configuration_error(yo_settings):
    yo_settings.YO_PUBLIC_CERT = ""
    yo_settings.YO_PUBLIC_CERT_PATH = ""
    with pytest.raises(ImproperlyConfigured):
        yo.verify_signature("x", base64.b64encode(b"sig").decode())


def _age(payment: Payment) -> None:
    Payment.objects.filter(pk=payment.pk).update(created_at=timezone.now() - timedelta(minutes=5))


def test_prompts_per_appointment_are_capped_per_day(
    fake_yo, yo_settings, customer, awaiting_payment, settings
):
    settings.YO_PROMPTS_PER_APPOINTMENT_PER_DAY = 2
    fake_yo.queue(PENDING_REPLY, {**PENDING_REPLY, "TransactionReference": "YO-TXN-0002"})
    _age(start(customer, awaiting_payment))
    _age(start(customer, awaiting_payment))
    with pytest.raises(services.PaymentError, match="Too many payment prompts"):
        start(customer, awaiting_payment)
    assert len(fake_yo.calls) == 2  # the third never reached Yo!


def test_prompts_to_one_number_are_capped_per_day(
    fake_yo, yo_settings, customer, awaiting_payment, settings
):
    settings.YO_PROMPTS_PER_NUMBER_PER_DAY = 1
    fake_yo.queue(PENDING_REPLY)
    _age(start(customer, awaiting_payment, phone="0772999111"))
    with pytest.raises(services.PaymentError, match="Too many payment prompts"):
        start(customer, awaiting_payment, phone="+256772999111")  # same number, other format
    assert len(fake_yo.calls) == 1
