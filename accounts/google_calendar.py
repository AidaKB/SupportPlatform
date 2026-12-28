import json
from datetime import timedelta
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from django.conf import settings
from django.core import signing
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from .models import CalendarAccount, CalendarBusy

SCOPES = " ".join([
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/calendar.freebusy",
    "https://www.googleapis.com/auth/calendar.events",
])
STATE_SALT = "google-calendar"


def google_configured():
    return bool(settings.GOOGLE_CLIENT_ID and settings.GOOGLE_CLIENT_SECRET)


def auth_url(user):
    if not google_configured():
        raise ValidationError({"provider": "Google Calendar is not configured."})
    state = signing.dumps({"uid": user.pk}, salt=STATE_SALT)
    query = urlencode({
        "client_id": settings.GOOGLE_CLIENT_ID,
        "redirect_uri": settings.GOOGLE_REDIRECT_URI,
        "response_type": "code",
        "scope": SCOPES,
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
        "state": state,
    })
    return f"https://accounts.google.com/o/oauth2/v2/auth?{query}"


def user_from_state(state):
    try:
        payload = signing.loads(state, salt=STATE_SALT, max_age=600)
    except signing.BadSignature as error:
        raise ValidationError({"state": "This Google connection link has expired."}) from error
    from .models import User
    user = User.objects.filter(pk=payload.get("uid"), is_active=True).first()
    if user is None:
        raise ValidationError({"state": "This Google connection link is not valid."})
    return user


def _request(url, data=None, headers=None, method=None):
    body = None
    req_headers = dict(headers or {})
    if data is not None and not isinstance(data, (bytes, bytearray)):
        if req_headers.get("Content-Type") == "application/x-www-form-urlencoded":
            body = urlencode(data).encode()
        else:
            body = json.dumps(data).encode()
            req_headers.setdefault("Content-Type", "application/json")
    request = Request(url, data=body, headers=req_headers, method=method)
    try:
        with urlopen(request, timeout=20) as response:
            raw = response.read().decode()
            return json.loads(raw) if raw else {}
    except HTTPError as error:
        detail = error.read().decode() if error.fp else str(error)
        raise ValidationError({"calendar": f"Google Calendar request failed: {detail[:200]}"}) from error
    except URLError as error:
        raise ValidationError({"calendar": "Google Calendar could not be reached."}) from error


def exchange_code(code):
    return _request(
        "https://oauth2.googleapis.com/token",
        {
            "code": code,
            "client_id": settings.GOOGLE_CLIENT_ID,
            "client_secret": settings.GOOGLE_CLIENT_SECRET,
            "redirect_uri": settings.GOOGLE_REDIRECT_URI,
            "grant_type": "authorization_code",
        },
        {"Content-Type": "application/x-www-form-urlencoded"},
    )


def refresh_access(account):
    if account.access_token and account.token_expiry and account.token_expiry > timezone.now() + timedelta(minutes=1):
        return account.access_token
    if not account.refresh_token:
        raise ValidationError({"calendar": "Google Calendar needs to be reconnected."})
    payload = _request(
        "https://oauth2.googleapis.com/token",
        {
            "refresh_token": account.refresh_token,
            "client_id": settings.GOOGLE_CLIENT_ID,
            "client_secret": settings.GOOGLE_CLIENT_SECRET,
            "grant_type": "refresh_token",
        },
        {"Content-Type": "application/x-www-form-urlencoded"},
    )
    account.access_token = payload["access_token"]
    account.token_expiry = timezone.now() + timedelta(seconds=int(payload.get("expires_in", 3600)))
    account.save(update_fields=["access_token", "token_expiry"])
    return account.access_token


def google_email(access_token):
    payload = _request(
        "https://www.googleapis.com/oauth2/v2/userinfo",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    email = (payload.get("email") or "").strip()
    if not email:
        raise ValidationError({"calendar": "Google did not return the calendar email."})
    return email


def sync_busy(user, days=14):
    account = CalendarAccount.objects.filter(user=user, provider="google", connected=True).first()
    if account is None or not account.refresh_token:
        return
    token = refresh_access(account)
    start = timezone.now()
    end = start + timedelta(days=days)
    payload = _request(
        "https://www.googleapis.com/calendar/v3/freeBusy",
        {
            "timeMin": start.isoformat(),
            "timeMax": end.isoformat(),
            "items": [{"id": "primary"}],
        },
        {"Authorization": f"Bearer {token}"},
    )
    busy = (((payload.get("calendars") or {}).get("primary") or {}).get("busy") or [])
    CalendarBusy.objects.filter(user=user, source="google").delete()
    for block in busy:
        CalendarBusy.objects.create(
            user=user,
            starts_at=block["start"],
            ends_at=block["end"],
            busy=True,
            source="google",
        )
    account.checked_at = timezone.now()
    account.warning = ""
    account.save(update_fields=["checked_at", "warning"])


def _event_body(meeting):
    return {
        "summary": f"Meeting with {meeting.person.name}",
        "description": f"{meeting.about}\nTicket #{meeting.ticket.number}",
        "start": {"dateTime": meeting.starts_at.isoformat()},
        "end": {"dateTime": meeting.ends_at.isoformat()},
    }


def write_meeting(meeting):
    account = CalendarAccount.objects.filter(user=meeting.agent, provider="google", connected=True).first()
    if account is None or not account.refresh_token:
        return ""
    token = refresh_access(account)
    payload = _request(
        "https://www.googleapis.com/calendar/v3/calendars/primary/events",
        _event_body(meeting),
        {"Authorization": f"Bearer {token}"},
    )
    return payload.get("id") or ""


def update_meeting(meeting):
    if not meeting.calendar_event_id:
        return write_meeting(meeting)
    account = CalendarAccount.objects.filter(user=meeting.agent, provider="google", connected=True).first()
    if account is None or not account.refresh_token:
        return meeting.calendar_event_id
    token = refresh_access(account)
    _request(
        f"https://www.googleapis.com/calendar/v3/calendars/primary/events/{meeting.calendar_event_id}",
        _event_body(meeting),
        {"Authorization": f"Bearer {token}"},
        method="PATCH",
    )
    return meeting.calendar_event_id


def delete_meeting(meeting):
    if not meeting.calendar_event_id:
        return
    account = CalendarAccount.objects.filter(user=meeting.agent, provider="google", connected=True).first()
    if account is None or not account.refresh_token:
        return
    token = refresh_access(account)
    _request(
        f"https://www.googleapis.com/calendar/v3/calendars/primary/events/{meeting.calendar_event_id}",
        headers={"Authorization": f"Bearer {token}"},
        method="DELETE",
    )
