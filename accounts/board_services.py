import csv
from datetime import timedelta
from io import StringIO
from zoneinfo import ZoneInfo

from django.db.models import Q
from django.http import HttpResponse
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from .help_services import popup_hours
from .models import CustomerOrganization, FieldFlow360Hours, Meeting, Notification, Role, Ticket, TicketEntry, User
from .ticket_services import side_name

OPEN_STATUSES = (Ticket.Status.NEW, Ticket.Status.OPEN, Ticket.Status.WAITING)
FIRST_REPLY = timedelta(minutes=10)
REASONS = {
    "software_problem": "software problem",
    "account_billing": "account or billing",
    "needs_ff360_data": "needs FieldFlow360 data",
    "other": "other",
    "software problem": "software problem",
    "account or billing": "account or billing",
    "needs FieldFlow360 data": "needs FieldFlow360 data",
}
SORTS = {
    "number": "number",
    "customer": "person__name",
    "organization": "customer__name",
    "product": "product",
    "status": "status",
    "agent": "assignee__full_name",
    "distributor": "origin__name",
    "started_with": "origin__name",
    "waiting_since": "waiting_since",
    "last_activity": "last_activity_at",
}


def side_zone(actor):
    if actor.distributor_id:
        return actor.distributor.time_zone or "UTC"
    return FieldFlow360Hours.load().time_zone or "UTC"


def board_tickets(actor):
    tickets = Ticket.objects.select_related("customer", "person", "owner", "origin", "assignee", "transferred_from")
    if actor.distributor_id:
        return tickets.filter(origin_id=actor.distributor_id)
    return tickets.filter(owner__isnull=True)


def transferred_away(actor, ticket):
    return bool(actor.distributor_id and ticket.origin_id == actor.distributor_id and ticket.owner_id is None)


def first_reply_at(ticket):
    if ticket.transferred_at and ticket.owner_id is None:
        return ticket.ff360_replied_at
    return ticket.last_agent_reply_at


def waiting_anchor(ticket):
    if ticket.transferred_at and ticket.owner_id is None and ticket.ff360_replied_at is None:
        return ticket.transferred_at
    return ticket.created_at


def is_red(actor, ticket):
    if transferred_away(actor, ticket):
        return False
    if ticket.status not in OPEN_STATUSES:
        return False
    from .call_services import call_is_red
    if ticket.call_alert in ("voicemail", "missed"):
        return True
    if call_is_red(ticket):
        return True
    if first_reply_at(ticket) is not None:
        return False
    return waiting_anchor(ticket) <= timezone.now() - FIRST_REPLY


def solved_today(ticket, zone):
    if ticket.status != Ticket.Status.SOLVED or ticket.solved_at is None:
        return False
    today = timezone.now().astimezone(ZoneInfo(zone)).date()
    return ticket.solved_at.astimezone(ZoneInfo(zone)).date() == today


def column_for(actor, ticket, zone):
    if transferred_away(actor, ticket):
        if solved_today(ticket, zone) or ticket.status == Ticket.Status.SOLVED:
            return "solved_today"
        if ticket.status == Ticket.Status.CLOSED:
            return None
        return "with_ff360"
    if actor.distributor_id is None and ticket.transferred_at and ticket.ff360_replied_at is None:
        if ticket.status == Ticket.Status.CLOSED:
            return None
        if solved_today(ticket, zone):
            return "solved_today"
        return "transferred"
    if solved_today(ticket, zone):
        return "solved_today"
    if ticket.status == Ticket.Status.NEW:
        return "new"
    if ticket.status == Ticket.Status.OPEN:
        return "open"
    if ticket.status == Ticket.Status.WAITING:
        return "waiting"
    return None


def channels_for(ticket):
    tags = []
    if ticket.channel == "call":
        tags.append("call")
    elif ticket.channel == "callback":
        tags.append("call-back")
    elif ticket.channel == "meeting":
        tags.append("meeting")
    if ticket.entries.filter(kind=TicketEntry.Kind.MESSAGE).exists():
        tags.append("chat")
    return tags


def initials(name):
    parts = [part for part in (name or "").split() if part]
    return "".join(part[0].upper() for part in parts[:2])


def card_payload(actor, ticket, zone):
    column = column_for(actor, ticket, zone)
    solved_by = transferred_away(actor, ticket) and ticket.status == Ticket.Status.SOLVED
    agent = ticket.assignee
    return {
        "id": ticket.pk,
        "number": ticket.number,
        "customer": ticket.person.name if ticket.person_id else "",
        "organization": ticket.customer.name if ticket.customer_id else "",
        "channels": channels_for(ticket),
        "product": ticket.product,
        "agent_initials": initials(agent.full_name) if agent else "",
        "agent_id": ticket.assignee_id,
        "agent_name": agent.full_name if agent else None,
        "status": ticket.status,
        "column": column,
        "timer_from": waiting_anchor(ticket),
        "red": is_red(actor, ticket),
        "read_only": transferred_away(actor, ticket),
        "violet": transferred_away(actor, ticket) and column == "with_ff360",
        "solved_by_ff360": solved_by,
        "solved_label": solved_label(ticket) if solved_by else "",
        "distributor": ticket.origin.name if ticket.origin_id else "direct",
        "transferred_from": ticket.origin.name if ticket.transferred_at and ticket.origin_id else "",
        "transfer_note": ticket.transfer_note if ticket.transferred_at else "",
        "call_alert": ticket.call_alert,
        "call_alert_text": ticket.call_alert_text,
    }


def solved_label(ticket):
    if ticket.status != Ticket.Status.SOLVED or not ticket.assignee_id or not ticket.solved_at:
        return "Solved by FieldFlow360"
    stamp = ticket.solved_at.strftime("%a ") + str(ticket.solved_at.day) + ticket.solved_at.strftime(" %b, %H:%M")
    return f"Solved by FieldFlow360 · {ticket.assignee.full_name} · {stamp}"


def apply_filters(actor, tickets, params):
    query = (params.get("q") or "").strip()
    if query:
        tickets = tickets.filter(
            Q(number__icontains=query)
            | Q(person__name__icontains=query)
            | Q(person__email__icontains=query)
            | Q(person__phone__icontains=query)
            | Q(customer__name__icontains=query)
            | Q(entries__kind=TicketEntry.Kind.MESSAGE, entries__body__icontains=query)
        ).distinct()
    if params.get("mine") in ("1", "true", "yes"):
        tickets = tickets.filter(assignee_id=actor.pk)
    channel = (params.get("channel") or "").strip()
    if channel == "chat":
        tickets = tickets.filter(entries__kind=TicketEntry.Kind.MESSAGE).distinct()
    elif channel == "call":
        tickets = tickets.filter(channel="call")
    elif channel in ("call-back", "callback"):
        tickets = tickets.filter(channel="callback")
    elif channel == "meeting":
        tickets = tickets.none()
    elif channel:
        raise ValidationError({"channel": "Use chat, call, call-back, or meeting."})
    product = (params.get("product") or "").strip().lower()
    if product in ("td", "tile_design"):
        tickets = tickets.filter(Q(product__iexact="tile_design") | Q(product__iexact="td") | Q(customer__products__contains=["tile_design"]))
    elif product == "cms":
        tickets = tickets.filter(Q(product__iexact="cms") | Q(customer__products__contains=["cms"]))
    elif product:
        raise ValidationError({"product": "Use cms or tile_design."})
    agent = params.get("agent")
    if agent:
        tickets = tickets.filter(assignee_id=agent)
    distributor = params.get("distributor")
    if distributor:
        if actor.distributor_id:
            raise ValidationError({"distributor": "Only FieldFlow360 filters by distributor."})
        if distributor == "direct":
            tickets = tickets.filter(origin__isnull=True)
        else:
            tickets = tickets.filter(origin_id=distributor)
    return tickets


def counts_for(actor, tickets, zone):
    rows = list(tickets)
    visible = [ticket for ticket in rows if column_for(actor, ticket, zone)]
    owned = [ticket for ticket in visible if not transferred_away(actor, ticket)]
    waiting = [
        ticket for ticket in owned
        if ticket.status in OPEN_STATUSES and first_reply_at(ticket) is None
        and waiting_anchor(ticket) <= timezone.now() - FIRST_REPLY
    ]
    payload = {
        "open_now": sum(1 for ticket in owned if ticket.status in OPEN_STATUSES),
        "waiting_over_10_min": len(waiting),
        "callbacks_today": sum(
            1 for ticket in owned
            if ticket.channel == "callback" and ticket.call_due_at
            and ticket.call_due_at.astimezone(ZoneInfo(zone)).date() == timezone.now().astimezone(ZoneInfo(zone)).date()
        ),
        "meetings_today": Meeting.objects.filter(
            ticket_id__in=[ticket.pk for ticket in owned],
            status="booked",
            starts_at__date=timezone.now().astimezone(ZoneInfo(zone)).date(),
        ).count(),
    }
    if actor.distributor_id:
        payload["with_ff360"] = sum(1 for ticket in visible if column_for(actor, ticket, zone) == "with_ff360")
    return payload


def board_payload(actor, params):
    zone = side_zone(actor)
    tickets = apply_filters(actor, board_tickets(actor), params)
    columns = {}
    for ticket in tickets:
        card = card_payload(actor, ticket, zone)
        if card["column"]:
            columns.setdefault(card["column"], []).append(card)
    payload = {
        "counts": counts_for(actor, board_tickets(actor), zone),
        "columns": columns,
        "warning": "",
        "phone_warning": "",
    }
    if actor.distributor_id is None:
        hours = popup_hours(CustomerOrganization.DefaultSide.FF360, None, None)
        available = User.objects.filter(
            is_active=True, distributor__isnull=True, presence=User.Presence.AVAILABLE,
            role__in=(Role.FF360_ADMIN, Role.FF360_AGENT),
        ).exists()
        if hours["is_open"] and not available:
            payload["warning"] = "FieldFlow360 is open and nobody is Available."
        record = FieldFlow360Hours.load()
        if record.phone and not record.phone_connected:
            payload["phone_warning"] = "Phone not connected"
        else:
            payload["phone_warning"] = ""
    return payload


def sorted_tickets(actor, tickets, params):
    tickets = apply_filters(actor, tickets, params)
    sort = params.get("sort") or "-last_activity"
    descending = sort.startswith("-")
    key = sort[1:] if descending else sort
    if key not in SORTS:
        raise ValidationError({"sort": "Sort by a list column."})
    order = ("-" if descending else "") + SORTS[key]
    return tickets.order_by(order, "-pk")


def list_rows(actor, params):
    return rows_for(actor, sorted_tickets(actor, board_tickets(actor), params))


def closed_page(actor, params):
    from .customer_services import page_customers
    from .ticket_services import SOLVED_REOPEN
    now = timezone.now()
    tickets = board_tickets(actor)
    # Solved tickets past the reopen window are closed even if nobody opened them since.
    Ticket.objects.filter(
        pk__in=tickets.filter(status=Ticket.Status.SOLVED, solved_at__lte=now - SOLVED_REOPEN).values("pk"),
    ).update(status=Ticket.Status.CLOSED, closed_at=now, close_reason="solved")
    page = page_customers(sorted_tickets(actor, tickets.filter(status=Ticket.Status.CLOSED), params), params)
    closed = page["results"]
    rows = rows_for(actor, closed)
    for row, ticket in zip(rows, closed):
        row["status"] = ticket.status
        row["closed_at"] = ticket.closed_at
        row["close_reason"] = ticket.close_reason
    page["results"] = rows
    return page


def rows_for(actor, tickets):
    zone = side_zone(actor)
    rows = []
    for ticket in tickets:
        card = card_payload(actor, ticket, zone)
        status = ticket.status
        if transferred_away(actor, ticket):
            status = "Solved by FieldFlow360" if ticket.status == Ticket.Status.SOLVED else "With FieldFlow360"
        rows.append({
            "id": ticket.pk,
            "number": ticket.number,
            "customer": card["customer"],
            "organization": card["organization"],
            "product": ticket.product,
            "channels": card["channels"],
            "status": status,
            "agent": card["agent_name"],
            "distributor": card["distributor"] if actor.distributor_id is None else None,
            "started_with": ticket.origin.name if ticket.origin_id else "FieldFlow360",
            "waiting_since": ticket.waiting_since,
            "last_activity": ticket.last_activity_at,
            "read_only": card["read_only"],
        })
    return rows


def csv_response(actor, params):
    if actor.role not in (Role.FF360_ADMIN, Role.DISTRIBUTOR_ADMIN):
        raise PermissionDenied()
    rows = list_rows(actor, params)
    buffer = StringIO()
    writer = csv.writer(buffer)
    header = ["number", "customer", "organization", "product", "channels", "status", "agent", "started_with", "waiting_since", "last_activity"]
    if actor.distributor_id is None:
        header.insert(7, "distributor")
    writer.writerow(header)
    for row in rows:
        values = [
            row["number"], row["customer"], row["organization"], row["product"],
            " ".join(row["channels"]), row["status"], row["agent"] or "",
        ]
        if actor.distributor_id is None:
            values.append(row["distributor"])
        values += [row["started_with"], row["waiting_since"] or "", row["last_activity"]]
        writer.writerow(values)
    response = HttpResponse(buffer.getvalue(), content_type="text/csv")
    response["Content-Disposition"] = 'attachment; filename="tickets.csv"'
    return response


def mark_closed_portals():
    from django.conf import settings
    cutoff = timezone.now() - timedelta(seconds=settings.PORTAL_OFFLINE_SECONDS)
    stale = User.objects.filter(
        is_active=True, portal_seen_at__lte=cutoff,
    ).exclude(presence=User.Presence.OFFLINE)
    return stale.update(presence=User.Presence.OFFLINE)


def email_unanswered_tickets():
    from django.conf import settings
    from django.core.mail import send_mail

    cutoff = timezone.now() - FIRST_REPLY
    tickets = Ticket.objects.filter(
        status__in=OPEN_STATUSES, no_reply_alerted_at__isnull=True,
    ).select_related("origin", "owner")
    sent = 0
    for ticket in tickets:
        started = waiting_anchor(ticket)
        if first_reply_at(ticket) is not None or started > cutoff:
            continue
        agents = User.objects.filter(is_active=True)
        if ticket.owner_id:
            agents = agents.filter(distributor_id=ticket.owner_id)
        else:
            agents = agents.filter(distributor__isnull=True, role__in=(Role.FF360_ADMIN, Role.FF360_AGENT))
        emails = [agent.email for agent in agents]
        if emails:
            send_mail(
                f"Ticket #{ticket.number} has no reply",
                f"Ticket #{ticket.number} has had no reply for 10 minutes.",
                settings.DEFAULT_FROM_EMAIL,
                emails,
                fail_silently=True,
            )
        ticket.no_reply_alerted_at = timezone.now()
        ticket.save(update_fields=["no_reply_alerted_at"])
        sent += 1
    return sent


def notification_payload(item):
    return {
        "id": item.pk,
        "kind": item.kind,
        "body": item.body,
        "sound": item.sound,
        "ticket_id": item.ticket_id,
        "created_at": item.created_at,
        "read_at": item.read_at,
    }
