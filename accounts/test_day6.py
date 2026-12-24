from datetime import timedelta

from django.core import mail
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from .board_services import email_unanswered_tickets, mark_closed_portals
from .help_auth import TOKEN_HEADER, issue_help_token
from .models import CustomerOrganization, CustomerPerson, Distributor, FieldFlow360Hours, Notification, Role, Ticket, User


@override_settings(PASSWORD_HASHERS=["accounts.tests.TestPasswordHasher"])
class Day6Tests(APITestCase):
    def setUp(self):
        self.company = Distributor.objects.create(name="Prairie", time_zone="America/Chicago")
        self.other = Distributor.objects.create(name="Lakeside", time_zone="America/Chicago")
        self.root = User.objects.create_user("root@example.test", "TestPassword2", full_name="Nora", role=Role.FF360_ADMIN)
        self.tom = User.objects.create_user(
            "tom@example.test", "TestPassword2", full_name="Tom Hayes",
            role=Role.DISTRIBUTOR_AGENT, distributor=self.company, presence=User.Presence.AVAILABLE,
        )
        self.lina = User.objects.create_user(
            "lina@example.test", "TestPassword2", full_name="Lina Haddad",
            role=Role.FF360_AGENT, presence=User.Presence.AVAILABLE,
        )
        self.away = User.objects.create_user(
            "away@example.test", "TestPassword2", full_name="Away Agent",
            role=Role.FF360_AGENT, presence=User.Presence.AWAY,
        )
        FieldFlow360Hours.load()
        self.org = CustomerOrganization.objects.create(
            external_id="org-1", name="Keller", distributor=self.company, products=["cms"],
        )
        self.sam = CustomerPerson.objects.create(
            organization=self.org, external_id="sam", name="Sam Keller",
            email="sam@keller.test", phone="5155550100",
        )
        self.token = issue_help_token(self.sam)

    def help(self):
        return {f"HTTP_{TOKEN_HEADER.upper().replace('-', '_')}": self.token}

    def start(self):
        response = self.client.post(
            reverse("help-conversations"),
            {"side": "distributor", "body": "Need help with a drain"},
            format="json", **self.help(),
        )
        self.assertEqual(response.status_code, 201)
        return Ticket.objects.get(pk=response.data["id"])

    def login(self, user):
        self.client.force_login(user)

    def test_board_card_search_and_csv(self):
        ticket = self.start()
        self.login(self.tom)
        board = self.client.get(reverse("board"))
        self.assertEqual(board.status_code, 200)
        self.assertEqual(board.data["columns"]["new"][0]["number"], ticket.number)
        found = self.client.get(reverse("board-list"), {"q": "5155550100"})
        self.assertEqual(found.data["results"][0]["id"], ticket.pk)
        self.assertEqual(self.client.get(reverse("board-export")).status_code, 403)
        self.login(self.root)
        ff_board = self.client.get(reverse("board"))
        self.assertNotIn("new", ff_board.data["columns"])
        admin = User.objects.create_user(
            "ann@example.test", "TestPassword2", full_name="Ann",
            role=Role.DISTRIBUTOR_ADMIN, distributor=self.company,
        )
        self.login(admin)
        export = self.client.get(reverse("board-export"))
        self.assertEqual(export.status_code, 200)
        self.assertIn(str(ticket.number), export.content.decode())

    def test_transfer_rules_and_read_only(self):
        ticket = self.start()
        self.login(self.tom)
        self.client.post(reverse("ticket-message", args=[ticket.pk]), {"body": "Looking now"}, format="json")
        empty = self.client.post(reverse("ticket-transfer", args=[ticket.pk]), {"reason": "other", "note": ""}, format="json")
        self.assertEqual(empty.status_code, 400)
        self.assertIn("Say what you tried", str(empty.data))
        moved = self.client.post(
            reverse("ticket-transfer", args=[ticket.pk]),
            {"reason": "software problem", "note": "Tried the map"},
            format="json",
        )
        self.assertEqual(moved.status_code, 200)
        ticket.refresh_from_db()
        self.assertIsNone(ticket.owner_id)
        again = self.client.post(
            reverse("ticket-transfer", args=[ticket.pk]),
            {"reason": "other", "note": "Again"},
            format="json",
        )
        self.assertEqual(again.status_code, 400)
        late = self.client.post(reverse("ticket-message", args=[ticket.pk]), {"body": "Too late"}, format="json")
        self.assertEqual(late.status_code, 403)
        detail = self.client.get(reverse("ticket-detail", args=[ticket.pk]))
        self.assertTrue(detail.data["read_only"])
        self.assertTrue(any(row["body"] == "Tried the map" for row in detail.data["timeline"]))
        board = self.client.get(reverse("board"))
        self.assertEqual(board.data["columns"]["with_ff360"][0]["id"], ticket.pk)
        self.assertEqual(board.data["counts"]["open_now"], 0)
        self.assertEqual(board.data["counts"]["with_ff360"], 1)
        self.login(self.lina)
        ff_board = self.client.get(reverse("board"))
        self.assertEqual(ff_board.data["columns"]["transferred"][0]["id"], ticket.pk)
        reply = self.client.post(reverse("ticket-message", args=[ticket.pk]), {"body": "We can help"}, format="json")
        self.assertEqual(reply.status_code, 201)
        ticket.refresh_from_db()
        self.assertEqual(ticket.assignee_id, self.lina.pk)
        solved = self.client.patch(reverse("ticket-detail", args=[ticket.pk]), {"status": "solved"}, format="json")
        self.assertEqual(solved.status_code, 200)
        self.login(self.tom)
        board = self.client.get(reverse("board"))
        card = board.data["columns"]["solved_today"][0]
        self.assertTrue(card["solved_by_ff360"])
        self.assertIn("Solved by FieldFlow360", card["solved_label"])
        notice = Notification.objects.filter(user=self.tom, kind="solved_by_ff360")
        self.assertEqual(notice.count(), 1)

    @override_settings(DEBUG=True)
    def test_customer_transfer_email_and_red_card(self):
        ticket = self.start()
        Ticket.objects.filter(pk=ticket.pk).update(created_at=timezone.now() - timedelta(minutes=11))
        self.login(self.tom)
        board = self.client.get(reverse("board"))
        self.assertTrue(board.data["columns"]["new"][0]["red"])
        offered = self.client.post(reverse("help-ff360", args=[ticket.pk]), {}, format="json", **self.help())
        self.assertEqual(offered.status_code, 200)
        self.assertEqual(offered.data["header"], "FieldFlow360 team")
        self.assertTrue(any("handed this to the FieldFlow360 team" in row["body"] for row in offered.data["messages"]))
        ticket.refresh_from_db()
        self.login(self.root)
        mailed = self.client.post(
            reverse("ticket-debug-email"),
            {"token": ticket.email_token, "body": "Still broken"},
            format="json",
        )
        self.assertEqual(mailed.status_code, 200)
        self.login(self.tom)
        detail = self.client.get(reverse("ticket-detail", args=[ticket.pk]))
        self.assertTrue(any(row["body"] == "Still broken" for row in detail.data["timeline"]))

    def test_presence_alerts_and_offline(self):
        self.login(self.lina)
        self.assertEqual(self.client.post(reverse("presence"), {"presence": "available"}, format="json").status_code, 200)
        direct = self.client.post(
            reverse("help-conversations"),
            {"side": "ff360", "body": "Need FieldFlow360"},
            format="json", **self.help(),
        )
        self.assertEqual(direct.status_code, 201)
        self.assertTrue(Notification.objects.filter(user=self.lina, ticket_id=direct.data["id"], kind="new_ticket").exists())
        self.assertFalse(Notification.objects.filter(user=self.away, ticket_id=direct.data["id"], kind="new_ticket").exists())
        ticket = self.start()
        self.login(self.tom)
        self.client.post(reverse("ticket-message", args=[ticket.pk]), {"body": "Looking now"}, format="json")
        self.client.post(reverse("ticket-transfer", args=[ticket.pk]), {"reason": "other", "note": "Tried"}, format="json")
        self.assertTrue(Notification.objects.filter(user=self.tom, kind="moved").exists())
        self.assertFalse(Notification.objects.filter(user=self.away, kind="transferred").exists())
        User.objects.filter(pk=self.lina.pk).update(
            presence=User.Presence.AVAILABLE, portal_seen_at=timezone.now() - timedelta(minutes=16),
        )
        mark_closed_portals()
        self.lina.refresh_from_db()
        self.assertEqual(self.lina.presence, User.Presence.OFFLINE)
        self.login(self.root)
        board = self.client.get(reverse("board"))
        self.assertIn("nobody is Available", board.data["warning"])

    @override_settings(DEBUG=True)
    def test_ten_minute_email_goes_to_every_agent(self):
        ticket = self.start()
        Ticket.objects.filter(pk=ticket.pk).update(created_at=timezone.now() - timedelta(minutes=11))
        mail.outbox.clear()
        self.assertEqual(email_unanswered_tickets(), 1)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn(self.tom.email, mail.outbox[0].to)
        self.assertEqual(email_unanswered_tickets(), 0)
