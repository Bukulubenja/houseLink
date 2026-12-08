from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth.decorators import login_required
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_http_methods, require_POST

from apps.bookings.models import Appointment
from apps.chat.models import Conversation
from apps.core import ratelimit
from apps.core.net import get_client_ip
from apps.core.phone import mask_phone
from apps.listings.models import SavedProperty

from . import services
from .forms import CodeForm, PhoneForm, ProfileForm
from .models import User

SESSION_PHONE = "signin_phone"
SESSION_NEXT = "signin_next"


def _safe_next(request: HttpRequest, candidate: str | None) -> str:
    if candidate and url_has_allowed_host_and_scheme(
        candidate, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return candidate
    return ""


@require_http_methods(["GET", "POST"])
def phone_step(request: HttpRequest) -> HttpResponse:
    if request.user.is_authenticated:
        return redirect(settings.LOGIN_REDIRECT_URL)

    form = PhoneForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        phone = form.cleaned_data["phone"]
        try:
            services.request_login_code(phone, client_ip=get_client_ip(request))
        except services.SignInError as exc:
            form.add_error(None, str(exc))
        else:
            request.session[SESSION_PHONE] = phone
            request.session[SESSION_NEXT] = _safe_next(request, request.GET.get("next"))
            return redirect("accounts:code")

    return render(request, "accounts/phone_step.html", {"form": form})


@require_http_methods(["GET", "POST"])
def code_step(request: HttpRequest) -> HttpResponse:
    phone = request.session.get(SESSION_PHONE)
    if not phone:
        return redirect("accounts:login")

    form = CodeForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            if not ratelimit.allow(
                f"otp-check-ip:{get_client_ip(request)}",
                settings.OTP_CHECKS_PER_IP_PER_HOUR,
                60 * 60,
            ):
                raise services.SignInError(services.TOO_MANY_CHECKS_MESSAGE)
            user = services.complete_login(phone, form.cleaned_data["code"])
        except services.SignInError as exc:
            form.add_error("code", str(exc))
        else:
            next_url = request.session.pop(SESSION_NEXT, "") or settings.LOGIN_REDIRECT_URL
            request.session.pop(SESSION_PHONE, None)
            # login() rotates the session key, preventing session fixation.
            login(request, user, backend="django.contrib.auth.backends.ModelBackend")
            return redirect(next_url)

    return render(
        request, "accounts/code_step.html", {"form": form, "masked_phone": mask_phone(phone)}
    )


@require_POST
def logout_view(request: HttpRequest) -> HttpResponse:
    logout(request)
    return redirect(settings.LOGOUT_REDIRECT_URL)


@login_required
@require_http_methods(["GET", "POST"])
def profile(request: HttpRequest) -> HttpResponse:
    user = request.user
    form = ProfileForm(request.POST or None, initial={"full_name": user.full_name})
    if request.method == "POST" and form.is_valid():
        User.objects.filter(pk=user.pk).update(full_name=form.cleaned_data["full_name"])
        messages.success(request, "Name saved.")
        return redirect("accounts:profile")
    return render(
        request,
        "accounts/profile.html",
        {
            "form": form,
            "masked_phone": mask_phone(user.phone),
            "initials": "".join(part[0] for part in (user.full_name or "?").split()[:2]).upper(),
            "counts": {
                "saved": SavedProperty.objects.filter(user=user).count(),
                "enquiries": Conversation.objects.filter(customer=user).count(),
                "viewings": Appointment.objects.filter(customer=user).count(),
            },
        },
    )
