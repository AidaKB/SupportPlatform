from datetime import timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from .call_services import phone_digits
from .help_services import next_ticket_number, popup_hours
from .models import (
    CustomerOrganization, CustomerPerson, FieldFlow360Hours, PhoneCall, RememberedNumber,
    Role, Ticket, TicketEntry, User,
)

RING_SECONDS = 25
MATCH_DAYS = 7
UNMATCHED_KEEP = timedelta(days=30)
SUMMARY_WAIT = timedelta(minutes=3)
RECORDED_LINE = "This call is recorded"
OPEN = (Ticket.Status.NEW, Ticket.Status.OPEN, Ticket.Status.WAITING)
USE_QUO = "Use the QUO app for this call. QUO does not let the portal control calls."


def require_ff360(actor):
    if actor.distributor_id:
        raise PermissionDenied()
    return actor


def digits_of(value):
    return phone_digits(value)


def find_person(number):
    digits = digits_of(number)
    if not digits:
        return None
    remembered = RememberedNumber.objects.select_related("person", "person__organization").filter(digits=digits).first()
    if remembered and remembered.person.is_active:
        return remembered.person
    for person in CustomerPerson.objects.filter(is_active=True, organization__is_listed=True).select_related("organization"):
        if digits_of(person.phone) == digits:
            return person
    return None


def recent_ff360_ticket(person):
    since = timezone.now() - timedelta(days=MATCH_DAYS)
    open_tickets = Ticket.objects.filter(
        person=person, owner__isnull=True, status__in=OPEN, last_activity_at__gte=since,
    )
    preferred = open_tickets.filter(channel__in=("call", "callback")).order_by("-last_activity_at", "-pk").first()
    if preferred:
        return preferred
    return open_tickets.order_by("-last_activity_at", "-pk").first()


def new_ff360_ticket(person, subject, channel="call"):
    ticket = Ticket.objects.create(
        customer=person.organization if person else None,
        person=person,
        origin=None,
        owner=None,
        number=next_ticket_number(),
        subject=subject[:255],
        channel=channel,
        email_token=__import__("secrets").token_hex(16),
        popup_open=True,
    )
    from .chat_live import publish_board
    from .transfer_services import notify_side_available
    notify_side_available(ticket)
    publish_board(ticket)
    return ticket


def ticket_for_known_call(person, subject):
    ticket = recent_ff360_ticket(person)
    if ticket:
        return ticket
    return new_ff360_ticket(person, subject)


def free_agents():
    busy_ids = PhoneCall.objects.filter(status=PhoneCall.Status.ANSWERED, agent__isnull=False).values_list("agent_id", flat=True)
    return User.objects.filter(
        is_active=True, distributor__isnull=True, presence=User.Presence.AVAILABLE,
        role__in=(Role.FF360_AGENT, Role.FF360_ADMIN),
    ).exclude(pk__in=busy_ids)


def agent_line(user):
    call = PhoneCall.objects.filter(agent=user, status=PhoneCall.Status.ANSWERED).select_related("person", "ticket").first()
    if call:
        who = call.person.name if call.person_id else (call.from_number or "Unknown caller")
        return {"id": user.pk, "name": user.full_name, "state": "on a call", "with": who, "since": call.answered_at}
    if user.presence == User.Presence.AWAY:
        return {"id": user.pk, "name": user.full_name, "state": "away", "with": "", "since": None}
    if user.presence == User.Presence.AVAILABLE:
        return {"id": user.pk, "name": user.full_name, "state": "free", "with": "", "since": None}
    return {"id": user.pk, "name": user.full_name, "state": "offline", "with": "", "since": None}


def phone_desk():
    people = User.objects.filter(
        is_active=True, distributor__isnull=True, role__in=(Role.FF360_AGENT, Role.FF360_ADMIN),
    ).order_by("full_name")
    return {
        "rings": "the agents set in QUO's call flow" if quo_configured() else "every Available FF360 agent who is not on a call, for 25 seconds",
        "agents": [agent_line(user) for user in people],
    }


def publish_ring(call):
    from .chat_live import publish_portal
    payload = live_payload(call)
    for agent in free_agents():
        if agent.pk not in (call.declined_by or []):
            publish_portal(agent.pk, payload)


def live_payload(call):
    ticket = call.ticket
    person = call.person
    return {
        "type": "call",
        "id": call.pk,
        "status": call.status,
        "recorded_line": RECORDED_LINE,
        "from": person.name if person else (call.from_number or "Unknown caller"),
        "unknown": person is None,
        "organization": person.organization.name if person else "",
        "ticket_id": ticket.pk if ticket else None,
        "ticket_number": ticket.number if ticket else None,
        "direction": call.direction,
        "provider": call.provider,
    }


def call_line(call, customer=False):
    who = call.person.name if call.person_id else (call.from_number or "Unknown caller")
    direction = "called us" if call.direction == "inbound" else "we called"
    clock = (call.answered_at or call.started_at).strftime("%H:%M")
    minutes = max(1, round((call.length_seconds or 0) / 60)) if call.length_seconds else 0
    length = f" · {minutes} min" if minutes else ""
    if customer:
        return f"{who} {direction} · {clock}{length}"
    agent = call.agent.full_name if call.agent_id else ""
    logged = f" · {agent}" if agent else ""
    media = "summary coming" if not call.summary else call.summary
    return f"{who} {direction} · {clock}{length}{logged} · {media}"


def attach_entry(call):
    if not call.ticket_id:
        return
    body = call_line(call)
    if call.entry_id:
        call.entry.body = body
        call.entry.save(update_fields=["body"])
        return
    entry = TicketEntry.objects.create(
        ticket=call.ticket, kind=TicketEntry.Kind.CALL, body=body,
        author_name=call.agent.full_name if call.agent_id else "FieldFlow360",
        author_side="FieldFlow360", author_user=call.agent,
    )
    call.entry = entry
    call.save(update_fields=["entry"])
    from .chat_live import publish_board
    publish_board(call.ticket)


def mark_alert(ticket, kind, text):
    if ticket is None:
        return
    ticket.call_alert = kind
    ticket.call_alert_text = text
    ticket.channel = ticket.channel or "call"
    ticket.last_activity_at = timezone.now()
    ticket.save(update_fields=["call_alert", "call_alert_text", "channel", "last_activity_at"])
    from .chat_live import publish_board
    publish_board(ticket)


def ensure_connected():
    hours = FieldFlow360Hours.load()
    if not hours.phone_connected or not (hours.phone or "").strip():
        raise ValidationError({"phone": "Phone not connected"})
    return hours


@transaction.atomic
def start_incoming(from_number, voicemail_text="", provider_call_id=None):
    expire_rings()
    hours = ensure_connected()
    person = find_service_caller(from_number) if provider_call_id else find_person(from_number)
    ticket = None
    unmatched = person is None
    if person:
        ticket = ticket_for_known_call(person, f"{person.name} is calling you")
    call = PhoneCall.objects.create(
        ticket=ticket, person=person, direction="inbound", from_number=from_number,
        unmatched=unmatched, ring_until=timezone.now() + timedelta(seconds=RING_SECONDS),
        provider_call_id=provider_call_id,
    )
    open_hours = popup_hours(CustomerOrganization.DefaultSide.FF360, None, None)["is_open"]
    if not open_hours:
        return finish_unanswered(call, PhoneCall.Status.CLOSED, hours.closed_message, voicemail_text)
    if not free_agents().exists():
        return finish_unanswered(call, PhoneCall.Status.BUSY, hours.busy_message, voicemail_text)
    publish_ring(call)
    return call


def finish_unanswered(call, status, spoken, voicemail_text=""):
    call.status = PhoneCall.Status.VOICEMAIL if voicemail_text else (
        PhoneCall.Status.MISSED if status == PhoneCall.Status.RINGING else status
    )
    if voicemail_text:
        call.status = PhoneCall.Status.VOICEMAIL
        call.recording = call.recording or "recorded"
        call.transcript = voicemail_text
    elif status in (PhoneCall.Status.BUSY, PhoneCall.Status.CLOSED):
        call.status = status
    else:
        call.status = PhoneCall.Status.MISSED
    call.ended_at = timezone.now()
    call.save()
    if call.unmatched:
        return call
    if call.ticket_id:
        if call.status == PhoneCall.Status.VOICEMAIL:
            mark_alert(call.ticket, "voicemail", voicemail_text[:255])
        elif call.status == PhoneCall.Status.MISSED:
            mark_alert(call.ticket, "missed", f"Missed call from {call.person.name if call.person_id else call.from_number} · call back")
        attach_entry(call)
    call.spoken = spoken
    return call


def expire_rings():
    due = list(PhoneCall.objects.filter(status=PhoneCall.Status.RINGING, ring_until__lte=timezone.now()))
    hours = FieldFlow360Hours.load()
    for call in due:
        finish_unanswered(call, PhoneCall.Status.MISSED, hours.busy_message)
    return len(due)


def live_for(actor):
    require_ff360(actor)
    expire_rings()
    ringing = []
    if actor.presence == User.Presence.AVAILABLE and not PhoneCall.objects.filter(agent=actor, status=PhoneCall.Status.ANSWERED).exists():
        for call in PhoneCall.objects.filter(status=PhoneCall.Status.RINGING).select_related("person", "person__organization", "ticket"):
            if actor.pk not in (call.declined_by or []):
                ringing.append(live_payload(call))
    current = PhoneCall.objects.filter(agent=actor, status=PhoneCall.Status.ANSWERED).select_related("person", "ticket").first()
    return {
        "recorded_line": RECORDED_LINE,
        "ringing": ringing,
        "current": None if current is None else live_payload(current),
        "agents": phone_desk()["agents"],
    }


@transaction.atomic
def answer_call(actor, call_id):
    require_ff360(actor)
    expire_rings()
    call = PhoneCall.objects.select_for_update().filter(pk=call_id).first()
    if call is None:
        raise ValidationError({"call": "This call is not ringing."})
    if call.provider == "quo":
        raise ValidationError({"call": USE_QUO})
    if call.status != PhoneCall.Status.RINGING:
        name = call.agent.full_name if call.agent_id else "someone"
        raise ValidationError({"call": f"Answered by {name}"})
    if actor.presence != User.Presence.AVAILABLE:
        raise PermissionDenied()
    if PhoneCall.objects.filter(agent=actor, status=PhoneCall.Status.ANSWERED).exists():
        raise ValidationError({"call": "You are already on a call."})
    call.status = PhoneCall.Status.ANSWERED
    call.agent = actor
    call.answered_at = timezone.now()
    call.save(update_fields=["status", "agent", "answered_at"])
    if call.ticket_id:
        call.ticket.assignee = actor
        if call.ticket.status == Ticket.Status.NEW:
            call.ticket.status = Ticket.Status.OPEN
        call.ticket.call_alert = ""
        call.ticket.call_alert_text = ""
        call.ticket.save(update_fields=["assignee", "status", "call_alert", "call_alert_text"])
    from .chat_live import publish_board, publish_portal
    if call.ticket_id:
        publish_board(call.ticket)
    for agent in User.objects.filter(is_active=True, distributor__isnull=True):
        publish_portal(agent.pk, {"type": "call", "id": call.pk, "status": "answered", "answered_by": actor.full_name})
    return call


@transaction.atomic
def decline_call(actor, call_id):
    require_ff360(actor)
    call = PhoneCall.objects.select_for_update().filter(pk=call_id, status=PhoneCall.Status.RINGING).first()
    if call is None:
        raise ValidationError({"call": "This call is not ringing."})
    declined = list(call.declined_by or [])
    if actor.pk not in declined:
        declined.append(actor.pk)
        call.declined_by = declined
        call.save(update_fields=["declined_by"])
    still_ringing = free_agents().exclude(pk__in=declined)
    if not still_ringing.exists():
        hours = FieldFlow360Hours.load()
        return finish_unanswered(call, PhoneCall.Status.MISSED, hours.busy_message)
    return call


@transaction.atomic
def end_call(actor, call_id):
    require_ff360(actor)
    call = PhoneCall.objects.select_for_update().filter(pk=call_id, agent=actor, status=PhoneCall.Status.ANSWERED).first()
    if call is None:
        raise ValidationError({"call": "You are not on this call."})
    if call.provider == "quo":
        raise ValidationError({"call": USE_QUO})
    call.status = PhoneCall.Status.ENDED
    call.ended_at = timezone.now()
    start = call.answered_at or call.started_at
    call.length_seconds = max(1, int((call.ended_at - start).total_seconds()))
    call.summary_ready_at = call.ended_at + SUMMARY_WAIT
    call.save()
    attach_entry(call)
    return call


@transaction.atomic
def save_result(actor, call_id, notes, result):
    require_ff360(actor)
    call = PhoneCall.objects.select_for_update().filter(pk=call_id, agent=actor).first()
    if call is None or call.status != PhoneCall.Status.ENDED:
        raise ValidationError({"call": "Finish the call first."})
    call.notes = (notes or "").strip()
    if result:
        if result not in ("resolved", "not_resolved"):
            raise ValidationError({"result": "Use resolved or not_resolved."})
        call.result = result
        if call.ticket_id:
            ticket = call.ticket
            if result == "resolved":
                ticket.status = Ticket.Status.SOLVED
                ticket.solved_at = timezone.now()
            else:
                ticket.status = Ticket.Status.OPEN
            ticket.assignee = actor
            ticket.save(update_fields=["status", "solved_at", "assignee"])
    call.save(update_fields=["notes", "result"])
    attach_entry(call)
    return call


@transaction.atomic
def start_outbound(actor, ticket=None, person=None):
    require_ff360(actor)
    ensure_connected()
    if quo_configured():
        raise ValidationError({"call": USE_QUO})
    if PhoneCall.objects.filter(agent=actor, status=PhoneCall.Status.ANSWERED).exists():
        raise ValidationError({"call": "You are already on a call."})
    if ticket is None and person is None:
        raise ValidationError({"ticket": "Choose a ticket or a customer."})
    if ticket is not None:
        if ticket.owner_id is not None:
            raise PermissionDenied()
        person = ticket.person
    if ticket is None:
        ticket = recent_ff360_ticket(person) or new_ff360_ticket(person, f"Call with {person.name}")
    call = PhoneCall.objects.create(
        ticket=ticket, person=person, agent=actor, direction="outbound",
        from_number=ticket.callback_phone or (person.phone if person else ""), status=PhoneCall.Status.ANSWERED,
        answered_at=timezone.now(),
    )
    ticket.assignee = actor
    if ticket.status == Ticket.Status.NEW:
        ticket.status = Ticket.Status.OPEN
    ticket.save(update_fields=["assignee", "status"])
    return call


def unmatched_rows():
    expire_rings()
    rows = []
    for call in PhoneCall.objects.filter(unmatched=True, hidden=False).select_related("agent"):
        rows.append({
            "id": call.pk,
            "when": call.started_at,
            "from": call.from_number,
            "agent": call.agent.full_name if call.agent_id else "",
            "length_seconds": call.length_seconds,
            "summary": call.summary or call.transcript or "",
            "recordings": recording_links(call),
        })
    return rows


@transaction.atomic
def apply_link(call, ticket, person, remember):
    call.ticket = ticket
    call.person = person
    call.unmatched = False
    call.save(update_fields=["ticket", "person", "unmatched"])
    if remember and person and call.from_number:
        RememberedNumber.objects.update_or_create(
            digits=digits_of(call.from_number),
            defaults={"person": person, "phone": call.from_number},
        )
    attach_entry(call)
    return call


@transaction.atomic
def link_unmatched(actor, call_id, data):
    require_ff360(actor)
    call = PhoneCall.objects.select_for_update().filter(pk=call_id, unmatched=True, hidden=False).first()
    if call is None:
        raise ValidationError({"call": "This unmatched call was not found."})
    extra_ids = [item for item in (data.get("call_ids") or []) if item != call.pk]
    extras = list(PhoneCall.objects.select_for_update().filter(pk__in=extra_ids, unmatched=True, hidden=False))
    if len(extras) != len(set(extra_ids)):
        raise ValidationError({"call_ids": "Choose unmatched calls that are still in the list."})
    if data.get("not_a_customer"):
        now = timezone.now()
        for row in [call, *extras]:
            row.hidden = True
            row.hidden_at = now
            row.save(update_fields=["hidden", "hidden_at"])
        return call
    ticket = None
    person = None
    if data.get("ticket_number"):
        ticket = Ticket.objects.filter(number=data["ticket_number"], owner__isnull=True).first()
        if ticket is None:
            raise ValidationError({"ticket_number": "Choose a FieldFlow360 ticket."})
        person = ticket.person
    elif data.get("person_id"):
        person = CustomerPerson.objects.filter(pk=data["person_id"], is_active=True).first()
        if person is None:
            raise ValidationError({"person_id": "Choose a customer."})
        if data.get("new_ticket"):
            ticket = new_ff360_ticket(person, f"Call with {person.name}")
        else:
            ticket = recent_ff360_ticket(person) or new_ff360_ticket(person, f"Call with {person.name}")
    else:
        raise ValidationError({"link": "Link to a ticket, a customer, or mark not a customer."})
    apply_link(call, ticket, person, data.get("remember"))
    for row in extras:
        apply_link(row, ticket, person, data.get("remember"))
    return call


@transaction.atomic
def purge_hidden_calls():
    from .retention_services import call_files, delete_stored_files
    cutoff = timezone.now() - UNMATCHED_KEEP
    due = PhoneCall.objects.filter(hidden=True, hidden_at__lte=cutoff)
    delete_stored_files(call_files(due))
    return due.delete()[0]


def fill_due_summaries():
    ready = 0
    # Calls from the real phone service wait for its own recording, transcript and summary.
    for call in PhoneCall.objects.filter(
        status=PhoneCall.Status.ENDED, summary="", summary_ready_at__lte=timezone.now(),
        provider_call_id__isnull=True,
    ):
        if not call.recording_deleted_at:
            call.recording = call.recording or "recorded"
        call.transcript = call.transcript or call.notes or "Transcript coming from the phone service."
        call.summary = call.summary or "Call summary coming from the phone service."
        call.save(update_fields=["recording", "transcript", "summary"])
        attach_entry(call)
        ready += 1
    return ready


def quo_configured():
    from django.conf import settings
    return bool(settings.QUO_WEBHOOK_SECRET)


def service_configured():
    from django.conf import settings
    return bool(settings.PHONE_WEBHOOK_SECRET) or quo_configured()


def find_service_caller(number):
    """Phone services send +1 numbers; profiles often hold the 10-digit form."""
    person = find_person(number)
    if person:
        return person
    digits = digits_of(number)
    if len(digits) == 11 and digits.startswith("1"):
        return find_person(digits[1:])
    if len(digits) == 10:
        return find_person("1" + digits)
    return None


def save_service_media(call, data):
    if data.get("recording") and not call.recording_deleted_at:
        call.recording = data["recording"]
    for field in ("transcript", "summary"):
        if data.get(field):
            setattr(call, field, data[field])
    call.save(update_fields=["recording", "transcript", "summary"])
    attach_entry(call)
    return call


def service_answered(call, data):
    if call.status == PhoneCall.Status.ANSWERED:
        return call
    agent = User.objects.filter(
        email__iexact=data.get("agent_email") or "", is_active=True, distributor__isnull=True,
        role__in=(Role.FF360_AGENT, Role.FF360_ADMIN),
    ).first()
    if agent is None:
        raise ValidationError({"agent_email": "Choose an active FieldFlow360 agent."})
    if call.status not in (PhoneCall.Status.RINGING, PhoneCall.Status.MISSED):
        raise ValidationError({"call": "This call is already finished."})
    # The phone service already connected this agent, so its report wins over the local ring timer.
    call.status = PhoneCall.Status.ANSWERED
    call.agent = agent
    call.answered_at = timezone.now()
    call.ended_at = None
    call.save(update_fields=["status", "agent", "answered_at", "ended_at"])
    from .chat_live import publish_board, publish_portal
    if call.ticket_id:
        call.ticket.assignee = agent
        if call.ticket.status == Ticket.Status.NEW:
            call.ticket.status = Ticket.Status.OPEN
        call.ticket.call_alert = ""
        call.ticket.call_alert_text = ""
        call.ticket.save(update_fields=["assignee", "status", "call_alert", "call_alert_text"])
        publish_board(call.ticket)
    for other in User.objects.filter(is_active=True, distributor__isnull=True):
        publish_portal(other.pk, {"type": "call", "id": call.pk, "status": "answered", "answered_by": agent.full_name})
    return call


def service_ended(call, data):
    if call.status == PhoneCall.Status.ANSWERED:
        call = end_call(call.agent, call.pk)
    elif call.status == PhoneCall.Status.RINGING:
        return finish_unanswered(call, PhoneCall.Status.MISSED, FieldFlow360Hours.load().busy_message)
    if call.status == PhoneCall.Status.ENDED and data.get("length_seconds") is not None:
        call.length_seconds = data["length_seconds"]
        call.save(update_fields=["length_seconds"])
        attach_entry(call)
    return call


def service_voicemail(call, data):
    text = (data.get("transcript") or "").strip()
    if not text:
        raise ValidationError({"transcript": "Send the voicemail text."})
    if call.status in (PhoneCall.Status.ANSWERED, PhoneCall.Status.ENDED):
        raise ValidationError({"call": "This call was answered."})
    if call.recording_deleted_at:
        return call
    call.recording = data.get("recording") or call.recording
    return finish_unanswered(call, call.status, "", text)


@transaction.atomic
def receive_service_event(data):
    """Apply one event from the phone service. Returns (call, created)."""
    event = data["event"]
    call_id = data["call_id"]
    # Serialize events so a retried delivery cannot create the same call twice.
    FieldFlow360Hours.load()
    FieldFlow360Hours.objects.select_for_update().get(pk=1)
    call = PhoneCall.objects.select_for_update().filter(provider_call_id=call_id).first()
    if call and call.provider:
        raise ValidationError({"call_id": "This call belongs to QUO."})
    if event == "incoming":
        if call:
            return call, False
        if not (data.get("from_number") or "").strip():
            raise ValidationError({"from_number": "Send the caller's number."})
        return start_incoming(data["from_number"].strip(), provider_call_id=call_id), True
    if call is None:
        raise ValidationError({"call_id": "This call was not found."})
    handlers = {
        "answered": service_answered,
        "ended": service_ended,
        "voicemail": service_voicemail,
        "media": save_service_media,
    }
    return handlers[event](call, data), False


def recording_links(call):
    """Download links for the audio files stored for this call."""
    if not call.provider or not call.recording or call.recording_deleted_at:
        return []
    from django.urls import reverse
    return [
        {
            "id": item.pk,
            "url": reverse("ff360-call-recording", args=[call.pk, item.pk]),
            "length_seconds": item.length_seconds,
        }
        for item in call.recordings.all()
    ]


def call_payload(call):
    from .retention_services import recording_text
    links = recording_links(call)
    return {
        "id": call.pk,
        "status": call.status,
        "ticket_id": call.ticket_id,
        "direction": call.direction,
        "from": call.from_number,
        "agent": call.agent.full_name if call.agent_id else None,
        "answered_by": call.agent.full_name if call.agent_id else None,
        "length_seconds": call.length_seconds,
        "notes": call.notes,
        "result": call.result,
        "provider": call.provider,
        "recording": links[0]["url"] if links else recording_text(call),
        "recordings": links,
        "recording_deleted": bool(call.recording_deleted_at),
        "transcript": call.transcript,
        "summary": call.summary or ("summary coming" if call.status == PhoneCall.Status.ENDED else ""),
        "unmatched": call.unmatched,
        "recorded_line": RECORDED_LINE,
    }
