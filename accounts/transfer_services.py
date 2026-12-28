from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from .board_services import REASONS
from .help_services import popup_hours
from .models import CustomerOrganization, Notification, Role, Ticket, TicketEntry, User
from .ticket_services import can_write, side_name

EMPTY_NOTE = "Say what you tried, so nobody asks Sam again."
CUSTOMER_NOTE = "The customer asked FieldFlow360 to take this ticket after 10 minutes without a reply."
CLOSED_LINE = "FieldFlow360 will answer you when it opens."


def handover_line(ticket):
    name = ticket.origin.name if ticket.origin_id else "The distributor"
    return f"{name} handed this to the FieldFlow360 team. FieldFlow360 will answer you here from now on."


def ff360_is_open():
    return popup_hours(CustomerOrganization.DefaultSide.FF360, None, None)["is_open"]


def notify(user, ticket, kind, body, sound=False):
    item = Notification.objects.create(user=user, ticket=ticket, kind=kind, body=body, sound=sound)
    from .chat_live import publish_notification
    publish_notification(item)
    return item


def notify_available(ticket, kind, body):
    agents = User.objects.filter(
        is_active=True, distributor__isnull=True, presence=User.Presence.AVAILABLE,
        role__in=(Role.FF360_AGENT, Role.FF360_ADMIN),
    )
    for agent in agents:
        notify(agent, ticket, kind, body, sound=True)


def notify_side_available(ticket):
    people = User.objects.filter(is_active=True, presence=User.Presence.AVAILABLE)
    if ticket.owner_id:
        people = people.filter(distributor_id=ticket.owner_id)
    else:
        people = people.filter(distributor__isnull=True, role__in=(Role.FF360_AGENT, Role.FF360_ADMIN))
    for person in people:
        notify(person, ticket, "new_ticket", f"#{ticket.number} · new ticket", sound=True)


@transaction.atomic
def transfer_ticket(ticket, note, reason, actor=None, by_customer=False):
    ticket = Ticket.objects.select_for_update().get(pk=ticket.pk)
    ticket = Ticket.objects.select_related("origin", "person", "assignee").get(pk=ticket.pk)
    if ticket.owner_id is None:
        raise ValidationError({"transfer": "This ticket is already with FieldFlow360."})
    if by_customer:
        note = CUSTOMER_NOTE
        reason = "other"
    else:
        note = (note or "").strip()
        if not note:
            raise ValidationError({"note": EMPTY_NOTE})
        reason = REASONS.get((reason or "").strip())
        if reason is None:
            raise ValidationError({"reason": "Choose a transfer reason."})
        if actor is not None and (not can_write(actor, ticket) or actor.distributor_id != ticket.owner_id):
            raise PermissionDenied()
    previous = ticket.assignee
    ticket.transferred_from = previous
    ticket.owner = None
    ticket.assignee = None
    ticket.transferred_at = timezone.now()
    ticket.transfer_reason = reason
    ticket.transfer_note = note
    ticket.ff360_replied_at = None
    ticket.no_reply_alerted_at = None
    ticket.save(update_fields=[
        "transferred_from", "owner", "assignee", "transferred_at", "transfer_reason",
        "transfer_note", "ff360_replied_at", "no_reply_alerted_at",
    ])
    TicketEntry.objects.create(
        ticket=ticket, kind=TicketEntry.Kind.TRANSFER, body=note,
        author_name=actor.full_name if actor else "FieldFlow360",
        author_side=actor.distributor.name if actor and actor.distributor_id else "FieldFlow360",
        author_user=actor,
    )
    TicketEntry.objects.create(
        ticket=ticket, kind=TicketEntry.Kind.NOTE, body=note,
        author_name=actor.full_name if actor else "Customer",
        author_side=ticket.origin.name if ticket.origin_id else "FieldFlow360",
        author_user=actor,
    )
    line = handover_line(ticket)
    TicketEntry.objects.create(
        ticket=ticket, kind=TicketEntry.Kind.MESSAGE, body=line,
        author_name="FieldFlow360", author_side="FieldFlow360",
    )
    if not ff360_is_open():
        TicketEntry.objects.create(
            ticket=ticket, kind=TicketEntry.Kind.MESSAGE, body=CLOSED_LINE,
            author_name="FieldFlow360", author_side="FieldFlow360",
        )
    if previous:
        notify(
            previous, ticket, "moved",
            f"#{ticket.number} · {ticket.person.name if ticket.person_id else 'Customer'} moved to FieldFlow360. You can follow it.",
        )
    notify_available(ticket, "transferred", f"#{ticket.number} · transferred from {ticket.origin.name if ticket.origin_id else 'FieldFlow360'}")
    from .chat_live import publish_board, publish_later
    from .meeting_invite import move_ticket_meetings
    move_ticket_meetings(ticket, CustomerOrganization.DefaultSide.FF360, None)
    for entry in ticket.entries.order_by("-id")[:4]:
        publish_later(entry)
    publish_board(ticket)
    return ticket


def transfer_by_agent(actor, ticket, note, reason):
    if actor.distributor_id is None:
        raise PermissionDenied()
    return transfer_ticket(ticket, note, reason, actor=actor)


def transfer_by_customer(person, ticket):
    from .ticket_services import offer_ff360
    if ticket.person_id != person.pk:
        raise PermissionDenied()
    if not offer_ff360(ticket):
        raise ValidationError({"transfer": "Talk to FieldFlow360 is not available now."})
    return transfer_ticket(ticket, "", "", by_customer=True)


def transfer_company_tickets(company):
    tickets = list(Ticket.objects.filter(owner=company).select_related("origin", "person", "assignee"))
    for ticket in tickets:
        transfer_ticket(ticket, "Distributor deactivated.", "other", actor=None)


def mark_ff360_reply(ticket, actor):
    if ticket.owner_id is None and actor.distributor_id is None and ticket.transferred_at and ticket.ff360_replied_at is None:
        ticket.ff360_replied_at = timezone.now()
        ticket.save(update_fields=["ff360_replied_at"])


def notify_solved(ticket, actor):
    if ticket.transferred_at and ticket.owner_id is None and ticket.transferred_from_id and actor.distributor_id is None:
        notify(
            ticket.transferred_from, ticket, "solved_by_ff360",
            f"#{ticket.number} · Solved by FieldFlow360",
        )


def notify_assignee_reply(ticket):
    if ticket.assignee_id:
        notify(ticket.assignee, ticket, "reply", f"#{ticket.number} · new reply")


def read_only_banner(actor, ticket):
    if not (actor.distributor_id and ticket.owner_id is None and ticket.origin_id == actor.distributor_id):
        return ""
    if ticket.status == Ticket.Status.SOLVED:
        from .board_services import solved_label
        return solved_label(ticket)
    agent = ticket.assignee.full_name if ticket.assignee_id else "FieldFlow360"
    return f"FieldFlow360 owns this ticket · read only · {agent} · {ticket.status}"


def composer_closed(actor, ticket):
    if actor.distributor_id and ticket.owner_id is None and ticket.person_id:
        return f"Chat is closed for you. FieldFlow360 is answering {ticket.person.name}."
    return ""


def note_visibility(actor, ticket):
    if actor.distributor_id is None and ticket.origin_id and ticket.owner_id is None:
        return f"{ticket.origin.name} can read this ticket, notes included"
    return ""
