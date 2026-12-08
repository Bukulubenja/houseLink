from django.conf import settings
from django.contrib.auth.signals import user_logged_in
from django.dispatch import receiver
from django.http import HttpRequest

from apps.accounts.models import User


@receiver(user_logged_in)
def shorten_staff_sessions(
    sender: type, request: HttpRequest, user: User, **kwargs: object
) -> None:
    """Staff can see ID documents and move money: their sessions end after a working day."""
    if user.is_staff and request is not None and hasattr(request, "session"):
        request.session.set_expiry(settings.STAFF_SESSION_SECONDS)
