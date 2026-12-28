from datetime import timedelta

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from .help_auth import TOKEN_HEADER, issue_help_token
from .models import CustomerOrganization, CustomerPerson, Distributor, Meeting, Role, Ticket, User


@override_settings(PASSWORD_HASHERS=["accounts.tests.TestPasswordHasher"], DEBUG=True)
class Day11Tests(APITestCase):
    def setUp(self):
        self.company = Distributor.objects.create(name="Prairie", time_zone="UTC", open_24_7=True)
        self.tom = User.objects.create_user(
            "tom@example.test", "TestPassword2", full_name="Tom Hayes",
            role=Role.DISTRIBUTOR_AGENT, distributor=self.company,
        )
        self.admin = User.objects.create_user(
            "ff@example.test", "TestPassword2", full_name="FF Admin", role=Role.FF360_ADMIN,
        )
        self.org = CustomerOrganization.objects.create(
            external_id="org-1", name="Keller", distributor=self.company, products=["cms"],
        )
        self.sam = CustomerPerson.objects.create(
            organization=self.org, external_id="sam", name="Sam Keller", email="sam@keller.test",
            time_zone="UTC",
        )
        self.sam_headers = {f"HTTP_{TOKEN_HEADER.upper().replace('-', '_')}": issue_help_token(self.sam)}
        self.ticket = Ticket.objects.create(
            customer=self.org, person=self.sam, origin=self.company, owner=self.company,
            assignee=self.tom, number=2101, subject="Map", status=Ticket.Status.OPEN,
        )
        now = timezone.now()
        self.meeting = Meeting.objects.create(
            ticket=self.ticket, person=self.sam, agent=self.tom, side="distributor",
            starts_at=now, ends_at=now + timedelta(minutes=30), about="Map",
            invite_email="sam@keller.test", kind="meet_now", join_token="join-token",
            room_opened_at=now, notice_shown_at=now,
        )

    def test_share_draw_record_and_customer_line(self):
        self.client.post(reverse("help-meeting-join", args=[self.meeting.pk]), **self.sam_headers)
        share = self.client.post(
            reverse("help-meeting-share", args=[self.meeting.pk]), {"mode": "tab"}, format="json", **self.sam_headers,
        )
        self.assertEqual(share.status_code, 200)
        self.assertIn("Sharing this tab with Tom Hayes", share.data["share_banner"])
        self.client.force_login(self.tom)
        drawn = self.client.post(
            reverse("meeting-draw", args=[self.meeting.pk]),
            {"tool": "arrow", "color": "red", "data": {"x": 10, "y": 20}},
            format="json",
        )
        self.assertEqual(drawn.status_code, 200)
        self.assertEqual(drawn.data["drawings"][0]["tool"], "arrow")
        stopped = self.client.post(reverse("help-meeting-draw-stop", args=[self.meeting.pk]), **self.sam_headers)
        self.assertTrue(stopped.data["drawing_stopped"])
        self.client.force_login(self.tom)
        blocked = self.client.post(
            reverse("meeting-draw", args=[self.meeting.pk]),
            {"tool": "pen", "color": "blue", "data": {}},
            format="json",
        )
        self.assertEqual(blocked.status_code, 400)
        recorded = self.client.post(reverse("meeting-record", args=[self.meeting.pk]))
        self.assertEqual(recorded.data["rec_label"], "• REC")
        ended = self.client.post(reverse("meeting-end", args=[self.meeting.pk]))
        self.assertEqual(ended.data["status"], "ended")
        self.client.force_login(self.admin)
        debug = self.client.post(
            reverse("meeting-debug-recording", args=[self.meeting.pk]),
            {"recording": "meet.mp4", "transcript": "Look at the valve"},
            format="json",
        )
        self.assertEqual(debug.status_code, 200)
        self.client.force_login(self.tom)
        ticket = self.client.get(reverse("ticket-detail", args=[self.ticket.pk]))
        self.assertEqual(ticket.data["meetings"][0]["recordings"][0]["transcript"], "Look at the valve")
        customer = self.client.get(reverse("help-conversation", args=[self.ticket.pk]), **self.sam_headers)
        self.assertIn("Video meeting with Tom Hayes", customer.data["meetings"][0]["line"])
        self.assertNotIn("recordings", customer.data["meetings"][0])

    def test_phone_cannot_share_and_guest_cannot_open_ticket(self):
        phone = self.client.post(
            reverse("help-meeting-share", args=[self.meeting.pk]),
            {"mode": "tab", "phone": True},
            format="json", **self.sam_headers,
        )
        self.assertEqual(phone.status_code, 400)
        self.assertIn("join from a computer", str(phone.data))
        guest = User.objects.create_user(
            "guest@example.test", "TestPassword2", full_name="Lina Haddad", role=Role.FF360_AGENT,
        )
        self.client.force_login(self.tom)
        invited = self.client.post(
            reverse("meeting-invite", args=[self.meeting.pk]),
            {"email": guest.email, "ff360": True},
            format="json",
        )
        self.assertEqual(invited.status_code, 200)
        self.client.force_login(guest)
        hidden = self.client.get(reverse("ticket-detail", args=[self.ticket.pk]))
        self.assertEqual(hidden.status_code, 404)
        joined = self.client.post(reverse("meeting-join", args=[self.meeting.pk]))
        self.assertEqual(joined.status_code, 200)
