"""Customer messages to House Link support, and the support team's inbox."""

import uuid
from datetime import datetime

from django.contrib import messages as flash
from django.contrib.auth.decorators import login_required
from django.db.models import BooleanField, Exists, ExpressionWrapper, F, OuterRef, Q
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from apps.bookings.models import Appointment
from apps.core.roles import Role, role_required
from apps.listings.models import Property

from . import services
from .models import Conversation, Message


def _conversation_for(request: HttpRequest, pk: str) -> Conversation:
    conversation = get_object_or_404(
        Conversation.objects.select_related("customer", "property"), pk=pk
    )
    if not services.can_view(request.user, conversation):
        raise Http404  # don't reveal that the conversation exists
    return conversation


def _is_fetch(request: HttpRequest) -> bool:
    return request.headers.get("X-Requested-With") == "fetch"


@login_required
@require_GET
def inbox(request: HttpRequest) -> HttpResponse:
    staff_reply_unread = Message.objects.filter(
        conversation=OuterRef("pk"), from_staff=True
    ).filter(
        Q(conversation__customer_read_at__isnull=True)
        | Q(created_at__gt=OuterRef("customer_read_at"))
    )
    conversations = (
        Conversation.objects.filter(customer=request.user)
        .select_related("property")
        .annotate(unread=Exists(staff_reply_unread))
    )
    return render(request, "chat/inbox.html", {"conversations": conversations})


@login_required
@require_http_methods(["GET", "POST"])
def new(request: HttpRequest) -> HttpResponse:
    prop = None
    home = request.GET.get("home") or request.POST.get("home")
    if home:
        try:
            prop = Property.objects.filter(pk=uuid.UUID(home)).first()
        except ValueError as exc:  # a malformed id is just "not found"
            raise Http404 from exc
        if prop is None or not prop.is_bookable:
            raise Http404
    error = None
    if request.method == "POST":
        try:
            conversation = services.start(
                customer=request.user, body=request.POST.get("body", ""), prop=prop
            )
        except services.ChatError as exc:
            error = str(exc)
        else:
            return redirect("chat:thread", pk=conversation.pk)
    return render(
        request,
        "chat/new.html",
        {"property": prop, "error": error, "body": request.POST.get("body", "")},
    )


def _thread_context(request: HttpRequest, conversation: Conversation, *, staff: bool) -> dict:
    viewing = None
    if conversation.property_id:
        viewing = (
            Appointment.objects.filter(
                customer=conversation.customer, property=conversation.property
            )
            .order_by("-created_at")
            .first()
        )
    return {
        "conversation": conversation,
        "chat_messages": conversation.messages.select_related("sender"),
        "viewing": viewing,
        "staff_view": staff,
    }


def _reply(request: HttpRequest, conversation: Conversation, back: str) -> HttpResponse:
    try:
        message = services.post(
            user=request.user, conversation=conversation, body=request.POST.get("body", "")
        )
    except services.ChatError as exc:
        if _is_fetch(request):
            return HttpResponse(str(exc), status=400, content_type="text/plain")
        flash.error(request, str(exc))
        return redirect(back, pk=conversation.pk)
    if _is_fetch(request):
        return render(
            request,
            "chat/_messages.html",
            {"chat_messages": [message], "staff_view": message.from_staff},
        )
    return redirect(back, pk=conversation.pk)


@login_required
@require_http_methods(["GET", "POST"])
def thread(request: HttpRequest, pk: str) -> HttpResponse:
    conversation = _conversation_for(request, pk)
    if conversation.customer_id != request.user.pk:
        return redirect("chat:ops_thread", pk=conversation.pk)
    if request.method == "POST":
        return _reply(request, conversation, "chat:thread")
    services.mark_read(user=request.user, conversation=conversation)
    return render(request, "chat/thread.html", _thread_context(request, conversation, staff=False))


@login_required
@require_GET
def poll(request: HttpRequest, pk: str) -> HttpResponse:
    """New messages since `after` (ISO time of the newest one the page shows)."""
    conversation = _conversation_for(request, pk)
    try:
        after = datetime.fromisoformat(request.GET.get("after", ""))
    except ValueError:
        return HttpResponseBadRequest("Bad 'after' time.")
    fresh = conversation.messages.filter(created_at__gt=after).select_related("sender")
    if fresh:
        services.mark_read(user=request.user, conversation=conversation)
    return render(
        request,
        "chat/_messages.html",
        {"chat_messages": fresh, "staff_view": conversation.customer_id != request.user.pk},
    )


@role_required(Role.BOOKINGS)
@require_GET
def ops_inbox(request: HttpRequest) -> HttpResponse:
    show = request.GET.get("show", "open")
    conversations = Conversation.objects.select_related("customer", "property").annotate(
        unread=ExpressionWrapper(
            Q(staff_read_at__isnull=True) | Q(last_message_at__gt=F("staff_read_at")),
            output_field=BooleanField(),
        )
    )
    if show != "all":
        conversations = conversations.filter(status=Conversation.Status.OPEN)
    return render(
        request,
        "chat/ops_inbox.html",
        {"conversations": conversations.order_by("-last_message_at")[:200], "show": show},
    )


@role_required(Role.BOOKINGS)
@require_http_methods(["GET", "POST"])
def ops_thread(request: HttpRequest, pk: str) -> HttpResponse:
    conversation = _conversation_for(request, pk)
    if request.method == "POST":
        return _reply(request, conversation, "chat:ops_thread")
    services.mark_read(user=request.user, conversation=conversation)
    return render(request, "chat/thread.html", _thread_context(request, conversation, staff=True))


@role_required(Role.BOOKINGS)
@require_POST
def ops_close(request: HttpRequest, pk: str) -> HttpResponse:
    conversation = _conversation_for(request, pk)
    services.close(user=request.user, conversation=conversation)
    flash.success(request, "Conversation closed. It reopens if the customer writes again.")
    return redirect("chat:ops_inbox")
