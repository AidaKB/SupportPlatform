import secrets
from datetime import timedelta
from zoneinfo import ZoneInfo

from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from .meeting_invite import meeting_by_token, side_label
from .models import Meeting, MeetingChat, MeetingDrawing, MeetingPerson, MeetingRecording, Role, TicketEntry
from django.conf import settings

from .ticket_services import can_write, ticket_or_404

OPEN_BEFORE = timedelta(minutes=10)
MAX_AFTER_START = timedelta(hours=5)
DRAW_TOOLS = {"pointer", "pen", "arrow", "box", "text", "highlight"}
DRAW_COLORS = {"red", "blue", "green", "black"}


def closes_at(meeting):
    return meeting.starts_at + MAX_AFTER_START


def refresh_room(meeting):
    now = timezone.now()
    if meeting.status == "booked" and meeting.empty_since and meeting.empty_since <= now - timedelta(minutes=15):
        finish_meeting(meeting, ended_for_all=False)
        meeting.refresh_from_db()
    if meeting.status == "booked" and meeting.room_opened_at and now > closes_at(meeting):
        finish_meeting(meeting, ended_for_all=False)
        meeting.refresh_from_db()
    if meeting.last_drop_at and meeting.last_drop_at <= now - timedelta(minutes=5):
        pass
    return meeting


def join_window(meeting, now=None, zone_name=None):
    now = now or timezone.now()
    if meeting.status == "cancelled":
        return "cancelled", f"Cancelled by {meeting.cancelled_by or meeting.agent.full_name} · Book another"
    if meeting.status in ("ended", "no_show"):
        return "ended", "This meeting has ended · Book another"
    if meeting.status == "needs_time":
        return "needs_time", "Please pick another meeting time"
    opens = meeting.starts_at - OPEN_BEFORE
    if meeting.kind == "meet_now":
        opens = meeting.starts_at
    closes = closes_at(meeting)
    if meeting.ended_at:
        closes = min(closes, meeting.ended_at)
    if now < opens:
        zone = ZoneInfo(zone_name or meeting.person.time_zone or "UTC")
        local = opens.astimezone(zone)
        return "early", f"Your meeting opens at {local.strftime('%H:%M')}"
    if now > closes:
        return "ended", "This meeting has ended · Book another"
    return "open", ""


def same_side_agent(user, meeting):
    if user is None or not user.is_authenticated:
        return False
    if meeting.side == "ff360":
        return user.distributor_id is None and user.role in (Role.FF360_AGENT, Role.FF360_ADMIN)
    return user.distributor_id == meeting.agent.distributor_id


def room_payload(meeting, viewer=None):
    refresh_room(meeting)
    people = [
        {
            "id": item.pk,
            "name": item.name,
            "role": item.role,
            "status": item.status,
        }
        for item in meeting.people.order_by("id")
    ]
    drawings = []
    if not meeting.drawing_stopped:
        cutoff = timezone.now() - timedelta(seconds=3)
        for item in meeting.drawings.order_by("id"):
            if item.tool == "highlight" and item.created_at < cutoff:
                continue
            drawings.append({
                "id": item.pk,
                "author_name": item.author_name,
                "tool": item.tool,
                "color": item.color,
                "data": item.data,
            })
    agent_here = meeting.people.filter(role__in=("agent", "colleague", "ff360_guest"), status="in_room").exists()
    customer_here = meeting.people.filter(role="customer", status="in_room").exists()
    waiting = ""
    if customer_here and not agent_here:
        waiting = f"{meeting.agent.full_name} will join in a moment"
    return {
        "id": meeting.pk,
        "ticket_id": meeting.ticket_id,
        "status": meeting.status,
        "kind": meeting.kind,
        "agent": meeting.agent.full_name,
        "about": meeting.about,
        "starts_at": meeting.starts_at,
        "ends_at": meeting.ends_at,
        "closes_at": closes_at(meeting),
        "notice": "This meeting may be recorded.",
        "notice_shown": bool(meeting.notice_shown_at),
        "recording": meeting.recording_active,
        "recording_enabled": settings.FF360_MEETING_RECORDING_ENABLED,
        "rec_label": "• REC" if meeting.recording_active else "",
        "video_provider": "livekit",
        "customer_can_draw": meeting.customer_can_draw,
        "drawing_stopped": meeting.drawing_stopped,
        "share_mode": meeting.share_mode,
        "share_banner": (
            f"Sharing this tab with {meeting.agent.full_name} · {meeting.agent.full_name} is drawing on your screen"
            if meeting.share_mode else ""
        ),
        "phone_note": "join from a computer to share your screen",
        "waiting": waiting,
        "card_red": meeting.card_red,
        "people": people,
        "lobby": [item for item in people if item["status"] == "waiting"],
        "drawings": drawings,
        "chat": [
            {"id": item.pk, "author_name": item.author_name, "body": item.body}
            for item in meeting.chats.order_by("id")
        ],
        "can_share": True,
        "drawings_kept_until": None if meeting.last_drop_at is None else meeting.last_drop_at + timedelta(minutes=5),
    }


def open_room(meeting):
    if meeting.room_opened_at is None:
        meeting.room_opened_at = timezone.now()
        meeting.save(update_fields=["room_opened_at"])
    if meeting.notice_shown_at is None:
        meeting.notice_shown_at = timezone.now()
        meeting.save(update_fields=["notice_shown_at"])
        from .meeting_services import profile_for
        if profile_for(meeting.agent).record_every_meeting:
            try:
                start_recording(meeting, meeting.agent, auto=True)
            except ValidationError:
                pass
    return meeting


def seat(meeting, name, role, user=None, person=None, email=""):
    row = None
    if user is not None:
        row = meeting.people.filter(user=user).first()
    elif person is not None:
        row = meeting.people.filter(person=person).first()
    if row is None:
        row = MeetingPerson.objects.create(
            meeting=meeting, user=user, person=person, name=name, email=email, role=role,
        )
    row.status = "in_room"
    row.joined_at = timezone.now()
    row.left_at = None
    row.save(update_fields=["status", "joined_at", "left_at"])
    meeting.empty_since = None
    fields = ["empty_since"]
    if role == "customer" and meeting.customer_joined_at is None:
        meeting.customer_joined_at = timezone.now()
        fields.append("customer_joined_at")
    if role in ("agent", "colleague") and meeting.agent_joined_at is None:
        meeting.agent_joined_at = timezone.now()
        fields.append("agent_joined_at")
        meeting.card_red = False
        fields.append("card_red")
    meeting.save(update_fields=fields)
    open_room(meeting)
    return row


def join_with_help(person, meeting):
    if meeting.person_id != person.pk:
        raise PermissionDenied()
    refresh_room(meeting)
    state, message = join_window(meeting)
    if state != "open":
        raise ValidationError({"meeting": message})
    row = seat(meeting, person.name, "customer", person=person, email=person.email)
    payload = room_payload(meeting)
    from .video_services import video_credentials
    payload["video"] = video_credentials(meeting, row)
    return payload


def join_with_agent(user, meeting):
    invited = meeting.people.filter(user=user, status__in=("waiting", "in_room", "invited")).exists()
    if invited and user.distributor_id is None and meeting.ticket.owner_id:
        refresh_room(meeting)
        state, message = join_window(meeting)
        if state != "open":
            raise ValidationError({"meeting": message})
        row = seat(meeting, user.full_name, "ff360_guest", user=user, email=user.email)
        payload = room_payload(meeting)
        from .video_services import video_credentials
        payload["video"] = video_credentials(meeting, row)
        return payload
    ticket_or_404(user, meeting.ticket_id)
    if not (same_side_agent(user, meeting) or invited or meeting.agent_id == user.pk):
        raise PermissionDenied()
    if user.role == Role.FF360_AGENT and meeting.ticket.owner_id and not invited and meeting.agent_id != user.pk:
        raise PermissionDenied()
    refresh_room(meeting)
    state, message = join_window(meeting)
    if state != "open":
        raise ValidationError({"meeting": message})
    role = "agent" if meeting.agent_id == user.pk else "colleague"
    if user.distributor_id is None and meeting.ticket.owner_id:
        role = "ff360_guest"
    row = seat(meeting, user.full_name, role, user=user, email=user.email)
    payload = room_payload(meeting)
    from .video_services import video_credentials
    payload["video"] = video_credentials(meeting, row)
    return payload


def join_with_link(token, name, help_person=None, user=None):
    meeting, moved = meeting_by_token(token)
    if moved:
        raise ValidationError({"meeting": "The meeting moved"})
    if help_person is not None:
        return {"lobby": False, "room": join_with_help(help_person, meeting)}
    if user is not None and user.is_authenticated:
        return {"lobby": False, "room": join_with_agent(user, meeting)}
    refresh_room(meeting)
    state, message = join_window(meeting)
    if state != "open":
        raise ValidationError({"meeting": message})
    name = (name or "").strip()
    if not name:
        raise ValidationError({"name": "Enter your name."})
    guest = MeetingPerson.objects.create(
        meeting=meeting, name=name, role="guest", status="waiting", lobby_token=secrets.token_hex(16),
    )
    return {
        "lobby": True,
        "lobby_token": guest.lobby_token,
        "message": "Please wait until the agent lets you in.",
        "meeting_id": meeting.pk,
    }


def lobby_status(lobby_token):
    guest = MeetingPerson.objects.select_related("meeting", "meeting__agent", "meeting__ticket", "meeting__person").filter(lobby_token=lobby_token).first()
    if guest is None:
        raise ValidationError({"lobby": "This lobby link is not valid."})
    if guest.status == "denied":
        raise PermissionDenied("The agent did not let you in.")
    if guest.status == "in_room":
        from .video_services import video_credentials
        room = room_payload(guest.meeting)
        room["video"] = video_credentials(guest.meeting, guest)
        return {"lobby": False, "room": room}
    return {"lobby": True, "message": "Please wait until the agent lets you in."}


def decide_lobby(user, meeting, person_id, admit):
    join_with_agent(user, meeting)
    guest = meeting.people.filter(pk=person_id, status="waiting").first()
    if guest is None:
        raise ValidationError({"lobby": "This person is not waiting."})
    if admit:
        guest.status = "in_room"
        guest.joined_at = timezone.now()
        guest.save(update_fields=["status", "joined_at"])
        open_room(meeting)
    else:
        guest.status = "denied"
        guest.save(update_fields=["status"])
    return room_payload(meeting)


def invite_person(user, meeting, email, name, ff360=False):
    join_with_agent(user, meeting)
    from .models import User
    guest_user = None
    role = "guest"
    if ff360:
        guest_user = User.objects.filter(email__iexact=email, distributor__isnull=True, is_active=True).first()
        if guest_user is None:
            raise ValidationError({"email": "Choose a FieldFlow360 agent."})
        role = "ff360_guest"
        name = guest_user.full_name
    row = MeetingPerson.objects.create(
        meeting=meeting, user=guest_user, name=name or email, email=email, role=role, status="invited",
        lobby_token=secrets.token_hex(16),
    )
    return {"id": row.pk, "name": row.name, "role": row.role, "status": row.status}


def leave_meeting(meeting, user=None, person=None, lobby_token=""):
    row = None
    if user is not None and user.is_authenticated:
        row = meeting.people.filter(user=user, status="in_room").first()
    elif person is not None:
        row = meeting.people.filter(person=person, status="in_room").first()
    elif lobby_token:
        row = meeting.people.filter(lobby_token=lobby_token, status="in_room").first()
    if row:
        row.status = "left"
        row.left_at = timezone.now()
        row.save(update_fields=["status", "left_at"])
    if not meeting.people.filter(status="in_room").exists():
        meeting.empty_since = timezone.now()
        meeting.last_drop_at = timezone.now()
        meeting.save(update_fields=["empty_since", "last_drop_at"])
    else:
        meeting.last_drop_at = timezone.now()
        meeting.save(update_fields=["last_drop_at"])
    return room_payload(meeting)


def finish_meeting(meeting, ended_for_all=True):
    if meeting.status in ("ended", "cancelled", "no_show"):
        return meeting
    now = min(timezone.now(), closes_at(meeting))
    meeting.status = "ended"
    meeting.ended_at = now
    meeting.recording_active = False
    meeting.save(update_fields=["status", "ended_at", "recording_active"])
    meeting.people.filter(status="in_room").update(status="left", left_at=now)
    from .video_services import stop_live_recording
    stop_live_recording(meeting)
    recording = meeting.recordings.filter(ended_at__isnull=True).first()
    if recording:
        recording.ended_at = now
        recording.save(update_fields=["ended_at"])
    length = 1
    if meeting.room_opened_at:
        length = max(1, int((now - meeting.room_opened_at).total_seconds() // 60))
    joined = ", ".join(meeting.people.exclude(joined_at__isnull=True).values_list("name", flat=True))
    shared = " · screen shared" if meeting.screen_shared else ""
    body = f"Meeting · {meeting.starts_at.strftime('%H:%M')} · {joined or 'nobody'} · {length} min{shared}"
    TicketEntry.objects.create(
        ticket=meeting.ticket, kind=TicketEntry.Kind.MEETING, body=body,
        author_name=meeting.agent.full_name, author_side=side_label(meeting), author_user=meeting.agent,
    )
    return meeting


def end_for_all(user, meeting):
    join_with_agent(user, meeting)
    return finish_meeting(meeting, ended_for_all=True)


def add_chat(meeting, author_name, body):
    body = (body or "").strip()
    if not body:
        raise ValidationError({"body": "Write a message."})
    item = MeetingChat.objects.create(meeting=meeting, author_name=author_name, body=body)
    TicketEntry.objects.create(
        ticket=meeting.ticket, kind=TicketEntry.Kind.NOTE, body=f"Meeting chat · {author_name}: {body}",
        author_name=author_name, author_side=side_label(meeting),
    )
    return item


def set_share(meeting, mode, phone=False):
    if phone:
        raise ValidationError({"share": "join from a computer to share your screen"})
    if mode not in ("tab", "other", ""):
        raise ValidationError({"share": "Use tab or other."})
    meeting.share_mode = mode
    if mode:
        meeting.screen_shared = True
        meeting.drawing_stopped = False
    meeting.save(update_fields=["share_mode", "screen_shared", "drawing_stopped"])
    return room_payload(meeting)


def stop_drawing(meeting):
    meeting.drawing_stopped = True
    meeting.save(update_fields=["drawing_stopped"])
    meeting.drawings.all().delete()
    return room_payload(meeting)


def set_customer_draw(user, meeting, allowed):
    join_with_agent(user, meeting)
    meeting.customer_can_draw = bool(allowed)
    meeting.save(update_fields=["customer_can_draw"])
    return room_payload(meeting)


def add_drawing(meeting, author_name, tool, color, data, customer=False):
    if meeting.drawing_stopped:
        raise ValidationError({"drawing": "Drawing is stopped."})
    if customer and not meeting.customer_can_draw:
        raise PermissionDenied()
    if tool not in DRAW_TOOLS:
        raise ValidationError({"tool": "Use pointer, pen, arrow, box, text or highlight."})
    if color not in DRAW_COLORS:
        raise ValidationError({"color": "Use red, blue, green or black."})
    MeetingDrawing.objects.create(meeting=meeting, author_name=author_name, tool=tool, color=color, data=data or {})
    return room_payload(meeting)


def undo_drawing(meeting):
    item = meeting.drawings.order_by("-id").first()
    if item:
        item.delete()
    return room_payload(meeting)


def clear_drawings(meeting):
    meeting.drawings.all().delete()
    return room_payload(meeting)


def start_recording(meeting, user, auto=False):
    from .video_services import recording_enabled, start_live_recording
    if not recording_enabled():
        if auto:
            return room_payload(meeting)
        raise ValidationError({"recording": "Meeting recording is turned off."})
    if meeting.notice_shown_at is None:
        raise ValidationError({"recording": "The recording notice must be shown first."})
    if meeting.recording_active:
        return room_payload(meeting)
    meeting.recording_active = True
    meeting.save(update_fields=["recording_active"])
    MeetingRecording.objects.create(meeting=meeting, recording="")
    start_live_recording(meeting)
    return room_payload(meeting)


def stop_recording(meeting):
    from .video_services import stop_live_recording
    meeting.recording_active = False
    meeting.save(update_fields=["recording_active"])
    stop_live_recording(meeting)
    recording = meeting.recordings.filter(ended_at__isnull=True).first()
    if recording:
        recording.ended_at = timezone.now()
        recording.save(update_fields=["ended_at"])
    return room_payload(meeting)


def save_summary(user, meeting, summary):
    ticket_or_404(user, meeting.ticket_id)
    if not can_write(user, meeting.ticket):
        raise PermissionDenied()
    meeting.summary = (summary or "").strip()
    meeting.save(update_fields=["summary"])
    return meeting_ticket_payload(meeting, customer=False)


def attach_debug_recording(meeting, recording, transcript):
    item = meeting.recordings.filter(recording_deleted_at__isnull=True).order_by("-id").first()
    if item is None:
        item = MeetingRecording.objects.create(meeting=meeting)
    from .video_services import drawing_snapshot
    item.recording = recording or item.recording or f"meeting-{meeting.pk}.mp4"
    item.transcript = transcript or item.transcript
    item.drawings = drawing_snapshot(meeting)
    item.ended_at = item.ended_at or timezone.now()
    item.save()
    return meeting_ticket_payload(meeting, customer=False)


def meeting_ticket_payload(meeting, customer):
    length = 0
    if meeting.room_opened_at and meeting.ended_at:
        length = max(1, int((meeting.ended_at - meeting.room_opened_at).total_seconds() // 60))
    line = f"Video meeting with {meeting.agent.full_name} · {length} min" if meeting.status == "ended" else f"Video meeting with {meeting.agent.full_name}"
    if meeting.status == "no_show":
        line = f"{meeting.person.name} did not join"
    if meeting.status == "cancelled":
        line = f"Cancelled by {meeting.cancelled_by or meeting.agent.full_name} · Book another"
    if customer:
        return {"id": meeting.pk, "line": line}
    from .retention_services import recording_text
    recordings = [
        {
            "id": item.pk,
            "recording": recording_text(item),
            "recording_deleted": bool(item.recording_deleted_at),
            "transcript": item.transcript or "transcript coming",
            "drawings": item.drawings or [],
        }
        for item in meeting.recordings.all()
    ]
    return {
        "id": meeting.pk,
        "line": line,
        "status": meeting.status,
        "joined": list(meeting.people.exclude(joined_at__isnull=True).values_list("name", flat=True)),
        "length_minutes": length,
        "screen_shared": meeting.screen_shared,
        "recordings": recordings,
        "summary": meeting.summary,
        "card_red": meeting.card_red,
    }


def ticket_meetings(ticket, customer):
    return [meeting_ticket_payload(item, customer) for item in ticket.meetings.all()]
