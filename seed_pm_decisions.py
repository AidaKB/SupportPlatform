"""Local test data for the days 6-11 PM decisions. Rerun to refresh the meeting times."""
import ast
import os
import secrets
from datetime import timedelta
from pathlib import Path

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "support.settings")
django.setup()

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from accounts.help_services import next_ticket_number
from accounts.models import (
    CustomerOrganization, CustomerPerson, Distributor, Meeting, MeetingPerson, PhoneCall, Ticket,
    TicketEntry, User,
)
from accounts.transfer_services import CUSTOMER_NOTE, handover_line

if not settings.DEBUG:
    raise SystemExit("This seed only runs with DEBUG on.")

# Reuse the password of the earlier seed without running that script.
source = ast.parse(Path(__file__).with_name("seed_day12.py").read_text(encoding="utf-8"))
PASSWORD = next(
    ast.literal_eval(node.value) for node in source.body
    if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "PASSWORD"
)
NOW = timezone.now()


def ticket(subject, channel="chat", status=Ticket.Status.OPEN, company=None, assignee=None, ago=timedelta(0), **fields):
    row = Ticket.objects.create(
        customer=org, person=who, origin=company, owner=company, assignee=assignee,
        number=next_ticket_number(), subject=subject, channel=channel, product="cms", status=status,
        created_at=NOW - ago, last_activity_at=NOW - ago, email_token=secrets.token_hex(16),
        no_reply_alerted_at=NOW, **fields,
    )
    if channel == "chat":
        TicketEntry.objects.create(
            ticket=row, kind=TicketEntry.Kind.MESSAGE, body=subject,
            author_name=who.name, author_side=org.name, author_person=who, created_at=NOW - ago,
        )
    return row


def meeting(row, ago):
    start = NOW - ago
    item = Meeting.objects.create(
        ticket=row, person=who, agent=ff_agent, side="ff360", starts_at=start,
        ends_at=start + timedelta(minutes=30), about=row.subject, invite_email=who.email,
        join_token=secrets.token_hex(16), room_opened_at=start, customer_joined_at=start,
        agent_joined_at=start, notice_shown_at=start,
    )
    MeetingPerson.objects.create(meeting=item, person=who, name=who.name, email=who.email, role="customer", status="in_room", joined_at=start)
    MeetingPerson.objects.create(meeting=item, user=ff_agent, name=ff_agent.full_name, email=ff_agent.email, role="agent", status="in_room", joined_at=start)
    return item


with transaction.atomic():
    company = Distributor.objects.get(name="Day67 Prairie")
    accounts = {}
    for key in ("agent", "ff", "ffadmin"):
        account = User.objects.get(email=f"day67.{key}@example.test")
        if not account.check_password(PASSWORD):
            account.set_password(PASSWORD)
            account.save(update_fields=["password"])
        accounts[key] = account
    agent, ff_agent = accounts["agent"], accounts["ff"]
    User.objects.filter(pk=ff_agent.pk).update(presence=User.Presence.AWAY, portal_seen_at=NOW)

    org, _ = CustomerOrganization.objects.update_or_create(
        external_id="org-pm",
        defaults={"name": "PM Decisions Farm", "distributor": company, "products": ["cms"], "is_listed": True},
    )
    PhoneCall.objects.filter(person__organization=org).delete()
    Ticket.objects.filter(customer=org).delete()
    who, _ = CustomerPerson.objects.update_or_create(
        external_id="pm-sam",
        defaults={"organization": org, "name": "Sam PM", "email": "sam.pm@example.test",
                  "phone": "5155550301", "role": "Owner", "time_zone": "America/Chicago", "is_active": True},
    )

    closed = [
        ticket(f"Closed sample {index}", status=Ticket.Status.CLOSED, assignee=ff_agent,
               ago=timedelta(days=index), closed_at=NOW - timedelta(days=index), close_reason="agent")
        for index in (1, 2, 3)
    ]
    stale = ticket("Solved 8 days ago", status=Ticket.Status.SOLVED, assignee=ff_agent,
                   ago=timedelta(days=8), solved_at=NOW - timedelta(days=8))
    own_closed = ticket("Distributor closed sample", status=Ticket.Status.CLOSED, company=company, assignee=agent,
                        ago=timedelta(days=1), closed_at=NOW - timedelta(days=1), close_reason="agent")

    moved = ticket("Transferred sample", company=company, assignee=ff_agent, ago=timedelta(minutes=20),
                   transferred_at=NOW - timedelta(minutes=5), transfer_reason="other",
                   transfer_note=CUSTOMER_NOTE, ff360_replied_at=NOW)
    moved.owner = None
    moved.save(update_fields=["owner"])
    for kind in (TicketEntry.Kind.TRANSFER, TicketEntry.Kind.NOTE):
        TicketEntry.objects.create(ticket=moved, kind=kind, body=CUSTOMER_NOTE, author_name="FieldFlow360", author_side="FieldFlow360")
    TicketEntry.objects.create(ticket=moved, kind=TicketEntry.Kind.MESSAGE, body=handover_line(moved), author_name="FieldFlow360", author_side="FieldFlow360")

    due = (NOW + timedelta(days=1)).replace(minute=0, second=0, microsecond=0)
    callback = ticket("Callback sample", channel="callback", company=company, assignee=agent,
                      call_due_at=due, callback_phone="6415550399")
    ff_callback = ticket("FF360 callback sample", channel="callback", assignee=ff_agent,
                         call_due_at=due, callback_phone="6415550398")

    live_ticket = ticket("Meeting started 3 hours ago", channel="meeting", assignee=ff_agent)
    live = meeting(live_ticket, timedelta(hours=3))
    expired = meeting(ticket("Meeting started 6 hours ago", channel="meeting", assignee=ff_agent), timedelta(hours=6))

print("person", who.pk, who.external_id)
print("closed", [(row.pk, row.number) for row in closed])
print("stale_solved", stale.pk, stale.number)
print("distributor_closed", own_closed.pk, own_closed.number)
print("transferred", moved.pk, moved.number)
print("callback", callback.pk, callback.number, due.isoformat())
print("ff_callback", ff_callback.pk, ff_callback.number)
print("meeting_ticket", live_ticket.pk, live_ticket.number)
print("live_meeting", live.pk, "expired_meeting", expired.pk)
