"""Customer <-> House Link support messages. Customers never message brokers or owners
directly: contacts stay private until a viewing is paid (see bookings)."""

from django.conf import settings
from django.db import models

from apps.core.models import PublicModel

MAX_MESSAGE_LENGTH = 2000


class Conversation(PublicModel):
    class Status(models.TextChoices):
        OPEN = "open", "Open"
        CLOSED = "closed", "Closed"

    customer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="conversations"
    )
    property = models.ForeignKey(
        "listings.Property",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="conversations",
    )
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.OPEN)
    last_message_at = models.DateTimeField(db_index=True)
    customer_read_at = models.DateTimeField(null=True, blank=True)
    staff_read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-last_message_at"]

    def __str__(self) -> str:
        about = f" about {self.property.title}" if self.property_id else ""
        return f"{self.customer}{about}"


class Message(PublicModel):
    conversation = models.ForeignKey(
        Conversation, on_delete=models.CASCADE, related_name="messages"
    )
    sender = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    from_staff = models.BooleanField(default=False)
    body = models.TextField(max_length=MAX_MESSAGE_LENGTH)

    class Meta:
        ordering = ["created_at"]

    def __str__(self) -> str:
        return f"{'Staff' if self.from_staff else 'Customer'}: {self.body[:40]}"
