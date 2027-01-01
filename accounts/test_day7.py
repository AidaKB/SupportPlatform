from datetime import timedelta

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from .call_services import close_due_ff360_calls
from .help_auth import TOKEN_HEADER, issue_help_token
from .models import CustomerOrganization, CustomerPerson, Distributor, FieldFlow360Hours, Role, Ticket, User


@override_settings(PASSWORD_HASHERS=["accounts.tests.TestPasswordHasher"])
class Day7Tests(APITestCase):
    def setUp(self):
        self.company = Distributor.objects.create(
            name="Prairie", time_zone="America/Chicago", phone="(515) 555-0142", phone_note="ask for support",
        )
        self.tom = User.objects.create_user(
            "tom@example.test", "TestPassword2", full_name="Tom Hayes",
            role=Role.DISTRIBUTOR_AGENT, distributor=self.company,
        )
        self.admin = User.objects.create_user(
            "ann@example.test", "TestPassword2", full_name="Ann",
            role=Role.DISTRIBUTOR_ADMIN, distributor=self.company,
        )
        self.root = User.objects.create_user("root@example.test", "TestPassword2", full_name="Nora", role=Role.FF360_ADMIN)
        self.lina = User.objects.create_user("lina@example.test", "TestPassword2", full_name="Lina", role=Role.FF360_AGENT)
        FieldFlow360Hours.load()
        self.org = CustomerOrganization.objects.create(
            external_id="org-1", name="Keller", distributor=self.company, products=["cms"],
        )
        self.sam = CustomerPerson.objects.create(
            organization=self.org, external_id="sam", name="Sam Keller", email="sam@keller.test", phone="5155550100",
        )
        self.headers = {f"HTTP_{TOKEN_HEADER.upper().replace('-', '_')}": issue_help_token(self.sam)}

    @override_settings(DEBUG=True)
    def test_phone_settings_and_hidden_options(self):
        self.client.force_login(self.tom)
        self.assertEqual(self.client.patch(
            reverse("distributor-phone", args=[self.company.pk]), {"phone": "1"}, format="json",
        ).status_code, 403)
        self.client.force_login(self.admin)
        bad = self.client.patch(reverse("distributor-phone", args=[self.company.pk]), {"phone": "1"}, format="json")
        self.assertEqual(bad.status_code, 400)
        self.assertIn("area code", str(bad.data))
        saved = self.client.patch(
            reverse("distributor-phone", args=[self.company.pk]),
            {"phone": "(515) 555-0199", "phone_note": "ask for support"},
            format="json",
        )
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.data["preview"]["phone"], "(515) 555-0199")
        self.client.force_login(self.lina)
        self.assertEqual(self.client.post(reverse("ff360-phone-connect")).status_code, 403)
        self.client.force_login(self.root)
        phone = self.client.patch(reverse("ff360-phone"), {"phone": "(800) 555-0360"}, format="json")
        self.assertEqual(phone.status_code, 200)
        connected = self.client.post(reverse("ff360-phone-connect"))
        self.assertTrue(connected.data["connected"])
        self.company.phone = ""
        self.company.save(update_fields=["phone"])
        hidden = self.client.get(reverse("help-how"), {"side": "distributor"}, **self.headers)
        self.assertFalse(hidden.data["options"]["call_now"]["available"])
        self.assertFalse(hidden.data["options"]["call_me_back"]["available"])

    def test_call_now_callback_and_log(self):
        self.company.phone = "(515) 555-0142"
        self.company.save(update_fields=["phone"])
        first = self.client.post(reverse("help-call-now"), {"side": "distributor"}, format="json", **self.headers)
        self.assertEqual(first.status_code, 201)
        self.assertIn("reference", first.data["lines"][0])
        second = self.client.post(reverse("help-call-now"), {"side": "distributor"}, format="json", **self.headers)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.data["ticket_id"], first.data["ticket_id"])
        ticket = Ticket.objects.get(pk=first.data["ticket_id"])
        Ticket.objects.filter(pk=ticket.pk).update(created_at=timezone.now() - timedelta(minutes=31))
        self.client.force_login(self.tom)
        board = self.client.get(reverse("board"))
        self.assertTrue(board.data["columns"]["new"][0]["red"])
        self.assertIn("call", board.data["columns"]["new"][0]["channels"])
        empty = self.client.post(reverse("calls"), {
            "person_id": self.sam.pk, "ticket_id": ticket.pk, "direction": "the customer called us",
            "talked": True, "notes": "", "result": "resolved",
        }, format="json")
        self.assertEqual(empty.status_code, 400)
        self.assertIn("Write a note", str(empty.data))
        saved = self.client.post(reverse("calls"), {
            "person_id": self.sam.pk, "ticket_id": ticket.pk, "direction": "the customer called us",
            "talked": True, "notes": "Reset the pump", "result": "resolved", "length_minutes": 8,
        }, format="json")
        self.assertEqual(saved.status_code, 201)
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, Ticket.Status.SOLVED)
        customer = self.client.get(reverse("help-conversation", args=[ticket.pk]), **self.headers)
        self.assertFalse(any("Reset the pump" in row["body"] for row in customer.data["messages"]))
        edited = self.client.patch(reverse("call-detail", args=[saved.data["id"]]), {"notes": "Reset the pump twice"}, format="json")
        self.assertTrue(edited.data["edited"])
        self.assertIn("edited", edited.data["line"])

    def test_callback_late_ff360_closes_and_moved_ticket_refuses_log(self):
        back = self.client.post(reverse("help-call-back"), {
            "side": "distributor", "phone": "(515) 555-0100", "when": "asap", "about": "The drain",
        }, format="json", **self.headers)
        self.assertEqual(back.status_code, 201)
        self.assertIn("Prairie will call you", back.data["message"])
        ticket = Ticket.objects.get(pk=back.data["ticket_id"])
        Ticket.objects.filter(pk=ticket.pk).update(call_due_at=timezone.now() - timedelta(minutes=31))
        self.client.force_login(self.tom)
        card = self.client.get(reverse("board")).data["columns"]["new"][0]
        self.assertTrue(card["red"])
        ticket.owner = None
        ticket.transferred_at = timezone.now()
        ticket.save(update_fields=["owner", "transferred_at"])
        refused = self.client.post(reverse("calls"), {
            "person_id": self.sam.pk, "ticket_id": ticket.pk, "direction": "we called the customer",
            "talked": False, "result": "not_resolved",
        }, format="json")
        self.assertEqual(refused.status_code, 400)
        ff = self.client.post(reverse("help-call-now"), {"side": "ff360"}, format="json", **self.headers)
        self.assertEqual(ff.status_code, 201)
        self.assertIn("Say #", ff.data["lines"][0])
        prairie = Ticket.objects.create(
            origin=self.company, owner=self.company, person=self.sam, customer=self.org,
            channel="call", number=2001, status=Ticket.Status.NEW, created_at=timezone.now() - timedelta(hours=3),
        )
        ff_ticket = Ticket.objects.get(pk=ff.data["ticket_id"])
        Ticket.objects.filter(pk=ff_ticket.pk).update(created_at=timezone.now() - timedelta(hours=3))
        self.assertEqual(close_due_ff360_calls(), 1)
        ff_ticket.refresh_from_db()
        prairie.refresh_from_db()
        self.assertEqual(ff_ticket.status, Ticket.Status.CLOSED)
        self.assertEqual(prairie.status, Ticket.Status.NEW)
