"""Yo! Payments (Yo! Uganda) mobile-money provider, written against API spec v3.48.

Flow for one payment attempt:
1. `request_deposit` sends `acdepositfunds` (pull method, NonBlocking=TRUE) with our payment
   reference as ExternalReference. The payer gets a prompt on their phone and approves it
   with their PIN. Yo! answers PENDING with its own TransactionReference.
2. Yo! then POSTs to our notification URL: an Instant Payment Notification (IPN) on success,
   or a failure notification. Both are form-encoded and RSA-SHA1 signed with Yo!'s key;
   `parse_webhook` verifies the signature against the public certificate from the Yo! portal.
3. `check_status` (`actransactioncheckstatus`) is the fallback for notifications that never
   arrive; a Celery beat task polls pending payments with it.

Unconfirmed until tested on the sandbox (the spec is ambiguous):
- whether `failed_transaction_reference` carries our ExternalReference or Yo!'s
  TransactionReference: both are matched;
- the failure notification's date field: the table says `transaction_init_date`, the sample
  says `transaction_date`: both are accepted.
"""

import base64
import binascii
import logging
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from urllib.parse import parse_qs
from xml.etree.ElementTree import Element, SubElement, tostring

import requests
from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
from defusedxml import ElementTree as SafeET
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from .providers import Checkout, ProviderEvent, WebhookError

logger = logging.getLogger(__name__)

SANDBOX_URL = "https://sandbox.yo.co.ug/services/yopaymentsdev/task.php"
PRODUCTION_URLS = (
    "https://paymentsapi1.yo.co.ug/ybs/task.php",
    "https://paymentsapi2.yo.co.ug/ybs/task.php",
)
CURRENCY = "UGX"
MNO_INFO_SEPARATOR = ",,,"  # Yo! appends extra MNO text to the reference after this
IPN_SIGNED_FIELDS = ("date_time", "amount", "narrative", "network_ref", "external_ref", "msisdn")

PENDING = "pending"
SUCCEEDED = "succeeded"
FAILED = "failed"


class YoUnavailable(Exception):
    """No usable answer from Yo! (network error, timeout or unreadable reply). For a deposit
    this is ambiguous: the prompt may or may not have been sent, so the payment stays pending
    and the poller asks Yo! about it later."""


@dataclass(frozen=True)
class YoResponse:
    status: str  # "OK" or "ERROR"
    status_code: int
    transaction_status: str  # SUCCEEDED, PENDING, FAILED, INDETERMINATE or ""
    fields: dict[str, str]

    @property
    def transaction_reference(self) -> str:
        return self.fields.get("TransactionReference", "")

    @property
    def error_text(self) -> str:
        return self.fields.get("ErrorMessage") or self.fields.get("StatusMessage", "")


@dataclass(frozen=True)
class DepositResult:
    state: str  # PENDING or FAILED
    provider_ref: str


@dataclass(frozen=True)
class StatusResult:
    state: str  # PENDING, SUCCEEDED or FAILED
    provider_ref: str
    amount_ugx: int | None = None
    currency: str = ""
    provider_txn_id: str = ""


# --- XML transport ------------------------------------------------------------


def build_request(method: str, params: dict[str, str]) -> bytes:
    root = Element("AutoCreate")
    request = SubElement(root, "Request")
    SubElement(request, "APIUsername").text = settings.YO_API_USERNAME
    SubElement(request, "APIPassword").text = settings.YO_API_PASSWORD
    SubElement(request, "Method").text = method
    for name, value in params.items():
        SubElement(request, name).text = value
    return tostring(root, encoding="UTF-8", xml_declaration=True)


def parse_response(body: bytes) -> YoResponse:
    try:
        root = SafeET.fromstring(body)
    except SafeET.ParseError as exc:
        raise YoUnavailable("Unreadable reply from Yo!") from exc
    response = root.find("Response")
    if response is None:
        raise YoUnavailable("Reply from Yo! has no <Response>.")
    fields = {child.tag: (child.text or "").strip() for child in response}
    try:
        status_code = int(fields.get("StatusCode", ""))
    except ValueError as exc:
        raise YoUnavailable("Reply from Yo! has no StatusCode.") from exc
    return YoResponse(
        status=fields.get("Status", ""),
        status_code=status_code,
        transaction_status=fields.get("TransactionStatus", "").upper(),
        fields=fields,
    )


def api_urls() -> tuple[str, ...]:
    return tuple(settings.YO_API_URLS) or (SANDBOX_URL,)


def call(method: str, params: dict[str, str], *, failover: bool) -> YoResponse:
    """POST one request. With `failover`, any network error moves on to the next server.
    Without it (deposits), only a connect timeout does: then nothing was sent, whereas a
    later error may mean the payer was already prompted, and a second server would prompt
    them again."""
    body = build_request(method, params)
    headers = {"Content-Type": "text/xml", "Content-transfer-encoding": "text"}
    last_error: Exception | None = None
    for url in api_urls():
        try:
            reply = requests.post(
                url, data=body, headers=headers, timeout=settings.YO_TIMEOUT_SECONDS
            )
            reply.raise_for_status()
        except requests.ConnectTimeout as exc:
            last_error = exc
            continue
        except requests.RequestException as exc:
            last_error = exc
            if failover:
                continue
            break
        return parse_response(reply.content)
    # Never log the request body: it holds the API password.
    logger.warning("Yo! %s failed: %s", method, type(last_error).__name__)
    raise YoUnavailable(f"Yo! {method} failed.") from last_error


# --- Notification signatures --------------------------------------------------


@lru_cache(maxsize=4)
def _load_public_key(pem: str, path: str) -> RSAPublicKey:
    """Yo!'s key from the PEM text in YO_PUBLIC_CERT (suits hosts without files, like
    Railway; a literal backslash-n is read as a newline) or else from the file at
    YO_PUBLIC_CERT_PATH."""
    if pem:
        data = pem.replace("\\n", "\n").encode()
    elif path:
        data = Path(path).read_bytes()
    else:
        raise ImproperlyConfigured("Set YO_PUBLIC_CERT or YO_PUBLIC_CERT_PATH.")
    try:
        key = x509.load_pem_x509_certificate(data).public_key()
    except ValueError:
        key = serialization.load_pem_public_key(data)
    if not isinstance(key, RSAPublicKey):
        raise ImproperlyConfigured("The Yo! public key must be an RSA key.")
    return key


def verify_signature(message: str, signature_b64: str) -> None:
    """Yo! signs the SHA1 digest of the concatenated fields with RSA (PKCS#1 v1.5)."""
    try:
        signature = base64.b64decode(signature_b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise WebhookError("Signature is not base-64.") from exc
    key = _load_public_key(settings.YO_PUBLIC_CERT, settings.YO_PUBLIC_CERT_PATH)
    try:
        key.verify(signature, message.encode(), padding.PKCS1v15(), hashes.SHA1())  # noqa: S303
    except InvalidSignature as exc:
        raise WebhookError("Bad signature.") from exc


def _form(body: bytes) -> dict[str, str]:
    try:
        parsed = parse_qs(body.decode(), keep_blank_values=True, strict_parsing=True)
    except (UnicodeDecodeError, ValueError) as exc:
        raise WebhookError("Malformed notification body.") from exc
    return {key: values[0] for key, values in parsed.items()}


def whole_ugx(raw: str) -> int:
    try:
        amount = Decimal(raw)
    except InvalidOperation as exc:
        raise WebhookError("Malformed amount.") from exc
    if amount != amount.to_integral_value() or amount < 0:
        raise WebhookError("Amount is not whole shillings.")
    return int(amount)


def mno_reference(raw: str) -> str:
    return raw.split(MNO_INFO_SEPARATOR, 1)[0].strip()


def parse_ipn(form: dict[str, str]) -> ProviderEvent:
    signature = form.get("signature", "")
    if not signature:
        raise WebhookError("Unsigned IPN.")
    verify_signature("".join(form.get(name, "") for name in IPN_SIGNED_FIELDS), signature)
    reference = form.get("external_ref", "").strip()
    network_ref = mno_reference(form.get("network_ref", ""))
    if not reference or not network_ref:
        raise WebhookError("IPN without a reference.")
    return ProviderEvent(
        # Yo!: a repeated network_ref + msisdn is the same payment notified again.
        event_id=f"ipn:{network_ref}:{form.get('msisdn', '')}",
        reference=reference,
        succeeded=True,
        amount_ugx=whole_ugx(form.get("amount", "")),
        currency=CURRENCY,  # an IPN carries no currency; the account is UGX only
        provider_txn_id=network_ref,
    )


def parse_failure(form: dict[str, str]) -> ProviderEvent:
    reference = form.get("failed_transaction_reference", "").strip()
    initiated = form.get("transaction_init_date", form.get("transaction_date", ""))
    signature = form.get("verification", "")
    if not reference or not signature:
        raise WebhookError("Incomplete failure notification.")
    verify_signature(reference + initiated, signature)
    return ProviderEvent(
        event_id=f"failed:{reference}",
        reference=reference,
        succeeded=False,
        amount_ugx=0,
        currency=CURRENCY,
        provider_txn_id="",
    )


# --- Provider -----------------------------------------------------------------


class YoProvider:
    name = "yo"
    has_checkout = True
    prompts_payer = True  # services asks for the payer's number and calls request_deposit

    def instructions(self, reference: str) -> str:
        return (
            "Tap Pay now and we'll send a mobile-money prompt to your phone. "
            "Approve it with your PIN to pay."
        )

    def checkout(self, payment: object) -> Checkout:
        return Checkout(None, self.instructions(payment.reference))

    def request_deposit(self, payment: object, *, msisdn: str, narrative: str) -> DepositResult:
        """Prompt `msisdn` (digits only, e.g. 256772123456) to pay `payment`."""
        params = {
            "NonBlocking": "TRUE",
            "Amount": str(payment.amount_ugx),
            "Account": msisdn,
            "Narrative": narrative,
            "ExternalReference": payment.reference,
            "ProviderReferenceText": f"Viewing fee {payment.reference}",
        }
        if settings.YO_NOTIFICATION_URL:
            params["InstantNotificationUrl"] = settings.YO_NOTIFICATION_URL
            params["FailureNotificationUrl"] = settings.YO_NOTIFICATION_URL
        response = call("acdepositfunds", params, failover=False)
        if response.status == "OK":
            return DepositResult(PENDING, response.transaction_reference)
        if response.transaction_status == "INDETERMINATE":
            # Yo! resolves these within 24 hours; the poller follows up.
            logger.warning("Yo! deposit %s indeterminate", payment.reference)
            return DepositResult(PENDING, response.transaction_reference)
        logger.warning(
            "Yo! refused deposit %s: code %s %s",
            payment.reference,
            response.status_code,
            response.error_text[:200],
        )
        return DepositResult(FAILED, response.transaction_reference)

    def check_status(self, payment: object) -> StatusResult:
        params = (
            {"TransactionReference": payment.provider_ref}
            if payment.provider_ref
            else {"PrivateTransactionReference": payment.reference}
        )
        params["DepositTransactionType"] = "PULL"
        response = call("actransactioncheckstatus", params, failover=True)
        ref = response.transaction_reference or payment.provider_ref
        if response.status == "OK" and response.transaction_status == "SUCCEEDED":
            try:
                amount = whole_ugx(response.fields.get("Amount", ""))
            except WebhookError as exc:
                raise YoUnavailable("Status reply has a malformed amount.") from exc
            txn_id = mno_reference(response.fields.get("MNOTransactionReferenceId", "")) or ref
            return StatusResult(
                SUCCEEDED,
                ref,
                amount_ugx=amount,
                # e.g. UGX-MTNMM, UGX-WTLMM: the part before the dash is the ISO currency.
                currency=response.fields.get("CurrencyCode", "").split("-", 1)[0],
                provider_txn_id=txn_id,
            )
        if response.transaction_status == "FAILED":
            return StatusResult(FAILED, ref)
        # PENDING, INDETERMINATE, or an error such as "not found yet": ask again later.
        return StatusResult(PENDING, ref)

    def parse_webhook(self, body: bytes, meta: dict) -> ProviderEvent:
        form = _form(body)
        if "failed_transaction_reference" in form:
            return parse_failure(form)
        return parse_ipn(form)
