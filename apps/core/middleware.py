"""Request guards that must run before Django parses a body or a login form."""

from collections.abc import Callable

from django.conf import settings
from django.contrib.auth.views import redirect_to_login
from django.http import HttpRequest, HttpResponse, HttpResponsePermanentRedirect
from django.urls import reverse

from . import ratelimit
from .net import get_client_ip

ONE_HOUR = 60 * 60
PERMISSIONS_POLICY = "camera=(self), microphone=(), geolocation=(), payment=(), usb=()"


class RequestGuardMiddleware:
    """Placed first in MIDDLEWARE:

    - refuses bodies over MAX_REQUEST_BODY_BYTES before CSRF middleware reads them (file
      parts would otherwise be spooled to disk first);
    - throttles password attempts on the staff (admin) login per IP and per username;
    - sets Permissions-Policy on every response.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response
        self.admin_login_path = f"/{settings.ADMIN_URL}login/"

    def __call__(self, request: HttpRequest) -> HttpResponse:
        response = self._refuse(request) or self.get_response(request)
        response.headers.setdefault("Permissions-Policy", PERMISSIONS_POLICY)
        return response

    def _refuse(self, request: HttpRequest) -> HttpResponse | None:
        if request.method not in {"POST", "PUT", "PATCH"}:
            return None
        try:
            length = int(request.META.get("CONTENT_LENGTH") or 0)
        except ValueError:
            return HttpResponse("Bad request.", status=400, content_type="text/plain")
        if length > settings.MAX_REQUEST_BODY_BYTES:
            return HttpResponse("Request too large.", status=413, content_type="text/plain")
        if request.path == self.admin_login_path and not self._admin_login_allowed(request):
            return HttpResponse(
                "Too many sign-in attempts. Try again later.",
                status=429,
                content_type="text/plain",
            )
        return None

    def _admin_login_allowed(self, request: HttpRequest) -> bool:
        # Reading POST here is safe: the body size was checked above.
        username = (request.POST.get("username") or "").strip().lower()[:64]
        by_ip = ratelimit.allow(
            f"admin-login-ip:{get_client_ip(request)}",
            settings.ADMIN_LOGIN_PER_IP_PER_HOUR,
            ONE_HOUR,
        )
        by_user = ratelimit.allow(
            f"admin-login-user:{username}", settings.ADMIN_LOGIN_PER_USER_PER_HOUR, ONE_HOUR
        )
        return by_ip and by_user


class StaffTwoStepMiddleware:
    """After OTPMiddleware: a staff user who signed in with a password but hasn't confirmed
    an authenticator code this session reaches nothing except the two-step page, sign-out
    and static files. Covers the admin, ops, finance and ID-document pages in one place."""

    ALWAYS_ALLOWED = ("/static/", "/healthz/")

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        if self._must_confirm(request):
            return redirect_to_login(request.get_full_path(), reverse("accounts:two_step"), "next")
        return self.get_response(request)

    def _must_confirm(self, request: HttpRequest) -> bool:
        user = getattr(request, "user", None)
        if not (settings.STAFF_TWO_STEP_REQUIRED and user and user.is_authenticated):
            return False
        if not user.is_staff or user.is_verified():
            return False
        allowed = (
            reverse("accounts:two_step"),
            reverse("accounts:logout"),
            reverse("admin:logout"),
            *self.ALWAYS_ALLOWED,
        )
        return not request.path.startswith(allowed)


class NoIndexPrivateMiddleware:
    """Tell search engines not to index signed-in, staff and payment pages, even if they
    find a link to one. The admin is covered too, without naming its path anywhere."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        from apps.core.seo import PRIVATE_PREFIXES

        response = self.get_response(request)
        if request.path.startswith((*PRIVATE_PREFIXES, f"/{settings.ADMIN_URL}")):
            response["X-Robots-Tag"] = "noindex, nofollow"
        return response


class CanonicalHostMiddleware:
    """Send visitors on any other allowed address (www, the platform's own address) to
    CANONICAL_HOST, keeping the path. Provider webhooks and the health check are served
    wherever they arrive: a redirect would make a payment notification fail."""

    EXEMPT_PREFIXES = ("/payments/webhook/", "/healthz/")

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        canonical = settings.CANONICAL_HOST
        if (
            canonical
            and request.get_host().lower() != canonical
            and not request.path.startswith(self.EXEMPT_PREFIXES)
        ):
            return HttpResponsePermanentRedirect(f"https://{canonical}{request.get_full_path()}")
        return self.get_response(request)
