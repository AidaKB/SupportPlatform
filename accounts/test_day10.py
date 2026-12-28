from datetime import timedelta
from zoneinfo import ZoneInfo

from django.core import mail
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from .help_auth import TOKEN_HEADER, issue_help_token
from .meeting_room import join_window
from .models import CustomerOrganization, CustomerPerson, Distributor, Meeting, Role, Ticket, User


@override_settings(PASSWORD_HASHERS=["accounts.tests.TestPasswordHasher"], DEBUG=True)
class Day10Tests(APITestCase):
    def setUp(self):
        self.company = Distributor.objects.create(name="Prairie", time_zone="UTC", open_24_7=True)
        self.tom = User.objects.create_user(
            "tom@example.test", "TestPassword2", full_name="Tom Hayes",
            role=Role.DISTRIBUTOR_AGENT, distributor=self.company,
        )
        self.ana = User.objects.create_user(
            "ana@example.test", "TestPassword2", full_name="Ana Ruiz",
            role=Role.DISTRIBUTOR_AGENT, distributor=self.company,
        )
        self.lina = User.objects.create_user(
            "lina@example.test", "TestPassword2", full_name="Lina Haddad", role=Role.FF360_AGENT,
        )
        self.org = CustomerOrganization.objects.create(
            external_id="org-1", name="Keller", distributor=self.company, products=["cms"],
        )
        self.sam = CustomerPerson.objects.create(
            organization=self.org, external_id="sam", name="Sam Keller", email="sam@keller.test",
            phone="5155550100", time_zone="UTC",
        )
        self.sam_headers = {f"HTTP_{TOKEN_HEADER.upper().replace('-', '_')}": issue_help_token(self.sam)}

    def connect(self, user, email):
        self.client.force_login(user)
        return self.client.post(reverse("calendar-connect"), {"provider": "google", "account_email": email}, format="json")

    def next_slot(self):
        start = timezone.now() + timedelta(hours=3)
        start = start.replace(minute=0 if start.minute < 30 else 30, second=0, microsecond=0)
        if start <= timezone.now() + timedelta(hours=2):
            start += timedelta(minutes=30)
        return start

    def book(self):
        self.connect(self.tom, "tom@prairie.test")
        slot = self.next_slot()
        booked = self.client.post(
            reverse("help-meeting-book"),
            {"side": "distributor", "start": slot.isoformat(), "about": "The pump", "email": "sam@keller.test"},
            format="json", **self.sam_headers,
        )
        self.assertEqual(booked.status_code, 201)
        return Meeting.objects.get(pk=booked.data["id"]), booked

    def test_booking_sends_invite_with_links_and_calendar_file(self):
        mail.outbox.clear()
        meeting, booked = self.book()
        self.assertTrue(meeting.join_token)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Join the meeting", mail.outbox[0].body)
        self.assertIn("Change the time", mail.outbox[0].body)
        self.assertIn("Cancel the meeting", mail.outbox[0].body)
        self.assertTrue(mail.outbox[0].attachments)
        self.assertIn("invite.ics", mail.outbox[0].attachments[0][0])

    def test_join_window_lobby_and_meet_now(self):
        meeting, _ = self.book()
        early = self.client.get(reverse("help-meeting-join", args=[meeting.pk]), **self.sam_headers)
        self.assertEqual(early.status_code, 200)
        self.assertEqual(early.data["state"], "early")
        meeting.starts_at = timezone.now() + timedelta(minutes=5)
        meeting.ends_at = meeting.starts_at + timedelta(minutes=30)
        meeting.save(update_fields=["starts_at", "ends_at"])
        joined = self.client.post(reverse("help-meeting-join", args=[meeting.pk]), **self.sam_headers)
        self.assertEqual(joined.status_code, 200)
        self.assertEqual(joined.data["waiting"], "Tom Hayes will join in a moment")
        self.client.logout()
        lobby = self.client.post(reverse("meeting-link", args=[meeting.join_token]), {"name": "Crew"}, format="json")
        self.assertEqual(lobby.status_code, 200)
        self.assertTrue(lobby.data["lobby"])
        self.client.force_login(self.tom)
        guest = meeting.people.get(name="Crew")
        admitted = self.client.post(
            reverse("meeting-lobby-decide", args=[meeting.pk, guest.pk]), {"admit": True}, format="json",
        )
        self.assertEqual(admitted.status_code, 200)
        ticket = Ticket.objects.create(
            customer=self.org, person=self.sam, origin=self.company, owner=self.company,
            assignee=self.tom, number=2001, subject="Chat", status=Ticket.Status.OPEN,
        )
        self.client.force_login(self.ana)
        grey = self.client.get(reverse("ticket-meet-schedule", args=[ticket.pk]))
        self.assertEqual(grey.data["message"], "Connect your calendar first")
        now = self.client.post(reverse("ticket-meet-now", args=[ticket.pk]))
        self.assertEqual(now.status_code, 201)
        chat = self.client.get(reverse("help-conversation", args=[ticket.pk]), **self.sam_headers)
        self.assertTrue(any("invites you to a video meeting" in item["body"] for item in chat.data["messages"]))

    def test_invite_text_is_empty_for_meet_now_only(self):
        meeting, booked = self.book()
        sent = "Invite + calendar file sent to sam@keller.test"
        self.assertEqual(booked.data["invite"], sent)
        preview = self.client.get(reverse("help-meeting-join", args=[meeting.pk]), **self.sam_headers)
        self.assertEqual(preview.data["invite"], sent)

        self.client.force_login(self.tom)
        now = self.client.post(reverse("ticket-meet-now", args=[meeting.ticket_id]))
        self.assertEqual(now.status_code, 201)
        self.assertEqual(now.data["kind"], "meet_now")
        self.assertEqual(now.data["invite"], "")
        preview = self.client.get(reverse("help-meeting-join", args=[now.data["id"]]), **self.sam_headers)
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(preview.data["invite"], "")

    def test_join_opens_message_uses_customer_time_zone(self):
        meeting, _ = self.book()
        self.sam.time_zone = "Asia/Tehran"
        self.sam.save(update_fields=["time_zone"])
        opens = meeting.starts_at - timedelta(minutes=10)
        expected = f"Your meeting opens at {opens.astimezone(ZoneInfo('Asia/Tehran')).strftime('%H:%M')}"

        early = self.client.get(reverse("help-meeting-join", args=[meeting.pk]), **self.sam_headers)
        self.assertEqual(early.data["message"], expected)
        self.assertEqual(early.data["join_opens_note"], expected)
        link = self.client.get(reverse("meeting-link", args=[meeting.join_token]))
        self.assertEqual(link.data["message"], expected)
        agent = self.client.get(reverse("meeting-join", args=[meeting.pk]))
        self.assertEqual(agent.data["message"], expected)

        meeting.refresh_from_db()
        self.assertEqual(join_window(meeting, zone_name="")[1], expected)
        override = f"Your meeting opens at {opens.astimezone(ZoneInfo('Asia/Tokyo')).strftime('%H:%M')}"
        self.assertEqual(join_window(meeting, zone_name="Asia/Tokyo")[1], override)

    def test_cancel_change_and_transfer_moves_meeting(self):
        meeting, _ = self.book()
        old = meeting.join_token
        changed = self.client.post(
            reverse("meeting-link-change", args=[old]),
            {"start": (meeting.starts_at + timedelta(hours=1)).isoformat()},
            format="json",
        )
        self.assertEqual(changed.status_code, 200)
        moved = self.client.get(reverse("meeting-link", args=[old]))
        self.assertEqual(moved.status_code, 400)
        meeting.refresh_from_db()
        self.client.logout()
        cancelled = self.client.post(reverse("meeting-link-cancel", args=[meeting.join_token]))
        self.assertEqual(cancelled.status_code, 200)
        self.assertIn("Cancelled by Sam Keller", cancelled.data["message"])
        meeting, booked = self.book()
        self.connect(self.lina, "lina@ff360.test")
        self.client.force_login(self.tom)
        transfer = self.client.post(
            reverse("ticket-transfer", args=[booked.data["ticket_id"]]),
            {"reason": "other", "note": "Tried the seal"},
            format="json",
        )
        self.assertEqual(transfer.status_code, 200)
        meeting.refresh_from_db()
        self.assertEqual(meeting.agent_id, self.lina.pk)
