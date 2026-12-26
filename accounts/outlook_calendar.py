import json
from datetime import datetime, timedelta
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core import signing
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from .models import CalendarAccount, CalendarBusy

SCOPES = " ".join([
    "offline_access",
    "openid",
    "email",
    "User.Read",
    "Calendars.ReadWrite",
])
STATE_SALT = "outlook-calendar"
BUSY_STATUSES = {"busy", "oof", "tentative"}


def outlook_configured():
    return bool(settings.OUTLOOK_CLIENT_ID and settings.OUTLOOK_CLIENT_SECRET)


def _tenant():
    return settings.OUTLOOK_TENANT or "common"


def auth_url(user):
    if not outlook_configured():
        raise ValidationError({"provider": "Outlook Calendar is not configured."})
    state = signing.dumps({"uid": user.pk}, salt=STATE_SALT)
    query = urlencode({
        "client_id": settings.OUTLOOK_CLIENT_ID,
        "redirect_uri": settings.OUTLOOK_REDIRECT_URI,
        "response_type": "code",
        "response_mode": "query",
        "scope": SCOPES,
        "prompt": "consent",
        "state": state,
    })
    return f"https://login.microsoftonline.com/{_tenant()}/oauth2/v2.0/authorize?{query}"


def user_from_state(state):
    try:
        payload = signing.loads(state, salt=STATE_SALT, max_age=600)
    except signing.BadSignature as error:
        raise ValidationError({"state": "This Outlook connection link has expired."}) from error
    from .models import User
    user = User.objects.filter(pk=payload.get("uid"), is_active=True).first()
    if user is None:
        raise ValidationError({"state": "This Outlook connection link is not valid."})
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
        raise ValidationError({"calendar": f"Outlook Calendar request failed: {detail[:200]}"}) from error
    except URLError as error:
        raise ValidationError({"calendar": "Outlook Calendar could not be reached."}) from error


def exchange_code(code):
    return _request(
        f"https://login.microsoftonline.com/{_tenant()}/oauth2/v2.0/token",
        {
            "code": code,
            "client_id": settings.OUTLOOK_CLIENT_ID,
            "client_secret": settings.OUTLOOK_CLIENT_SECRET,
            "redirect_uri": settings.OUTLOOK_REDIRECT_URI,
            "grant_type": "authorization_code",
            "scope": SCOPES,
        },
        {"Content-Type": "application/x-www-form-urlencoded"},
    )


def refresh_access(account):
    if account.access_token and account.token_expiry and account.token_expiry > timezone.now() + timedelta(minutes=1):
        return account.access_token
    if not account.refresh_token:
        raise ValidationError({"calendar": "Outlook Calendar needs to be reconnected."})
    payload = _request(
        f"https://login.microsoftonline.com/{_tenant()}/oauth2/v2.0/token",
        {
            "refresh_token": account.refresh_token,
            "client_id": settings.OUTLOOK_CLIENT_ID,
            "client_secret": settings.OUTLOOK_CLIENT_SECRET,
            "grant_type": "refresh_token",
            "scope": SCOPES,
        },
        {"Content-Type": "application/x-www-form-urlencoded"},
    )
    account.access_token = payload["access_token"]
    account.token_expiry = timezone.now() + timedelta(seconds=int(payload.get("expires_in", 3600)))
    fields = ["access_token", "token_expiry"]
    if payload.get("refresh_token"):
        account.refresh_token = payload["refresh_token"]
        fields.append("refresh_token")
    account.save(update_fields=fields)
    return account.access_token


def outlook_email(access_token):
    payload = _request(
        "https://graph.microsoft.com/v1.0/me?$select=mail,userPrincipalName",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    email = (payload.get("mail") or payload.get("userPrincipalName") or "").strip()
    if not email:
        raise ValidationError({"calendar": "Outlook did not return the calendar email."})
    return email


def _parse_graph_time(value):
    text = (value or {}).get("dateTime") or ""
    if "." in text:
        head, frac = text.split(".", 1)
        digits = "".join(ch for ch in frac if ch.isdigit())[:6]
        text = f"{head}.{digits}" if digits else head
    moment = datetime.fromisoformat(text)
    if timezone.is_naive(moment):
        zone_name = (value or {}).get("timeZone") or "UTC"
        moment = timezone.make_aware(moment, ZoneInfo(zone_name))
    return moment


def _calendar_events(token, start, end):
    query = urlencode({
        "startDateTime": start.isoformat(),
        "endDateTime": end.isoformat(),
        "$select": "start,end,showAs,isAllDay",
        "$top": "100",
    })
    url = f"https://graph.microsoft.com/v1.0/me/calendarView?{query}"
    headers = {
        "Authorization": f"Bearer {token}",
        "Prefer": 'outlook.timezone="UTC"',
    }
    events = []
    while url:
        payload = _request(url, headers=headers)
        events.extend(payload.get("value") or [])
        url = payload.get("@odata.nextLink")
    return events


def sync_busy(user, days=14):
    account = CalendarAccount.objects.filter(user=user, provider="outlook", connected=True).first()
    if account is None or not account.refresh_token:
        return
    token = refresh_access(account)
    start = timezone.now()
    end = start + timedelta(days=days)
    CalendarBusy.objects.filter(user=user, source="outlook").delete()
    for event in _calendar_events(token, start, end):
        if (event.get("showAs") or "busy") not in BUSY_STATUSES:
            continue
        CalendarBusy.objects.create(
            user=user,
            starts_at=_parse_graph_time(event.get("start")),
            ends_at=_parse_graph_time(event.get("end")),
            all_day=bool(event.get("isAllDay")),
            busy=True,
            source="outlook",
        )
    account.checked_at = timezone.now()
    account.warning = ""
    account.save(update_fields=["checked_at", "warning"])


def _event_body(meeting):
    return {
        "subject": f"Meeting with {meeting.person.name}",
        "body": {
            "contentType": "Text",
            "content": f"{meeting.about}\nTicket #{meeting.ticket.number}",
        },
        "start": {"dateTime": meeting.starts_at.isoformat(), "timeZone": "UTC"},
        "end": {"dateTime": meeting.ends_at.isoformat(), "timeZone": "UTC"},
        "showAs": "busy",
    }


def write_meeting(meeting):
    account = CalendarAccount.objects.filter(user=meeting.agent, provider="outlook", connected=True).first()
    if account is None or not account.refresh_token:
        return ""
    token = refresh_access(account)
    payload = _request(
        "https://graph.microsoft.com/v1.0/me/events",
        _event_body(meeting),
        {"Authorization": f"Bearer {token}"},
    )
    return payload.get("id") or ""


def update_meeting(meeting):
    if not meeting.calendar_event_id:
        return write_meeting(meeting)
    account = CalendarAccount.objects.filter(user=meeting.agent, provider="outlook", connected=True).first()
    if account is None or not account.refresh_token:
        return meeting.calendar_event_id
    token = refresh_access(account)
    _request(
        f"https://graph.microsoft.com/v1.0/me/events/{meeting.calendar_event_id}",
        _event_body(meeting),
        {"Authorization": f"Bearer {token}"},
        method="PATCH",
    )
    return meeting.calendar_event_id


def delete_meeting(meeting):
    if not meeting.calendar_event_id:
        return
    account = CalendarAccount.objects.filter(user=meeting.agent, provider="outlook", connected=True).first()
    if account is None or not account.refresh_token:
        return
    token = refresh_access(account)
    _request(
        f"https://graph.microsoft.com/v1.0/me/events/{meeting.calendar_event_id}",
        headers={"Authorization": f"Bearer {token}"},
        method="DELETE",
    )
