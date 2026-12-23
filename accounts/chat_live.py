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
    if entry.kind == TicketEntry.Kind.NOTE:
        return
    customer_payload = entry_payload(entry, customer=True)
    customer_payload["created_at"] = entry.created_at.isoformat()
    async_to_sync(layer.group_send)(
        f"ticket_{entry.ticket_id}_customer",
        {"type": "chat.event", "payload": customer_payload},
    )


def publish_later(entry):
    transaction.on_commit(lambda: publish_entry(entry.pk))
