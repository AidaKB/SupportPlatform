from datetime import timedelta

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from .help_auth import TOKEN_HEADER, issue_help_token
from .models import (
    CalendarAccount, CustomerOrganization, CustomerPerson, Distributor, FieldFlow360Hours, Role, Ticket, User,
)


@override_settings(PASSWORD_HASHERS=["accounts.tests.TestPasswordHasher"])
class Day4Tests(APITestCase):
    def setUp(self):
        self.company = Distributor.objects.create(
            name="Prairie", time_zone="America/Chicago", phone="(515) 555-0142",
        )
        self.other = Distributor.objects.create(name="Other", time_zone="America/Chicago")
        self.root = User.objects.create_user(
            "root@example.test", "TestPassword2", full_name="root", role=Role.FF360_ADMIN,
        )
        FieldFlow360Hours.load()
        self.org = CustomerOrganization.objects.create(
            external_id="org-1", name="Keller Farms Drainage", distributor=self.company, products=["cms"],
        )
        self.sam = CustomerPerson.objects.create(
            organization=self.org, external_id="sam", name="Sam Keller",
            email="sam@keller.test", phone="5155550100", role="Owner",
        )
        self.pat = CustomerPerson.objects.create(
            organization=self.org, external_id="pat", name="Pat Keller",
            email="pat@keller.test", role="Member",
        )
        self.sam_token = self.token_for(self.sam)
        self.pat_token = self.token_for(self.pat)

    def token_for(self, person):
        return issue_help_token(person)

    def help(self, token, method, name, data=None, args=None, **params):
        headers = {f"HTTP_{TOKEN_HEADER.upper().replace('-', '_')}": token}
        url = reverse(name, args=args or [])
        call = getattr(self.client, method)
        if method in ("patch", "post", "delete"):
            return call(url, data or {}, format="json", QUERY_STRING=self.query(params), **headers)
        return call(url, params, **headers)

    def query(self, params):
        return "&".join(f"{key}={value}" for key, value in params.items())

    def ticket(self, person, **fields):
        values = dict(
            customer=person.organization, person=person, origin=self.company, owner=self.company,
            number=Ticket.objects.count() + 1001, subject="Need help", status=Ticket.Status.NEW,
        )
        values.update(fields)
        return Ticket.objects.create(**values)

    def test_bootstrap_cards_continue_and_colleague_isolation(self):
        older = self.ticket(self.sam, subject="Old", last_activity_at=timezone.now() - timedelta(hours=2))
        newer = self.ticket(self.sam, subject="New drain", last_reply="On it", customer_unread=True)
        self.ticket(self.pat, subject="Pat only")
        data = self.help(self.sam_token, "get", "help").data
        self.assertEqual(data["person"]["name"], "Sam Keller")
        self.assertEqual(data["person"]["organization"], "Keller Farms Drainage")
        self.assertFalse(data["skip_who"])
        self.assertTrue(data["ask_who"])
        self.assertEqual(len(data["cards"]), 2)
        self.assertEqual(data["continue"]["id"], newer.pk)
        self.assertEqual(data["continue"]["subject"], "New drain")
        self.assertTrue(data["has_unread"])
        self.assertEqual(data["past_conversations"], 2)
        self.assertEqual(data["fallback"]["timeout_seconds"], 8)
        again = self.help(self.sam_token, "get", "help").data
        self.assertEqual(again["continue"]["id"], newer.pk)
        colleague = self.help(self.pat_token, "get", "help-conversations")
        self.assertEqual(colleague.data["count"], 1)
        self.assertEqual(colleague.data["results"][0]["about"], "Pat only")
        hidden = self.help(self.pat_token, "get", "help-conversation", args=[newer.pk])
        self.assertEqual(hidden.status_code, 404)
        self.assertEqual(older.person_id, self.sam.pk)

    def test_no_distributor_and_inactive_distributor_open_ff360(self):
        self.org.distributor = None
        self.org.save(update_fields=["distributor"])
        data = self.help(self.sam_token, "get", "help").data
        self.assertTrue(data["skip_who"])
        self.assertFalse(data["show_default_tick"])
        self.assertEqual(data["open_side"], "ff360")
        self.assertEqual(data["how"]["side"], "ff360")
        self.org.distributor = self.company
        self.org.default_side = "distributor"
        self.org.save(update_fields=["distributor", "default_side"])
        self.company.is_active = False
        self.company.save(update_fields=["is_active"])
        closed = self.help(self.sam_token, "get", "help").data
        self.assertTrue(closed["skip_who"])
        self.assertEqual(closed["open_side"], "ff360")
        self.assertFalse(closed["default"]["available"])

    def test_closed_distributor_is_listed_after_open_ff360(self):
        self.company.open_24_7 = False
        self.company.opening_hours = {day: [] for day in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")}
        self.company.save(update_fields=["open_24_7", "opening_hours"])
        data = self.help(self.sam_token, "get", "help").data
        self.assertEqual(data["cards"][0]["side"], "ff360")
        self.assertTrue(data["cards"][0]["highlighted"])
        self.assertEqual(data["cards"][1]["side"], "distributor")
        self.assertTrue(data["cards"][1]["greyed"])
        how = self.help(self.sam_token, "get", "help-how", side="distributor").data
        self.assertTrue(how["options"]["chat"]["available"])
        self.assertTrue(how["options"]["call_now"]["greyed"])
        self.assertTrue(how["options"]["call_me_back"]["available"])
        self.assertIsNotNone(how["other_side_open"])

    def test_phone_and_booking_hide_options(self):
        self.company.phone = ""
        self.company.save(update_fields=["phone"])
        how = self.help(self.sam_token, "get", "help-how", side="distributor").data
        self.assertFalse(how["options"]["call_now"]["available"])
        self.assertFalse(how["options"]["call_me_back"]["available"])
        self.assertFalse(how["options"]["book_meeting"]["available"])
        tom = User.objects.create_user(
            "tom@example.test", "TestPassword2", full_name="Tom",
            role=Role.DISTRIBUTOR_AGENT, distributor=self.company,
            booking_enabled=True, calendar_provider="google",
        )
        CalendarAccount.objects.create(
            user=tom, provider="google", account_email="tom@prairie.test", connected=True,
        )
        booked = self.help(self.sam_token, "get", "help-how", side="distributor").data
        self.assertTrue(booked["options"]["book_meeting"]["available"])

    def test_default_tick_temporary_choice_and_remove(self):
        saved = self.help(self.sam_token, "patch", "help-default", {
            "side": "distributor", "save_for_organization": True,
        })
        self.assertEqual(saved.status_code, 200, saved.data)
        self.assertEqual(saved.data["default"]["side"], "distributor")
        self.assertEqual(saved.data["default"]["set_by"], "Sam Keller")
        opened = self.help(self.pat_token, "get", "help").data
        self.assertFalse(opened["ask_who"])
        self.assertEqual(opened["open_side"], "distributor")
        temporary = self.help(self.pat_token, "patch", "help-default", {
            "side": "ff360", "save_for_organization": False,
        })
        self.assertFalse(temporary.data["saved"])
        self.org.refresh_from_db()
        self.assertEqual(self.org.default_side, "distributor")
        self.help(self.pat_token, "patch", "help-default", {
            "side": "ff360", "save_for_organization": True,
        })
        self.org.refresh_from_db()
        self.assertEqual(self.org.default_side, "ff360")
        self.assertEqual(self.org.default_set_by_name, "Pat Keller")
        removed = self.help(self.sam_token, "delete", "help-default")
        self.assertTrue(removed.data["ask_who"])
        self.org.refresh_from_db()
        self.assertEqual(self.org.default_side, "")

    def test_default_follows_new_distributor(self):
        self.org.default_side = "distributor"
        self.org.default_set_by_name = "Sam Keller"
        self.org.save(update_fields=["default_side", "default_set_by_name"])
        self.org.distributor = self.other
        self.org.save(update_fields=["distributor"])
        data = self.help(self.sam_token, "get", "help").data
        self.assertEqual(data["open_side"], "distributor")
        self.assertEqual(data["default"]["name"], "Other")
        self.assertEqual(data["how"]["name"], "Other")

    def test_history_transfer_and_read_only_after_seven_days(self):
        moved = self.ticket(self.sam, owner=None, status=Ticket.Status.OPEN, subject="Moved")
        old = self.ticket(
            self.sam, status=Ticket.Status.SOLVED, subject="Old solved",
            solved_at=timezone.now() - timedelta(days=8),
        )
        listed = self.help(self.sam_token, "get", "help-conversations").data
        self.assertEqual(listed["count"], 2)
        with_names = {row["id"]: row["with"] for row in listed["results"]}
        self.assertEqual(with_names[moved.pk], "FieldFlow360 team")
        detail = self.help(self.sam_token, "get", "help-conversation", args=[old.pk]).data
        self.assertTrue(detail["read_only"])
        self.assertEqual(detail["calls"], [])
        self.assertEqual(detail["meetings"], [])

    def test_help_token_required_and_fallback_is_public(self):
        self.assertEqual(self.client.get(reverse("help")).status_code, 403)
        fallback = self.client.get(reverse("help-fallback"))
        self.assertEqual(fallback.status_code, 200)
        self.assertIn("(800) 555-0360", fallback.data["message"])
        self.client.force_login(self.root)
        self.assertEqual(self.client.get(reverse("help")).status_code, 403)

    @override_settings(DEBUG=True)
    def test_debug_session_is_only_for_ff360_admin(self):
        self.client.force_login(self.root)
        created = self.client.post(reverse("help-debug-session"), {
            "person_external_id": "sam",
        }, format="json")
        self.assertEqual(created.status_code, 200, created.data)
        self.assertTrue(created.data["help_token"])
