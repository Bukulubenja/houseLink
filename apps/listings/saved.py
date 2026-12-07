"""Saved properties (a customer's shortlist)."""

from django.db import IntegrityError, transaction
from django.db.models import Prefetch, QuerySet

from apps.accounts.models import User

from .models import Property, PropertyPhoto, SavedProperty

MAX_SAVED = 100  # a shortlist, not an archive; stops unbounded growth per account


class SaveLimitReached(Exception):
    pass


def saved_ids(user: User) -> set:
    """IDs of the properties `user` has saved (empty for anonymous users)."""
    if not user.is_authenticated:
        return set()
    return set(SavedProperty.objects.filter(user=user).values_list("property_id", flat=True))


def toggle(*, user: User, prop: Property) -> bool:
    """Save `prop` for `user`, or unsave it if already saved. Returns True when now saved.
    Only bookable listings can be newly saved; unsaving always works."""
    existing = SavedProperty.objects.filter(user=user, property=prop)
    if existing.exists():
        existing.delete()
        return False
    if not prop.is_bookable:
        raise Property.DoesNotExist
    if SavedProperty.objects.filter(user=user).count() >= MAX_SAVED:
        raise SaveLimitReached
    try:
        with transaction.atomic():
            SavedProperty.objects.create(user=user, property=prop)
    except IntegrityError:
        pass  # a double click saved it already
    return True


def saved_for(user: User) -> QuerySet[SavedProperty]:
    photos = Prefetch("property__photos", queryset=PropertyPhoto.objects.order_by("position"))
    return (
        SavedProperty.objects.filter(user=user).select_related("property").prefetch_related(photos)
    )
