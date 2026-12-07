"""Create sample listings that use the stock photos in static/demo/.

Samples are labelled on every page, are never bookable or saveable, and only appear when
SHOW_SAMPLE_LISTINGS is on, so this is safe to run on the live site as a showcase.
Running it again replaces the previous samples."""

from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import ProtectedError, QuerySet
from django.utils import timezone

from apps.accounts.models import User
from apps.bookings.models import Appointment, Feedback, ViewingReport
from apps.listings.models import (
    Property,
    PropertyContact,
    PropertyPhoto,
    Verification,
    approximate,
)
from apps.payments.models import Payment, Refund

PHOTOS = Path(__file__).resolve().parents[4] / "static" / "demo"
SAMPLE_LIFETIME = timedelta(days=3650)  # never due for re-inspection; samples aren't inspected
DEMO_CONTACT = {"name": "Demo owner", "phone": "+256700000002"}
DEMO_STAFF_PHONE = "+256700000099"
DESCRIPTION = (
    "{blurb}\n\nSample listing with stock photos from Unsplash. This is not a real home "
    "and can't be booked."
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


# Approximate neighbourhood centres; each sample gets a random point near one.
AREA_CENTRES = {
    "Ntinda": (Decimal("0.3530"), Decimal("32.6160")),
    "Kiwatule": (Decimal("0.3700"), Decimal("32.6270")),
    "Naguru": (Decimal("0.3380"), Decimal("32.6120")),
    "Kigoowa": (Decimal("0.3640"), Decimal("32.6350")),
}
FEATURES = [
    ["parking", "security", "fenced", "water_tank", "backup_power", "garden", "tiled"],
    ["parking", "fenced", "water_tank", "tiled", "garden"],
    ["security", "backup_power", "wifi", "balcony", "tiled"],
    ["parking", "security", "fenced", "pool", "garden", "solar", "staff_quarters"],
    ["water_tank", "tiled", "wifi"],
    ["parking", "fenced", "garden", "water_tank"],
]


class Command(BaseCommand):
    help = "Create labelled, unbookable sample listings with stock photos."

    def handle(self, *args: object, **options: object) -> None:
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
        self.stdout.write(self.style.SUCCESS(f"Created {created} sample listings."))
        if not settings.SHOW_SAMPLE_LISTINGS:
            self.stdout.write("They stay hidden until SHOW_SAMPLE_LISTINGS is on.")

    @staticmethod
    def _clear_old_demo(old: QuerySet[Property]) -> None:
        """Remove earlier samples. Local test bookings on old demo homes go too, but only
        with DEBUG on: on a live site a booking is never deleted by this command."""
        appointments = Appointment.objects.filter(property__in=old)
        if not settings.DEBUG:
            appointments = appointments.none()
        Refund.objects.filter(payment__appointment__in=appointments).delete()
        Payment.objects.filter(appointment__in=appointments).delete()
        Feedback.objects.filter(appointment__in=appointments).delete()
        ViewingReport.objects.filter(appointment__in=appointments).delete()
        appointments.delete()
        Verification.objects.filter(property__in=old).delete()
        old.delete()

    @transaction.atomic
    def _seed(self) -> int:
        staff = (
            User.objects.filter(is_superuser=True).order_by("date_joined").first()
            or User.objects.filter(phone=DEMO_STAFF_PHONE).first()
            or User.objects.create_user(DEMO_STAFF_PHONE, full_name="Demo staff")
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
                is_sample=True,
                sourced_by=staff,
                published_at=now - timedelta(days=i),
                recheck_due_at=now + SAMPLE_LIFETIME,
                features=FEATURES[i % len(FEATURES)],
            )
            if area in AREA_CENTRES:
                prop.approx_latitude, prop.approx_longitude = approximate(*AREA_CENTRES[area])
                prop.save(update_fields=["approx_latitude", "approx_longitude"])
            PropertyPhoto.objects.bulk_create(
                PropertyPhoto(
                    property=prop, static_path=f"demo/{name}.jpg", position=position, added_by=staff
                )
                for position, name in enumerate(photos)
            )
        return len(LISTINGS)
