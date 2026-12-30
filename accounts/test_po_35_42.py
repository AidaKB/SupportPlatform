from datetime import timedelta

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from .call_services import close_due_ff360_calls
from .help_auth import TOKEN_HEADER, issue_help_token
from .models import (
    CustomerOrganization, CustomerPerson, Distributor, FieldFlow360Hours, Role, SavedReply, Ticket, User,
)
from .ticket_services import apply_timers


@override_settings(PASSWORD_HASHERS=["accounts.tests.TestPasswordHasher"], MEDIA_ROOT="test-media")
class ClosedTicketReplyTests(APITestCase):
    def setUp(self):
        self.company = Distributor.objects.create(name="Prairie", time_zone="UTC", open_24_7=True)
        self.tom = User.objects.create_user(
            "tom@example.test", "TestPassword2", full_name="Tom Hayes",
            role=Role.DISTRIBUTOR_AGENT, distributor=self.company,
        )
        self.lina = User.objects.create_user(
            "lina@example.test", "TestPassword2", full_name="Lina Haddad", role=Role.FF360_AGENT,
        )
        self.root = User.objects.create_user(
            "root@example.test", "TestPassword2", full_name="Nora Admin", role=Role.FF360_ADMIN,
        )
        FieldFlow360Hours.load()
        self.org = CustomerOrganization.objects.create(
            external_id="org-1", name="Keller", distributor=self.company, products=["cms"],
        )
        self.sam = CustomerPerson.objects.create(
            organization=self.org, external_id="sam", name="Sam Keller", email="sam@keller.test",
        )
        self.headers = {f"HTTP_{TOKEN_HEADER.upper().replace('-', '_')}": issue_help_token(self.sam)}

    def start(self):
        created = self.client.post(
            reverse("help-conversations"),
            {"side": "distributor", "body": "Need help"},
            format="json", **self.headers,
        )
        self.assertEqual(created.status_code, 201, created.data)
        return created.data["id"]

    def close_as_agent(self, ticket_id):
        self.client.force_login(self.tom)
        closed = self.client.patch(reverse("ticket-detail", args=[ticket_id]), {"status": "closed"}, format="json")
        self.assertEqual(closed.status_code, 200, closed.data)
        self.client.logout()

    def test_agent_closed_ticket_is_read_only_for_the_customer(self):
        ticket_id = self.start()
        self.close_as_agent(ticket_id)
        detail = self.client.get(reverse("help-conversation", args=[ticket_id]), **self.headers)
        self.assertEqual(detail.status_code, 200, detail.data)
        self.assertEqual(detail.data["status"], "closed")
        self.assertTrue(detail.data["read_only"])
        self.assertEqual(detail.data["read_only_message"], "")
        refused = self.client.post(
            reverse("help-chat-message", args=[ticket_id]), {"body": "Still broken"},
            format="json", **self.headers,
        )
        self.assertEqual(refused.status_code, 400, refused.data)
        self.assertIn("This ticket is closed.", str(refused.data))
        ticket = Ticket.objects.get(pk=ticket_id)
        self.assertEqual(ticket.status, Ticket.Status.CLOSED)
        self.assertFalse(ticket.entries.filter(body="Still broken").exists())

    @override_settings(DEBUG=True)
    def test_inbound_email_cannot_reply_on_an_agent_closed_ticket(self):
        ticket_id = self.start()
        self.close_as_agent(ticket_id)
        ticket = Ticket.objects.get(pk=ticket_id)
        self.client.force_login(self.root)
        inbound = self.client.post(reverse("ticket-debug-email"), {
            "token": ticket.email_token, "body": "Email reply",
        }, format="json")
        self.assertEqual(inbound.status_code, 400, inbound.data)
        self.assertFalse(ticket.entries.filter(body="Email reply").exists())

    def test_staff_can_still_reply_on_an_agent_closed_ticket(self):
        ticket_id = self.start()
        self.client.force_login(self.tom)
        self.client.post(reverse("ticket-message", args=[ticket_id]), {"body": "Looking"}, format="json")
        self.client.logout()
        self.close_as_agent(ticket_id)
        self.client.force_login(self.tom)
        reply = self.client.post(reverse("ticket-message", args=[ticket_id]), {"body": "Closing note"}, format="json")
        self.assertEqual(reply.status_code, 201, reply.data)
        self.assertEqual(reply.data["status"], "closed")

    def test_waiting_closed_ticket_still_reopens_when_the_customer_replies(self):
        ticket_id = self.start()
        ticket = Ticket.objects.get(pk=ticket_id)
        ticket.status = Ticket.Status.WAITING
        ticket.waiting_since = timezone.now() - timedelta(days=3, minutes=1)
        ticket.save(update_fields=["status", "waiting_since"])
        apply_timers(ticket)
        ticket.refresh_from_db()
        self.assertEqual((ticket.status, ticket.close_reason), (Ticket.Status.CLOSED, "waiting"))
        detail = self.client.get(reverse("help-conversation", args=[ticket_id]), **self.headers)
        self.assertFalse(detail.data["read_only"])
        reopen = self.client.post(
            reverse("help-chat-message", args=[ticket_id]), {"body": "Please reopen"},
            format="json", **self.headers,
        )
        self.assertEqual(reopen.status_code, 201, reopen.data)
        self.assertEqual(reopen.data["id"], ticket_id)
        self.assertEqual(reopen.data["status"], "new")

    def test_solved_seven_days_still_starts_a_new_ticket(self):
        ticket_id = self.start()
        ticket = Ticket.objects.get(pk=ticket_id)
        ticket.status = Ticket.Status.SOLVED
        ticket.solved_at = timezone.now() - timedelta(days=8)
        ticket.save(update_fields=["status", "solved_at"])
        apply_timers(ticket)
        detail = self.client.get(reverse("help-conversation", args=[ticket_id]), **self.headers)
        self.assertTrue(detail.data["read_only"])
        self.assertEqual(detail.data["read_only_message"], "Reply to start a new conversation")
        newer = self.client.post(
            reverse("help-chat-message", args=[ticket_id]), {"body": "New problem"},
            format="json", **self.headers,
        )
        self.assertEqual(newer.status_code, 201, newer.data)
        self.assertNotEqual(newer.data["id"], ticket_id)

    def test_ff360_call_now_closed_without_a_call_is_read_only(self):
        ticket = Ticket.objects.create(
            customer=self.org, person=self.sam, origin=None, owner=None, number=4100,
            subject="Call", channel="call", status=Ticket.Status.OPEN,
            created_at=timezone.now() - timedelta(hours=3),
        )
        self.assertEqual(close_due_ff360_calls(), 1)
        ticket.refresh_from_db()
        self.assertEqual((ticket.status, ticket.close_reason), (Ticket.Status.CLOSED, "no_call"))
        refused = self.client.post(
            reverse("help-chat-message", args=[ticket.pk]), {"body": "I called"},
            format="json", **self.headers,
        )
        self.assertEqual(refused.status_code, 400, refused.data)


@override_settings(PASSWORD_HASHERS=["accounts.tests.TestPasswordHasher"])
class SavedReplyScopeTests(APITestCase):
    def setUp(self):
        self.company = Distributor.objects.create(name="Prairie", time_zone="UTC")
        self.other = Distributor.objects.create(name="Valley", time_zone="UTC")
        self.owner = User.objects.create_user(
            "owner@example.test", "TestPassword2", full_name="Owner",
            role=Role.DISTRIBUTOR_ADMIN, distributor=self.company,
        )
        self.tom = User.objects.create_user(
            "tom@example.test", "TestPassword2", full_name="Tom Hayes",
            role=Role.DISTRIBUTOR_AGENT, distributor=self.company,
        )
        self.ann = User.objects.create_user(
            "ann@example.test", "TestPassword2", full_name="Ann Reed",
            role=Role.DISTRIBUTOR_AGENT, distributor=self.company,
        )
        self.valley = User.objects.create_user(
            "valley@example.test", "TestPassword2", full_name="Val Agent",
            role=Role.DISTRIBUTOR_AGENT, distributor=self.other,
        )
        self.lina = User.objects.create_user(
            "lina@example.test", "TestPassword2", full_name="Lina Haddad", role=Role.FF360_AGENT,
        )
        self.root = User.objects.create_user(
            "root@example.test", "TestPassword2", full_name="Nora Admin", role=Role.FF360_ADMIN,
        )

    def test_admin_shared_replies_are_visible_to_the_same_team_only(self):
        self.client.force_login(self.owner)
        created = self.client.post(reverse("saved-replies"), {
            "title": "Hours", "body": "We open at 7.",
        }, format="json")
        self.assertEqual(created.status_code, 201, created.data)
        self.assertEqual(created.data["scope"], "shared")
        self.client.force_login(self.tom)
        listed = self.client.get(reverse("saved-replies"))
        self.assertEqual([(row["title"], row["scope"]) for row in listed.data], [("Hours", "shared")])
        refused = self.client.post(reverse("saved-replies"), {
            "title": "Shared by agent", "body": "No", "scope": "shared",
        }, format="json")
        self.assertEqual(refused.status_code, 403)
        self.client.force_login(self.valley)
        self.assertEqual(self.client.get(reverse("saved-replies")).data, [])
        self.client.force_login(self.lina)
        self.assertEqual(self.client.get(reverse("saved-replies")).data, [])

    def test_personal_replies_belong_to_one_agent(self):
        self.client.force_login(self.tom)
        created = self.client.post(reverse("saved-replies"), {
            "title": "Pump", "body": "Reset the pump.", "scope": "personal",
        }, format="json")
        self.assertEqual(created.status_code, 201, created.data)
        self.assertEqual(created.data["scope"], "personal")
        mine = self.client.get(reverse("saved-replies"))
        self.assertEqual([(row["title"], row["scope"]) for row in mine.data], [("Pump", "personal")])
        self.client.force_login(self.ann)
        self.assertEqual(self.client.get(reverse("saved-replies")).data, [])
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(reverse("saved-replies")).data, [])
        self.assertEqual(SavedReply.objects.get(pk=created.data["id"]).owner_id, self.tom.pk)

    def test_ff360_admin_shared_replies_stay_on_the_ff360_team(self):
        self.client.force_login(self.root)
        created = self.client.post(reverse("saved-replies"), {
            "title": "FF hours", "body": "We are open.", "scope": "shared",
        }, format="json")
        self.assertEqual(created.status_code, 201, created.data)
        self.client.force_login(self.lina)
        listed = self.client.get(reverse("saved-replies"))
        self.assertEqual([row["title"] for row in listed.data], ["FF hours"])
        personal = self.client.post(reverse("saved-replies"), {
            "title": "Mine", "body": "Lina only",
        }, format="json")
        self.assertEqual(personal.status_code, 201, personal.data)
        self.assertEqual(personal.data["scope"], "personal")
        self.client.force_login(self.root)
        titles = [row["title"] for row in self.client.get(reverse("saved-replies")).data]
        self.assertEqual(titles, ["FF hours"])
        self.client.force_login(self.tom)
        self.assertEqual(self.client.get(reverse("saved-replies")).data, [])
