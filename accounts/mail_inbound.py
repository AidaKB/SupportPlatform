"""Inbound customer email replies. AWS SES delivers them; this module puts the text on the ticket."""
import json
import re
from urllib.parse import urlparse
from urllib.request import urlopen

from django.conf import settings
from django.core.mail import EmailMessage
from rest_framework.exceptions import PermissionDenied, ValidationError

TOKEN_RE = re.compile(r"\+([0-9a-f]{16,64})@", re.I)
INBOUND_HEADER = "X-Inbound-Secret"


def inbound_mailbox():
    return (getattr(settings, "FF360_INBOUND_EMAIL", "") or "").strip()


def email_domain():
    domain = (getattr(settings, "FF360_EMAIL_DOMAIN", "") or "").strip()
    if domain:
        return domain
    mailbox = inbound_mailbox()
    if "@" in mailbox:
        return mailbox.split("@", 1)[1]
    return ""


def reply_to_for(ticket):
    mailbox = inbound_mailbox()
    domain = email_domain()
    token = ticket.email_token or ""
    if not token or not mailbox or "@" not in mailbox or not domain:
        return ""
    local = mailbox.split("@", 1)[0]
    return f"{local}+{token}@{domain}"


def send_customer_mail(ticket, subject, body):
    if ticket.person_id is None or not ticket.person.email:
        return
    message = EmailMessage(subject, body, None, [ticket.person.email])
    reply = reply_to_for(ticket)
    if reply:
        message.reply_to = [reply]
    message.send(fail_silently=True)


def token_from_address(value):
    text = " ".join(value) if isinstance(value, (list, tuple)) else str(value or "")
    match = TOKEN_RE.search(text)
    return match.group(1) if match else ""


def require_inbound_secret(request):
    secret = getattr(settings, "FF360_INBOUND_SECRET", "") or ""
    given = request.headers.get(INBOUND_HEADER, "")
    if secret:
        if given != secret:
            raise PermissionDenied()
        return
    if not settings.DEBUG:
        raise PermissionDenied("Inbound email is not configured.")


def confirm_sns(payload):
    url = payload.get("SubscribeURL") or ""
    host = urlparse(url).hostname or ""
    if urlparse(url).scheme != "https" or not host.endswith(".amazonaws.com"):
        raise ValidationError({"email": "This subscription link is not valid."})
    with urlopen(url, timeout=10) as response:
        response.read()
    return {"status": "subscribed"}


def text_from_payload(payload):
    for key in ("text", "body", "content"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    mail = payload.get("mail") if isinstance(payload.get("mail"), dict) else {}
    common = mail.get("commonHeaders") if isinstance(mail.get("commonHeaders"), dict) else {}
    subject = common.get("subject") or payload.get("subject") or ""
    return str(subject).strip()


def destinations(payload):
    found = []
    for key in ("to", "destination", "recipient"):
        value = payload.get(key)
        if isinstance(value, list):
            found.extend(str(item) for item in value)
        elif value:
            found.append(str(value))
    mail = payload.get("mail") if isinstance(payload.get("mail"), dict) else {}
    found.extend(str(item) for item in mail.get("destination") or [])
    receipt = payload.get("receipt") if isinstance(payload.get("receipt"), dict) else {}
    found.extend(str(item) for item in receipt.get("recipients") or [])
    return found


def receive_inbound(payload):
    if not isinstance(payload, dict):
        raise ValidationError({"email": "Send a JSON object."})
    kind = payload.get("Type") or payload.get("type") or ""
    if kind == "SubscriptionConfirmation":
        return confirm_sns(payload)
    if kind == "Notification" and payload.get("Message"):
        try:
            inner = json.loads(payload["Message"])
        except (TypeError, ValueError) as error:
            raise ValidationError({"email": "The AWS message is not valid JSON."}) from error
        if isinstance(inner, dict):
            payload = inner
    token = str(payload.get("token") or "").strip() or token_from_address(destinations(payload))
    if not token:
        raise ValidationError({"token": "The reply address has no ticket token."})
    body = text_from_payload(payload)
    if not body:
        raise ValidationError({"body": "Write a message."})
    from .ticket_services import inbound_email
    ticket = inbound_email(token, body)
    return {
        "ticket_id": ticket.pk,
        "number": ticket.number,
        "status": ticket.status,
        "token": token,
    }


def mailbox_ready():
    return bool(inbound_mailbox() and email_domain())
