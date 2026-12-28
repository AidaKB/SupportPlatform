from collections import Counter

from django.db.models import Exists, OuterRef, Q
from django.shortcuts import get_object_or_404
from rest_framework.exceptions import NotFound

from .call_services import log_payload
from .meeting_invite import side_label
from .meeting_room import meeting_ticket_payload
from .models import CallLog, CustomerOrganization, CustomerPerson, Meeting, PhoneCall, Role, Ticket, TicketEntry
from .phone_services import call_payload
from .retention_services import expire_recordings
from .ticket_services import apply_timers, can_write
from .transfer_services import read_only_banner

OPEN = (Ticket.Status.NEW, Ticket.Status.OPEN, Ticket.Status.WAITING)


def organization_or_404(actor, customer_id):
    organization = get_object_or_404(CustomerOrganization.objects.select_related("distributor"), pk=customer_id)
    if actor.role == Role.FF360_ADMIN:
        return organization
    current = organization.is_listed and (
        actor.role == Role.FF360_AGENT or organization.distributor_id == actor.distributor_id
    )
    if current or Ticket.visible_to(actor).filter(customer=organization).exists():
        return organization
    raise NotFound()


def channels_of(ticket, call_tickets, meeting_tickets):
    channels = []
    if ticket.has_chat or not ticket.channel:
        channels.append("chat")
    if ticket.channel in ("call", "callback") or ticket.pk in call_tickets:
        channels.append("call")
    if ticket.channel == "meeting" or ticket.pk in meeting_tickets:
        channels.append("meeting")
    return channels


def handled_by(ticket):
    now = ticket.assignee.full_name if ticket.assignee_id else ""
    before = ticket.transferred_from.full_name if ticket.transferred_at and ticket.transferred_from_id else ""
    if before and before != now:
        return f"{before} → {now or 'FieldFlow360'}"
    return now


def duration_label(minutes):
    hours, rest = divmod(minutes, 60)
    if hours:
        return f"{hours} h {rest:02d}"
    return f"{rest} min"


def ticket_link(actor, ticket):
    return {
        "ticket_id": ticket.pk,
        "ticket_number": ticket.number,
        "person_id": ticket.person_id,
        "person": ticket.person.name if ticket.person_id else "",
        "read_only": not can_write(actor, ticket),
    }


def ticket_row(actor, ticket, call_tickets, meeting_tickets):
    return {
        "id": ticket.pk,
        "number": ticket.number,
        "person_id": ticket.person_id,
        "person": ticket.person.name if ticket.person_id else "",
        "about": ticket.subject,
        "channels": channels_of(ticket, call_tickets, meeting_tickets),
        "started_with": ticket.origin.name if ticket.origin_id else "FieldFlow360",
        "handled_by": handled_by(ticket),
        "status": ticket.status,
        "date": ticket.created_at,
        "rating": ticket.rating,
        "transferred": bool(ticket.transferred_at),
        "read_only": not can_write(actor, ticket),
        "read_only_banner": read_only_banner(actor, ticket),
    }


def call_rows(actor, tickets):
    rows = []
    logs = CallLog.objects.filter(ticket_id__in=tickets).select_related("author", "entry")
    for log in logs:
        ticket = tickets[log.ticket_id]
        row = log_payload(log)
        row.update(ticket_link(actor, ticket))
        row.update({
            "kind": "distributor",
            "side": ticket.origin.name if ticket.origin_id else "",
            "agent": log.author.full_name if log.author_id else "",
            "when": log.happened_at,
            "length_seconds": (log.length_minutes or 0) * 60,
        })
        rows.append(row)
    calls = PhoneCall.objects.filter(ticket_id__in=tickets).select_related("agent")
    for call in calls:
        row = call_payload(call)
        row.update(ticket_link(actor, tickets[call.ticket_id]))
        row.update({"kind": "ff360", "side": "FieldFlow360", "when": call.started_at})
        rows.append(row)
    rows.sort(key=lambda row: row["when"], reverse=True)
    return rows


def meeting_rows(actor, tickets):
    meetings = Meeting.objects.filter(ticket_id__in=tickets).select_related(
        "agent", "person", "ticket__owner", "ticket__origin",
    ).prefetch_related("recordings").order_by("-starts_at", "-id")
    rows = []
    for meeting in meetings:
        row = meeting_ticket_payload(meeting, customer=False)
        row.update(ticket_link(actor, tickets[meeting.ticket_id]))
        row.update({
            "kind": meeting.kind,
            "side": side_label(meeting),
            "agent": meeting.agent.full_name,
            "about": meeting.about,
            "starts_at": meeting.starts_at,
            "ends_at": meeting.ends_at,
        })
        rows.append(row)
    return rows


def people_rows(actor, organization, tickets):
    per_person = Counter(ticket.person_id for ticket in tickets if ticket.person_id)
    listed = Q(pk__in=list(per_person))
    current = organization.is_listed and (
        actor.role in (Role.FF360_ADMIN, Role.FF360_AGENT) or organization.distributor_id == actor.distributor_id
    )
    if current or actor.role == Role.FF360_ADMIN:
        listed |= Q(organization=organization, is_active=True)
    rows = []
    for person in CustomerPerson.objects.filter(listed).order_by("name", "pk"):
        member = person.organization_id == organization.pk and person.is_active
        rows.append({
            "id": person.pk,
            "name": person.name,
            "email": person.email,
            "phone": person.phone,
            "role": person.role,
            "left": not member,
            "tickets": per_person.get(person.pk, 0),
            "can_delete_data": actor.role == Role.FF360_ADMIN,
        })
    return rows


def history_payload(actor, customer_id):
    organization = organization_or_404(actor, customer_id)
    chat = TicketEntry.objects.filter(ticket=OuterRef("pk"), kind=TicketEntry.Kind.MESSAGE)
    tickets = list(
        Ticket.visible_to(actor).filter(customer=organization)
        .select_related("person", "origin", "owner", "assignee", "transferred_from")
        .annotate(has_chat=Exists(chat))
        .order_by("-created_at", "-pk")
    )
    by_id = {ticket.pk: apply_timers(ticket) for ticket in tickets}
    expire_recordings(list(by_id))
    calls = call_rows(actor, by_id)
    meetings = meeting_rows(actor, by_id)
    people = people_rows(actor, organization, tickets)
    call_tickets = {row["ticket_id"] for row in calls}
    meeting_tickets = {row["ticket_id"] for row in meetings}
    minutes = round(sum(row["length_seconds"] or 0 for row in calls) / 60)
    yes = sum(1 for ticket in tickets if ticket.rating == "yes")
    rated = sum(1 for ticket in tickets if ticket.rating in ("yes", "no"))
    company = organization.distributor
    if actor.distributor_id and organization.distributor_id != actor.distributor_id:
        company = None
    return {
        "organization": {
            "id": organization.pk,
            "name": organization.name,
            "owner_name": organization.owner_name,
            "products": organization.products,
        },
        "distributor": None if company is None else {"id": company.pk, "name": company.name},
        "can_set_distributor": actor.role == Role.FF360_ADMIN and organization.is_listed,
        "counts": {
            "tickets": len(tickets),
            "open": sum(1 for ticket in tickets if ticket.status in OPEN),
            "calls": len(calls),
            "call_minutes": minutes,
            "calls_label": f"{len(calls)} · {duration_label(minutes)}",
            "meetings": len(meetings),
            "transferred_to_ff360": sum(1 for ticket in tickets if ticket.transferred_at),
            "solved_yes": yes,
            "rated": rated,
            "solved_yes_label": f"{yes} of {rated}",
        },
        "tabs": {
            "tickets": len(tickets),
            "calls": len(calls),
            "meetings": len(meetings),
            "people": len(people),
        },
        "tickets": [ticket_row(actor, ticket, call_tickets, meeting_tickets) for ticket in tickets],
        "calls": calls,
        "meetings": meetings,
        "people": people,
    }
