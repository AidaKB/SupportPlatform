from datetime import timedelta

from django.core import mail
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from .help_auth import TOKEN_HEADER, issue_help_token
from .models import (
    CustomerOrganization, CustomerPerson, Distributor, FieldFlow360Hours, Meeting, PhoneCall,
    Role, Ticket, User,
)
from .phone_services import expire_rings


@override_settings(
    PASSWORD_HASHERS=["accounts.tests.TestPasswordHasher"],
    DEBUG=True,
    FF360_INBOUND_EMAIL="support@example.test",
    FF360_EMAIL_DOMAIN="example.test",
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
)
class ManagerAnswerTests(APITestCase):
    def setUp(self):
        self.company = Distributor.objects.create(name="Prairie", time_zone="UTC", open_24_7=True)
        self.tom = User.objects.create_user(
            "tom@example.test", "TestPassword2", full_name="Tom Hayes",
            role=Role.DISTRIBUTOR_AGENT, distributor=self.company, presence=User.Presence.AVAILABLE,
        )
        self.root = User.objects.create_user(
            "root@example.test", "TestPassword2", full_name="Nora",
            role=Role.FF360_ADMIN, presence=User.Presence.AVAILABLE,
        )
        self.lina = User.objects.create_user(
            "lina@example.test", "TestPassword2", full_name="Lina",
            role=Role.FF360_AGENT, presence=User.Presence.AVAILABLE,
        )
        self.omar = User.objects.create_user(
            "omar@example.test", "TestPassword2", full_name="Omar",
            role=Role.FF360_AGENT, presence=User.Presence.AVAILABLE,
        )
        hours = FieldFlow360Hours.load()
        hours.phone = "(800) 555-0360"
        hours.phone_connected = True
        hours.open_24_7 = True
        hours.save()
        self.org = CustomerOrganization.objects.create(
            external_id="org-1", name="Keller", distributor=self.company, products=["cms"],
        )
        self.sam = CustomerPerson.objects.create(
            organization=self.org, external_id="sam", name="Sam Keller", email="sam@keller.test",
            phone="5155550100", time_zone="UTC",
        )
        self.sam_headers = {f"HTTP_{TOKEN_HEADER.upper().replace('-', '_')}": issue_help_token(self.sam)}
        self.ticket = Ticket.objects.create(
            customer=self.org, person=self.sam, origin=None, owner=None,
            assignee=self.lina, number=3101, subject="Pump", status=Ticket.Status.OPEN,
            email_token="aabbccddeeff0011",
        )
        now = timezone.now()
        self.meeting = Meeting.objects.create(
            ticket=self.ticket, person=self.sam, agent=self.lina, side="ff360",
            starts_at=now, ends_at=now + timedelta(minutes=30), about="Pump",
            invite_email="sam@keller.test", kind="meet_now", join_token="join-token",
            room_opened_at=now, notice_shown_at=now,
        )

    def test_inbound_email_uses_plus_token_and_lands_on_the_ticket(self):
        reply = self.client.post(
            reverse("email-inbound"),
            {"to": "support+aabbccddeeff0011@example.test", "text": "The pump is still loud"},
            format="json",
        )
        self.assertEqual(reply.status_code, 200, reply.data)
        self.assertEqual(reply.data["ticket_id"], self.ticket.pk)
        self.ticket.refresh_from_db()
        self.assertTrue(self.ticket.entries.filter(body="The pump is still loud").exists())

    def test_customer_reply_email_sets_reply_to(self):
        from .mail_inbound import send_customer_mail
        send_customer_mail(self.ticket, "Reply on ticket #3101", "Please check")
        self.assertEqual(mail.outbox[0].reply_to, ["support+aabbccddeeff0011@example.test"])

    def test_decline_all_ends_the_call_immediately(self):
        self.client.force_login(self.root)
        created = self.client.post(
            reverse("ff360-call-debug"), {"from_number": "5155550100"}, format="json",
        )
        self.assertEqual(created.status_code, 201)
        call_id = created.data["id"]
        for agent in (self.root, self.lina, self.omar):
            self.client.force_login(agent)
            declined = self.client.post(reverse("ff360-call-decline", args=[call_id]))
            self.assertEqual(declined.status_code, 200, declined.data)
        call = PhoneCall.objects.get(pk=call_id)
        self.assertEqual(call.status, PhoneCall.Status.MISSED)
        self.assertIsNotNone(call.ended_at)

    def test_busy_without_a_message_is_not_voicemail(self):
        self.client.force_login(self.root)
        missed = self.client.post(
            reverse("ff360-call-debug"), {"from_number": "5155550199", "voicemail": ""}, format="json",
        )
        PhoneCall.objects.filter(pk=missed.data["id"]).update(ring_until=timezone.now() - timedelta(seconds=1))
        expire_rings()
        self.assertEqual(PhoneCall.objects.get(pk=missed.data["id"]).status, PhoneCall.Status.MISSED)
        PhoneCall.objects.create(
            ticket=self.ticket, person=self.sam, agent=self.lina, direction="inbound",
            from_number="5155550100", status=PhoneCall.Status.ANSWERED, answered_at=timezone.now(),
        )
        PhoneCall.objects.create(
            ticket=self.ticket, person=self.sam, agent=self.omar, direction="inbound",
            from_number="5155550101", status=PhoneCall.Status.ANSWERED, answered_at=timezone.now(),
        )
        PhoneCall.objects.create(
            ticket=self.ticket, person=self.sam, agent=self.root, direction="inbound",
            from_number="5155550102", status=PhoneCall.Status.ANSWERED, answered_at=timezone.now(),
        )
        busy = self.client.post(
            reverse("ff360-call-debug"), {"from_number": "5155550100"}, format="json",
        )
        self.assertEqual(busy.status_code, 201)
        self.assertEqual(busy.data["status"], PhoneCall.Status.BUSY)
        left = self.client.post(
            reverse("ff360-call-debug"),
            {"from_number": "5155550100", "voicemail": "Please call me"},
            format="json",
        )
        self.assertEqual(left.data["status"], PhoneCall.Status.VOICEMAIL)

    def test_video_join_recording_webhook_and_local_debug(self):
        joined = self.client.post(reverse("help-meeting-join", args=[self.meeting.pk]), **self.sam_headers)
        self.assertEqual(joined.status_code, 200, joined.data)
        self.assertEqual(joined.data["video"]["provider"], "livekit")
        self.assertEqual(joined.data["video"]["mode"], "local")
        self.assertTrue(joined.data["video"]["token"])
        video = self.client.get(reverse("help-meeting-video", args=[self.meeting.pk]), **self.sam_headers)
        self.assertEqual(video.status_code, 200)
        self.assertEqual(video.data["room"], f"ff360-meeting-{self.meeting.pk}")
        self.client.force_login(self.lina)
        agent_join = self.client.post(reverse("meeting-join", args=[self.meeting.pk]))
        self.assertEqual(agent_join.data["video"]["identity"], f"user-{self.lina.pk}")
        drawn = self.client.post(
            reverse("meeting-draw", args=[self.meeting.pk]),
            {"tool": "arrow", "color": "red", "data": {"x": 4, "y": 8}},
            format="json",
        )
        self.assertEqual(drawn.status_code, 200)
        recorded = self.client.post(reverse("meeting-record", args=[self.meeting.pk]))
        self.assertEqual(recorded.data["rec_label"], "• REC")
        webhook = self.client.post(
            reverse("meeting-video-webhook"),
            {
                "event": "egress_ended",
                "room": {"name": f"ff360-meeting-{self.meeting.pk}"},
                "recording": "meetings/local.mp4",
                "transcript": "Look at the valve",
                "ended": True,
            },
            format="json",
        )
        self.assertEqual(webhook.status_code, 200, webhook.data)
        self.assertEqual(webhook.data["status"], "saved")
        self.client.force_login(self.root)
        debug = self.client.post(
            reverse("meeting-debug-video", args=[self.meeting.pk]),
            {"recording": "meetings/local.mp4", "transcript": "Look at the valve"},
            format="json",
        )
        self.assertEqual(debug.status_code, 200, debug.data)
        ticket = self.client.get(reverse("ticket-detail", args=[self.ticket.pk]))
        recording = ticket.data["meetings"][0]["recordings"][0]
        self.assertEqual(recording["transcript"], "Look at the valve")
        self.assertEqual(recording["drawings"][0]["tool"], "arrow")

    @override_settings(FF360_MEETING_RECORDING_ENABLED=False)
    def test_recording_can_be_turned_off(self):
        self.client.force_login(self.lina)
        self.client.post(reverse("meeting-join", args=[self.meeting.pk]))
        blocked = self.client.post(reverse("meeting-record", args=[self.meeting.pk]))
        self.assertEqual(blocked.status_code, 400)
        self.assertIn("turned off", str(blocked.data))
