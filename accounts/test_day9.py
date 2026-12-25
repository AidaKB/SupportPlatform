from datetime import timedelta

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from .help_auth import TOKEN_HEADER, issue_help_token
from .models import CalendarBusy, CustomerOrganization, CustomerPerson, Distributor, Notification, Role, User


@override_settings(PASSWORD_HASHERS=["accounts.tests.TestPasswordHasher"], DEBUG=True)
class Day9Tests(APITestCase):
    def setUp(self):
        self.company = Distributor.objects.create(
            name="Prairie", time_zone="UTC", phone="(515) 555-0142", open_24_7=True,
        )
        self.tom = User.objects.create_user(
            "tom@example.test", "TestPassword2", full_name="Tom Hayes",
            role=Role.DISTRIBUTOR_AGENT, distributor=self.company,
        )
        self.ana = User.objects.create_user(
            "ana@example.test", "TestPassword2", full_name="Ana Ruiz",
            role=Role.DISTRIBUTOR_AGENT, distributor=self.company,
        )
        self.ben = User.objects.create_user(
            "ben@example.test", "TestPassword2", full_name="Ben",
            role=Role.DISTRIBUTOR_AGENT, distributor=self.company,
        )
        self.admin = User.objects.create_user(
            "ann@example.test", "TestPassword2", full_name="Ann",
            role=Role.DISTRIBUTOR_ADMIN, distributor=self.company,
        )
        self.org = CustomerOrganization.objects.create(
            external_id="org-1", name="Keller", distributor=self.company, products=["cms"],
        )
        self.sam = CustomerPerson.objects.create(
            organization=self.org, external_id="sam", name="Sam Keller", email="sam@keller.test",
            phone="5155550100", time_zone="UTC",
        )
        self.dale = CustomerPerson.objects.create(
            organization=self.org, external_id="dale", name="M Dale", email="dale@keller.test",
            phone="5155550101", time_zone="UTC",
        )
        self.sam_headers = {f"HTTP_{TOKEN_HEADER.upper().replace('-', '_')}": issue_help_token(self.sam)}
        self.dale_headers = {f"HTTP_{TOKEN_HEADER.upper().replace('-', '_')}": issue_help_token(self.dale)}

    def connect(self, user, email):
        self.client.force_login(user)
        return self.client.post(
            reverse("calendar-connect"), {"provider": "google", "account_email": email}, format="json",
        )

    def next_slot(self):
        start = timezone.now() + timedelta(hours=3)
        start = start.replace(minute=0 if start.minute < 30 else 30, second=0, microsecond=0)
        if start <= timezone.now() + timedelta(hours=2):
            start += timedelta(minutes=30)
        return start

    def test_connect_booking_and_two_agents_two_slots(self):
        self.assertEqual(self.connect(self.tom, "tom@prairie.test").status_code, 200)
        settings = self.client.get(reverse("meeting-settings"))
        self.assertTrue(settings.data["booking_enabled"])
        self.assertEqual(self.connect(self.ana, "ana@prairie.test").status_code, 200)
        taken = self.connect(self.ben, "tom@prairie.test")
        self.assertEqual(taken.status_code, 400)
        self.assertIn("already connected by Tom Hayes", str(taken.data))
        slot = self.next_slot().isoformat()
        times = self.client.get(reverse("help-meetings"), {"side": "distributor"}, **self.sam_headers)
        self.assertEqual(times.status_code, 200)
        self.assertTrue(times.data["available"])
        first = self.client.post(
            reverse("help-meeting-book"),
            {"side": "distributor", "start": slot, "about": "The drain", "email": "sam@keller.test"},
            format="json", **self.sam_headers,
        )
        self.assertEqual(first.status_code, 201)
        second = self.client.post(
            reverse("help-meeting-book"),
            {"side": "distributor", "start": slot, "about": "The pump", "email": "dale@keller.test"},
            format="json", **self.dale_headers,
        )
        self.assertEqual(second.status_code, 201)
        self.assertNotEqual(first.data["agent"], second.data["agent"])
        third_person = CustomerPerson.objects.create(
            organization=self.org, external_id="lee", name="Lee", email="lee@keller.test", time_zone="UTC",
        )
        headers = {f"HTTP_{TOKEN_HEADER.upper().replace('-', '_')}": issue_help_token(third_person)}
        gone = self.client.post(
            reverse("help-meeting-book"),
            {"side": "distributor", "start": slot, "about": "Again", "email": "lee@keller.test"},
            format="json", **headers,
        )
        self.assertEqual(gone.status_code, 400)
        self.assertIn("That time just went", str(gone.data))

    def test_busy_free_disconnect_and_privacy(self):
        self.connect(self.tom, "tom@prairie.test")
        self.connect(self.ana, "ana@prairie.test")
        slot = self.next_slot()
        self.client.force_login(self.tom)
        busy = self.client.post(
            reverse("calendar-debug-busy"),
            {"starts_at": slot.isoformat(), "ends_at": (slot + timedelta(hours=1)).isoformat(), "busy": True},
            format="json",
        )
        self.assertEqual(busy.status_code, 201)
        booked = self.client.post(
            reverse("help-meeting-book"),
            {"side": "distributor", "start": slot.isoformat(), "about": "Map", "email": "sam@keller.test"},
            format="json", **self.sam_headers,
        )
        self.assertEqual(booked.status_code, 201)
        self.assertEqual(booked.data["agent"], "Ana Ruiz")
        self.client.force_login(self.tom)
        free = self.client.post(
            reverse("calendar-debug-busy"),
            {
                "starts_at": (slot + timedelta(hours=2)).isoformat(),
                "ends_at": (slot + timedelta(hours=3)).isoformat(),
                "busy": False,
            },
            format="json",
        )
        self.assertEqual(free.status_code, 201)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse("meeting-settings")).status_code, 200)
        self.assertEqual(CalendarBusy.objects.filter(user=self.admin).count(), 0)
        self.client.force_login(self.ana)
        dropped = self.client.post(reverse("calendar-disconnect"))
        self.assertEqual(dropped.status_code, 200)
        self.assertFalse(dropped.data["booking_enabled"])
        self.client.force_login(self.ben)
        hidden = self.client.get(reverse("help-meetings"), {"side": "distributor"}, **self.sam_headers)
        self.assertTrue(hidden.data["available"])

    def test_overlap_warning_and_closed_day_keeps_meeting(self):
        self.connect(self.tom, "tom@prairie.test")
        slot = self.next_slot()
        booked = self.client.post(
            reverse("help-meeting-book"),
            {"side": "distributor", "start": slot.isoformat(), "about": "Map", "email": "sam@keller.test"},
            format="json", **self.sam_headers,
        )
        self.assertEqual(booked.status_code, 201)
        self.client.force_login(self.tom)
        busy = self.client.post(
            reverse("calendar-debug-busy"),
            {"starts_at": slot.isoformat(), "ends_at": (slot + timedelta(minutes=30)).isoformat(), "busy": True},
            format="json",
        )
        self.assertEqual(busy.data["warning"], "You have 1 meeting in this time")
        self.client.force_login(self.admin)
        closed = self.client.post(
            reverse("hours-closed-days"),
            {"date": slot.date().isoformat(), "reason": "Holiday"},
            format="json",
        )
        self.assertEqual(closed.status_code, 201)
        self.assertTrue(Notification.objects.filter(user=self.tom, kind="meeting").exists())
        still = self.client.get(reverse("ticket-detail", args=[booked.data["ticket_id"]]))
        self.assertEqual(still.status_code, 200)

    @override_settings(GOOGLE_CLIENT_ID="google-id", GOOGLE_CLIENT_SECRET="google-secret")
    def test_google_connect_without_email_returns_auth_url(self):
        self.client.force_login(self.tom)
        started = self.client.post(reverse("calendar-connect"), {"provider": "google"}, format="json")
        self.assertEqual(started.status_code, 200)
        self.assertEqual(started.data["provider"], "google")
        self.assertIn("accounts.google.com", started.data["auth_url"])

    @override_settings(OUTLOOK_CLIENT_ID="", OUTLOOK_CLIENT_SECRET="")
    def test_outlook_connect_without_keys_is_not_configured(self):
        self.client.force_login(self.ana)
        started = self.client.post(reverse("calendar-connect"), {"provider": "outlook"}, format="json")
        self.assertEqual(started.status_code, 400)
        self.assertIn("Outlook Calendar is not configured.", str(started.data))

    @override_settings(
        OUTLOOK_CLIENT_ID="outlook-id",
        OUTLOOK_CLIENT_SECRET="outlook-secret",
        OUTLOOK_REDIRECT_URI="http://127.0.0.1:8000/api/meetings/calendar/outlook/callback/",
        OUTLOOK_TENANT="common",
    )
    def test_outlook_connect_without_email_returns_auth_url(self):
        self.client.force_login(self.ana)
        started = self.client.post(reverse("calendar-connect"), {"provider": "outlook"}, format="json")
        self.assertEqual(started.status_code, 200)
        self.assertEqual(started.data["provider"], "outlook")
        self.assertIn("login.microsoftonline.com", started.data["auth_url"])

    def test_outlook_debug_connect_works_like_google(self):
        self.client.force_login(self.ana)
        connected = self.client.post(
            reverse("calendar-connect"),
            {"provider": "outlook", "account_email": "ana@prairie.test"},
            format="json",
        )
        self.assertEqual(connected.status_code, 200)
        self.assertEqual(connected.data["calendar"]["provider"], "outlook")
        self.assertTrue(connected.data["booking_enabled"])
        times = self.client.get(reverse("help-meetings"), {"side": "distributor"}, **self.sam_headers)
        self.assertTrue(times.data["available"])
