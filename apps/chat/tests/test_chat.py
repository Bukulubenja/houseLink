from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.chat import services
from apps.chat.models import Conversation, Message
from apps.core.roles import Role

pytestmark = pytest.mark.django_db
FETCH = {"HTTP_X_REQUESTED_WITH": "fetch"}


@pytest.fixture
def support(make_staff):
    return make_staff(Role.BOOKINGS, name="Support Sam")


@pytest.fixture
def customer(make_customer):
    return make_customer("Asha Customer")


@pytest.fixture
def conversation(customer, published_property):
    return services.start(customer=customer, body="Is parking included?", prop=published_property)


def test_customer_starts_conversation_about_a_home(client, customer, published_property):
    client.force_login(customer)
    url = reverse("chat:new") + f"?home={published_property.pk}"
    assert published_property.title.encode() in client.get(url).content
    response = client.post(url, {"body": "Is water reliable?", "home": published_property.pk})
    conversation = Conversation.objects.get()
    assert response["Location"] == reverse("chat:thread", args=[conversation.pk])
    assert conversation.property == published_property
    assert conversation.messages.get().body == "Is water reliable?"


def test_general_question_without_a_home(client, customer):
    client.force_login(customer)
    client.post(reverse("chat:new"), {"body": "How do refunds work?"})
    assert Conversation.objects.get().property is None


def test_messages_need_sign_in(client, conversation):
    assert client.get(reverse("chat:inbox")).status_code == 302
    assert client.get(reverse("chat:thread", args=[conversation.pk])).status_code == 302


def test_other_customers_cannot_see_or_post(client, make_customer, conversation):
    client.force_login(make_customer("Nosy"))
    thread = reverse("chat:thread", args=[conversation.pk])
    assert client.get(thread).status_code == 404
    assert client.post(thread, {"body": "hi"}).status_code == 404
    poll = reverse("chat:poll", args=[conversation.pk]) + "?after=2000-01-01T00:00:00%2B00:00"
    assert client.get(poll).status_code == 404
    assert b"Is parking included" not in client.get(reverse("chat:inbox")).content
    assert conversation.messages.count() == 1


def test_staff_without_support_role_cannot_reply(client, make_staff, conversation):
    client.force_login(make_staff(Role.FINANCE))
    assert client.get(reverse("chat:ops_inbox")).status_code == 404  # roles hide pages
    assert (
        client.post(reverse("chat:ops_thread", args=[conversation.pk]), {"body": "x"}).status_code
        == 404
    )
    with pytest.raises(services.ChatError):
        services.post(user=make_staff(Role.FINANCE), conversation=conversation, body="x")


def test_support_replies_and_customer_sees_it(client, support, customer, conversation):
    client.force_login(support)
    inbox = client.get(reverse("chat:ops_inbox")).content
    assert b"Asha Customer" in inbox
    client.post(reverse("chat:ops_thread", args=[conversation.pk]), {"body": "Yes, two cars."})
    reply = conversation.messages.last()
    assert reply.from_staff and reply.sender == support

    client.force_login(customer)
    assert b"dot" in client.get(reverse("chat:inbox")).content  # unread marker
    page = client.get(reverse("chat:thread", args=[conversation.pk])).content
    assert b"Yes, two cars." in page
    assert b"House Link support" in page
    assert b"Support Sam" not in page  # staff names stay internal
    assert b'class="dot"' not in client.get(reverse("chat:inbox")).content  # now read


def test_poll_returns_only_newer_messages(client, customer, support, conversation):
    first = conversation.messages.get()
    services.post(user=support, conversation=conversation, body="Newer reply")
    client.force_login(customer)
    url = reverse("chat:poll", args=[conversation.pk])
    html = client.get(url, {"after": first.created_at.isoformat()}, **FETCH).content
    assert b"Newer reply" in html and b"Is parking included" not in html
    assert client.get(url, {"after": "not-a-time"}).status_code == 400


def test_fetch_post_returns_the_new_message(client, customer, conversation):
    client.force_login(customer)
    response = client.post(
        reverse("chat:thread", args=[conversation.pk]), {"body": "<b>hello</b>"}, **FETCH
    )
    assert response.status_code == 200
    assert b"&lt;b&gt;hello&lt;/b&gt;" in response.content  # escaped, never raw HTML


def test_empty_and_overlong_messages_are_refused(client, customer, conversation):
    client.force_login(customer)
    url = reverse("chat:thread", args=[conversation.pk])
    assert client.post(url, {"body": "   "}, **FETCH).status_code == 400
    assert client.post(url, {"body": "x" * 2001}, **FETCH).status_code == 400
    assert conversation.messages.count() == 1


def test_rate_limit(customer, conversation, monkeypatch):
    monkeypatch.setattr(services, "MESSAGES_PER_HOUR", 1)
    with pytest.raises(services.ChatError, match="a lot of messages"):
        services.post(user=customer, conversation=conversation, body="again")


def test_open_conversation_cap(customer, monkeypatch):
    monkeypatch.setattr(services, "MAX_OPEN_CONVERSATIONS", 1)
    services.start(customer=customer, body="one")
    with pytest.raises(services.ChatError, match="many open"):
        services.start(customer=customer, body="two")


def test_cannot_ask_about_unavailable_or_sample_home(client, customer, published_property):
    published_property.is_sample = True
    published_property.save()
    client.force_login(customer)
    assert client.get(reverse("chat:new") + f"?home={published_property.pk}").status_code == 404
    assert client.get(reverse("chat:new") + "?home=not-a-uuid").status_code == 404


def test_close_then_customer_reply_reopens(client, support, customer, conversation):
    client.force_login(support)
    client.post(reverse("chat:ops_close", args=[conversation.pk]))
    conversation.refresh_from_db()
    assert conversation.status == Conversation.Status.CLOSED
    services.post(user=customer, conversation=conversation, body="One more thing")
    conversation.refresh_from_db()
    assert conversation.status == Conversation.Status.OPEN
    with pytest.raises(services.ChatError):
        services.close(user=customer, conversation=conversation)


def test_thread_links_the_customers_viewing(client, customer, conversation):
    from apps.bookings import services as bookings

    appointment = bookings.request_viewing(
        customer=customer,
        prop=conversation.property,
        preferred_start=(timezone.now() + timedelta(days=2)).replace(hour=11, minute=0),
    )
    client.force_login(customer)
    page = client.get(reverse("chat:thread", args=[conversation.pk])).content
    assert reverse("bookings:detail", args=[appointment.pk]).encode() in page


def test_support_opening_customer_url_is_redirected(client, support, conversation):
    client.force_login(support)
    response = client.get(reverse("chat:thread", args=[conversation.pk]))
    assert response["Location"] == reverse("chat:ops_thread", args=[conversation.pk])
    assert Message.objects.count() == 1
