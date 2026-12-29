import secrets
from datetime import timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.mail import EmailMessage
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from .help_services import next_ticket_number
from .meeting_services import (
    calendar_ready, delete_calendar_meeting, free_agents_at, offered_times, parse_start,
    pick_agent, profile_for, side_agents, team_schedule, update_calendar_meeting, write_calendar_meeting,
)
from .models import CustomerOrganization, Meeting, Ticket, TicketEntry, User
from .ticket_services import can_write, ticket_or_404
from .transfer_services import notify


def new_token():
    return secrets.token_hex(16)


def ensure_join_token(meeting):
    if not meeting.join_token:
        meeting.join_token = new_token()
        meeting.save(update_fields=["join_token"])
    return meeting.join_token


def side_label(meeting):
    if meeting.side == CustomerOrganization.DefaultSide.FF360:
        return "FieldFlow360"
    ticket = meeting.ticket
    if ticket.owner_id:
        return ticket.owner.name
    if ticket.origin_id:
        return ticket.origin.name
    return "FieldFlow360"


def local_when(meeting, zone_name=None):
    zone = ZoneInfo(zone_name or meeting.person.time_zone or "UTC")
    local = meeting.starts_at.astimezone(zone)
    return local.strftime("%a %d %b, %H:%M"), zone.key


def join_links(meeting):
    token = ensure_join_token(meeting)
    base = f"{settings.PORTAL_ORIGIN}/api/meetings/link/{token}"
    return {
        "join": f"{base}/",
        "change": f"{base}/change/",
        "cancel": f"{base}/cancel/",
    }


def calendar_file(meeting):
    stamp = timezone.now().strftime("%Y%m%dT%H%M%SZ")
    start = meeting.starts_at.strftime("%Y%m%dT%H%M%SZ")
    end = meeting.ends_at.strftime("%Y%m%dT%H%M%SZ")
    links = join_links(meeting)
    return "\r\n".join([
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//FieldFlow360 Support//EN",
        "BEGIN:VEVENT",
        f"UID:meeting-{meeting.pk}@fieldflow360",
        f"DTSTAMP:{stamp}",
        f"DTSTART:{start}",
        f"DTEND:{end}",
        f"SUMMARY:Video meeting with {side_label(meeting)}",
        f"DESCRIPTION:{meeting.about}\\nJoin: {links['join']}",
        "END:VEVENT",
        "END:VCALENDAR",
        "",
    ])


def send_invite(meeting, moved=False):
    ensure_join_token(meeting)
    when, zone = local_when(meeting)
    links = join_links(meeting)
    subject = f"Video meeting with {side_label(meeting)} · {when}"
    if moved:
        subject = f"Meeting moved · {subject}"
    body = "\n".join([
        f"{meeting.person.name} · {meeting.agent.full_name}",
        f"{when} ({zone})",
        meeting.about,
        "",
        f"Join the meeting: {links['join']}",
        f"Change the time: {links['change']}",
        f"Cancel the meeting: {links['cancel']}",
    ])
    message = EmailMessage(subject, body, None, [meeting.invite_email])
    message.attach("invite.ics", calendar_file(meeting), "text/calendar")
    message.send(fail_silently=True)


def add_meeting_line(meeting, body, customer_body=None):
    entry = TicketEntry.objects.create(
        ticket=meeting.ticket,
        kind=TicketEntry.Kind.MEETING,
        body=body,
        author_name=meeting.agent.full_name,
        author_side=side_label(meeting),
        author_user=meeting.agent,
    )
    from .chat_live import publish_later
    publish_later(entry)
    return entry


def after_booked(meeting):
    ensure_join_token(meeting)
    send_invite(meeting)
    when, _zone = local_when(meeting)
    add_meeting_line(meeting, f"Video meeting with {meeting.agent.full_name} · {when}")
    return meeting


def meeting_by_token(token):
    meeting = Meeting.objects.select_related("ticket", "person", "agent", "ticket__owner", "ticket__origin").filter(join_token=token).first()
    if meeting:
        return meeting, False
    moved = Meeting.objects.select_related("ticket", "person", "agent").filter(previous_join_token=token).first()
    if moved:
        return moved, True
    raise ValidationError({"meeting": "This meeting link is not valid."})


def cancel_meeting(meeting, who):
    if meeting.status == "cancelled":
        return meeting
    if meeting.status in ("ended", "no_show"):
        raise ValidationError({"meeting": "This meeting has ended · Book another"})
    try:
        delete_calendar_meeting(meeting)
    except ValidationError:
        pass
    meeting.status = "cancelled"
    meeting.cancelled_by = who
    meeting.calendar_event_id = ""
    meeting.save(update_fields=["status", "cancelled_by", "calendar_event_id"])
    notify(meeting.agent, meeting.ticket, "meeting", f"#{meeting.ticket.number} · meeting cancelled")
    add_meeting_line(meeting, f"Cancelled by {who} · Book another")
    EmailMessage(
        f"Meeting cancelled · {side_label(meeting)}",
        f"Cancelled by {who} · Book another",
        None,
        [meeting.invite_email],
    ).send(fail_silently=True)
    return meeting


def change_meeting_time(meeting, start, zone_name=None):
    if meeting.status != "booked":
        raise ValidationError({"meeting": "This meeting cannot be changed."})
    start = parse_start(start, zone_name or meeting.person.time_zone) if isinstance(start, str) else start
    distributor = meeting.person.organization.distributor if meeting.side != CustomerOrganization.DefaultSide.FF360 else None
    if meeting.side != CustomerOrganization.DefaultSide.FF360:
        from .help_services import active_distributor
        distributor = active_distributor(meeting.person.organization)
    agents = free_agents_at(meeting.side, distributor, start)
    if meeting.agent in agents or any(agent.pk == meeting.agent_id for agent in agents):
        chosen = meeting.agent
    else:
        schedule, _ = team_schedule(meeting.side, distributor)
        chosen = pick_agent(agents, meeting.person, start, schedule.time_zone or "UTC")
    if chosen is None:
        raise ValidationError({"start": "That time just went"})
    old_agent = meeting.agent
    try:
        delete_calendar_meeting(meeting)
    except ValidationError:
        pass
    profile = profile_for(chosen)
    meeting.previous_join_token = meeting.join_token or ""
    meeting.join_token = new_token()
    meeting.agent = chosen
    meeting.starts_at = start
    meeting.ends_at = start + timedelta(minutes=profile.length_minutes)
    meeting.calendar_event_id = ""
    meeting.reminder_hour_sent_at = None
    meeting.reminder_soon_sent_at = None
    meeting.save()
    if old_agent.pk != chosen.pk:
        meeting.ticket.assignee = chosen
        meeting.ticket.save(update_fields=["assignee"])
    try:
        meeting.calendar_event_id = write_calendar_meeting(meeting)
        meeting.save(update_fields=["calendar_event_id"])
    except ValidationError:
        pass
    send_invite(meeting, moved=True)
    when, _zone = local_when(meeting)
    add_meeting_line(meeting, f"Video meeting with {meeting.agent.full_name} · {when}")
    return meeting


def change_times_payload(meeting):
    return offered_times(meeting.person, meeting.side, meeting.person.time_zone)


def require_ticket_write(actor, ticket):
    ticket_or_404(actor, ticket.pk)
    if not can_write(actor, ticket):
        raise PermissionDenied()
    return ticket


def meet_now(actor, ticket):
    require_ticket_write(actor, ticket)
    if ticket.person_id is None:
        raise ValidationError({"meeting": "This ticket has no customer."})
    now = timezone.now()
    profile = profile_for(actor)
    meeting = Meeting.objects.create(
        ticket=ticket,
        person=ticket.person,
        agent=actor,
        side=CustomerOrganization.DefaultSide.FF360 if ticket.owner_id is None else CustomerOrganization.DefaultSide.DISTRIBUTOR,
        starts_at=now,
        ends_at=now + timedelta(minutes=profile.length_minutes),
        about=ticket.subject or "Video meeting",
        invite_email=ticket.person.email or "noreply@fieldflow360.com",
        kind="meet_now",
        join_token=new_token(),
        room_opened_at=now,
    )
    try:
        meeting.calendar_event_id = write_calendar_meeting(meeting)
        meeting.save(update_fields=["calendar_event_id"])
    except ValidationError:
        pass
    TicketEntry.objects.create(
        ticket=ticket,
        kind=TicketEntry.Kind.MESSAGE,
        body=f"{actor.full_name} invites you to a video meeting · Join",
        author_name=actor.full_name,
        author_side=side_label(meeting),
        author_user=actor,
    )
    add_meeting_line(meeting, f"Video meeting with {actor.full_name} · now")
    from .chat_live import publish_board
    publish_board(ticket)
    return meeting


def schedule_from_ticket(actor, ticket, start, about, email, zone_name=None):
    require_ticket_write(actor, ticket)
    if not calendar_ready(actor):
        raise ValidationError({"calendar": "Connect your calendar first"})
    if ticket.person_id is None:
        raise ValidationError({"meeting": "This ticket has no customer."})
    start = parse_start(start, zone_name or ticket.person.time_zone)
    side = CustomerOrganization.DefaultSide.FF360 if ticket.owner_id is None else CustomerOrganization.DefaultSide.DISTRIBUTOR
    distributor = ticket.owner
    from .meeting_services import agent_free
    if not agent_free(actor, start, side, distributor):
        raise ValidationError({"start": "That time just went"})
    profile = profile_for(actor)
    meeting = Meeting.objects.create(
        ticket=ticket,
        person=ticket.person,
        agent=actor,
        side=side,
        starts_at=start,
        ends_at=start + timedelta(minutes=profile.length_minutes),
        about=(about or ticket.subject or "Video meeting").strip(),
        invite_email=(email or ticket.person.email).strip(),
        kind="scheduled",
        join_token=new_token(),
    )
    try:
        meeting.calendar_event_id = write_calendar_meeting(meeting)
        meeting.save(update_fields=["calendar_event_id"])
    except ValidationError:
        pass
    after_booked(meeting)
    return meeting


def agent_free_times(actor, ticket):
    if not calendar_ready(actor):
        return {"available": False, "days": [], "message": "Connect your calendar first"}
    side = "ff360" if ticket.owner_id is None else "distributor"
    payload = offered_times(ticket.person, side, ticket.person.time_zone if ticket.person_id else None)
    return payload


def move_or_ask(meeting, side, distributor):
    if meeting.status != "booked" or meeting.starts_at < timezone.now():
        return meeting
    agents = [agent for agent in free_agents_at(side, distributor, meeting.starts_at) if agent.pk != meeting.agent_id]
    schedule, _ = team_schedule(side, distributor)
    chosen = pick_agent(agents, meeting.person, meeting.starts_at, schedule.time_zone or "UTC")
    try:
        delete_calendar_meeting(meeting)
    except ValidationError:
        pass
    if chosen is None:
        meeting.status = "needs_time"
        meeting.calendar_event_id = ""
        meeting.previous_join_token = meeting.join_token or ""
        meeting.join_token = new_token()
        meeting.save(update_fields=["status", "calendar_event_id", "previous_join_token", "join_token"])
        links = join_links(meeting)
        EmailMessage(
            "Pick another meeting time",
            f"Please pick another time: {links['change']}",
            None,
            [meeting.invite_email],
        ).send(fail_silently=True)
        add_meeting_line(meeting, "Please pick another meeting time")
        return meeting
    meeting.agent = chosen
    meeting.side = side
    meeting.calendar_event_id = ""
    meeting.save(update_fields=["agent", "side", "calendar_event_id"])
    try:
        meeting.calendar_event_id = write_calendar_meeting(meeting)
        meeting.save(update_fields=["calendar_event_id"])
    except ValidationError:
        pass
    send_invite(meeting, moved=True)
    add_meeting_line(meeting, f"Video meeting with {chosen.full_name} · moved")
    return meeting


def move_ticket_meetings(ticket, side, distributor):
    for meeting in ticket.meetings.filter(status="booked"):
        move_or_ask(meeting, side, distributor)


def move_agent_meetings(agent):
    side = CustomerOrganization.DefaultSide.FF360 if agent.distributor_id is None else CustomerOrganization.DefaultSide.DISTRIBUTOR
    for meeting in Meeting.objects.filter(agent=agent, status="booked", starts_at__gte=timezone.now()).select_related("ticket", "person", "person__organization"):
        move_or_ask(meeting, side, agent.distributor)


def send_due_reminders():
    now = timezone.now()
    hour_from = now + timedelta(minutes=50)
    hour_to = now + timedelta(minutes=70)
    soon_from = now + timedelta(minutes=5)
    soon_to = now + timedelta(minutes=15)
    for meeting in Meeting.objects.filter(status="booked", reminder_hour_sent_at__isnull=True, starts_at__gte=hour_from, starts_at__lte=hour_to).select_related("person", "agent", "ticket"):
        when, zone = local_when(meeting)
        EmailMessage(
            f"Reminder · Video meeting with {side_label(meeting)} · {when}",
            f"{when} ({zone})\nJoin: {join_links(meeting)['join']}",
            None,
            [meeting.invite_email],
        ).send(fail_silently=True)
        meeting.reminder_hour_sent_at = now
        meeting.save(update_fields=["reminder_hour_sent_at"])
    for meeting in Meeting.objects.filter(status="booked", reminder_soon_sent_at__isnull=True, starts_at__gte=soon_from, starts_at__lte=soon_to).select_related("person", "agent", "ticket"):
        notify(meeting.agent, meeting.ticket, "meeting", f"#{meeting.ticket.number} · meeting in 10 minutes")
        meeting.reminder_soon_sent_at = now
        meeting.save(update_fields=["reminder_soon_sent_at"])
    for meeting in Meeting.objects.filter(status="booked", starts_at__lte=now - timedelta(minutes=5), agent_joined_at__isnull=True, customer_joined_at__isnull=False):
        if not meeting.card_red:
            meeting.card_red = True
            meeting.save(update_fields=["card_red"])
            notify(meeting.agent, meeting.ticket, "meeting", f"#{meeting.ticket.number} · customer waiting")
    # Meet now stays open until someone ends it or the cap is reached.
    for meeting in Meeting.objects.filter(status="booked", starts_at__lte=now - timedelta(minutes=15), customer_joined_at__isnull=True).exclude(kind="meet_now"):
        meeting.status = "no_show"
        meeting.ended_at = now
        meeting.save(update_fields=["status", "ended_at"])
        add_meeting_line(meeting, f"{meeting.person.name} did not join")
    from .meeting_room import MAX_AFTER_START, finish_meeting
    for meeting in Meeting.objects.filter(status="booked", empty_since__isnull=False, empty_since__lte=now - timedelta(minutes=15)):
        finish_meeting(meeting, ended_for_all=False)
    for meeting in Meeting.objects.filter(status="booked", starts_at__lt=now - MAX_AFTER_START).select_related("agent", "ticket"):
        finish_meeting(meeting, ended_for_all=False)
