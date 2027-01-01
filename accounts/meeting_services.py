from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from .help_services import active_distributor, next_ticket_number
from .hours_services import closed_days_for, is_open_at
from .models import (
    CalendarAccount, CalendarBusy, CustomerOrganization, FieldFlow360Hours, Meeting, MeetingProfile,
    Role, Ticket, User,
)

TIME_GONE = "That time just went"
NO_FREE = "No free time, try chat or call"
DISCONNECTED = "Your calendar is disconnected. Reconnect"


def profile_for(user):
    profile, _ = MeetingProfile.objects.get_or_create(user=user)
    return profile


def account_for(user):
    return CalendarAccount.objects.filter(user=user).first()


def calendar_ready(user):
    if not (user.booking_enabled and user.is_active):
        return False
    account = account_for(user)
    return bool(account and account.connected)


def settings_payload(user):
    profile = profile_for(user)
    account = account_for(user)
    connected = bool(account and account.connected)
    return {
        "calendar": None if account is None else {
            "provider": account.provider,
            "account_email": account.account_email,
            "connected": account.connected,
            "checked_at": account.checked_at,
            "warning": account.warning,
        },
        "booking_enabled": bool(user.booking_enabled and connected),
        "booking_greyed": not connected,
        "booking_note": "" if connected else "Customers cannot book you until your calendar is connected.",
        "use_team_hours": profile.use_team_hours,
        "meeting_hours": profile.meeting_hours,
        "length_minutes": profile.length_minutes,
        "gap_minutes": profile.gap_minutes,
        "earliest_hours": profile.earliest_hours,
        "furthest_days": profile.furthest_days,
        "record_every_meeting": profile.record_every_meeting,
    }


def save_settings(user, data):
    profile = profile_for(user)
    account = account_for(user)
    if "booking_enabled" in data:
        if data["booking_enabled"] and not (account and account.connected):
            raise ValidationError({"booking_enabled": "Customers cannot book you until your calendar is connected."})
        user.booking_enabled = data["booking_enabled"]
        user.save(update_fields=["booking_enabled"])
    for field in ("use_team_hours", "meeting_hours", "length_minutes", "gap_minutes", "earliest_hours", "furthest_days", "record_every_meeting"):
        if field in data:
            setattr(profile, field, data[field])
    profile.save()
    return settings_payload(user)


def start_google_connect(user):
    from .google_calendar import auth_url, google_configured
    if not google_configured():
        raise ValidationError({"provider": "Google Calendar is not configured."})
    return {"auth_url": auth_url(user), "provider": "google"}


def start_outlook_connect(user):
    from .outlook_calendar import auth_url, outlook_configured
    if not outlook_configured():
        raise ValidationError({"provider": "Outlook Calendar is not configured."})
    return {"auth_url": auth_url(user), "provider": "outlook"}


def finish_google_connect(user, code):
    from .google_calendar import exchange_code, google_email, sync_busy
    return _finish_provider_connect(user, "google", code, exchange_code, google_email, sync_busy, "Google")


def finish_outlook_connect(user, code):
    from .outlook_calendar import exchange_code, outlook_email, sync_busy
    return _finish_provider_connect(user, "outlook", code, exchange_code, outlook_email, sync_busy, "Outlook")


def _finish_provider_connect(user, provider, code, exchange_code, read_email, sync_busy, label):
    payload = exchange_code(code)
    access = payload.get("access_token")
    if not access:
        raise ValidationError({"calendar": f"{label} did not return an access token."})
    email = read_email(access)
    taken = CalendarAccount.objects.filter(account_email__iexact=email, connected=True).exclude(user=user).select_related("user").first()
    if taken:
        raise ValidationError({"account_email": f"This calendar is already connected by {taken.user.full_name}"})
    previous = CalendarAccount.objects.filter(user=user).first()
    same_provider = previous is not None and previous.provider == provider
    refresh = payload.get("refresh_token") or (previous.refresh_token if same_provider else "")
    if not refresh:
        raise ValidationError({"calendar": f"{label} did not return a refresh token. Reconnect and allow access again."})
    account, _ = CalendarAccount.objects.update_or_create(
        user=user,
        defaults={
            "provider": provider,
            "account_email": email,
            "connected": True,
            "warning": "",
            "checked_at": timezone.now(),
            "access_token": access,
            "refresh_token": refresh,
            "token_expiry": timezone.now() + timedelta(seconds=int(payload.get("expires_in", 3600))),
        },
    )
    CalendarBusy.objects.filter(user=user).exclude(source="debug").exclude(source=provider).delete()
    user.calendar_provider = provider
    user.booking_enabled = True
    user.save(update_fields=["calendar_provider", "booking_enabled"])
    profile_for(user)
    try:
        sync_busy(user)
    except ValidationError:
        mark_disconnected(user)
        raise
    return account


def sync_agent_calendar(user):
    account = account_for(user)
    if account is None or not account.connected or not account.refresh_token:
        return
    try:
        if account.provider == "google":
            from .google_calendar import sync_busy
        elif account.provider == "outlook":
            from .outlook_calendar import sync_busy
        else:
            return
        sync_busy(user, days=profile_for(user).furthest_days)
    except ValidationError:
        mark_disconnected(user)


def write_calendar_meeting(meeting):
    account = account_for(meeting.agent)
    if account is None or not account.connected or not account.refresh_token:
        return ""
    if account.provider == "google":
        from .google_calendar import write_meeting
        return write_meeting(meeting)
    if account.provider == "outlook":
        from .outlook_calendar import write_meeting
        return write_meeting(meeting)
    return ""


def update_calendar_meeting(meeting):
    account = account_for(meeting.agent)
    if account is None or not account.connected or not account.refresh_token:
        return meeting.calendar_event_id
    if account.provider == "google":
        from .google_calendar import update_meeting
        return update_meeting(meeting)
    if account.provider == "outlook":
        from .outlook_calendar import update_meeting
        return update_meeting(meeting)
    return meeting.calendar_event_id


def delete_calendar_meeting(meeting):
    account = account_for(meeting.agent)
    if account is None or not account.connected or not account.refresh_token:
        return
    if account.provider == "google":
        from .google_calendar import delete_meeting
        delete_meeting(meeting)
    elif account.provider == "outlook":
        from .outlook_calendar import delete_meeting
        delete_meeting(meeting)


def connect_calendar(user, provider, account_email):
    if provider not in ("google", "outlook"):
        raise ValidationError({"provider": "Use google or outlook."})
    taken = CalendarAccount.objects.filter(account_email__iexact=account_email, connected=True).exclude(user=user).select_related("user").first()
    if taken:
        raise ValidationError({"account_email": f"This calendar is already connected by {taken.user.full_name}"})
    account, _ = CalendarAccount.objects.update_or_create(
        user=user,
        defaults={
            "provider": provider, "account_email": account_email, "connected": True,
            "warning": "", "checked_at": timezone.now(),
            "access_token": "", "refresh_token": "", "token_expiry": None,
        },
    )
    user.calendar_provider = provider
    user.booking_enabled = True
    user.save(update_fields=["calendar_provider", "booking_enabled"])
    profile_for(user)
    return account


def disconnect_calendar(user):
    account = account_for(user)
    if account:
        account.connected = False
        account.warning = DISCONNECTED
        account.access_token = ""
        account.save(update_fields=["connected", "warning", "access_token"])
    user.calendar_provider = ""
    user.booking_enabled = False
    user.save(update_fields=["calendar_provider", "booking_enabled"])
    return settings_payload(user)


def mark_disconnected(user):
    account = account_for(user)
    if account is None:
        return
    account.connected = False
    account.warning = DISCONNECTED
    account.save(update_fields=["connected", "warning"])
    user.booking_enabled = False
    user.save(update_fields=["booking_enabled"])
    send_mail(DISCONNECTED, DISCONNECTED, None, [user.email], fail_silently=True)


def side_agents(side, distributor):
    people = User.objects.filter(is_active=True, booking_enabled=True)
    if side == CustomerOrganization.DefaultSide.FF360:
        return people.filter(distributor__isnull=True, role__in=(Role.FF360_AGENT, Role.FF360_ADMIN))
    return people.filter(distributor=distributor)


def team_schedule(side, distributor):
    if side == CustomerOrganization.DefaultSide.FF360:
        return FieldFlow360Hours.load(), None
    return distributor, distributor.pk


def agent_hours_ok(agent, moment, side, distributor):
    profile = profile_for(agent)
    schedule, distributor_id = team_schedule(side, distributor)
    closed = {item.date for item in closed_days_for(distributor_id)}
    if not is_open_at(schedule, closed, moment):
        return False
    if profile.use_team_hours:
        return True
    local = moment.astimezone(ZoneInfo(schedule.time_zone or "UTC"))
    day = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")[local.weekday()]
    clock = local.strftime("%H:%M")
    for start, end in profile.meeting_hours.get(day) or []:
        if start <= clock < end:
            return True
    return False


def overlaps(start, end, other_start, other_end):
    return start < other_end and end > other_start


def agent_free(agent, start, side, distributor):
    if not calendar_ready(agent):
        return False
    profile = profile_for(agent)
    now = timezone.now()
    if start < now + timedelta(hours=profile.earliest_hours):
        return False
    if start > now + timedelta(days=profile.furthest_days):
        return False
    end = start + timedelta(minutes=profile.length_minutes)
    if not agent_hours_ok(agent, start, side, distributor):
        return False
    if not agent_hours_ok(agent, end - timedelta(minutes=1), side, distributor):
        return False
    for block in CalendarBusy.objects.filter(user=agent, busy=True):
        block_start = block.starts_at
        block_end = block.ends_at
        if block.all_day:
            zone = ZoneInfo("UTC")
            day = start.astimezone(zone).date()
            if block_start.astimezone(zone).date() <= day <= (block_end.astimezone(zone).date()):
                return False
        elif overlaps(start, end, block_start, block_end):
            return False
    gap = timedelta(minutes=profile.gap_minutes)
    for meeting in Meeting.objects.filter(agent=agent, status="booked"):
        if overlaps(start - gap, end + gap, meeting.starts_at, meeting.ends_at):
            return False
    return True


def week_bounds(moment, zone):
    local = moment.astimezone(ZoneInfo(zone))
    start = (local - timedelta(days=local.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    return start, start + timedelta(days=7)


def meetings_this_week(agent, moment, zone):
    start, end = week_bounds(moment, zone)
    return Meeting.objects.filter(agent=agent, status="booked", starts_at__gte=start, starts_at__lt=end).count()


def knows_customer(agent, person):
    return Ticket.objects.filter(person=person, assignee=agent).exists()


def pick_agent(agents, person, moment, zone):
    ranked = sorted(
        agents,
        key=lambda agent: (meetings_this_week(agent, moment, zone), 0 if knows_customer(agent, person) else 1, agent.pk),
    )
    return ranked[0] if ranked else None


def free_agents_at(side, distributor, start):
    return [agent for agent in side_agents(side, distributor) if agent_free(agent, start, side, distributor)]


def offered_times(person, side, customer_zone):
    distributor = active_distributor(person.organization)
    if side == CustomerOrganization.DefaultSide.DISTRIBUTOR and distributor is None:
        raise ValidationError({"side": "This organization has no active distributor."})
    agents = [agent for agent in side_agents(side, distributor) if calendar_ready(agent)]
    for agent in agents:
        sync_agent_calendar(agent)
    agents = [agent for agent in agents if calendar_ready(agent)]
    if not agents:
        return {"available": False, "days": [], "message": NO_FREE}
    schedule, _ = team_schedule(side, distributor)
    zone_name = customer_zone or person.time_zone or "UTC"
    zone = ZoneInfo(zone_name)
    now = timezone.now()
    earliest_hours = min(profile_for(agent).earliest_hours for agent in agents)
    furthest_days = max(profile_for(agent).furthest_days for agent in agents)
    earliest = now + timedelta(hours=earliest_hours)
    furthest = now + timedelta(days=furthest_days)
    days = []
    cursor = earliest.astimezone(zone).replace(second=0, microsecond=0)
    minute = (cursor.minute // 30) * 30
    cursor = cursor.replace(minute=minute)
    if cursor < earliest.astimezone(zone):
        cursor += timedelta(minutes=30)
    end_limit = furthest.astimezone(zone)
    seen = {}
    while cursor <= end_limit:
        start = cursor.astimezone(ZoneInfo("UTC"))
        if free_agents_at(side, distributor, start):
            day = cursor.date().isoformat()
            seen.setdefault(day, []).append(cursor.strftime("%H:%M"))
        cursor += timedelta(minutes=30)
    for day, times in seen.items():
        days.append({"date": day, "times": times})
    return {
        "available": True,
        "time_zone": zone_name,
        "length_minutes": 30,
        "days": days,
        "message": "" if days else NO_FREE,
    }


def existing_booking(person, side):
    return Meeting.objects.filter(person=person, side=side, status="booked", starts_at__gte=timezone.now()).order_by("starts_at").first()


@transaction.atomic
def book_meeting(person, side, start, about, email, confirm=False):
    distributor = active_distributor(person.organization)
    about = (about or "").strip()
    email = (email or "").strip()
    if not about:
        raise ValidationError({"about": "Say what we should look at."})
    if not email:
        raise ValidationError({"email": "Enter an email for the invite."})
    current = existing_booking(person, side)
    if current and not confirm:
        stamp = current.starts_at.strftime("%a %H:%M")
        raise ValidationError({"confirm": f"You already have {stamp}, book another?"})
    locked_ids = list(side_agents(side, distributor).values_list("pk", flat=True))
    list(User.objects.select_for_update().filter(pk__in=locked_ids).order_by("pk"))
    for agent in side_agents(side, distributor):
        sync_agent_calendar(agent)
    agents = free_agents_at(side, distributor, start)
    schedule, _ = team_schedule(side, distributor)
    chosen = pick_agent(agents, person, start, schedule.time_zone or "UTC")
    if chosen is None:
        offered_times(person, side, person.time_zone)
        raise ValidationError({"start": TIME_GONE})
    profile = profile_for(chosen)
    end = start + timedelta(minutes=profile.length_minutes)
    ticket = Ticket.objects.create(
        customer=person.organization, person=person,
        origin=None if side == CustomerOrganization.DefaultSide.FF360 else distributor,
        owner=None if side == CustomerOrganization.DefaultSide.FF360 else distributor,
        assignee=chosen, number=next_ticket_number(), subject=about[:255], channel="meeting",
        status=Ticket.Status.OPEN, email_token=__import__("secrets").token_hex(16), popup_open=True,
    )
    meeting = Meeting.objects.create(
        ticket=ticket, person=person, agent=chosen, side=side, starts_at=start, ends_at=end,
        about=about, invite_email=email,
    )
    try:
        meeting.calendar_event_id = write_calendar_meeting(meeting)
        if meeting.calendar_event_id:
            meeting.save(update_fields=["calendar_event_id"])
    except ValidationError:
        mark_disconnected(chosen)
    from .chat_live import publish_board
    from .meeting_invite import after_booked
    publish_board(ticket)
    after_booked(meeting)
    return meeting


def overlap_warning(user, start, end):
    count = Meeting.objects.filter(
        agent=user, status="booked", starts_at__lt=end, ends_at__gt=start,
    ).count()
    if not count:
        return ""
    noun = "meeting" if count == 1 else "meetings"
    return f"You have {count} {noun} in this time"


def warn_closed_day_meetings(distributor_id, day):
    from .transfer_services import notify
    meetings = Meeting.objects.filter(status="booked", starts_at__date=day).select_related("agent", "ticket")
    if distributor_id is None:
        meetings = meetings.filter(side=CustomerOrganization.DefaultSide.FF360)
    else:
        meetings = meetings.filter(side=CustomerOrganization.DefaultSide.DISTRIBUTOR, agent__distributor_id=distributor_id)
    warned = set()
    for meeting in meetings:
        if meeting.agent_id in warned:
            continue
        warned.add(meeting.agent_id)
        notify(
            meeting.agent, meeting.ticket, "meeting",
            "This side is closed on a day that already has a meeting.",
        )


def meeting_payload(meeting, zone_name=None):
    from .meeting_room import closes_at
    zone = ZoneInfo(zone_name or meeting.person.time_zone or "UTC")
    local = meeting.starts_at.astimezone(zone)
    return {
        "id": meeting.pk,
        "ticket_id": meeting.ticket_id,
        "number": meeting.ticket.number,
        "day": local.date().isoformat(),
        "time": local.strftime("%H:%M"),
        "agent": meeting.agent.full_name,
        "join": f"/help/meetings/{meeting.pk}/",
        "invite": "" if meeting.kind == "meet_now" else f"Invite + calendar file sent to {meeting.invite_email}",
        "about": meeting.about,
        "join_token": meeting.join_token,
        "status": meeting.status,
        "kind": meeting.kind,
        "closes_at": closes_at(meeting),
    }


def parse_start(value, zone_name):
    try:
        moment = datetime.fromisoformat(value)
    except ValueError as error:
        raise ValidationError({"start": "Use a date and time."}) from error
    if timezone.is_naive(moment):
        moment = timezone.make_aware(moment, ZoneInfo(zone_name or "UTC"))
    return moment
