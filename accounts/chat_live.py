from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.db import transaction

from .models import TicketEntry
from .ticket_services import entry_payload


def publish_entry(entry_id):
    entry = TicketEntry.objects.prefetch_related("files").filter(pk=entry_id).first()
    if entry is None:
        return
    layer = get_channel_layer()
    if layer is None:
        return
    agent_payload = entry_payload(entry, customer=False)
    agent_payload["created_at"] = entry.created_at.isoformat()
    async_to_sync(layer.group_send)(
        f"ticket_{entry.ticket_id}_agent",
        {"type": "chat.event", "payload": agent_payload},
    )
    if entry.kind in (TicketEntry.Kind.NOTE, TicketEntry.Kind.TRANSFER):
        from .models import Ticket
        ticket = Ticket.objects.filter(pk=entry.ticket_id).first()
        if ticket:
            publish_board(ticket)
        return
    from .models import Ticket
    ticket = Ticket.objects.filter(pk=entry.ticket_id).first()
    if ticket:
        publish_board(ticket)
    customer_payload = entry_payload(entry, customer=True)
    customer_payload["created_at"] = entry.created_at.isoformat()
    async_to_sync(layer.group_send)(
        f"ticket_{entry.ticket_id}_customer",
        {"type": "chat.event", "payload": customer_payload},
    )


def publish_later(entry):
    transaction.on_commit(lambda: publish_entry(entry.pk))


def publish_board(ticket):
    layer = get_channel_layer()
    if layer is None or ticket is None:
        return
    payload = {"type": "board", "ticket_id": ticket.pk}
    groups = ["board_ff360"]
    if ticket.origin_id:
        groups.append(f"board_distributor_{ticket.origin_id}")
    if ticket.owner_id and ticket.owner_id != ticket.origin_id:
        groups.append(f"board_distributor_{ticket.owner_id}")

    def send():
        for group in groups:
            async_to_sync(layer.group_send)(group, {"type": "chat.event", "payload": payload})

    if transaction.get_connection().in_atomic_block:
        transaction.on_commit(send)
    else:
        send()


def publish_portal(user_id, payload):
    layer = get_channel_layer()
    if layer is None:
        return
    async_to_sync(layer.group_send)(
        f"portal_{user_id}",
        {"type": "chat.event", "payload": payload},
    )


def publish_notification(item):
    layer = get_channel_layer()
    if layer is None:
        return
    from .board_services import notification_payload
    payload = notification_payload(item)
    payload["created_at"] = item.created_at.isoformat()
    if payload["read_at"]:
        payload["read_at"] = item.read_at.isoformat()

    def send():
        async_to_sync(layer.group_send)(
            f"portal_{item.user_id}",
            {"type": "chat.event", "payload": payload},
        )

    if transaction.get_connection().in_atomic_block:
        transaction.on_commit(send)
    else:
        send()
