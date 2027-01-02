"""Receive QUO call webhooks and keep the matching PhoneCall records up to date.

QUO runs the call itself. This module only records what QUO reports.
"""
import base64
import binascii
import hashlib
import hmac
import logging
import time
import uuid
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.core.files.storage import default_storage
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework.exceptions import APIException, PermissionDenied, ValidationError

from . import phone_services, quo_client
from .chat_live import publish_board, publish_portal
from .models import FieldFlow360Hours, PhoneCall, PhoneRecording, QuoDelivery, Role, Ticket, User
from .quo_client import QuoError
from .retention_services import recording_cutoff

logger = logging.getLogger(__name__)

PROVIDER = "quo"
EVENTS = (
    "call.ringing", "call.answered", "call.completed", "call.ended", "call.missed",
    "call.recording.completed", "call.transcript.completed", "call.summary.completed",
    "call.voicemail.completed",
)
ARTIFACTS = ("call.transcript.completed", "call.summary.completed")
MAX_SKEW_SECONDS = 300
# QUO decides how long a call rings. This only clears a call whose final event never arrived.
RING_SAFETY = timedelta(minutes=5)
DELIVERY_KEEP = timedelta(days=30)
Status = PhoneCall.Status
LIVE = (Status.RINGING, Status.ANSWERED)


class RetryLater(APIException):
    status_code = 503
    default_detail = "Try this delivery again later."


# Signature

def configured():
    return bool(settings.QUO_WEBHOOK_SECRET)


def signing_key():
    secret = settings.QUO_WEBHOOK_SECRET.strip().removeprefix("whsec_")
    try:
        key = base64.b64decode(secret + "=" * (-len(secret) % 4), validate=True)
    except (binascii.Error, ValueError):
        key = b""
    if not key:
        raise PermissionDenied("QUO is not configured.")
    return key


def sign(delivery_id, timestamp, body):
    content = f"{delivery_id}.{timestamp}.".encode() + body
    return "v1," + base64.b64encode(hmac.new(signing_key(), content, hashlib.sha256).digest()).decode()


def verify(delivery_id, timestamp, signatures, body):
    if not configured():
        raise PermissionDenied("QUO is not configured.")
    if not delivery_id or not timestamp or not signatures or len(delivery_id) > 128:
        raise PermissionDenied("Missing QUO signature headers.")
    if not (timestamp.isascii() and timestamp.isdigit()) or len(timestamp) > 12:
        raise PermissionDenied("Invalid QUO timestamp.")
    if abs(time.time() - int(timestamp)) > MAX_SKEW_SECONDS:
        raise PermissionDenied("The QUO timestamp is too old.")
    expected = sign(delivery_id, timestamp, body).encode()
    if not any(hmac.compare_digest(expected, item.encode()) for item in signatures.split()):
        raise PermissionDenied("Invalid QUO signature.")


# Parsing helpers

def as_dict(value):
    return value if isinstance(value, dict) else {}


def as_list(value):
    return value if isinstance(value, list) else []


def text(value):
    return value.replace("\x00", "").strip() if isinstance(value, str) else ""


def moment(value):
    try:
        parsed = parse_datetime(value) if isinstance(value, str) else None
    except ValueError:
        return None
    return parsed if parsed and timezone.is_aware(parsed) else None


def seconds(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 7 * 24 * 3600:
        return None
    return round(value)


def number_key(value):
    digits = phone_services.digits_of(text(value))
    return "1" + digits if len(digits) == 10 else digits


def same_number(left, right):
    return bool(number_key(left)) and number_key(left) == number_key(right)


def first_number(values):
    return next((text(item)[:64] for item in as_list(values) if text(item)), "")


# Lookups in the QUO API

def lookup(fetch, *args, required=False):
    """Ask QUO for extra detail. Temporary failures make QUO retry the delivery."""
    if not quo_client.api_configured():
        if required:
            raise RetryLater("This call is not known yet.")
        return None
    try:
        return fetch(*args)
    except QuoError as error:
        if error.temporary:
            raise RetryLater() from error
        logger.warning("QUO lookup failed: %s", error)
        return None


def find_agent(user_id):
    user_id = text(user_id)
    if not user_id.startswith("US"):
        return None
    email = lookup(quo_client.user_email, user_id)
    if not email:
        return None
    return User.objects.filter(
        email__iexact=email, is_active=True, distributor__isnull=True,
        role__in=(Role.FF360_AGENT, Role.FF360_ADMIN),
    ).first()


def ff360_number_id(phone):
    key = f"quo-number:{number_key(phone)}"
    found = cache.get(key)
    if found is None:
        numbers = lookup(quo_client.list_phone_numbers) or []
        found = next((item.get("id", "") for item in numbers if same_number(item.get("phoneNumber"), phone)), "")
        if found:
            cache.set(key, found, 3600)
    return found


def from_api_call(detail, phone):
    """Turn a GET /calls/{id} answer into the shape of a call.completed event."""
    parties = [as_dict(item) for item in as_list(detail.get("participants"))]
    outside = [
        item.get("phoneNumber") for item in parties
        if not item.get("actorId") and not same_number(item.get("phoneNumber"), phone)
    ]
    inside = [item.get("phoneNumber") for item in parties if item.get("phoneNumber") not in outside]
    status = detail.get("status")
    if detail.get("aiHandled"):
        status = "ai-handled"
    elif status == "completed":
        status = "answered" if detail.get("answeredAt") else "unanswered"
    resource = {**detail, "status": status, "hasVoicemail": bool(detail.get("voicemail"))}
    context = {
        "phoneNumberId": detail.get("phoneNumberId"),
        "userId": detail.get("initiatedBy") or "",
        "participants": {"workspace": inside, "external": outside},
    }
    return resource, context


# Text for the ticket

def summary_text(resource):
    lines = [text(item) for item in as_list(resource.get("summary")) if text(item)]
    steps = [text(item) for item in as_list(resource.get("nextSteps")) if text(item)]
    if steps:
        lines += ["Next steps:", *[f"- {step}" for step in steps]]
    return "\n".join(lines)


def transcript_text(call, dialogue, names):
    lines = []
    for entry in dialogue:
        words = text(entry.get("content"))
        if not words:
            continue
        speaker_id = text(entry.get("userId") or entry.get("actorId"))
        identifier = text(entry.get("identifier"))
        if speaker_id:
            speaker = names.get(speaker_id) or "FieldFlow360"
        elif call.person_id and (not identifier or same_number(identifier, call.from_number)):
            speaker = call.person.name
        else:
            speaker = identifier or "Caller"
        lines.append(f"{speaker}: {words}")
    return "\n".join(lines)


# Preparing a delivery, outside the database lock

def audio_items(kind, call_id, resource):
    if kind == "call.voicemail.completed":
        rows = [{
            "id": text(resource.get("voicemailId")) or text(resource.get("id")) or f"voicemail-{call_id}",
            "url": resource.get("recordingUrl"), "duration": resource.get("duration"),
            "startTime": resource.get("createdAt"),
        }]
    elif kind == "call.recording.completed":
        rows = [as_dict(item) for item in as_list(resource.get("recordings"))]
        if not rows:
            rows = [item for item in lookup(quo_client.get_recordings, call_id) or [] if item.get("status") == "completed"]
    else:
        return []
    items = []
    for index, row in enumerate(rows):
        if not text(row.get("url")):
            continue
        key = text(row.get("id")) or f"part-{text(row.get('startTime')) or index}"
        items.append({
            "key": key[:128], "url": text(row["url"]), "type": text(row.get("type")),
            "length": seconds(row.get("duration")), "started": moment(row.get("startTime")),
        })
    return items


def fresh_audio_url(kind, call_id, key):
    if kind == "call.voicemail.completed":
        detail = lookup(quo_client.get_call, call_id, "voicemail") or {}
        return text(as_dict(detail.get("voicemail")).get("recordingUrl"))
    rows = lookup(quo_client.get_recordings, call_id) or []
    return next((text(item.get("url")) for item in rows if item.get("id") == key), "")


def fetch_audio(kind, call_id, item, download):
    name = uuid.uuid4().hex
    try:
        return download(item["url"], name, item["type"])
    except QuoError as error:
        url = fresh_audio_url(kind, call_id, item["key"]) if error.status in (401, 403, 404, 410) else ""
        if not url or url == item["url"]:
            raise RetryLater("The recording could not be downloaded.") from error
    try:
        return download(url, name, item["type"])
    except QuoError as error:
        raise RetryLater("The recording could not be downloaded.") from error


def belongs_here(context, phone):
    inside = [item for item in as_list(as_dict(context.get("participants")).get("workspace")) if text(item)]
    if inside:
        return any(same_number(item, phone) for item in inside)
    number_id = text(context.get("phoneNumberId"))
    if number_id and quo_client.api_configured():
        return number_id == ff360_number_id(phone)
    # Without detail, rely on the webhook subscription being limited to FieldFlow360's number.
    return True


def quo_user_for(kind, resource, context, direction, call_id):
    if direction == "outbound":
        return resource.get("answeredByUserId") or resource.get("initiatedBy") or context.get("userId")
    if resource.get("answeredByUserId") or resource.get("answeredBy"):
        return resource.get("answeredByUserId") or resource.get("answeredBy")
    if kind in ("call.completed", "call.ended") and resource.get("status") == "answered":
        return (lookup(quo_client.get_call, call_id) or {}).get("answeredBy")
    return None


def was_answered(resource):
    status = resource.get("status")
    if status in ("answered", "ai-handled"):
        return True
    return status == "unknown" and bool(resource.get("answeredAt"))


def prepare(kind, call_id, resource, context, existing, phone):
    plan = {"kind": kind, "resource": resource, "context": context, "agent": None, "names": {}, "dialogue": []}
    direction = existing.direction if existing else direction_of(kind, resource)
    if kind in ARTIFACTS:
        if resource.get("processingStatus") != "completed":
            return None
        if existing is None:
            detail = lookup(quo_client.get_call, call_id, required=True)
            if not detail:
                return None
            plan["resource"], plan["context"] = from_api_call(detail, phone)
            plan["kind"] = "call.completed" if detail.get("completedAt") else "call.answered"
            direction = direction_of(plan["kind"], plan["resource"])
        if kind == "call.summary.completed":
            plan["summary"] = summary_text(resource)
            plan["agent_hint"] = resource.get("answeredByUserId")
        else:
            dialogue = as_list(resource.get("dialogue"))
            segments = [item for item in lookup(quo_client.get_transcripts, call_id) or [] if item.get("status") == "completed"]
            if len(segments) > 1:
                dialogue = [entry for item in segments for entry in as_list(item.get("dialogue"))]
            plan["dialogue"] = [as_dict(entry) for entry in dialogue]
            for speaker in {text(e.get("userId") or e.get("actorId")) for e in plan["dialogue"]} - {""}:
                agent = find_agent(speaker)
                if agent:
                    plan["names"][speaker] = agent.full_name
    if kind == "call.voicemail.completed":
        plan["context"] = {**context, "participants": {
            "workspace": as_list(as_dict(context.get("participants")).get("workspace")) or [resource.get("to")],
            "external": as_list(as_dict(context.get("participants")).get("external")) or [resource.get("from")],
        }}
    needs_agent = existing is None or not existing.agent_id
    answered = plan["kind"] in ("call.answered", "call.recording.completed") or (
        plan["kind"] in ("call.completed", "call.ended") and was_answered(plan["resource"])
    )
    if needs_agent and (answered or direction == "outbound"):
        user_id = plan.get("agent_hint") or quo_user_for(plan["kind"], plan["resource"], plan["context"], direction, call_id)
        plan["agent"] = find_agent(user_id)
    return plan


def direction_of(kind, resource):
    if kind == "call.missed":
        return "inbound"
    return "outbound" if resource.get("direction") == "outgoing" else "inbound"


# Applying a delivery, inside the database lock

def caller_name(call):
    return call.person.name if call.person_id else (call.from_number or "Unknown caller")


def match_caller(number, direction):
    if direction == "outbound" and number_key(number):
        # An agent calling back uses the number saved on the callback request.
        since = timezone.now() - timedelta(days=phone_services.MATCH_DAYS)
        callbacks = Ticket.objects.filter(
            owner__isnull=True, status__in=phone_services.OPEN, last_activity_at__gte=since,
            person__is_active=True,
        ).exclude(callback_phone="").select_related("person").order_by("-last_activity_at", "-pk")
        for ticket in callbacks:
            if same_number(ticket.callback_phone, number):
                return ticket.person, ticket
    person = phone_services.find_service_caller(number)
    if person is None:
        return None, None
    subject = f"{person.name} is calling you" if direction == "inbound" else f"Call with {person.name}"
    return person, phone_services.ticket_for_known_call(person, subject)


def create_call(call_id, plan):
    resource = plan["resource"]
    direction = direction_of(plan["kind"], resource)
    number = first_number(as_dict(plan["context"].get("participants")).get("external"))
    person, ticket = match_caller(number, direction)
    started = moment(resource.get("createdAt")) or timezone.now()
    return PhoneCall.objects.create(
        ticket=ticket, person=person, direction=direction, from_number=number, unmatched=person is None,
        provider=PROVIDER, provider_call_id=call_id, started_at=started, ring_until=started + RING_SAFETY,
    )


def fill_late_caller(call, plan):
    number = first_number(as_dict(plan["context"].get("participants")).get("external"))
    if call.from_number or not number:
        return
    call.from_number = number
    if call.unmatched and not call.hidden:
        person, ticket = match_caller(number, call.direction)
        if person:
            call.person, call.ticket, call.unmatched = person, ticket, False


def tell_agents(call, status, answered_by=""):
    payload = {"type": "call", "id": call.pk, "status": status, "answered_by": answered_by}
    for agent_id in User.objects.filter(is_active=True, distributor__isnull=True).values_list("pk", flat=True):
        publish_portal(agent_id, payload)


def give_ticket(call):
    if not call.ticket_id or call.hidden:
        return
    ticket = call.ticket
    if call.agent_id:
        ticket.assignee = call.agent
    if ticket.status == Ticket.Status.NEW:
        ticket.status = Ticket.Status.OPEN
    ticket.call_alert = ""
    ticket.call_alert_text = ""
    ticket.save(update_fields=["assignee", "status", "call_alert", "call_alert_text"])
    publish_board(ticket)


def alert(call):
    if not call.ticket_id or call.unmatched or call.direction != "inbound":
        return
    if call.status == Status.VOICEMAIL:
        phone_services.mark_alert(call.ticket, "voicemail", (call.transcript or f"Voicemail from {caller_name(call)}")[:255])
    elif call.status == Status.MISSED:
        phone_services.mark_alert(call.ticket, "missed", f"Missed call from {caller_name(call)} · call back"[:255])


def set_length(call, resource):
    length = seconds(resource.get("duration"))
    if length is None and call.answered_at and call.ended_at:
        length = max(0, int((call.ended_at - call.answered_at).total_seconds()))
    if length is not None:
        call.length_seconds = length


def apply_answered(call, resource):
    if call.status not in (Status.RINGING, Status.MISSED):
        return
    call.status = Status.ANSWERED
    call.answered_at = moment(resource.get("answeredAt")) or timezone.now()
    call.ended_at = None
    give_ticket(call)
    tell_agents(call, "answered", call.agent.full_name if call.agent_id else "FieldFlow360")


def apply_missed(call, resource):
    if call.status != Status.RINGING:
        return
    call.status = Status.MISSED
    call.ended_at = moment(resource.get("updatedAt")) or timezone.now()
    alert(call)
    tell_agents(call, call.status)


def apply_completed(call, resource):
    before = call.status
    call.ended_at = moment(resource.get("completedAt")) or call.ended_at or timezone.now()
    if was_answered(resource):
        call.status = Status.ENDED
        call.answered_at = moment(resource.get("answeredAt")) or call.answered_at
        set_length(call, resource)
        if before in (Status.RINGING, Status.MISSED, Status.VOICEMAIL):
            give_ticket(call)
    elif before == Status.VOICEMAIL:
        call.status = Status.VOICEMAIL
    elif (
        resource.get("hasVoicemail")
        and call.direction == "inbound"
        and (call.transcript or call.recording or call.recordings.exists())
    ):
        call.status = Status.VOICEMAIL
    elif before == Status.ENDED:
        pass
    else:
        call.status = Status.MISSED
        call.answered_at = None
    if call.status != before:
        alert(call)
        if before in LIVE:
            tell_agents(call, call.status)


def apply_recording(call, resource):
    if call.status == Status.ANSWERED and not resource.get("completedAt"):
        return  # Recording was stopped while the call goes on.
    if call.status in LIVE:
        call.status = Status.ENDED
        call.answered_at = moment(resource.get("answeredAt")) or call.answered_at
        call.ended_at = moment(resource.get("completedAt")) or timezone.now()
        set_length(call, resource)
        give_ticket(call)


def apply_voicemail(call, resource):
    words = text(resource.get("transcript"))
    recording = text(resource.get("recordingUrl")) or text(as_dict(resource.get("voicemail")).get("recordingUrl"))
    if not words and not recording and not call.transcript and not call.recordings.exists():
        if call.status != Status.VOICEMAIL:
            call.status = Status.MISSED
            call.ended_at = call.ended_at or moment(resource.get("createdAt")) or timezone.now()
            alert(call)
        return
    changed = call.status != Status.VOICEMAIL or (words and words != call.transcript)
    call.status = Status.VOICEMAIL
    call.ended_at = call.ended_at or moment(resource.get("createdAt")) or timezone.now()
    call.transcript = words or call.transcript
    if changed:
        alert(call)


def store_audio(call, items):
    kept = set()
    if call.recording_deleted_at or call.started_at <= recording_cutoff():
        return kept
    known = set(call.recordings.values_list("provider_id", flat=True))
    for item in items:
        if item["key"] in known:
            continue
        PhoneRecording.objects.create(
            call=call, provider_id=item["key"], file=item["file"], content_type=item["content_type"],
            length_seconds=item["length"], started_at=item["started"] or call.started_at,
        )
        known.add(item["key"])
        kept.add(item["file"])
    first = call.recordings.first()
    if first:
        call.recording = first.file
    return kept


def apply(call, plan, items):
    kind, resource = plan["kind"], plan["resource"]
    fill_late_caller(call, plan)
    new_agent = plan["agent"] if plan["agent"] and not call.agent_id else None
    if new_agent:
        call.agent = new_agent
    if kind == "call.answered":
        apply_answered(call, resource)
    elif kind == "call.missed":
        apply_missed(call, resource)
    elif kind in ("call.completed", "call.ended"):
        apply_completed(call, resource)
    elif kind == "call.recording.completed":
        apply_recording(call, resource)
    elif kind == "call.voicemail.completed":
        apply_voicemail(call, resource)
    if new_agent and call.ticket_id and call.status in (Status.ANSWERED, Status.ENDED) and call.ticket.assignee_id != new_agent.pk:
        call.ticket.assignee = new_agent
        call.ticket.save(update_fields=["assignee"])
    call.summary = plan.get("summary") or call.summary
    call.transcript = transcript_text(call, plan["dialogue"], plan["names"]) or call.transcript
    kept = store_audio(call, items) if items else set()
    call.save()
    if call.status not in LIVE or call.entry_id:
        phone_services.attach_entry(call)
        if call.entry_id and call.agent_id and call.entry.author_user_id != call.agent_id:
            call.entry.author_user = call.agent
            call.entry.author_name = call.agent.full_name
            call.entry.save(update_fields=["author_user", "author_name"])
    return kept


def result(outcome, call=None, reason=""):
    return {
        "result": outcome, "reason": reason,
        "call_id": call.pk if call else None, "status": call.status if call else "",
    }


def skip_reason(kind, call_id, resource, existing, hours):
    if existing:
        return "" if existing.provider == PROVIDER else "This call id belongs to another service."
    if QuoDelivery.objects.filter(call_id=call_id).exists():
        return "This call was deleted."
    if not hours.phone_connected or not (hours.phone or "").strip():
        return "Phone not connected"
    if kind == "call.voicemail.completed" and resource.get("direction") == "outgoing":
        return "Outgoing voicemail is part of the call."
    if kind == "call.ringing":
        if resource.get("direction") == "outgoing":
            return "Outgoing calls are recorded once answered or finished."
        started = moment(resource.get("createdAt"))
        if started and started + RING_SAFETY <= timezone.now():
            return "This ring is too old."
    return ""


def receive(delivery_id, event, download=None):
    """Apply one verified QUO event. Returns a short result for the response."""
    event = as_dict(event)
    kind = text(event.get("type"))
    if not kind:
        raise ValidationError({"type": "Send the QUO event type."})
    if kind not in EVENTS:
        return result("ignored", reason="This event is not used.")
    if event.get("apiVersion") not in (None, quo_client.API_VERSION):
        raise ValidationError({"apiVersion": f"Create the QUO webhook with version {quo_client.API_VERSION}."})
    data = as_dict(event.get("data"))
    resource, context = as_dict(data.get("resource")), as_dict(data.get("context"))
    if kind in ARTIFACTS:
        call_id = text(resource.get("callId"))
    elif kind == "call.voicemail.completed":
        call_id = text(resource.get("callId")) or text(resource.get("id"))
    else:
        call_id = text(resource.get("id"))
    if not call_id or len(call_id) > 128:
        raise ValidationError({"data": "The event has no call id."})
    if QuoDelivery.objects.filter(delivery_id=delivery_id).exists():
        return result("duplicate")

    hours = FieldFlow360Hours.load()
    existing = PhoneCall.objects.filter(provider_call_id=call_id).first()
    reason = skip_reason(kind, call_id, resource, existing, hours)
    if reason:
        return result("ignored", reason=reason)
    if kind == "call.voicemail.completed" and resource.get("direction") == "outgoing":
        return result("ignored", existing, "Outgoing voicemail is part of the call.")
    if existing is None and kind in ARTIFACTS and not belongs_here(context, hours.phone):
        return result("ignored", reason="This call is for another number.")
    plan = prepare(kind, call_id, resource, context, existing, hours.phone)
    if plan is None:
        return result("ignored", existing, "Nothing to store for this event.")
    if existing is None and not belongs_here(plan["context"], hours.phone):
        return result("ignored", reason="This call is for another number.")

    items = []
    kept = set()
    try:
        started = existing.started_at if existing else (moment(resource.get("createdAt")) or timezone.now())
        if not (existing and existing.recording_deleted_at) and started > recording_cutoff():
            known = set(existing.recordings.values_list("provider_id", flat=True)) if existing else set()
            for item in audio_items(kind, call_id, resource):
                if item["key"] not in known:
                    item["file"], item["content_type"] = fetch_audio(kind, call_id, item, download or quo_client.download_audio)
                    items.append(item)
        with transaction.atomic():
            # Same lock as the generic phone endpoint, so one call is never created twice.
            hours = FieldFlow360Hours.objects.select_for_update().get(pk=1)
            if QuoDelivery.objects.filter(delivery_id=delivery_id).exists():
                return result("duplicate")
            call = PhoneCall.objects.select_for_update().filter(provider_call_id=call_id).first()
            reason = skip_reason(kind, call_id, resource, call, hours)
            if reason:
                return result("ignored", reason=reason)
            created = call is None
            if created:
                call = create_call(call_id, plan)
            kept = apply(call, plan, items)
            QuoDelivery.objects.create(delivery_id=delivery_id, call_id=call_id)
            if created and call.status == Status.RINGING:
                phone_services.publish_ring(call)
    except BaseException:
        kept = set()
        raise
    finally:
        for item in items:
            if item["file"] not in kept:
                default_storage.delete(item["file"])
    return result("applied", call)


def purge_deliveries():
    return QuoDelivery.objects.filter(received_at__lte=timezone.now() - DELIVERY_KEEP).delete()[0]
