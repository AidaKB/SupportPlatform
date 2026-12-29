from datetime import timedelta

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from .call_services import close_due_ff360_calls
from .help_auth import TOKEN_HEADER, issue_help_token
from .meeting_invite import send_due_reminders
from .meeting_room import join_window
from .meeting_services import connect_calendar
from .models import (
    CustomerOrganization, CustomerPerson, Distributor, FieldFlow360Hours, Meeting, PhoneCall, Role,
    Ticket, TicketEntry, User,
)
from .phone_services import expire_rings, fill_due_summaries
from .transfer_services import CUSTOMER_NOTE, transfer_ticket


@override_settings(PASSWORD_HASHERS=["accounts.tests.TestPasswordHasher"], DEBUG=True, PHONE_WEBHOOK_SECRET="")
class PMDecisionTests(APITestCase):
    def setUp(self):
        self.company = Distributor.objects.create(name="Prairie", time_zone="UTC", open_24_7=True, phone="5155550142")
        self.tom = User.objects.create_user(
            "tom@example.test", "TestPassword2", full_name="Tom Hayes",
            role=Role.DISTRIBUTOR_AGENT, distributor=self.company,
        )
        self.lina = User.objects.create_user(
            "lina@example.test", "TestPassword2", full_name="Lina Haddad", role=Role.FF360_AGENT,
            presence=User.Presence.AVAILABLE,
        )
        self.root = User.objects.create_user(
            "root@example.test", "TestPassword2", full_name="Nora Admin", role=Role.FF360_ADMIN,
        )
        hours = FieldFlow360Hours.load()
        hours.open_24_7 = True
        hours.phone = "(800) 555-0360"
        hours.phone_connected = True
        hours.save()
        self.org = CustomerOrganization.objects.create(
            external_id="org-1", name="Keller", distributor=self.company, products=["cms"],
        )
        self.sam = CustomerPerson.objects.create(
            organization=self.org, external_id="sam", name="Sam Keller", email="sam@keller.test",
            phone="5155550100", time_zone="UTC",
        )
        self.headers = {f"HTTP_{TOKEN_HEADER.upper().replace('-', '_')}": issue_help_token(self.sam)}
        self.number = 3000

    def ticket(self, company=None, **fields):
        self.number += 1
        fields.setdefault("status", Ticket.Status.OPEN)
        return Ticket.objects.create(
            customer=self.org, person=self.sam, origin=company, owner=company,
            number=self.number, subject="Map", **fields,
        )

    def meeting(self, ago, kind="booked", **fields):
        start = timezone.now() - ago
        return Meeting.objects.create(
            ticket=self.ticket(), person=self.sam, agent=self.lina, side="ff360",
            starts_at=start, ends_at=start + timedelta(minutes=30), about="Map",
            invite_email=self.sam.email, kind=kind, join_token=f"token-{self.number}", **fields,
        )

    def event(self, event, secret="test-secret", **fields):
        fields.setdefault("call_id", "svc-1")
        return self.client.post(
            reverse("ff360-phone-events"), {"event": event, **fields}, format="json",
            HTTP_X_PHONE_SECRET=secret,
        )

    def test_closed_tickets_are_paginated_and_scoped(self):
        now = timezone.now()
        older = self.ticket(status="closed", closed_at=now, close_reason="agent", last_activity_at=now - timedelta(days=2))
        newer = self.ticket(status="closed", closed_at=now, close_reason="waiting")
        self.ticket()
        theirs = self.ticket(self.company, status="closed", closed_at=now, close_reason="agent")
        self.assertEqual(self.client.get(reverse("board-closed")).status_code, 403)

        self.client.force_login(self.root)
        first = self.client.get(reverse("board-closed"), {"page": 1, "page_size": 1})
        self.assertEqual(first.status_code, 200)
        self.assertEqual((first.data["count"], first.data["page"], first.data["page_size"]), (2, 1, 1))
        self.assertEqual(first.data["results"][0]["id"], newer.pk)
        self.assertEqual(first.data["results"][0]["close_reason"], "waiting")
        second = self.client.get(reverse("board-closed"), {"page": 2, "page_size": 1})
        self.assertEqual([row["id"] for row in second.data["results"]], [older.pk])
        self.assertEqual(self.client.get(reverse("board-closed"), {"page": "x"}).status_code, 400)
        on_board = [card["id"] for cards in self.client.get(reverse("board")).data["columns"].values() for card in cards]
        self.assertNotIn(newer.pk, on_board)

        self.client.force_login(self.tom)
        self.assertEqual([row["id"] for row in self.client.get(reverse("board-closed")).data["results"]], [theirs.pk])
        Ticket.objects.filter(pk=theirs.pk).update(owner=None, transferred_at=now)
        moved = self.client.get(reverse("board-closed")).data["results"][0]
        self.assertEqual((moved["status"], moved["read_only"]), ("closed", True))

    def test_closed_tickets_include_solved_past_reopen_window(self):
        stale = self.ticket(status="solved", solved_at=timezone.now() - timedelta(days=8))
        self.ticket(status="solved", solved_at=timezone.now() - timedelta(days=6))
        self.client.force_login(self.lina)
        rows = self.client.get(reverse("board-closed")).data["results"]
        self.assertEqual([(row["id"], row["close_reason"]) for row in rows], [(stale.pk, "solved")])

    def test_sign_in_makes_away_agent_available_and_can_change_it(self):
        User.objects.filter(pk=self.tom.pk).update(presence=User.Presence.AWAY)
        signed = self.client.post(reverse("login"), {"email": self.tom.email, "password": "TestPassword2"}, format="json")
        self.assertEqual(signed.data["account"]["presence"], "available")
        self.tom.refresh_from_db()
        self.assertEqual(self.tom.presence, "available")
        changed = self.client.post(reverse("presence"), {"presence": "away"}, format="json")
        self.assertEqual(changed.data["presence"], "away")

    def test_transfer_note_stays_internal(self):
        ticket = transfer_ticket(self.ticket(self.company), "", "", by_customer=True)
        customer = self.client.get(reverse("help-conversation", args=[ticket.pk]), **self.headers)
        self.assertNotIn(CUSTOMER_NOTE, str(customer.data))
        self.client.force_login(self.lina)
        agent = self.client.get(reverse("ticket-detail", args=[ticket.pk]))
        self.assertTrue(any(row["body"] == CUSTOMER_NOTE for row in agent.data["timeline"]))

    def test_empty_ff360_phone_hides_call_options(self):
        FieldFlow360Hours.objects.update(phone="")
        options = self.client.get(reverse("help-how"), {"side": "ff360"}, **self.headers).data["options"]
        self.assertFalse(options["call_now"]["available"])
        self.assertFalse(options["call_me_back"]["available"])

    def test_repeated_callback_at_same_time_updates_ticket_only(self):
        when = (timezone.now() + timedelta(hours=2)).replace(microsecond=0).isoformat()
        body = {"side": "distributor", "phone": "5155550100", "when": when, "about": "Drain"}
        first = self.client.post(reverse("help-call-back"), body, format="json", **self.headers)
        again = self.client.post(
            reverse("help-call-back"), {**body, "phone": "6415550199", "about": "Pump"}, format="json", **self.headers,
        )
        self.assertEqual(again.status_code, 200)
        self.assertEqual(again.data["ticket_id"], first.data["ticket_id"])
        ticket = Ticket.objects.get(pk=first.data["ticket_id"])
        self.assertEqual((ticket.callback_phone, ticket.subject), ("6415550199", "Pump"))
        self.sam.refresh_from_db()
        self.assertEqual(self.sam.phone, "5155550100")
        self.client.force_login(self.tom)
        self.assertEqual(self.client.get(reverse("ticket-dial", args=[ticket.pk])).data["phone"], "6415550199")

        ff = self.client.post(reverse("help-call-back"), {**body, "side": "ff360", "phone": "6415550188"}, format="json", **self.headers)
        self.client.force_login(self.lina)
        out = self.client.post(reverse("ff360-call-out"), {"ticket_id": ff.data["ticket_id"]}, format="json")
        self.assertEqual(out.data["from"], "6415550188")

    @override_settings(DEBUG=False)
    def test_phone_service_needs_secret(self):
        self.assertEqual(self.event("incoming", from_number="5155550100").status_code, 403)
        self.client.force_login(self.root)
        self.assertEqual(self.client.post(reverse("ff360-phone-connect")).status_code, 400)
        with override_settings(PHONE_WEBHOOK_SECRET="test-secret"):
            connected = self.client.post(reverse("ff360-phone-connect"))
            self.assertTrue(connected.data["connected"] and connected.data["service_configured"])
            self.assertEqual(self.event("incoming", secret="wrong", from_number="5155550100").status_code, 403)
        self.assertFalse(PhoneCall.objects.exists())

    @override_settings(DEBUG=False, PHONE_WEBHOOK_SECRET="test-secret")
    def test_phone_service_call_lifecycle(self):
        pressed = self.client.post(reverse("help-call-now"), {"side": "ff360"}, format="json", **self.headers)
        incoming = self.event("incoming", from_number="+15155550100")
        self.assertEqual(incoming.status_code, 201)
        self.assertEqual((incoming.data["status"], incoming.data["ticket_id"]), ("ringing", pressed.data["ticket_id"]))
        retry = self.event("incoming", from_number="+15155550100")
        self.assertEqual((retry.status_code, retry.data["id"]), (200, incoming.data["id"]))

        self.assertEqual(self.event("answered", agent_email=self.tom.email).status_code, 400)
        answered = self.event("answered", agent_email=self.lina.email)
        self.assertEqual((answered.data["status"], answered.data["agent"]), ("answered", "Lina Haddad"))
        ended = self.event("ended", length_seconds=300)
        self.assertEqual((ended.data["status"], ended.data["length_seconds"]), ("ended", 300))
        self.assertEqual(self.event("ended").data["length_seconds"], 300)

        PhoneCall.objects.update(summary_ready_at=timezone.now() - timedelta(minutes=1))
        self.assertEqual(fill_due_summaries(), 0)
        media = self.event("media", recording="svc-1.mp3", transcript="Hello", summary="Fixed the map")
        self.assertEqual(media.data["recording"], "svc-1.mp3")
        entry = TicketEntry.objects.get(ticket_id=pressed.data["ticket_id"], kind="call")
        self.assertIn("Fixed the map", entry.body)
        Ticket.objects.filter(pk=pressed.data["ticket_id"]).update(created_at=timezone.now() - timedelta(hours=3))
        self.assertEqual(close_due_ff360_calls(), 0)
        self.assertEqual(self.event("ended", call_id="nope").status_code, 400)

    @override_settings(PHONE_WEBHOOK_SECRET="test-secret")
    def test_phone_service_voicemail_after_missed_call(self):
        incoming = self.event("incoming", from_number="5155550100")
        PhoneCall.objects.update(ring_until=timezone.now() - timedelta(seconds=1))
        expire_rings()
        text = "Please call me back. " * 20
        left = self.event("voicemail", transcript=text, recording="vm.mp3")
        self.assertEqual((left.data["status"], left.data["recording"]), ("voicemail", "vm.mp3"))
        ticket = Ticket.objects.get(pk=incoming.data["ticket_id"])
        self.assertEqual(ticket.call_alert, "voicemail")
        self.assertEqual(ticket.entries.filter(kind="call").count(), 1)

    def test_join_window_lasts_five_hours_after_start(self):
        meeting = self.meeting(timedelta(hours=3))
        self.assertEqual(join_window(meeting)[0], "open")
        self.assertEqual(join_window(meeting, now=meeting.starts_at + timedelta(hours=5))[0], "open")
        self.assertEqual(join_window(meeting, now=meeting.starts_at + timedelta(hours=5, seconds=1))[0], "ended")
        link = self.client.get(reverse("meeting-link", args=[meeting.join_token]))
        self.assertEqual(link.data["closes_at"], meeting.starts_at + timedelta(hours=5))
        self.assertEqual(self.client.post(reverse("help-meeting-join", args=[meeting.pk]), **self.headers).status_code, 200)

        self.client.force_login(self.lina)
        self.assertEqual(self.client.post(reverse("meeting-end", args=[meeting.pk])).data["status"], "ended")
        self.assertEqual(self.client.post(reverse("help-meeting-join", args=[meeting.pk]), **self.headers).status_code, 400)

    def test_meet_now_stays_open_until_ended_or_five_hours(self):
        meeting = self.meeting(timedelta(hours=4), kind="meet_now", room_opened_at=timezone.now() - timedelta(hours=4))
        send_due_reminders()
        meeting.refresh_from_db()
        self.assertEqual(meeting.status, "booked")
        self.client.force_login(self.lina)
        self.assertEqual(self.client.post(reverse("meeting-join", args=[meeting.pk])).status_code, 200)

        start = timezone.now() - timedelta(hours=6)
        Meeting.objects.filter(pk=meeting.pk).update(starts_at=start, room_opened_at=start)
        self.assertEqual(self.client.post(reverse("meeting-join", args=[meeting.pk])).status_code, 400)
        meeting.refresh_from_db()
        self.assertEqual((meeting.status, meeting.ended_at), ("ended", start + timedelta(hours=5)))
        self.assertFalse(meeting.people.filter(status="in_room").exists())

    def test_scheduler_closes_rooms_after_five_hours(self):
        start = timezone.now() - timedelta(hours=5, minutes=1)
        meeting = self.meeting(timedelta(0), room_opened_at=start, customer_joined_at=start, agent_joined_at=start)
        Meeting.objects.filter(pk=meeting.pk).update(starts_at=start)
        send_due_reminders()
        meeting.refresh_from_db()
        self.assertEqual((meeting.status, meeting.ended_at), ("ended", start + timedelta(hours=5)))

    def test_agent_can_reschedule_from_ticket(self):
        connect_calendar(self.lina, "google", "lina@ff360.test")
        meeting = self.meeting(-timedelta(hours=4))
        self.client.force_login(self.lina)
        start = meeting.starts_at + timedelta(hours=2)
        changed = self.client.post(reverse("meeting-change", args=[meeting.pk]), {"start": start.isoformat()}, format="json")
        self.assertEqual(changed.status_code, 200)
        meeting.refresh_from_db()
        self.assertEqual(meeting.starts_at, start)
