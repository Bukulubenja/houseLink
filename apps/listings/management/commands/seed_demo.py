"""Fill a local database with demo listings that use the stock photos in demo_photos/.

Local development only: the photos are not real Crib Link homes, so this refuses to run
unless DEBUG is on. Running it again replaces the previous demo listings."""

from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.core.files import File
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import ProtectedError, QuerySet
from django.utils import timezone

from apps.accounts.models import User
from apps.bookings.models import Appointment, Feedback, ViewingReport
from apps.listings.models import (
    CHECKLIST,
    Property,
    PropertyContact,
    PropertyPhoto,
    Verification,
)
from apps.payments.models import Payment, Refund

PHOTOS = Path(__file__).resolve().parents[2] / "demo_photos"
DEMO_CONTACT = {"name": "Demo owner", "phone": "+256700000002"}
DEMO_STAFF_PHONE = "+256700000099"
DESCRIPTION = (
    "{blurb}\n\nDemo listing for local development. Photos from Unsplash (see "
    "demo_photos/CREDITS.md); this is not a real home."
)

LISTINGS = [
    (
        "Modern two-storey family house",
        "Naguru",
        "house",
        3_500_000,
        4,
        3,
        False,
        ["house-1", "living-1", "kitchen-1", "bedroom-1"],
        "Bright, open-plan house with a garden, parking for two cars and a quiet street.",
    ),
    (
        "Three-bedroom house with garage",
        "Ntinda",
        "house",
        2_400_000,
        3,
        2,
        False,
        ["house-2", "living-2", "kitchen-2", "bedroom-2"],
        "Clean, well-kept house with a private garage and secure compound.",
    ),
    (
        "Two-bedroom apartment with balcony",
        "Kiwatule",
        "apartment",
        1_200_000,
        2,
        2,
        True,
        ["apartment-1", "living-2", "bedroom-1"],
        "Furnished apartment on the third floor with a balcony and backup power.",
    ),
    (
        "Spacious villa with pool",
        "Naguru",
        "house",
        6_000_000,
        5,
        4,
        True,
        ["house-4", "living-1", "kitchen-2", "bedroom-2"],
        "Large furnished home with a pool, outdoor lounge and staff quarters.",
    ),
    (
        "One-bedroom apartment near the main road",
        "Ntinda",
        "apartment",
        750_000,
        1,
        1,
        False,
        ["apartment-2", "kitchen-1", "bedroom-2"],
        "Compact, tidy apartment close to shops and transport.",
    ),
    (
        "Townhouse in a quiet close",
        "Kigoowa",
        "house",
        1_800_000,
        3,
        2,
        False,
        ["house-3", "living-2", "kitchen-1"],
        "Modern townhouse with a small garden and parking.",
    ),
]


class Command(BaseCommand):
    help = "Create demo listings with stock photos (local development only)."

    def handle(self, *args: object, **options: object) -> None:
        if not settings.DEBUG:
            raise CommandError("seed_demo only runs with DEBUG on: its photos are not real homes.")
        missing = sorted(
            {name for row in LISTINGS for name in row[7]} - {p.stem for p in PHOTOS.glob("*.jpg")}
        )
        if missing:
            raise CommandError(f"Missing demo photos: {', '.join(missing)}")
        try:
            created = self._seed()
        except ProtectedError as exc:
            raise CommandError(
                "Old demo listings are still referenced by other records. Start from an "
                "empty database."
            ) from exc
        self.stdout.write(self.style.SUCCESS(f"Created {created} demo listings."))

    @staticmethod
    def _clear_old_demo(old: QuerySet[Property]) -> None:
        """Remove earlier demo listings and any local test bookings made on them."""
        appointments = Appointment.objects.filter(property__in=old)
        Refund.objects.filter(payment__appointment__in=appointments).delete()
        Payment.objects.filter(appointment__in=appointments).delete()
        Feedback.objects.filter(appointment__in=appointments).delete()
        ViewingReport.objects.filter(appointment__in=appointments).delete()
        appointments.delete()
        Verification.objects.filter(property__in=old).delete()
        old.delete()

    @transaction.atomic
    def _seed(self) -> int:
        staff = User.objects.filter(phone=DEMO_STAFF_PHONE).first() or User.objects.create_user(
            DEMO_STAFF_PHONE, full_name="Demo staff"
        )
        contact, _ = PropertyContact.objects.get_or_create(
            **DEMO_CONTACT,
            defaults={"relationship": PropertyContact.Relationship.OWNER, "created_by": staff},
        )
        self._clear_old_demo(Property.objects.filter(contact=contact))

        now = timezone.now()
        for i, (title, area, kind, rent, beds, baths, furnished, photos, blurb) in enumerate(
            LISTINGS
        ):
            prop = Property.objects.create(
                title=title,
                area=area,
                location_hint=f"Off the main road, {area}",
                directions="Demo listing: no real directions.",
                kind=kind,
                rent_ugx=rent,
                bedrooms=beds,
                bathrooms=baths,
                furnished=furnished,
                description=DESCRIPTION.format(blurb=blurb),
                contact=contact,
                status=Property.Status.PUBLISHED,
                sourced_by=staff,
                published_at=now - timedelta(days=i),
                last_verified_at=now - timedelta(days=i),
                recheck_due_at=now + timedelta(days=30),
            )
            for position, name in enumerate(photos):
                with (PHOTOS / f"{name}.jpg").open("rb") as fh:
                    PropertyPhoto.objects.create(
                        property=prop,
                        image=File(fh, name=f"{name}.jpg"),
                        position=position,
                        added_by=staff,
                    )
            Verification.objects.create(
                property=prop,
                verified_by=staff,
                checked_at=now - timedelta(days=i),
                checklist=dict.fromkeys(CHECKLIST, True),
                decision=Verification.Decision.APPROVED,
                decided_by=staff,
                decided_at=now - timedelta(days=i),
            )
        return len(LISTINGS)
