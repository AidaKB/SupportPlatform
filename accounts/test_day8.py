from datetime import timedelta

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from .help_auth import TOKEN_HEADER, issue_help_token
from .call_services import close_due_ff360_calls
from .models import CustomerOrganization, CustomerPerson, Distributor, FieldFlow360Hours, PhoneCall, Role, Ticket, User
from .phone_services import expire_rings


@override_settings(PASSWORD_HASHERS=["accounts.tests.TestPasswordHasher"], DEBUG=True)
class Day8Tests(APITestCase):
    def setUp(self):
        self.company = Distributor.objects.create(name="Prairie", time_zone="America/Chicago", phone="(515) 555-0142")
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
        self.away = User.objects.create_user(
            "away@example.test", "TestPassword2", full_name="Away",
            role=Role.FF360_AGENT, presence=User.Presence.AWAY,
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
            organization=self.org, external_id="sam", name="Sam Keller", email="sam@keller.test", phone="5155550100",
        )

    def incoming(self, number="5155550100", voicemail=""):
        self.client.force_login(self.root)
        return self.client.post(
            reverse("ff360-call-debug"), {"from_number": number, "voicemail": voicemail}, format="json",
        )

    def test_known_call_rings_available_agents_and_first_answer_wins(self):
        created = self.incoming()
        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.data["recorded_line"], "This call is recorded")
        self.client.force_login(self.lina)
        live = self.client.get(reverse("ff360-calls-live"))
        self.assertEqual(live.status_code, 200)
        self.assertEqual(len(live.data["ringing"]), 1)
        self.assertEqual(live.data["ringing"][0]["ticket_id"], created.data["ticket_id"])
        self.client.force_login(self.away)
        away_live = self.client.get(reverse("ff360-calls-live"))
        self.assertEqual(away_live.data["ringing"], [])
        self.client.force_login(self.lina)
        answered = self.client.post(reverse("ff360-call-answer", args=[created.data["id"]]))
        self.assertEqual(answered.status_code, 200)
        self.client.force_login(self.omar)
        lost = self.client.post(reverse("ff360-call-answer", args=[created.data["id"]]))
        self.assertEqual(lost.status_code, 400)
        self.assertIn("Answered by Lina", str(lost.data))
        desk = self.client.get(reverse("ff360-phone"))
        states = {row["name"]: row["state"] for row in desk.data["agents"]}
        self.assertEqual(states["Lina"], "on a call")

    def test_second_call_rings_free_agents_and_unknown_stays_off_board(self):
        first = self.incoming()
        self.client.force_login(self.lina)
        self.client.post(reverse("ff360-call-answer", args=[first.data["id"]]))
        second = self.incoming("5155550100")
        self.assertEqual(second.status_code, 201)
        self.client.force_login(self.omar)
        live = self.client.get(reverse("ff360-calls-live"))
        self.assertEqual(live.data["ringing"][0]["id"], second.data["id"])
        unknown = self.incoming("6415550173")
        self.assertTrue(unknown.data["unmatched"])
        self.assertIsNone(unknown.data["ticket_id"])
        board = self.client.get(reverse("board"))
        ids = [card["id"] for column in board.data["columns"].values() for card in column]
        self.assertNotIn(None, ids)
        unmatched = self.client.get(reverse("unmatched-calls"))
        self.assertEqual(unmatched.status_code, 200)
        self.assertEqual(unmatched.data["results"][0]["from"], "6415550173")
        self.client.force_login(self.tom)
        self.assertEqual(self.client.get(reverse("unmatched-calls")).status_code, 403)
        self.assertEqual(self.client.get(reverse("ff360-calls-live")).status_code, 403)

    def test_link_remember_voicemail_and_result(self):
        unknown = self.incoming("6415550173")
        ticket = Ticket.objects.create(
            customer=self.org, person=self.sam, number=1043, subject="Open", owner=None, origin=None,
        )
        self.client.force_login(self.lina)
        linked = self.client.post(
            reverse("unmatched-call-link", args=[unknown.data["id"]]),
            {"ticket_number": 1043, "remember": True}, format="json",
        )
        self.assertEqual(linked.status_code, 200)
        self.assertEqual(linked.data["ticket_id"], ticket.pk)
        again = self.incoming("6415550173")
        self.assertFalse(again.data["unmatched"])
        self.assertEqual(again.data["ticket_id"], ticket.pk)
        missed = self.incoming("5155550100")
        PhoneCall.objects.filter(pk=missed.data["id"]).update(ring_until=timezone.now() - timedelta(seconds=1))
        expire_rings()
        board = self.client.get(reverse("board"))
        reds = [card for column in board.data["columns"].values() for card in column if card["red"]]
        self.assertTrue(any(card["call_alert"] == "missed" for card in reds))
        answered = self.incoming("5155550100")
        self.client.post(reverse("ff360-call-answer", args=[answered.data["id"]]))
        ended = self.client.post(reverse("ff360-call-end", args=[answered.data["id"]]))
        self.assertEqual(ended.status_code, 200)
        result = self.client.post(
            reverse("ff360-call-result", args=[answered.data["id"]]),
            {"notes": "Reset the pump", "result": "resolved"}, format="json",
        )
        self.assertEqual(result.status_code, 200)
        self.assertEqual(Ticket.objects.get(pk=answered.data["ticket_id"]).status, Ticket.Status.SOLVED)
        self.client.force_login(self.lina)
        outbound = self.client.post(reverse("ff360-call-out"), {"person_id": self.sam.pk}, format="json")
        self.assertEqual(outbound.status_code, 201)
        self.assertEqual(outbound.data["direction"], "outbound")

    def test_call_now_lands_and_customer_sees_no_recording(self):
        headers = {f"HTTP_{TOKEN_HEADER.upper().replace('-', '_')}": issue_help_token(self.sam)}
        pressed = self.client.post(reverse("help-call-now"), {"side": "ff360"}, format="json", **headers)
        self.assertEqual(pressed.status_code, 201)
        incoming = self.incoming("5155550100")
        self.assertEqual(incoming.data["ticket_id"], pressed.data["ticket_id"])
        self.client.force_login(self.lina)
        self.client.post(reverse("ff360-call-answer", args=[incoming.data["id"]]))
        self.client.post(reverse("ff360-call-end", args=[incoming.data["id"]]))
        Ticket.objects.filter(pk=pressed.data["ticket_id"]).update(created_at=timezone.now() - timedelta(hours=3))
        self.assertEqual(close_due_ff360_calls(), 0)
        agent = self.client.get(reverse("ticket-detail", args=[pressed.data["ticket_id"]]))
        call_rows = [row for row in agent.data["timeline"] if row["kind"] == "call"]
        self.assertTrue(call_rows)
        self.assertIn("summary", call_rows[0])
        customer = self.client.get(
            reverse("help-conversation", args=[pressed.data["ticket_id"]]), **headers,
        )
        customer_calls = [row for row in customer.data["messages"] if row["kind"] == "call"]
        self.assertTrue(customer_calls)
        self.assertNotIn("recording", customer_calls[0])
        self.assertNotIn("summary", customer_calls[0]["body"])

    def test_unknown_calls_can_be_linked_together(self):
        first = self.incoming("6415550173")
        second = self.incoming("6415550173")
        ticket = Ticket.objects.create(
            customer=self.org, person=self.sam, number=1043, subject="Open", owner=None, origin=None,
        )
        self.client.force_login(self.lina)
        linked = self.client.post(
            reverse("unmatched-call-link", args=[first.data["id"]]),
            {"ticket_number": 1043, "call_ids": [second.data["id"]], "remember": True},
            format="json",
        )
        self.assertEqual(linked.status_code, 200)
        self.assertEqual(PhoneCall.objects.filter(ticket=ticket, unmatched=False).count(), 2)
        unmatched = self.client.get(reverse("unmatched-calls"))
        self.assertEqual(unmatched.data["results"], [])
