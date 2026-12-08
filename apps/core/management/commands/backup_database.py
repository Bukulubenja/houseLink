"""Take a database backup now (the worker also does it nightly at 02:30 Kampala time):
railway ssh --service worker -- python manage.py backup_database
"""

from django.core.management.base import BaseCommand, CommandError

from apps.core import backups


class Command(BaseCommand):
    help = "Back up the database to the private backup bucket now."

    def handle(self, *args: object, **options: object) -> None:
        try:
            result = backups.run_backup()
        except backups.BackupError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(
            f"Uploaded {result.key} ({result.size_bytes:,} bytes); removed {result.pruned} old."
        )
