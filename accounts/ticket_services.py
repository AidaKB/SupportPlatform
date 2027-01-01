import secrets
from datetime import timedelta
from pathlib import Path

from django.core.mail import send_mail
from django.db import transaction
from django.db.models import F, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from .help_services import active_distributor, next_ticket_number, popup_hours
from .models import (
    CustomerOrganization, Role, SavedReply, Ticket, TicketEntry, TicketFile, User,
)

MAX_FILE = 50 * 1024 * 1024
ALLOWED_EXT = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".pdf", ".mp4", ".mov", ".webm", ".zip", ".shp", ".dxf"}
SOLVED_REOPEN = timedelta(days=7)
EMAIL_AFTER = timedelta(minutes=5)
FF360_WAIT = timedelta(minutes=10)


def waiting_close_after():
    from django.conf import settings
    return timedelta(seconds=settings.WAITING_CLOSE_SECONDS)


def close_waiting_ticket(ticket_id):
    with transaction.atomic():
        ticket = Ticket.objects.select_for_update().filter(pk=ticket_id).first()
        if ticket is None or ticket.status != Ticket.Status.WAITING:
            return False
        apply_timers(ticket)
        ticket.refresh_from_db()
        return ticket.status == Ticket.Status.CLOSED and ticket.close_reason == "waiting"


def close_due_waiting_tickets():
    cutoff = timezone.now() - waiting_close_after()
    ticket_ids = list(Ticket.objects.filter(
        status=Ticket.Status.WAITING, waiting_since__lte=cutoff,
    ).values_list("id", flat=True))
    return sum(1 for ticket_id in ticket_ids if close_waiting_ticket(ticket_id))


def close_solved_ticket(ticket_id):
    with transaction.atomic():
        ticket = Ticket.objects.select_for_update().filter(pk=ticket_id).first()
        if ticket is None or ticket.status != Ticket.Status.SOLVED:
            return False
        apply_timers(ticket)
        ticket.refresh_from_db()
        return ticket.status == Ticket.Status.CLOSED and ticket.close_reason == "solved"


def close_due_solved_tickets():
    cutoff = timezone.now() - SOLVED_REOPEN
    ticket_ids = list(Ticket.objects.filter(
        status=Ticket.Status.SOLVED, solved_at__lte=cutoff,
    ).values_list("id", flat=True))
    return sum(1 for ticket_id in ticket_ids if close_solved_ticket(ticket_id))


def email_due_closed_popup_replies():
    cutoff = timezone.now() - EMAIL_AFTER
    ticket_ids = list(Ticket.objects.filter(
        person__isnull=False,
        customer_unread=True,
        popup_open=False,
        last_agent_reply_at__lte=cutoff,
        popup_closed_at__lte=cutoff,
    ).filter(
        Q(emailed_reply_at__isnull=True) | ~Q(emailed_reply_at=F("last_agent_reply_at")),
    ).values_list("id", flat=True))
    emailed = 0
    for ticket_id in ticket_ids:
        with transaction.atomic():
            ticket = Ticket.objects.select_for_update().filter(pk=ticket_id).first()
            if ticket is None:
                continue
            before = ticket.emailed_reply_at
            apply_timers(ticket)
            ticket.refresh_from_db()
            if ticket.emailed_reply_at and ticket.emailed_reply_at != before:
                emailed += 1
    return emailed


def run_due_ticket_mail():
    from .call_services import close_due_ff360_calls
    from .phone_services import expire_rings, fill_due_summaries
    from .retention_services import apply_retention
    expire_rings()
    fill_due_summaries()
    apply_retention()
    close_due_solved_tickets()
    return close_due_waiting_tickets(), email_due_closed_popup_replies(), close_due_ff360_calls()


def apply_timers(ticket):
    now = timezone.now()
    changed = []
    if ticket.status == Ticket.Status.WAITING and ticket.waiting_since:
        if ticket.waiting_since <= now - waiting_close_after():
            ticket.status = Ticket.Status.CLOSED
            ticket.closed_at = now
            ticket.close_reason = "waiting"
            ticket.waiting_since = None
            changed += ["status", "closed_at", "close_reason", "waiting_since"]
            if ticket.person_id:
                send_mail(
                    f"Ticket #{ticket.number} closed",
                    "Closed after 3 days with no reply. Reply to open it again.",
                    None, [ticket.person.email], fail_silently=True,
                )
    if ticket.status == Ticket.Status.SOLVED and ticket.solved_at:
        if ticket.solved_at <= now - SOLVED_REOPEN:
            ticket.status = Ticket.Status.CLOSED
            ticket.closed_at = now
            ticket.close_reason = "solved"
            changed += ["status", "closed_at", "close_reason"]
    if (
        ticket.person_id
        and ticket.customer_unread
        and not ticket.popup_open
        and ticket.last_agent_reply_at
        and ticket.popup_closed_at
        and ticket.last_agent_reply_at <= now - EMAIL_AFTER
        and ticket.popup_closed_at <= now - EMAIL_AFTER
        and ticket.emailed_reply_at != ticket.last_agent_reply_at
    ):
        send_mail(
            f"Reply on ticket #{ticket.number}",
            ticket.last_reply or "You have a new reply.",
            None, [ticket.person.email], fail_silently=True,
        )
        ticket.emailed_reply_at = ticket.last_agent_reply_at
        changed.append("emailed_reply_at")
    if changed:
        ticket.save(update_fields=changed)
    return ticket


def ticket_or_404(actor, ticket_id):
    ticket = get_object_or_404(
        Ticket.visible_to(actor).select_related("customer", "person", "owner", "origin", "assignee"),
        pk=ticket_id,
    )
    return apply_timers(ticket)


def owns_ticket(actor, ticket):
    if ticket.owner_id:
        return actor.distributor_id == ticket.owner_id
    return actor.distributor_id is None


def can_write(actor, ticket):
    if actor.role == Role.FF360_ADMIN and ticket.owner_id:
        return False
    return owns_ticket(actor, ticket)


def require_write(actor, ticket):
    if not can_write(actor, ticket):
        raise PermissionDenied()


def side_name(ticket):
    if ticket.owner_id:
        return ticket.owner.name
    return "FieldFlow360 team"


def author_side(actor):
    if actor.distributor_id:
        return actor.distributor.name
    return "FieldFlow360 team"


def customer_messages(ticket):
    return [
        entry_payload(entry, customer=True)
        for entry in ticket.entries.exclude(
            kind__in=(TicketEntry.Kind.NOTE, TicketEntry.Kind.TRANSFER),
        ).prefetch_related("files")
    ]


def agent_timeline(ticket):
    return [
        entry_payload(entry, customer=False)
        for entry in ticket.entries.prefetch_related("files")
    ]


def entry_payload(entry, customer):
    files = [
        {
            "id": item.pk,
            "name": item.original_name,
            "size": item.size,
            "url": item.file.url if item.file else "",
        }
        for item in entry.files.all()
    ]
    data = {
        "id": entry.pk,
        "kind": entry.kind,
        "body": entry.body,
        "author_name": entry.author_name,
        "author_side": entry.author_side,
        "created_at": entry.created_at,
        "files": files,
    }
    if customer and entry.kind == TicketEntry.Kind.NOTE:
        return None
    if entry.kind == TicketEntry.Kind.CALL:
        from .models import CallLog, PhoneCall
        from .phone_services import call_line
        phone_call = PhoneCall.objects.filter(entry=entry).first()
        if customer:
            if phone_call:
                data["body"] = call_line(phone_call, customer=True)
            return data
        log = CallLog.objects.filter(entry=entry).first()
        if log:
            data["notes"] = log.notes
            data["result"] = log.result
        if phone_call:
            data["notes"] = phone_call.notes
            data["result"] = phone_call.result
            from .phone_services import recording_links
            from .retention_services import recording_text
            links = recording_links(phone_call)
            data["recording"] = links[0]["url"] if links else recording_text(phone_call)
            data["recordings"] = links
            data["recording_deleted"] = bool(phone_call.recording_deleted_at)
            data["transcript"] = phone_call.transcript
            data["summary"] = phone_call.summary or "summary coming"
    if customer and entry.kind == TicketEntry.Kind.MEETING:
        data["body"] = entry.body
    return data


def offer_ff360(ticket):
    if ticket.owner_id is None or ticket.last_agent_reply_at:
        return False
    started = ticket.created_at
    if started > timezone.now() - FF360_WAIT:
        return False
    hours = popup_hours(CustomerOrganization.DefaultSide.FF360, ticket.owner, None)
    return hours["is_open"]


def customer_closed_read_only(ticket):
    return ticket.status == Ticket.Status.CLOSED and ticket.close_reason != "waiting"


def customer_detail(ticket):
    apply_timers(ticket)
    solved_closed = ticket.status == Ticket.Status.CLOSED and ticket.close_reason == "solved"
    read_only = customer_closed_read_only(ticket)
    return {
        "id": ticket.pk,
        "number": ticket.number,
        "about": ticket.subject,
        "with": side_name(ticket),
        "status": ticket.status,
        "header": side_name(ticket),
        "read_only": read_only,
        "read_only_message": "Reply to start a new conversation" if solved_closed else "",
        "rating": ticket.rating,
        "ask_rating": ticket.status == Ticket.Status.SOLVED and not ticket.rating,
        "offer_ff360": offer_ff360(ticket),
        "origin": {
            "app": ticket.origin_app,
            "page": ticket.origin_page,
            "job": ticket.origin_job,
        },
        "messages": customer_messages(ticket),
        "calls": [],
        "meetings": __import__("accounts.meeting_room", fromlist=["ticket_meetings"]).ticket_meetings(ticket, customer=True),
        "last_activity_at": ticket.last_activity_at,
    }


def agent_detail(actor, ticket):
    apply_timers(ticket)
    from .retention_services import expire_recordings
    expire_recordings([ticket.pk])
    person = ticket.person
    organization = ticket.customer
    writable = can_write(actor, ticket)
    from .transfer_services import composer_closed, handover_line, note_visibility, read_only_banner
    payload = {
        "id": ticket.pk,
        "number": ticket.number,
        "subject": ticket.subject,
        "status": ticket.status,
        "assignee_id": ticket.assignee_id,
        "assignee_name": ticket.assignee.full_name if ticket.assignee_id else None,
        "started_with": ticket.origin.name if ticket.origin_id else "FieldFlow360",
        "owner": side_name(ticket),
        "origin": {
            "app": ticket.origin_app,
            "page": ticket.origin_page,
            "job": ticket.origin_job,
        },
        "read_only": not writable,
        "read_only_banner": read_only_banner(actor, ticket),
        "composer_closed": composer_closed(actor, ticket) if not writable else "",
        "note_visibility": note_visibility(actor, ticket),
        "transfer_preview": handover_line(ticket) if writable and actor.distributor_id else "",
        "rating": ticket.rating,
        "customer": None if person is None else {
            "name": person.name,
            "role": person.role,
            "email": person.email,
            "phone": person.phone,
            "organization": organization.name if organization else "",
            "organization_id": ticket.customer_id,
            "products": organization.products if organization else [],
            "seats": None,
            "distributor": organization.distributor.name if organization and organization.distributor_id else None,
            "local_time": person_local_time(person),
        },
        "earlier_tickets": earlier_tickets(actor, ticket),
        "timeline": agent_timeline(ticket),
        "meetings": __import__("accounts.meeting_room", fromlist=["ticket_meetings"]).ticket_meetings(ticket, customer=False),
        "schedule_greyed": not __import__("accounts.meeting_services", fromlist=["calendar_ready"]).calendar_ready(actor),
        "schedule_note": "" if __import__("accounts.meeting_services", fromlist=["calendar_ready"]).calendar_ready(actor) else "Connect your calendar first",
        "saved_replies": saved_reply_rows(actor),
    }
    return payload


def person_local_time(person):
    from zoneinfo import ZoneInfo
    zone = person.time_zone or "America/Chicago"
    return timezone.now().astimezone(ZoneInfo(zone)).isoformat()


def earlier_tickets(actor, ticket):
    if not ticket.person_id:
        return []
    rows = Ticket.visible_to(actor).filter(person_id=ticket.person_id).exclude(pk=ticket.pk).order_by("-last_activity_at")[:10]
    return [{"id": item.pk, "number": item.number, "subject": item.subject, "status": item.status} for item in rows]


def saved_replies_for(actor):
    team = (
        SavedReply.objects.filter(distributor_id=actor.distributor_id)
        if actor.distributor_id
        else SavedReply.objects.filter(distributor__isnull=True)
    )
    return team.filter(Q(owner__isnull=True) | Q(owner_id=actor.pk)).order_by("title", "id")


def saved_reply_rows(actor):
    return [
        {
            "id": reply.pk,
            "title": reply.title,
            "body": reply.body,
            "scope": "personal" if reply.owner_id else "shared",
        }
        for reply in saved_replies_for(actor)
    ]


def check_files(files):
    for uploaded in files:
        if uploaded.size > MAX_FILE:
            raise ValidationError({"file": f"{uploaded.name} is over 50 MB. Send a smaller file."})
        if Path(uploaded.name).suffix.lower() not in ALLOWED_EXT:
            raise ValidationError({"file": "Use an image, PDF, video, SHP, DXF, or a SHP/DXF zip."})


def attach_files(entry, files):
    check_files(files)
    for uploaded in files:
        TicketFile.objects.create(
            entry=entry, file=uploaded, original_name=uploaded.name,
            size=uploaded.size, content_type=getattr(uploaded, "content_type", "") or "",
        )


def touch(ticket, preview):
    ticket.last_activity_at = timezone.now()
    ticket.last_reply = (preview or "")[:255]
    ticket.save(update_fields=["last_activity_at", "last_reply"])


@transaction.atomic
def start_chat(person, data, files):
    organization = person.organization
    distributor = active_distributor(organization)
    side = data["side"]
    if side == "distributor" and distributor is None:
        raise ValidationError({"side": "This organization has no active distributor."})
    owner = distributor if side == "distributor" else None
    origin = distributor if side == "distributor" else None
    body = (data.get("body") or "").strip()
    if not body and not files:
        raise ValidationError({"body": "Write a message or attach a file."})
    ticket = Ticket.objects.create(
        customer=organization,
        person=person,
        origin=origin,
        owner=owner,
        number=next_ticket_number(),
        subject=(data.get("subject") or body or "Chat")[:255],
        product=data.get("product") or "",
        origin_app=data.get("app") or "",
        origin_page=data.get("page") or "",
        origin_job=data.get("job") or "",
        email_token=secrets.token_hex(16),
        popup_open=True,
    )
    add_customer_message(person, ticket, body, files, data.get("client_id") or "")
    from .chat_live import publish_board
    from .transfer_services import notify_side_available
    notify_side_available(ticket)
    publish_board(ticket)
    return ticket


def reopen_or_new(person, ticket, body, files, client_id, origin):
    apply_timers(ticket)
    if ticket.status == Ticket.Status.CLOSED and ticket.close_reason == "solved":
        return start_chat(person, {
            "side": "ff360" if ticket.owner_id is None else "distributor",
            "body": body,
            "subject": ticket.subject,
            "app": origin.get("app") or ticket.origin_app,
            "page": origin.get("page") or ticket.origin_page,
            "job": origin.get("job") or ticket.origin_job,
            "product": ticket.product,
            "client_id": client_id,
        }, files)
    if customer_closed_read_only(ticket):
        raise ValidationError({"body": "This ticket is closed."})
    if ticket.status == Ticket.Status.SOLVED:
        ticket.status = Ticket.Status.OPEN
        ticket.solved_at = None
        if ticket.assignee_id and not ticket.assignee.is_active:
            ticket.assignee = None
            ticket.status = Ticket.Status.NEW
        ticket.save(update_fields=["status", "solved_at", "assignee"])
    elif ticket.status == Ticket.Status.CLOSED and ticket.close_reason == "waiting":
        ticket.status = Ticket.Status.OPEN if ticket.assignee_id else Ticket.Status.NEW
        ticket.closed_at = None
        ticket.close_reason = ""
        ticket.save(update_fields=["status", "closed_at", "close_reason"])
    elif ticket.status == Ticket.Status.WAITING:
        ticket.status = Ticket.Status.OPEN
        ticket.waiting_since = None
        ticket.save(update_fields=["status", "waiting_since"])
    return add_customer_message(person, ticket, body, files, client_id)


@transaction.atomic
def add_customer_message(person, ticket, body, files, client_id=""):
    ticket = Ticket.objects.select_for_update().get(pk=ticket.pk)
    if client_id:
        existing = ticket.entries.filter(client_id=client_id).first()
        if existing:
            return ticket
    body = (body or "").strip()
    if not body and not files:
        raise ValidationError({"body": "Write a message or attach a file."})
    entry = TicketEntry.objects.create(
        ticket=ticket, kind=TicketEntry.Kind.MESSAGE, body=body,
        author_name=person.name, author_side=person.organization.name,
        author_person=person, client_id=client_id,
    )
    attach_files(entry, files)
    ticket.popup_open = True
    ticket.customer_unread = False
    ticket.save(update_fields=["popup_open", "customer_unread"])
    touch(ticket, body or (files[0].name if files else ""))
    from .chat_live import publish_board, publish_later
    from .transfer_services import notify_assignee_reply
    publish_later(entry)
    notify_assignee_reply(ticket)
    publish_board(ticket)
    return ticket


@transaction.atomic
def add_agent_entry(actor, ticket, body, files, internal=False, client_id=""):
    require_write(actor, ticket)
    apply_timers(ticket)
    ticket = Ticket.objects.select_for_update().get(pk=ticket.pk)
    if client_id:
        existing = ticket.entries.filter(client_id=client_id).first()
        if existing:
            return ticket
    body = (body or "").strip()
    if not body and not files:
        raise ValidationError({"body": "Write a message or attach a file."})
    entry = TicketEntry.objects.create(
        ticket=ticket,
        kind=TicketEntry.Kind.NOTE if internal else TicketEntry.Kind.MESSAGE,
        body=body,
        author_name=actor.full_name,
        author_side=author_side(actor),
        author_user=actor,
        client_id=client_id,
    )
    attach_files(entry, files)
    if not internal:
        previous = ticket.status
        if ticket.status == Ticket.Status.NEW or ticket.assignee_id is None:
            ticket.assignee = actor
            ticket.status = Ticket.Status.OPEN
        elif ticket.status == Ticket.Status.WAITING:
            ticket.status = Ticket.Status.OPEN
            ticket.waiting_since = None
        ticket.last_agent_reply_at = timezone.now()
        ticket.customer_unread = True
        reply_fields = [
            "assignee", "status", "waiting_since", "last_agent_reply_at", "customer_unread",
        ]
        if ticket.owner_id is None and actor.distributor_id is None and ticket.transferred_at and ticket.ff360_replied_at is None:
            ticket.ff360_replied_at = ticket.last_agent_reply_at
            reply_fields.append("ff360_replied_at")
        ticket.save(update_fields=reply_fields)
        if previous != ticket.status:
            status_entry = TicketEntry.objects.create(
                ticket=ticket, kind=TicketEntry.Kind.STATUS,
                body=f"Status: {ticket.status}", author_name=actor.full_name, author_side=author_side(actor),
            )
            from .chat_live import publish_later
            publish_later(status_entry)
    touch(ticket, body if not internal else ticket.last_reply)
    from .chat_live import publish_board, publish_later
    publish_later(entry)
    publish_board(ticket)
    return ticket


@transaction.atomic
def set_status(actor, ticket, status):
    require_write(actor, ticket)
    apply_timers(ticket)
    if status not in Ticket.Status.values:
        raise ValidationError({"status": "Use a known status."})
    ticket.status = status
    fields = ["status"]
    if status == Ticket.Status.WAITING:
        ticket.waiting_since = timezone.now()
        fields.append("waiting_since")
    if status == Ticket.Status.SOLVED:
        ticket.solved_at = timezone.now()
        ticket.waiting_since = None
        fields += ["solved_at", "waiting_since"]
    if status == Ticket.Status.CLOSED:
        ticket.closed_at = timezone.now()
        ticket.close_reason = ticket.close_reason or "agent"
        fields += ["closed_at", "close_reason"]
    ticket.save(update_fields=fields)
    TicketEntry.objects.create(
        ticket=ticket, kind=TicketEntry.Kind.STATUS,
        body=f"Status: {status}", author_name=actor.full_name, author_side=author_side(actor),
    )
    from .chat_live import publish_board
    from .transfer_services import notify_solved
    if status == Ticket.Status.SOLVED:
        notify_solved(ticket, actor)
    publish_board(ticket)
    return ticket


@transaction.atomic
def assign_ticket(actor, ticket, assignee_id):
    require_write(actor, ticket)
    person = get_object_or_404(User, pk=assignee_id, is_active=True)
    if ticket.owner_id:
        if person.distributor_id != ticket.owner_id:
            raise ValidationError({"assignee_id": "Assign an agent of the side that owns this ticket."})
    elif person.distributor_id:
        raise ValidationError({"assignee_id": "Assign an agent of the side that owns this ticket."})
    ticket.assignee = person
    ticket.save(update_fields=["assignee"])
    from .chat_live import publish_board
    publish_board(ticket)
    return ticket


def set_rating(person, ticket, rating):
    if ticket.person_id != person.pk:
        raise PermissionDenied()
    apply_timers(ticket)
    if ticket.status != Ticket.Status.SOLVED:
        raise ValidationError({"rating": "Rate the ticket after it is solved."})
    if rating not in ("yes", "no"):
        raise ValidationError({"rating": "Use yes or no."})
    ticket.rating = rating
    ticket.save(update_fields=["rating"])
    return ticket


def set_popup(person, ticket, is_open):
    if ticket.person_id != person.pk:
        raise PermissionDenied()
    ticket.popup_open = is_open
    ticket.popup_closed_at = None if is_open else timezone.now()
    ticket.save(update_fields=["popup_open", "popup_closed_at"])
    apply_timers(ticket)
    return ticket


def inbound_email(token, body):
    ticket = get_object_or_404(Ticket.objects.select_related("person", "customer", "owner"), email_token=token)
    if ticket.person is None:
        raise ValidationError({"token": "This ticket has no customer."})
    return reopen_or_new(ticket.person, ticket, body, [], "", {})
