from datetime import timedelta
from io import BytesIO

from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from .help_auth import TOKEN_HEADER, issue_help_token
from .models import CustomerOrganization, CustomerPerson, Distributor, FieldFlow360Hours, Role, Ticket, User
from .ticket_services import (
    apply_timers, close_due_solved_tickets, close_due_waiting_tickets, email_due_closed_popup_replies,
)


@override_settings(PASSWORD_HASHERS=["accounts.tests.TestPasswordHasher"], MEDIA_ROOT="test-media")
class Day5Tests(APITestCase):
    def setUp(self):
        self.company = Distributor.objects.create(name="Prairie", time_zone="America/Chicago", phone="(515) 555-0142")
        self.root = User.objects.create_user("root@example.test", "TestPassword2", full_name="root", role=Role.FF360_ADMIN)
        self.tom = User.objects.create_user(
            "tom@example.test", "TestPassword2", full_name="Tom Hayes",
            role=Role.DISTRIBUTOR_AGENT, distributor=self.company,
        )
        self.ann = User.objects.create_user(
            "ann@example.test", "TestPassword2", full_name="Ann Reed",
            role=Role.DISTRIBUTOR_AGENT, distributor=self.company,
        )
        self.lina = User.objects.create_user(
            "lina@example.test", "TestPassword2", full_name="Lina Haddad", role=Role.FF360_AGENT,
        )
        FieldFlow360Hours.load()
        self.org = CustomerOrganization.objects.create(
            external_id="org-1", name="Keller Farms Drainage", distributor=self.company, products=["cms"],
        )
        self.sam = CustomerPerson.objects.create(
            organization=self.org, external_id="sam", name="Sam Keller", email="sam@keller.test", role="Owner",
        )
        self.pat = CustomerPerson.objects.create(
            organization=self.org, external_id="pat", name="Pat Keller", email="pat@keller.test",
        )
        self.sam_token = issue_help_token(self.sam)
        self.pat_token = issue_help_token(self.pat)

    def help_headers(self, token):
        return {f"HTTP_{TOKEN_HEADER.upper().replace('-', '_')}": token}

    def start(self, body="Need help with a drain"):
        return self.client.post(
            reverse("help-conversations"),
            {"side": "distributor", "body": body, "app": "tile_design", "page": "Map", "job": "667"},
            format="json", **self.help_headers(self.sam_token),
        )

    def test_customer_starts_chat_and_agent_sees_it(self):
        created = self.start()
        self.assertEqual(created.status_code, 201, created.data)
        self.assertEqual(created.data["status"], "new")
        self.assertEqual(created.data["messages"][0]["author_name"], "Sam Keller")
        self.client.force_login(self.tom)
        page = self.client.get(reverse("ticket-detail", args=[created.data["id"]]))
        self.assertEqual(page.status_code, 200, page.data)
        self.assertEqual(page.data["timeline"][0]["body"], "Need help with a drain")
        self.assertEqual(page.data["origin"]["job"], "667")

    def test_first_reply_assigns_agent_and_hides_notes(self):
        ticket_id = self.start().data["id"]
        self.client.force_login(self.tom)
        reply = self.client.post(reverse("ticket-message", args=[ticket_id]), {
            "body": "We can look today",
        }, format="json")
        self.assertEqual(reply.status_code, 201, reply.data)
        self.assertEqual(reply.data["status"], "open")
        self.assertEqual(reply.data["assignee_id"], self.tom.pk)
        note = self.client.post(reverse("ticket-message", args=[ticket_id]), {
            "body": "Internal only", "internal": True,
        }, format="json")
        self.assertEqual(note.status_code, 201, note.data)
        self.client.logout()
        seen = self.client.get(reverse("help-conversation", args=[ticket_id]), **self.help_headers(self.sam_token))
        bodies = [item["body"] for item in seen.data["messages"]]
        self.assertIn("We can look today", bodies)
        self.assertNotIn("Internal only", bodies)
        hidden = self.client.get(reverse("help-conversation", args=[ticket_id]), **self.help_headers(self.pat_token))
        self.assertEqual(hidden.status_code, 404)

    def test_two_agents_replies_keep_order(self):
        ticket_id = self.start().data["id"]
        self.client.force_login(self.tom)
        self.client.post(reverse("ticket-message", args=[ticket_id]), {"body": "Tom first"}, format="json")
        self.client.force_login(self.ann)
        self.client.post(reverse("ticket-message", args=[ticket_id]), {"body": "Ann second"}, format="json")
        page = self.client.get(reverse("ticket-detail", args=[ticket_id]))
        bodies = [item["body"] for item in page.data["timeline"] if item["kind"] == "message"]
        self.assertEqual(bodies, ["Need help with a drain", "Tom first", "Ann second"])

    def test_file_limit_and_allowed_types(self):
        big = SimpleUploadedFile("video.mov", b"x" * (50 * 1024 * 1024 + 1), content_type="video/quicktime")
        refused = self.client.post(
            reverse("help-conversations"),
            {"side": "distributor", "body": "file", "files": big},
            **self.help_headers(self.sam_token),
        )
        self.assertEqual(refused.status_code, 400)
        self.assertIn("video.mov is over 50 MB. Send a smaller file.", str(refused.data))
        bad = SimpleUploadedFile("notes.exe", b"abc", content_type="application/octet-stream")
        wrong = self.client.post(
            reverse("help-conversations"),
            {"side": "distributor", "body": "file", "files": bad},
            **self.help_headers(self.sam_token),
        )
        self.assertEqual(wrong.status_code, 400)
        good = SimpleUploadedFile("map.pdf", b"%PDF-1.4", content_type="application/pdf")
        saved = self.client.post(
            reverse("help-conversations"),
            {"side": "distributor", "body": "see file", "files": good},
            **self.help_headers(self.sam_token),
        )
        self.assertEqual(saved.status_code, 201, saved.data)
        self.assertEqual(saved.data["messages"][0]["files"][0]["name"], "map.pdf")

    def test_rating_waiting_close_and_seven_day_reopen(self):
        ticket_id = self.start().data["id"]
        self.client.force_login(self.tom)
        self.client.post(reverse("ticket-message", args=[ticket_id]), {"body": "Done"}, format="json")
        solved = self.client.patch(reverse("ticket-detail", args=[ticket_id]), {"status": "solved"}, format="json")
        self.assertEqual(solved.data["status"], "solved")
        self.client.logout()
        rated = self.client.post(
            reverse("help-chat-rating", args=[ticket_id]), {"rating": "yes"},
            format="json", **self.help_headers(self.sam_token),
        )
        self.assertEqual(rated.data["rating"], "yes")
        ticket = Ticket.objects.get(pk=ticket_id)
        ticket.solved_at = timezone.now() - timedelta(days=6)
        ticket.save(update_fields=["solved_at"])
        reopen = self.client.post(
            reverse("help-chat-message", args=[ticket_id]), {"body": "Still broken"},
            format="json", **self.help_headers(self.sam_token),
        )
        self.assertEqual(reopen.data["id"], ticket_id)
        self.assertEqual(reopen.data["status"], "open")
        ticket.refresh_from_db()
        ticket.status = Ticket.Status.SOLVED
        ticket.solved_at = timezone.now() - timedelta(days=8)
        ticket.save(update_fields=["status", "solved_at"])
        newer = self.client.post(
            reverse("help-chat-message", args=[ticket_id]), {"body": "New problem"},
            format="json", **self.help_headers(self.sam_token),
        )
        self.assertNotEqual(newer.data["id"], ticket_id)
        waiting = Ticket.objects.get(pk=ticket_id)
        waiting.status = Ticket.Status.WAITING
        waiting.waiting_since = timezone.now() - timedelta(days=3, minutes=1)
        waiting.close_reason = ""
        waiting.save(update_fields=["status", "waiting_since", "close_reason"])
        apply_timers(waiting)
        waiting.refresh_from_db()
        self.assertEqual(waiting.status, "closed")
        self.assertEqual(waiting.close_reason, "waiting")

    @override_settings(WAITING_CLOSE_SECONDS=180)
    def test_waiting_close_job_runs_without_opening_the_ticket(self):
        ticket_id = self.start().data["id"]
        ticket = Ticket.objects.get(pk=ticket_id)
        ticket.status = Ticket.Status.WAITING
        ticket.waiting_since = timezone.now() - timedelta(minutes=3, seconds=1)
        ticket.save(update_fields=["status", "waiting_since"])
        mail.outbox.clear()
        closed = close_due_waiting_tickets()
        ticket.refresh_from_db()
        self.assertEqual(closed, 1)
        self.assertEqual(ticket.status, "closed")
        self.assertEqual(ticket.close_reason, "waiting")
        self.assertEqual(mail.outbox[0].to, ["sam@keller.test"])
        self.assertIn("Closed after 3 days with no reply. Reply to open it again.", mail.outbox[0].body)
        ticket.status = Ticket.Status.WAITING
        ticket.waiting_since = timezone.now() - timedelta(minutes=1)
        ticket.close_reason = ""
        ticket.save(update_fields=["status", "waiting_since", "close_reason"])
        self.assertEqual(close_due_waiting_tickets(), 0)

    def test_solved_close_job_runs_without_opening_the_ticket(self):
        ticket_id = self.start().data["id"]
        ticket = Ticket.objects.get(pk=ticket_id)
        ticket.status = Ticket.Status.SOLVED
        ticket.solved_at = timezone.now() - timedelta(days=8)
        ticket.save(update_fields=["status", "solved_at"])
        closed = close_due_solved_tickets()
        ticket.refresh_from_db()
        self.assertEqual(closed, 1)
        self.assertEqual(ticket.status, "closed")
        self.assertEqual(ticket.close_reason, "solved")
        self.assertIsNotNone(ticket.closed_at)
        ticket.status = Ticket.Status.SOLVED
        ticket.solved_at = timezone.now() - timedelta(days=6)
        ticket.closed_at = None
        ticket.close_reason = ""
        ticket.save(update_fields=["status", "solved_at", "closed_at", "close_reason"])
        self.assertEqual(close_due_solved_tickets(), 0)
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, "solved")

    @override_settings(DEBUG=True)
    def test_email_after_closed_popup_and_inbound_reply(self):
        ticket_id = self.start().data["id"]
        self.client.post(
            reverse("help-chat-popup", args=[ticket_id]), {"open": False},
            format="json", **self.help_headers(self.sam_token),
        )
        self.client.force_login(self.tom)
        self.client.post(reverse("ticket-message", args=[ticket_id]), {"body": "Please check"}, format="json")
        ticket = Ticket.objects.get(pk=ticket_id)
        ticket.last_agent_reply_at = timezone.now() - timedelta(minutes=6)
        ticket.popup_closed_at = timezone.now() - timedelta(minutes=6)
        ticket.save(update_fields=["last_agent_reply_at", "popup_closed_at"])
        mail.outbox.clear()
        self.assertEqual(email_due_closed_popup_replies(), 1)
        self.assertEqual(mail.outbox[0].to, ["sam@keller.test"])
        self.assertIn("Please check", mail.outbox[0].body)
        self.assertEqual(email_due_closed_popup_replies(), 0)
        self.client.force_login(self.root)
        inbound = self.client.post(reverse("ticket-debug-email"), {
            "token": ticket.email_token, "body": "Thanks, checking now",
        }, format="json")
        self.assertEqual(inbound.status_code, 200, inbound.data)
        self.assertEqual(inbound.data["id"], ticket_id)
        self.assertIn("Thanks, checking now", [item["body"] for item in inbound.data["messages"]])

    def test_isolation_and_saved_replies(self):
        ticket_id = self.start().data["id"]
        self.client.force_login(self.lina)
        self.assertEqual(self.client.get(reverse("ticket-detail", args=[ticket_id])).status_code, 404)
        self.client.force_login(self.root)
        admin_view = self.client.get(reverse("ticket-detail", args=[ticket_id]))
        self.assertEqual(admin_view.status_code, 200)
        self.assertTrue(admin_view.data["read_only"])
        refused = self.client.post(reverse("ticket-message", args=[ticket_id]), {"body": "no"}, format="json")
        self.assertEqual(refused.status_code, 403)
        owner = User.objects.create_user(
            "owner@example.test", "TestPassword2", full_name="Owner",
            role=Role.DISTRIBUTOR_ADMIN, distributor=self.company,
        )
        self.client.force_login(owner)
        created = self.client.post(reverse("saved-replies"), {
            "title": "Hours", "body": "We open at 7.",
        }, format="json")
        self.assertEqual(created.status_code, 201, created.data)
        listed = self.client.get(reverse("saved-replies"))
        self.assertEqual(listed.data[0]["title"], "Hours")
        self.client.force_login(self.tom)
        assigned = self.client.patch(reverse("ticket-detail", args=[ticket_id]), {
            "assignee_id": self.ann.pk,
        }, format="json")
        self.assertEqual(assigned.data["assignee_id"], self.ann.pk)
