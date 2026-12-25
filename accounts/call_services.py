import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from .help_services import active_distributor, next_ticket_number, popup_hours
from .hours_services import closed_days_for, hours_status, is_open_at, localize, next_opening
from .models import CallLog, CustomerOrganization, CustomerPerson, FieldFlow360Hours, Role, Ticket, TicketEntry, User

NOTE_REQUIRED = "Write a note, so the next person knows what was said."
PHONE_INVALID = "Enter a full phone number, with the area code."
OPEN = (Ticket.Status.NEW, Ticket.Status.OPEN, Ticket.Status.WAITING)
CALL_NOW_RED = timedelta(minutes=30)
FF360_CALL_CLOSE = timedelta(hours=2)


def phone_digits(value):
    return re.sub(r"\D", "", value or "")


def clean_phone(value, allow_blank=True):
    value = (value or "").strip()
    if not value:
        if allow_blank:
            return ""
        raise ValidationError({"phone": PHONE_INVALID})
    digits = phone_digits(value)
    if len(digits) < 10 or not re.fullmatch(r"[+\d ().-]+", value):
        raise ValidationError({"phone": PHONE_INVALID})
    return value


def ff360_phone():
    hours = FieldFlow360Hours.load()
    return hours, (hours.phone or "").strip()


def side_open(side, distributor):
    return popup_hours(side, distributor, None)


def schedule_for(side, distributor):
    if side == CustomerOrganization.DefaultSide.FF360:
        return FieldFlow360Hours.load(), None
    return distributor, distributor.pk


def call_screen(person, side):
    organization = person.organization
    distributor = active_distributor(organization)
    if side == CustomerOrganization.DefaultSide.DISTRIBUTOR and distributor is None:
        raise ValidationError({"side": "This organization has no active distributor."})
    hours = side_open(side, distributor)
    if side == CustomerOrganization.DefaultSide.FF360:
        record, number = ff360_phone()
        note = ""
        recorded = True
        name = "FieldFlow360"
    else:
        record = None
        number = (distributor.phone or "").strip()
        note = distributor.phone_note
        recorded = False
        name = distributor.name
    return {
        "side": side,
        "name": name,
        "phone": number,
        "note": note,
        "recorded": recorded,
        "connected": bool(record and record.phone_connected) if record else False,
        "greyed": bool(number) and not hours["is_open"],
        "available": bool(number),
        "hours": hours,
        "closed_line": f"We are closed · opens {hours['next_opens_at']}" if number and not hours["is_open"] else "",
        "callback_when": "first thing when they open" if not hours["is_open"] else "as soon as possible",
        "your_phone": person.phone,
    }


def open_call_ticket(person, side, channel):
    organization = person.organization
    distributor = active_distributor(organization)
    owner = None if side == CustomerOrganization.DefaultSide.FF360 else distributor
    return Ticket.objects.filter(
        person=person, channel=channel, owner=owner, status__in=OPEN,
    ).order_by("-pk").first()


def make_ticket(person, side, channel, subject, due=None, callback_phone=""):
    existing = open_call_ticket(person, side, channel)
    if existing:
        return existing, False
    organization = person.organization
    distributor = active_distributor(organization)
    owner = None if side == CustomerOrganization.DefaultSide.FF360 else distributor
    ticket = Ticket.objects.create(
        customer=organization, person=person, origin=owner, owner=owner,
        number=next_ticket_number(), subject=subject[:255], channel=channel,
        call_due_at=due, callback_phone=callback_phone, email_token=__import__("secrets").token_hex(16),
        popup_open=True,
    )
    from .chat_live import publish_board
    from .transfer_services import notify_side_available
    notify_side_available(ticket)
    publish_board(ticket)
    return ticket, True


def press_call_now(person, side):
    screen = call_screen(person, side)
    if not screen["available"]:
        raise ValidationError({"phone": "This side has no phone number."})
    subject = f"{person.name} is calling you"
    ticket, created = make_ticket(person, side, "call", subject)
    if side == CustomerOrganization.DefaultSide.FF360:
        lines = [
            f"We recognise you from {person.phone or 'your number'}. Calling from another phone? Say #{ticket.number}.",
        ]
    else:
        lines = [f"Tell them your reference: #{ticket.number}"]
    return {
        "created": created,
        "ticket_id": ticket.pk,
        "number": ticket.number,
        "phone": screen["phone"],
        "note": screen["note"],
        "recorded": screen["recorded"],
        "greyed": screen["greyed"],
        "lines": lines,
        "subject": ticket.subject,
    }


def due_time(person, side, when_value):
    distributor = active_distributor(person.organization)
    schedule, distributor_id = schedule_for(side, distributor)
    hours = side_open(side, distributor)
    closed = list(closed_days_for(distributor_id))
    zone = ZoneInfo(schedule.time_zone or "UTC")
    now = timezone.now().astimezone(zone)
    if (when_value or "").strip().lower() in ("", "asap", "as soon as possible"):
        if hours["is_open"]:
            return timezone.now(), "as soon as possible"
        opening = next_opening(schedule, {item.date for item in closed}, now)
        if opening is None:
            raise ValidationError({"when": "This side has no opening time."})
        return opening, "first thing when they open"
    try:
        moment = datetime.fromisoformat(when_value)
    except ValueError as error:
        raise ValidationError({"when": "Use as soon as possible or a time."}) from error
    if timezone.is_naive(moment):
        moment = timezone.make_aware(moment, zone)
    local = moment.astimezone(zone)
    if not is_open_at(schedule, {item.date for item in closed}, local):
        raise ValidationError({"when": "Choose a time inside their hours."})
    return moment, local.strftime("%H:%M")


def request_callback(person, side, phone, when_value, about):
    screen = call_screen(person, side)
    if not screen["available"]:
        raise ValidationError({"phone": "This side has no phone number."})
    number = clean_phone(phone, allow_blank=False)
    about = (about or "").strip()
    if not about:
        raise ValidationError({"about": "Say what it is about."})
    due, label = due_time(person, side, when_value)
    ticket, created = make_ticket(person, side, "callback", about, due=due, callback_phone=number)
    if not created and ticket.call_due_at != due:
        ticket.call_due_at = due
        ticket.callback_phone = number
        ticket.subject = about[:255]
        ticket.save(update_fields=["call_due_at", "callback_phone", "subject"])
    name = screen["name"]
    return {
        "created": created,
        "message": f"Done. {name} will call you · conversation #{ticket.number}",
        "ticket_id": ticket.pk,
        "number": ticket.number,
        "when": label,
        "phone": number,
    }


def require_distributor(actor):
    if actor.distributor_id is None:
        raise PermissionDenied()
    return actor.distributor


def own_people(actor):
    return CustomerPerson.objects.filter(
        is_active=True, organization__distributor_id=actor.distributor_id, organization__is_listed=True,
    ).select_related("organization")


def call_line(log, person_name):
    who = "called us" if log.direction == "inbound" else "we called"
    clock = log.happened_at.strftime("%H:%M")
    length = f" · {log.length_minutes} min" if log.length_minutes else ""
    edited = " · edited" if log.edited_at else ""
    author = log.author.full_name if log.author_id else ""
    return f"{person_name} {who} · {clock}{length} · logged by {author}{edited}".replace("  ", " ")


def apply_result(actor, ticket, result):
    if result == "resolved":
        ticket.status = Ticket.Status.SOLVED
        ticket.solved_at = timezone.now()
        ticket.waiting_since = None
        ticket.assignee = actor
        ticket.save(update_fields=["status", "solved_at", "waiting_since", "assignee"])
    else:
        ticket.status = Ticket.Status.OPEN
        ticket.assignee = actor
        ticket.save(update_fields=["status", "assignee"])
    TicketEntry.objects.create(
        ticket=ticket, kind=TicketEntry.Kind.STATUS, body=f"Status: {ticket.status}",
        author_name=actor.full_name, author_side=actor.distributor.name,
    )


def refuse_moved(ticket, actor):
    if ticket.origin_id == actor.distributor_id and ticket.owner_id is None:
        raise ValidationError({"ticket": "A call cannot be logged on a ticket moved to FieldFlow360."})


@transaction.atomic
def log_call(actor, data):
    require_distributor(actor)
    person = get_object_or_404(own_people(actor), pk=data["person_id"])
    talked = data["talked"]
    notes = (data.get("notes") or "").strip()
    if talked and not notes:
        raise ValidationError({"notes": NOTE_REQUIRED})
    result = data["result"]
    if result not in ("resolved", "not_resolved"):
        raise ValidationError({"result": "Use resolved or not_resolved."})
    direction = "inbound" if data["direction"] in ("inbound", "customer", "the customer called us") else "outbound"
    if data["direction"] not in ("inbound", "outbound", "customer", "us", "the customer called us", "we called the customer"):
        raise ValidationError({"direction": "Say who called."})
    ticket = None
    if data.get("ticket_id"):
        ticket = Ticket.objects.select_for_update().filter(pk=data["ticket_id"], person=person).first()
        if ticket is None or ticket.origin_id != actor.distributor_id:
            raise ValidationError({"ticket_id": "Choose one of this customer's open tickets."})
        refuse_moved(ticket, actor)
    else:
        ticket, _created = make_ticket(person, CustomerOrganization.DefaultSide.DISTRIBUTOR, "call", f"Call with {person.name}")
    happened = data.get("when") or timezone.now()
    log = CallLog.objects.create(
        ticket=ticket, author=actor, direction=direction, happened_at=happened,
        length_minutes=data.get("length_minutes"), talked=talked, notes=notes, result=result,
    )
    entry = TicketEntry.objects.create(
        ticket=ticket, kind=TicketEntry.Kind.CALL, body=call_line(log, person.name),
        author_name=actor.full_name, author_side=actor.distributor.name, author_user=actor,
    )
    log.entry = entry
    log.save(update_fields=["entry"])
    apply_result(actor, ticket, result)
    from .chat_live import publish_board
    publish_board(ticket)
    return log


def dial_sheet(actor, ticket):
    require_distributor(actor)
    if ticket.person_id is None or ticket.origin_id != actor.distributor_id:
        raise PermissionDenied()
    refuse_moved(ticket, actor)
    return {
        "ticket_id": ticket.pk,
        "person_id": ticket.person_id,
        "phone": ticket.person.phone,
        "direction": "we called the customer",
        "name": ticket.person.name,
    }


def edit_call(actor, log, data):
    if log.author_id != actor.pk:
        raise PermissionDenied()
    if "talked" in data:
        log.talked = data["talked"]
    if "notes" in data:
        log.notes = (data["notes"] or "").strip()
    if log.talked and not log.notes:
        raise ValidationError({"notes": NOTE_REQUIRED})
    if data.get("result"):
        if data["result"] not in ("resolved", "not_resolved"):
            raise ValidationError({"result": "Use resolved or not_resolved."})
        log.result = data["result"]
        apply_result(actor, log.ticket, log.result)
    if data.get("length_minutes") is not None:
        log.length_minutes = data["length_minutes"]
    log.edited_at = timezone.now()
    log.save()
    if log.entry_id:
        log.entry.body = call_line(log, log.ticket.person.name if log.ticket.person_id else "Customer")
        log.entry.save(update_fields=["body"])
    return log


def delete_call(actor, log):
    if log.author_id != actor.pk:
        raise PermissionDenied()
    zone = ZoneInfo(actor.distributor.time_zone or "UTC")
    if log.happened_at.astimezone(zone).date() != timezone.now().astimezone(zone).date():
        raise ValidationError({"call": "You can delete your own call only on the day it was logged."})
    entry = log.entry
    log.delete()
    if entry:
        entry.delete()


def close_due_ff360_calls():
    cutoff = timezone.now() - FF360_CALL_CLOSE
    closed = 0
    rows = Ticket.objects.filter(
        channel="call", owner__isnull=True, origin__isnull=True, created_at__lte=cutoff,
        status__in=OPEN, calls__isnull=True, phone_calls__isnull=True,
    )
    for ticket in rows:
        ticket.status = Ticket.Status.CLOSED
        ticket.closed_at = timezone.now()
        ticket.close_reason = "no_call"
        ticket.save(update_fields=["status", "closed_at", "close_reason"])
        closed += 1
    return closed


def call_is_red(ticket):
    if ticket.status not in OPEN or ticket.calls.exists():
        return False
    if ticket.channel == "call" and ticket.owner_id:
        return ticket.created_at <= timezone.now() - CALL_NOW_RED
    if ticket.channel == "callback" and ticket.call_due_at:
        return ticket.call_due_at <= timezone.now() - CALL_NOW_RED
    return False


def log_payload(log):
    return {
        "id": log.pk,
        "ticket_id": log.ticket_id,
        "direction": log.direction,
        "happened_at": log.happened_at,
        "length_minutes": log.length_minutes,
        "talked": log.talked,
        "notes": log.notes,
        "result": log.result,
        "edited": bool(log.edited_at),
        "line": log.entry.body if log.entry_id else "",
    }
