from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.test import override_settings
from django.urls import reverse
from rest_framework.test import APITestCase

from .models import CustomerOrganization, Distributor, FieldFlow360Hours, Role, Ticket, User, standard_hours


@override_settings(PASSWORD_HASHERS=["accounts.tests.TestPasswordHasher"])
class Day3Tests(APITestCase):
    def setUp(self):
        self.company = Distributor.objects.create(name="Prairie", time_zone="America/Chicago")
        self.other = Distributor.objects.create(name="Other", time_zone="America/Chicago")
        self.root = self.user("root", Role.FF360_ADMIN)
        self.admin = self.user("owner", Role.DISTRIBUTOR_ADMIN, self.company)
        self.agent = self.user("agent", Role.DISTRIBUTOR_AGENT, self.company)
        self.ff_agent = self.user("staff", Role.FF360_AGENT)
        FieldFlow360Hours.load()

    def user(self, name, role, distributor=None):
        return User.objects.create_user(
            name + "@example.test", "TestPassword2", full_name=name, role=role, distributor=distributor,
        )

    def week(self, **days):
        hours = standard_hours()
        hours.update(days)
        return hours

    def test_distributor_admin_saves_hours_and_agent_cannot_change(self):
        self.client.force_login(self.admin)
        payload = {"opening_hours": self.week(mon=[["07:00", "12:00"], ["13:00", "17:00"]]),
                   "time_zone": "America/Chicago", "open_24_7": False}
        saved = self.client.patch(reverse("hours"), payload, format="json")
        self.assertEqual(saved.status_code, 200, saved.data)
        self.assertEqual(saved.data["opening_hours"]["mon"], [["07:00", "12:00"], ["13:00", "17:00"]])
        self.client.force_login(self.agent)
        self.assertEqual(self.client.get(reverse("hours")).status_code, 200)
        self.assertEqual(self.client.patch(reverse("hours"), payload, format="json").status_code, 403)
        self.client.force_login(self.ff_agent)
        self.assertEqual(self.client.get(reverse("hours")).status_code, 200)
        self.assertEqual(self.client.get(reverse("distributor-hours", args=[self.company.pk])).status_code, 403)

    def test_overlap_and_end_before_start_are_refused(self):
        self.client.force_login(self.admin)
        overlap = self.client.patch(reverse("hours"), {
            "opening_hours": self.week(mon=[["07:00", "12:00"], ["11:00", "17:00"]]),
        }, format="json")
        self.assertEqual(overlap.status_code, 400)
        self.assertIn("These times overlap.", str(overlap.data))
        backwards = self.client.patch(reverse("hours"), {
            "opening_hours": self.week(mon=[["17:00", "07:00"]]),
        }, format="json")
        self.assertEqual(backwards.status_code, 400)
        self.assertIn("The end must be after the start.", str(backwards.data))

    def test_lunch_gap_midnight_closed_day_and_customer_zone(self):
        self.client.force_login(self.admin)
        self.company.opening_hours = self.week(mon=[["07:00", "12:00"], ["13:00", "17:00"]])
        self.company.save(update_fields=["opening_hours"])
        monday_lunch = datetime(2026, 12, 21, 12, 30, tzinfo=ZoneInfo("America/Chicago"))
        with patch("accounts.hours_services.current_time", return_value=monday_lunch):
            lunch = self.client.get(reverse("hours")).data["status"]
        self.assertEqual(lunch["label"], "Closed · opens today 13:00")
        monday_open = datetime(2026, 12, 21, 13, 0, tzinfo=ZoneInfo("America/Chicago"))
        with patch("accounts.hours_services.current_time", return_value=monday_open):
            self.assertEqual(self.client.get(reverse("hours")).data["status"]["label"], "Open now")
        saturday = datetime(2026, 12, 19, 10, 0, tzinfo=ZoneInfo("America/Chicago"))
        with patch("accounts.hours_services.current_time", return_value=saturday):
            self.assertEqual(self.client.get(reverse("hours")).data["status"]["label"], "Closed · opens Mon 7:00")
        self.company.opening_hours = self.week(mon=[["18:00", "24:00"]], tue=[["00:00", "02:00"]])
        self.company.save(update_fields=["opening_hours"])
        overnight = datetime(2026, 12, 22, 1, 0, tzinfo=ZoneInfo("America/Chicago"))
        with patch("accounts.hours_services.current_time", return_value=overnight):
            self.assertTrue(self.client.get(reverse("hours")).data["status"]["is_open"])
        self.company.open_24_7 = True
        self.company.save(update_fields=["open_24_7"])
        self.client.post(reverse("hours-closed-days"), {"date": "2026-12-25", "reason": "Christmas"}, format="json")
        christmas = datetime(2026, 12, 25, 10, 0, tzinfo=ZoneInfo("America/Chicago"))
        with patch("accounts.hours_services.current_time", return_value=christmas):
            self.assertFalse(self.client.get(reverse("hours")).data["status"]["is_open"])
        self.company.open_24_7 = False
        self.company.opening_hours = standard_hours()
        self.company.save(update_fields=["open_24_7", "opening_hours"])
        evening = datetime(2026, 12, 21, 18, 0, tzinfo=ZoneInfo("America/Chicago"))
        with patch("accounts.hours_services.current_time", return_value=evening):
            converted = self.client.get(reverse("hours"), {"customer_time_zone": "Asia/Tehran"}).data["status"]
        self.assertFalse(converted["is_open"])
        self.assertEqual(converted["label"], "Closed · opens today 16:30")

    def test_copy_and_restore_hours_after_24_7(self):
        self.client.force_login(self.admin)
        self.client.patch(reverse("hours"), {
            "opening_hours": self.week(mon=[["08:00", "12:00"]]),
        }, format="json")
        copied = self.client.post(reverse("hours-copy"), {"from_day": "mon", "to_days": ["tue", "wed"]}, format="json")
        self.assertEqual(copied.data["opening_hours"]["tue"], [["08:00", "12:00"]])
        self.client.patch(reverse("hours"), {"open_24_7": True}, format="json")
        restored = self.client.patch(reverse("hours"), {"open_24_7": False}, format="json")
        self.assertEqual(restored.data["opening_hours"]["mon"], [["08:00", "12:00"]])
        self.assertFalse(restored.data["open_24_7"])

    def test_ff360_defaults_to_24_7_and_admin_can_change(self):
        self.client.force_login(self.ff_agent)
        current = self.client.get(reverse("ff360-hours"))
        self.assertEqual(current.status_code, 200)
        self.assertTrue(current.data["open_24_7"])
        self.assertEqual(current.data["status"]["label"], "Open 24/7")
        self.assertEqual(self.client.patch(reverse("ff360-hours"), {"open_24_7": False}, format="json").status_code, 403)
        self.client.force_login(self.root)
        changed = self.client.patch(reverse("ff360-hours"), {
            "open_24_7": False, "time_zone": "America/Chicago", "opening_hours": standard_hours(),
        }, format="json")
        self.assertEqual(changed.status_code, 200, changed.data)
        self.assertFalse(changed.data["open_24_7"])

    def test_dst_keeps_local_opening_time(self):
        self.company.opening_hours = standard_hours()
        self.company.save(update_fields=["opening_hours"])
        self.client.force_login(self.admin)
        before = datetime(2026, 3, 6, 7, 0, tzinfo=ZoneInfo("America/Chicago"))
        after = datetime(2026, 3, 9, 7, 0, tzinfo=ZoneInfo("America/Chicago"))
        with patch("accounts.hours_services.current_time", return_value=before):
            self.assertTrue(self.client.get(reverse("hours")).data["status"]["is_open"])
        with patch("accounts.hours_services.current_time", return_value=after):
            self.assertTrue(self.client.get(reverse("hours")).data["status"]["is_open"])

    def seed(self, external_id, name, owner="Sam Keller", products=None):
        return CustomerOrganization.objects.create(
            external_id=external_id, name=name, owner_name=owner, products=products or ["cms"],
        )

    def test_customer_assignment_search_and_permissions(self):
        keller = self.seed("org-1", "Keller Farms Drainage")
        other = self.seed("org-2", "Other Farm", owner="Pat", products=["tile_design"])
        self.client.force_login(self.root)
        listed = self.client.get(reverse("customers"), {"search": "Keller", "no_distributor": True})
        self.assertEqual(listed.data["count"], 1)
        assigned = self.client.patch(reverse("customer-details", args=[keller.pk]),
                                     {"distributor_id": self.company.pk}, format="json")
        self.assertEqual(assigned.data["distributor_name"], "Prairie")
        bulk = self.client.post(reverse("customers-assign"), {
            "customer_ids": [keller.pk, other.pk], "distributor_id": self.company.pk,
        }, format="json")
        self.assertEqual(len(bulk.data), 2)
        ticket = Ticket.objects.create(customer=keller, origin=self.company, owner=self.company)
        self.client.force_login(self.admin)
        own = self.client.get(reverse("customers"))
        self.assertEqual(own.data["count"], 2)
        self.assertEqual(self.client.patch(reverse("customer-details", args=[keller.pk]),
                                          {"distributor_id": None}, format="json").status_code, 403)
        self.client.force_login(self.ff_agent)
        self.assertEqual(self.client.get(reverse("customers")).data["count"], 2)
        self.assertEqual(self.client.patch(reverse("customer-details", args=[keller.pk]),
                                          {"distributor_id": self.other.pk}, format="json").status_code, 403)
        self.client.force_login(self.root)
        moved = self.client.patch(reverse("customer-details", args=[keller.pk]),
                                  {"distributor_id": self.other.pk}, format="json")
        ticket.refresh_from_db()
        self.assertEqual(moved.data["distributor_id"], self.other.pk)
        self.assertEqual(ticket.owner_id, self.company.pk)
        self.assertEqual(ticket.origin_id, self.company.pk)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse("customers")).data["count"], 1)
        self.assertEqual(self.client.get(reverse("customer-details", args=[keller.pk])).status_code, 404)
