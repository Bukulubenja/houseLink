"""Remove a staff member's authenticator so they set it up again at the next sign-in.

Use when a phone is lost and no other super admin can reset it in the admin:
    railway ssh --service web -- python manage.py reset_staff_two_step +2567XXXXXXXX
"""

from django.core.management.base import BaseCommand, CommandError

from apps.accounts.models import User
from apps.accounts.two_step import reset


class Command(BaseCommand):
    help = "Reset a staff member's two-step sign-in (authenticator app)."

    def add_arguments(self, parser) -> None:
        parser.add_argument("phone", help="The account's phone number, e.g. +256772123456")

    def handle(self, *args: object, phone: str, **options: object) -> None:
        user = User.objects.filter(phone=phone).first()
        if user is None:
            raise CommandError("No account with that phone number.")
        deleted = reset(user=user, actor=None)
        self.stdout.write(f"Removed {deleted} authenticator(s). They set it up again at sign-in.")
