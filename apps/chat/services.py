from django.db import transaction
from django.utils import timezone

from apps.accounts.models import User
from apps.core import ratelimit
from apps.core.roles import Role, has_role
from apps.listings.models import Property

from .models import MAX_MESSAGE_LENGTH, Conversation, Message

MESSAGES_PER_HOUR = 30
MAX_OPEN_CONVERSATIONS = 10


class ChatError(Exception):
    pass


def is_support(user: User) -> bool:
    return has_role(user, Role.BOOKINGS)


def can_view(user: User, conversation: Conversation) -> bool:
    return conversation.customer_id == user.pk or is_support(user)


def _clean(body: str) -> str:
    body = (body or "").strip()
    if not body:
        raise ChatError("Write a message first.")
    if len(body) > MAX_MESSAGE_LENGTH:
        raise ChatError(f"Keep messages under {MAX_MESSAGE_LENGTH} characters.")
    return body


def _throttle(user: User) -> None:
    if not ratelimit.allow(f"chat:{user.pk}", MESSAGES_PER_HOUR, 3600):
        raise ChatError("You've sent a lot of messages. Please wait a little and try again.")


def start(*, customer: User, body: str, prop: Property | None = None) -> Conversation:
    body = _clean(body)
    if prop is not None and not prop.is_bookable:
        raise ChatError("This home isn't available any more.")
    open_count = Conversation.objects.filter(
        customer=customer, status=Conversation.Status.OPEN
    ).count()
    if open_count >= MAX_OPEN_CONVERSATIONS:
        raise ChatError("You have many open conversations. Reply in one of those instead.")
    _throttle(customer)
    now = timezone.now()
    with transaction.atomic():
        conversation = Conversation.objects.create(
            customer=customer, property=prop, last_message_at=now, customer_read_at=now
        )
        Message.objects.create(conversation=conversation, sender=customer, body=body)
    return conversation


def post(*, user: User, conversation: Conversation, body: str) -> Message:
    from_staff = conversation.customer_id != user.pk
    if from_staff and not is_support(user):
        raise ChatError("You can't reply to this conversation.")
    body = _clean(body)
    if not from_staff:  # support staff answer many customers; only customers are throttled
        _throttle(user)
    now = timezone.now()
    with transaction.atomic():
        message = Message.objects.create(
            conversation=conversation, sender=user, from_staff=from_staff, body=body
        )
        updates = {"last_message_at": now, "status": Conversation.Status.OPEN}
        updates["staff_read_at" if from_staff else "customer_read_at"] = now
        Conversation.objects.filter(pk=conversation.pk).update(**updates)
    return message


def mark_read(*, user: User, conversation: Conversation) -> None:
    field = "customer_read_at" if conversation.customer_id == user.pk else "staff_read_at"
    Conversation.objects.filter(pk=conversation.pk).update(**{field: timezone.now()})


def close(*, user: User, conversation: Conversation) -> None:
    if not is_support(user):
        raise ChatError("Only the support team can close a conversation.")
    Conversation.objects.filter(pk=conversation.pk).update(status=Conversation.Status.CLOSED)
