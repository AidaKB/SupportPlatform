import os
from datetime import timedelta

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "support.settings")
django.setup()

from django.utils import timezone

from accounts.help_auth import issue_help_token
from accounts.help_services import next_ticket_number
from accounts.models import (
    CallLog, CustomerOrganization, CustomerPerson, Distributor, FieldFlow360Hours,
    Notification, Role, Ticket, TicketEntry, User,
)

PASSWORD = "Day67Pass1"
NOW = timezone.now()


def user(email, name, role, distributor=None, presence=User.Presence.AVAILABLE):
    account = User.objects.filter(email=email).first()
    if account is None:
        account = User.objects.create_user(
            email, PASSWORD, full_name=name, role=role, distributor=distributor, presence=presence,
        )
    else:
        account.full_name = name
        account.role = role
        account.distributor = distributor
        account.presence = presence
        account.is_active = True
        account.set_password(PASSWORD)
        account.save()
    return account


def ticket(person, owner, subject, channel, status, created, assignee=None, due=None):
    row = Ticket.objects.create(
        customer=person.organization,
        person=person,
        origin=owner,
        owner=owner,
        assignee=assignee,
        number=next_ticket_number(),
        subject=subject,
        channel=channel,
        product="cms",
        status=status,
        call_due_at=due,
        callback_phone=person.phone if channel == "callback" else "",
        email_token=f"day67-{person.external_id}-{subject[:12]}-{next_ticket_number()}",
        created_at=created,
        last_activity_at=created,
        popup_open=True,
    )
    if channel == "chat":
        TicketEntry.objects.create(
            ticket=row,
            kind=TicketEntry.Kind.MESSAGE,
            body=subject,
            author_name=person.name,
            author_side=person.organization.name,
            author_person=person,
            created_at=created,
        )
    return row


company, _ = Distributor.objects.get_or_create(
    name="Day67 Prairie",
    defaults={"time_zone": "America/Chicago", "phone": "(515) 555-0167", "phone_note": "ask for support"},
)
company.phone = "(515) 555-0167"
company.phone_note = "ask for support"
company.is_active = True
company.time_zone = "America/Chicago"
company.open_24_7 = True
company.save()

other, _ = Distributor.objects.get_or_create(
    name="Day67 Lakeside",
    defaults={"time_zone": "America/Chicago", "phone": ""},
)
other.phone = ""
other.is_active = True
other.save()

admin = user("day67.admin@example.test", "Day67 Admin", Role.DISTRIBUTOR_ADMIN, company)
agent = user("day67.agent@example.test", "Day67 Agent", Role.DISTRIBUTOR_AGENT, company)
agent2 = user("day67.agent2@example.test", "Day67 Agent Two", Role.DISTRIBUTOR_AGENT, company)
away_agent = user(
    "day67.awayd@example.test", "Day67 Away Agent", Role.DISTRIBUTOR_AGENT, company,
    presence=User.Presence.AWAY,
)
outsider = user("day67.other@example.test", "Day67 Other", Role.DISTRIBUTOR_AGENT, other)
ff_admin = user("day67.ffadmin@example.test", "Day67 FF Admin", Role.FF360_ADMIN)
ff_agent = user("day67.ff@example.test", "Day67 FF Agent", Role.FF360_AGENT)
ff_away = user("day67.away@example.test", "Day67 Away", Role.FF360_AGENT, presence=User.Presence.AWAY)

org, _ = CustomerOrganization.objects.get_or_create(
    external_id="org-day67",
    defaults={"name": "Keller Day67", "distributor": company, "products": ["cms"]},
)
org.name = "Keller Day67"
org.distributor = company
org.products = ["cms"]
org.is_listed = True
org.save()

sam, _ = CustomerPerson.objects.get_or_create(
    external_id="sam-d67",
    defaults={
        "organization": org, "name": "Sam Day67", "email": "sam.d67@example.test",
        "phone": "5155550167", "role": "Owner",
    },
)
sam.organization = org
sam.name = "Sam Day67"
sam.phone = "5155550167"
sam.email = "sam.d67@example.test"
sam.is_active = True
sam.save()

pat, _ = CustomerPerson.objects.get_or_create(
    external_id="pat-d67",
    defaults={
        "organization": org, "name": "Pat Day67", "email": "pat.d67@example.test",
        "phone": "5155550168",
    },
)
pat.organization = org
pat.phone = "5155550168"
pat.save()

lake_org, _ = CustomerOrganization.objects.get_or_create(
    external_id="org-day67-lake",
    defaults={"name": "Lakeside Day67", "distributor": other, "products": ["cms"]},
)
lake_org.name = "Lakeside Day67"
lake_org.distributor = other
lake_org.products = ["cms"]
lake_org.is_listed = True
lake_org.save()

lee, _ = CustomerPerson.objects.get_or_create(
    external_id="lee-d67",
    defaults={
        "organization": lake_org, "name": "Lee Day67", "email": "lee.d67@example.test",
        "phone": "5155550199",
    },
)
lee.organization = lake_org
lee.phone = "5155550199"
lee.is_active = True
lee.save()

# Remove a previous Day67 seed so reruns stay predictable.
Ticket.objects.filter(customer__in=[org, lake_org]).delete()

red_chat = ticket(sam, company, "Need help with a drain", "chat", Ticket.Status.NEW, NOW - timedelta(minutes=11))
transfer_me = ticket(
    sam, company, "Map will not load", "chat", Ticket.Status.OPEN, NOW - timedelta(minutes=20), assignee=agent,
)
TicketEntry.objects.create(
    ticket=transfer_me, kind=TicketEntry.Kind.MESSAGE, body="We are checking the map",
    author_name=agent.full_name, author_side=company.name, author_user=agent,
)
transfer_me.last_agent_reply_at = NOW - timedelta(minutes=15)
transfer_me.save(update_fields=["last_agent_reply_at"])
customer_move = ticket(pat, company, "Still waiting on the pump", "chat", Ticket.Status.NEW, NOW - timedelta(minutes=11))
moved = ticket(sam, company, "Already with FieldFlow360", "chat", Ticket.Status.OPEN, NOW - timedelta(hours=1), assignee=agent)
moved.owner = None
moved.assignee = None
moved.transferred_at = NOW - timedelta(minutes=30)
moved.transfer_reason = "software problem"
moved.transfer_note = "Tried the map"
moved.transferred_from = agent
moved.save()
TicketEntry.objects.create(
    ticket=moved, kind=TicketEntry.Kind.NOTE, body="Tried the map",
    author_name=agent.full_name, author_side=company.name, author_user=agent,
)
TicketEntry.objects.create(
    ticket=moved, kind=TicketEntry.Kind.MESSAGE,
    body="Day67 Prairie handed this to the FieldFlow360 team. FieldFlow360 will answer you here from now on.",
    author_name="FieldFlow360", author_side="FieldFlow360",
)
call_red = ticket(sam, company, "Sam Day67 is calling you", "call", Ticket.Status.NEW, NOW - timedelta(minutes=31))
callback_red = ticket(
    sam, company, "The drain is blocked", "callback", Ticket.Status.NEW,
    NOW - timedelta(minutes=40), due=NOW - timedelta(minutes=31),
)
log_me = ticket(sam, company, "Sam Day67 is calling you", "call", Ticket.Status.NEW, NOW - timedelta(minutes=2))
ff_call = ticket(sam, None, "Sam Day67 is calling you", "call", Ticket.Status.NEW, NOW - timedelta(minutes=5))
ff_call.origin = None
ff_call.owner = None
ff_call.save(update_fields=["origin", "owner"])

edit_ticket = ticket(
    sam, company, "Logged pump call", "call", Ticket.Status.OPEN, NOW - timedelta(minutes=8), assignee=agent,
)
call_log = CallLog.objects.create(
    ticket=edit_ticket, author=agent, direction="inbound", happened_at=NOW - timedelta(minutes=3),
    length_minutes=8, talked=True, notes="Reset the pump", result="not_resolved",
)
call_entry = TicketEntry.objects.create(
    ticket=edit_ticket, kind=TicketEntry.Kind.CALL,
    body="Sam Day67 called us · logged by Day67 Agent",
    author_name=agent.full_name, author_side=company.name, author_user=agent,
)
call_log.entry = call_entry
call_log.save(update_fields=["entry"])

Notification.objects.filter(user__email__startswith="day67.").delete()
note = Notification.objects.create(
    user=agent, ticket=red_chat, kind="new_ticket",
    body=f"#{red_chat.number} · new ticket", sound=True,
)

hours = FieldFlow360Hours.load()
hours.phone = "(800) 555-0360"
hours.phone_connected = False
hours.save()

print("company", company.pk, company.name, company.phone)
print("other", other.pk, other.name)
print("admin", admin.pk, admin.email)
print("agent", agent.pk, agent.email)
print("agent2", agent2.pk, agent2.email)
print("away_agent", away_agent.pk, away_agent.email)
print("outsider", outsider.pk, outsider.email)
print("ff_admin", ff_admin.pk, ff_admin.email)
print("ff_agent", ff_agent.pk, ff_agent.email)
print("ff_away", ff_away.pk, ff_away.email)
print("sam", sam.pk, sam.external_id, sam.phone)
print("pat", pat.pk, pat.external_id)
print("lee", lee.pk, lee.external_id)
print("red_chat", red_chat.pk, red_chat.number)
print("transfer_me", transfer_me.pk, transfer_me.number)
print("customer_move", customer_move.pk, customer_move.number)
print("moved", moved.pk, moved.number)
print("call_red", call_red.pk, call_red.number)
print("callback_red", callback_red.pk, callback_red.number)
print("log_me", log_me.pk, log_me.number)
print("ff_call", ff_call.pk, ff_call.number)
print("edit_ticket", edit_ticket.pk, edit_ticket.number)
print("call_log", call_log.pk)
print("notification", note.pk)
print("token", issue_help_token(sam))
print("pat_token", issue_help_token(pat))
print("lee_token", issue_help_token(lee))
