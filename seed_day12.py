import os
from datetime import timedelta

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "support.settings")
django.setup()

from django.db import connection
from django.utils import timezone

from accounts.call_services import call_line
from accounts.help_services import next_ticket_number
from accounts.history_services import history_payload
from accounts.models import (
    CallLog, CustomerOrganization, CustomerPerson, Distributor, Meeting, MeetingRecording,
    PhoneCall, Role, Ticket, TicketEntry, User,
)
from accounts.phone_services import attach_entry
from accounts.retention_services import delete_preview
from accounts.ticket_services import agent_detail

NOW = timezone.now()
PASSWORD = "Day67Pass1"


def user(email):
    account = User.objects.get(email=email)
    account.set_password(PASSWORD)
    account.is_active = True
    account.save()
    return account


def person(org, external_id, name, email, phone, active=True):
    row, _ = CustomerPerson.objects.get_or_create(
        external_id=external_id,
        defaults={
            "organization": org, "name": name, "email": email, "phone": phone,
            "role": "Owner", "time_zone": "America/Chicago", "is_active": active,
        },
    )
    row.organization = org
    row.name = name
    row.email = email
    row.phone = phone
    row.is_active = active
    row.time_zone = "America/Chicago"
    row.save()
    return row


def make_ticket(org, who, subject, channel, status, origin, owner, assignee=None, **fields):
    ticket_id = fields.pop("ticket_id", None)
    created = fields.pop("created_at", NOW)
    row = Ticket(
        customer=org,
        person=who,
        origin=origin,
        owner=owner,
        assignee=assignee,
        number=next_ticket_number(),
        subject=subject,
        channel=channel,
        product="cms",
        status=status,
        created_at=created,
        last_activity_at=created,
        **fields,
    )
    if ticket_id and not Ticket.objects.filter(pk=ticket_id).exists():
        row.id = ticket_id
    row.save()
    if channel == "chat" or channel == "meeting":
        TicketEntry.objects.create(
            ticket=row, kind=TicketEntry.Kind.MESSAGE, body=subject,
            author_name=who.name, author_side=org.name, author_person=who, created_at=created,
        )
    return row


company = Distributor.objects.get(name="Day67 Prairie")
agent = user("day67.agent@example.test")
ff_admin = user("day67.ffadmin@example.test")
ff_agent = user("day67.ff@example.test")
agent.full_name = "Day67 Agent"
agent.save(update_fields=["full_name"])
ff_agent.full_name = "Day67 FF Agent"
ff_agent.save(update_fields=["full_name"])

org, _ = CustomerOrganization.objects.get_or_create(
    external_id="org-day12",
    defaults={"name": "Day12 Keller Farms", "distributor": company, "products": ["cms"]},
)
org.name = "Day12 Keller Farms"
org.distributor = company
org.products = ["cms"]
org.is_listed = True
org.save()

Ticket.objects.filter(customer=org).delete()
PhoneCall.objects.filter(person__organization=org).delete()

sam = person(org, "sam-d12", "Sam Day12", "sam.d12@example.test", "5155550201")
jo = person(org, "jo-d12", "Jo Day12", "jo.d12@example.test", "5155550202", active=False)
kim = person(org, "kim-d12", "Kim Day12", "kim.d12@example.test", "5155550203")

prairie_open = make_ticket(
    org, sam, "Need help with the pump", "chat", Ticket.Status.OPEN, company, company, agent,
    created_at=NOW - timedelta(hours=2),
)
prairie_log = CallLog.objects.create(
    ticket=prairie_open, author=agent, direction="inbound", happened_at=NOW - timedelta(hours=2),
    length_minutes=20, talked=True, notes="Checked the pump", result="not_resolved",
)
prairie_entry = TicketEntry.objects.create(
    ticket=prairie_open, kind=TicketEntry.Kind.CALL, body=call_line(prairie_log, sam.name),
    author_name=agent.full_name, author_side=company.name, author_user=agent,
    created_at=NOW - timedelta(hours=2),
)
prairie_log.entry = prairie_entry
prairie_log.save(update_fields=["entry"])

moved = make_ticket(
    org, sam, "Invoice download", "chat", Ticket.Status.SOLVED, company, None, ff_agent,
    transferred_from=agent, transferred_at=NOW - timedelta(days=1),
    transfer_reason="software problem", transfer_note="Tried the invoice page",
    solved_at=NOW - timedelta(hours=20), rating="yes",
    created_at=NOW - timedelta(days=1, hours=2),
)
meeting_fields = dict(
    ticket=moved, person=sam, agent=ff_agent, side="ff360",
    starts_at=NOW - timedelta(days=1, hours=1), ends_at=NOW - timedelta(days=1, minutes=30),
    about="Invoice download", invite_email=sam.email, status="ended", kind="booked",
    room_opened_at=NOW - timedelta(days=1, hours=1), ended_at=NOW - timedelta(days=1, minutes=30),
    summary="Showed where to download the invoice",
)
if not Meeting.objects.filter(pk=12).exists():
    meeting = Meeting(id=12, **meeting_fields)
else:
    meeting = Meeting(**meeting_fields)
meeting.save()
TicketEntry.objects.create(
    ticket=moved, kind=TicketEntry.Kind.MEETING,
    body="Video meeting with Day67 FF Agent · 30 min",
    author_name=ff_agent.full_name, author_side="FieldFlow360", author_user=ff_agent,
)

jo_ticket = make_ticket(
    org, jo, "Jo left after a call", "call", Ticket.Status.SOLVED, None, None, ff_agent,
    solved_at=NOW - timedelta(days=3), rating="no",
    created_at=NOW - timedelta(days=3),
)
attach_entry(PhoneCall.objects.create(
    ticket=jo_ticket, person=jo, agent=ff_agent, direction="inbound",
    from_number=jo.phone, status=PhoneCall.Status.ENDED,
    started_at=NOW - timedelta(days=3), ended_at=NOW - timedelta(days=3) + timedelta(minutes=15),
    length_seconds=15 * 60, result="resolved", notes="Helped Jo",
    recording="jo-call.mp3", transcript="Jo call transcript", summary="Jo call summary",
))

old_call_ticket = make_ticket(
    org, sam, "Old recorded call", "call", Ticket.Status.SOLVED, None, None, ff_agent,
    solved_at=NOW - timedelta(days=800), ticket_id=10,
    created_at=NOW - timedelta(days=800),
)
attach_entry(PhoneCall.objects.create(
    ticket=old_call_ticket, person=sam, agent=ff_agent, direction="inbound",
    from_number=sam.phone, status=PhoneCall.Status.ENDED,
    started_at=NOW - timedelta(days=800),
    ended_at=NOW - timedelta(days=800) + timedelta(minutes=25),
    length_seconds=25 * 60, result="resolved",
    recording="", recording_deleted_at=NOW - timedelta(days=70),
    transcript="Old call transcript", summary="Old call summary",
))

kim_ticket = make_ticket(
    org, kim, "Kim open call", "call", Ticket.Status.OPEN, None, None, ff_agent,
    created_at=NOW - timedelta(minutes=40),
)
attach_entry(PhoneCall.objects.create(
    ticket=kim_ticket, person=kim, agent=ff_agent, direction="inbound",
    from_number=kim.phone, status=PhoneCall.Status.ENDED,
    started_at=NOW - timedelta(minutes=40), ended_at=NOW - timedelta(minutes=25),
    length_seconds=15 * 60, result="not_resolved",
    recording="kim-call.mp3", transcript="Kim call transcript", summary="Kim call summary",
))

with connection.cursor() as cursor:
    cursor.execute("SELECT setval(pg_get_serial_sequence('accounts_ticket', 'id'), (SELECT MAX(id) FROM accounts_ticket))")
    cursor.execute("SELECT setval(pg_get_serial_sequence('accounts_meeting', 'id'), (SELECT MAX(id) FROM accounts_meeting))")

admin_history = history_payload(ff_admin, org.pk)
agent_history = history_payload(ff_agent, org.pk)
dist_history = history_payload(agent, org.pk)
preview = delete_preview(kim)

print("org", org.pk, org.name)
print("distributor", company.pk, company.name)
print("sam", sam.pk, sam.name)
print("jo", jo.pk, jo.name, "left", not jo.is_active)
print("kim", kim.pk, kim.name)
print("prairie_open", prairie_open.pk, prairie_open.number)
print("moved", moved.pk, moved.number)
print("jo_ticket", jo_ticket.pk, jo_ticket.number)
print("old_call_ticket", old_call_ticket.pk, old_call_ticket.number)
print("kim_ticket", kim_ticket.pk, kim_ticket.number)
print("meeting", meeting.pk)
print("admin_counts", admin_history["counts"])
print("admin_tabs", admin_history["tabs"])
print("admin_tickets", [(row["number"], row["person"], row["status"], row["read_only"], row["handled_by"]) for row in admin_history["tickets"]])
print("ff_tickets", [row["number"] for row in agent_history["tickets"]], "can_set", agent_history["can_set_distributor"])
print("dist_tickets", [(row["number"], row["read_only"]) for row in dist_history["tickets"]])
print("people", [(row["id"], row["name"], row["left"], row["tickets"], row["can_delete_data"]) for row in admin_history["people"]])
print("old_call", [row for row in admin_history["calls"] if row.get("transcript") == "Old call transcript"])
print("ticket10_timeline", agent_detail(ff_admin, old_call_ticket)["timeline"])
print("kim_preview", preview)
