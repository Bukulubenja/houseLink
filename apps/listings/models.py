"""Staff-sourced rental listings.

Lifecycle: DRAFT -> (verifier inspects) AWAITING_APPROVAL -> (a different person approves)
PUBLISHED -> PAUSED / RENTED / EXPIRED. An expired listing needs a fresh inspection.
"""

import builtins
import math
import secrets
import uuid
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.templatetags.static import static
from django.utils import timezone

from apps.core.models import PublicModel
from apps.core.storage import private_storage


class PropertyContact(PublicModel):
    """The owner, caretaker or agent who authorised House Link to advertise a property."""

    class Relationship(models.TextChoices):
        OWNER = "owner", "Owner"
        CARETAKER = "caretaker", "Caretaker (authorised by the owner)"
        AGENT = "agent", "Agent (authorised by the owner)"

    name = models.CharField(max_length=150)
    phone = models.CharField(max_length=16, help_text="E.164")
    relationship = models.CharField(max_length=16, choices=Relationship.choices)
    landlord_profile = models.ForeignKey(
        "landlords.LandlordProfile",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="property_contacts",
        help_text="Set when the owner has also passed the ID check.",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )

    def __str__(self) -> str:
        return f"{self.name} ({self.get_relationship_display()})"


def authority_upload_to(instance: "Property", filename: str) -> str:
    return f"authority/{instance.pk}/{uuid.uuid4().hex}.jpg"


def photo_upload_to(instance: "PropertyPhoto", filename: str) -> str:
    return f"listings/{instance.property_id}/{uuid.uuid4().hex}.jpg"


# Amenities staff can tick when listing a home; shown as "Key features".
AMENITIES = {
    "parking": "Parking",
    "security": "Security guard",
    "fenced": "Fenced compound",
    "water_tank": "Water tank",
    "backup_power": "Backup power",
    "solar": "Solar",
    "wifi": "Wi-Fi ready",
    "tiled": "Tiled floors",
    "garden": "Garden",
    "balcony": "Balcony",
    "pool": "Swimming pool",
    "staff_quarters": "Staff quarters",
}

# How far the public map circle may sit from the real spot, and how big it is drawn.
APPROX_JITTER_METRES = 200
APPROX_RADIUS_METRES = 350


def approximate(lat: Decimal, lng: Decimal) -> tuple[Decimal, Decimal]:
    """A random point within APPROX_JITTER_METRES of (lat, lng), rounded to ~100 m, so the
    public map never reveals the exact house. Kampala is near the equator, so one degree
    is about 111 km in both directions."""
    rng = secrets.SystemRandom()
    distance = APPROX_JITTER_METRES * math.sqrt(rng.random())
    angle = rng.uniform(0, 2 * math.pi)
    dlat = distance * math.cos(angle) / 111_000
    dlng = distance * math.sin(angle) / 111_000
    step = Decimal("0.001")
    return (
        (lat + Decimal(str(dlat))).quantize(step),
        (lng + Decimal(str(dlng))).quantize(step),
    )


def samples_active() -> bool:
    """Sample listings are a fallback: shown only while switched on AND no real home is live,
    so the first inspected home replaces them everywhere without anyone flipping a switch."""
    return settings.SHOW_SAMPLE_LISTINGS and not Property.objects.bookable().exists()


class PropertyQuerySet(models.QuerySet):
    def _live(self) -> "PropertyQuerySet":
        return self.filter(status=Property.Status.PUBLISHED, recheck_due_at__gt=timezone.now())

    def bookable(self) -> "PropertyQuerySet":
        """Real, published and inside its recheck window: the only homes customers can book."""
        return self._live().filter(is_sample=False)

    def shown(self) -> "PropertyQuerySet":
        """What public pages list: bookable homes, or sample listings while there are none."""
        live = self._live()
        return live if samples_active() else live.filter(is_sample=False)


class Property(PublicModel):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        AWAITING_APPROVAL = "awaiting_approval", "Verified, awaiting approval"
        PUBLISHED = "published", "Published"
        PAUSED = "paused", "Paused"
        RENTED = "rented", "Rented"
        EXPIRED = "expired", "Expired (needs re-inspection)"

    class Kind(models.TextChoices):
        SINGLE_ROOM = "single_room", "Single room"
        DOUBLE_ROOM = "double_room", "Double room"
        APARTMENT = "apartment", "Apartment"
        HOUSE = "house", "House"
        BEDSITTER = "bedsitter", "Bedsitter"

    title = models.CharField(max_length=120)
    area = models.CharField(max_length=40, db_index=True, help_text="One of SERVICE_AREAS")
    location_hint = models.CharField(
        max_length=160, help_text="Public, approximate: e.g. 'off Ntinda-Kisaasi Rd, near…'"
    )
    directions = models.TextField(help_text="Private. Only the assigned broker sees this.")
    kind = models.CharField(max_length=16, choices=Kind.choices)
    rent_ugx = models.PositiveIntegerField(help_text="Monthly rent in UGX")
    bedrooms = models.PositiveSmallIntegerField(default=1)
    bathrooms = models.PositiveSmallIntegerField(default=1)
    furnished = models.BooleanField(default=False)
    description = models.TextField(blank=True)
    features = models.JSONField(default=list, blank=True, help_text="Keys of AMENITIES")
    latitude = models.DecimalField(
        max_digits=9, decimal_places=6, null=True, blank=True, help_text="Private: exact spot"
    )
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    approx_latitude = models.DecimalField(
        max_digits=8,
        decimal_places=3,
        null=True,
        blank=True,
        editable=False,
        help_text="Public: a nearby point for the map circle, never the exact house",
    )
    approx_longitude = models.DecimalField(
        max_digits=8, decimal_places=3, null=True, blank=True, editable=False
    )
    is_sample = models.BooleanField(
        default=False,
        editable=False,
        help_text="Showcase listing with stock photos. Never bookable; shown only when "
        "SHOW_SAMPLE_LISTINGS is on.",
    )

    contact = models.ForeignKey(
        PropertyContact, on_delete=models.PROTECT, related_name="properties"
    )
    authority_document = models.FileField(
        storage=private_storage,
        upload_to=authority_upload_to,
        blank=True,
        help_text="Photo of the written permission to advertise (private).",
    )
    authority_sha256 = models.CharField(max_length=64, blank=True)

    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.DRAFT, db_index=True
    )
    sourced_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="sourced_properties"
    )
    published_at = models.DateTimeField(null=True, blank=True)
    last_verified_at = models.DateTimeField(null=True, blank=True)
    recheck_due_at = models.DateTimeField(null=True, blank=True, db_index=True)

    objects = PropertyQuerySet.as_manager()

    class Meta:
        verbose_name_plural = "properties"
        ordering = ["-published_at", "-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(rent_ugx__gt=0), name="property_rent_positive"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.title} · {self.area}"

    @property
    def is_bookable(self) -> bool:
        return (
            not self.is_sample
            and self.status == self.Status.PUBLISHED
            and self.recheck_due_at is not None
            and self.recheck_due_at > timezone.now()
        )

    def refresh_approx_location(self) -> None:
        if self.latitude is None or self.longitude is None:
            self.approx_latitude = self.approx_longitude = None
        else:
            self.approx_latitude, self.approx_longitude = approximate(self.latitude, self.longitude)

    @property
    def feature_labels(self) -> list[str]:
        return [AMENITIES[key] for key in self.features if key in AMENITIES]

    @property
    def is_shown(self) -> bool:
        if self.is_sample:
            return (
                samples_active()
                and self.status == self.Status.PUBLISHED
                and self.recheck_due_at is not None
                and self.recheck_due_at > timezone.now()
            )
        return self.is_bookable

    @property
    def latest_approved_verification(self) -> "Verification | None":
        return (
            self.verifications.filter(decision=Verification.Decision.APPROVED)
            .order_by("-checked_at")
            .first()
        )


class PropertyPhoto(PublicModel):
    property = models.ForeignKey(Property, on_delete=models.CASCADE, related_name="photos")
    image = models.ImageField(upload_to=photo_upload_to, blank=True)
    static_path = models.CharField(
        max_length=120, blank=True, help_text="Sample listings only: a file under static/."
    )
    caption = models.CharField(max_length=120, blank=True)
    position = models.PositiveSmallIntegerField(default=0)
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        ordering = ["position", "created_at"]

    @builtins.property  # the `property` field above shadows the builtin in this class body
    def url(self) -> str:
        return static(self.static_path) if self.static_path else self.image.url


# What the verifier must confirm on site. Shown to customers as "what we checked".
CHECKLIST = {
    "authority": "Permission to advertise confirmed with the owner or their representative",
    "location": "Location matches the listing",
    "rent": "Rent and charges confirmed",
    "availability": "Available to rent now",
    "condition": "Condition matches the description",
    "photos": "Photos are of this property and current",
}


class Verification(PublicModel):
    """One inspection. Approval must come from someone other than the sourcer and verifier."""

    class Decision(models.TextChoices):
        PENDING = "pending", "Awaiting approval"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Sent back"

    property = models.ForeignKey(Property, on_delete=models.PROTECT, related_name="verifications")
    verified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="verifications_done"
    )
    checked_at = models.DateTimeField(help_text="When the inspection happened")
    checklist = models.JSONField(help_text="CHECKLIST key -> true")
    notes = models.TextField(blank=True)
    decision = models.CharField(
        max_length=16, choices=Decision.choices, default=Decision.PENDING, db_index=True
    )
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="verifications_decided",
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.TextField(blank=True)

    class Meta:
        ordering = ["-checked_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["property"],
                condition=models.Q(decision="pending"),
                name="one_pending_verification_per_property",
            ),
        ]

    def __str__(self) -> str:
        return f"Inspection of {self.property} on {self.checked_at:%d %b %Y}"

    @builtins.property
    def checked_items(self) -> list[str]:
        return [label for key, label in CHECKLIST.items() if self.checklist.get(key)]


class SavedProperty(PublicModel):
    """A customer's shortlist. Saving needs no staff action and reveals nothing private."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="saved_properties"
    )
    property = models.ForeignKey(Property, on_delete=models.CASCADE, related_name="saved_by")

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["user", "property"], name="unique_saved_property")
        ]

    def __str__(self) -> str:
        return f"{self.user} saved {self.property}"
