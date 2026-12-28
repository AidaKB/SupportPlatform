import tempfile
from datetime import timedelta
from unittest.mock import patch

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.test import APITestCase

from .help_auth import TOKEN_HEADER, issue_help_token
from .models import (
    CalendarAccount, CallLog, CustomerOrganization, CustomerPerson, Distributor, FieldFlow360Hours,
    Meeting, MeetingPerson, MeetingRecording, Notification, PhoneCall, RememberedNumber, Role,
    Ticket, TicketEntry, TicketFile, User,
)
from .phone_services import attach_entry, fill_due_summaries
from .retention_services import RECORDING_DELETED, recording_cutoff


@override_settings(PASSWORD_HASHERS=["accounts.tests.TestPasswordHasher"], DEBUG=True)
class Day12Base(APITestCase):
    def setUp(self):
        self.company = Distributor.objects.create(
            name="Prairie", time_zone="UTC", open_24_7=True, phone="(515) 555-0142",
        )
        self.other = Distributor.objects.create(name="Valley", time_zone="UTC", open_24_7=True)
        self.tom = self.user("tom", "Tom Hayes", Role.DISTRIBUTOR_AGENT, self.company)
        self.boss = self.user("boss", "Pat Boss", Role.DISTRIBUTOR_ADMIN, self.company)
        self.vic = self.user("vic", "Vic Valley", Role.DISTRIBUTOR_AGENT, self.other)
        self.lina = self.user("lina", "Lina Haddad", Role.FF360_AGENT)
        self.root = self.user("root", "Nora Admin", Role.FF360_ADMIN)
        hours = FieldFlow360Hours.load()
        hours.open_24_7 = True
        hours.phone = "(800) 555-0360"
        hours.phone_connected = True
        hours.save()
        self.org = CustomerOrganization.objects.create(
            external_id="org-1", name="Keller Farms", distributor=self.company, products=["cms"],
        )
        self.sam = self.person("sam", "Sam Keller", "5155550100")
        self.jo = self.person("jo", "Jo Keller", "5155550101")
        self.sam_headers = {f"HTTP_{TOKEN_HEADER.upper().replace('-', '_')}": issue_help_token(self.sam)}
        self.number = 5000

    def user(self, key, name, role, company=None):
        return User.objects.create_user(
            f"{key}@example.test", "TestPassword2", full_name=name, role=role,
            distributor=company, presence=User.Presence.AVAILABLE,
        )

    def person(self, key, name, phone):
        return CustomerPerson.objects.create(
            organization=self.org, external_id=key, name=name, email=f"{key}@keller.test",
            phone=phone, time_zone="UTC",
        )

    def ticket(self, person=None, origin=None, owner=None, **fields):
        self.number += 1
        fields.setdefault("status", Ticket.Status.OPEN)
        return Ticket.objects.create(
            customer=self.org, person=person or self.sam, origin=origin, owner=owner,
            number=self.number, subject=f"Ticket {self.number}", **fields,
        )

    def history(self, actor):
        self.client.force_login(actor)
        return self.client.get(reverse("customer-history", args=[self.org.pk]))

    def meeting(self, ticket, agent, **fields):
        now = timezone.now()
        fields.setdefault("starts_at", now)
        fields.setdefault("ends_at", now + timedelta(minutes=30))
        return Meeting.objects.create(
            ticket=ticket, person=ticket.person, agent=agent, side="distributor",
            about="Map", invite_email=ticket.person.email, **fields,
        )


class HistoryTests(Day12Base):
    def setUp(self):
        super().setUp()
        self.own = self.ticket(origin=self.company, owner=self.company, assignee=self.tom)
        self.moved = self.ticket(
            origin=self.company, owner=None, assignee=self.lina, transferred_from=self.tom,
            transferred_at=timezone.now(), status=Ticket.Status.SOLVED, solved_at=timezone.now(), rating="yes",
        )
        self.direct = self.ticket(
            person=self.jo, assignee=self.lina, status=Ticket.Status.SOLVED,
            solved_at=timezone.now(), rating="no", channel="call",
        )

    def ids(self, response):
        return {row["id"] for row in response.data["tickets"]}

    def test_each_role_lists_and_counts_only_its_tickets(self):
        admin = self.history(self.root)
        self.assertEqual(admin.status_code, 200)
        self.assertEqual(self.ids(admin), {self.own.pk, self.moved.pk, self.direct.pk})
        self.assertEqual(admin.data["organization"]["name"], "Keller Farms")
        self.assertEqual(admin.data["distributor"]["name"], "Prairie")
        self.assertTrue(admin.data["can_set_distributor"])
        counts = admin.data["counts"]
        self.assertEqual((counts["tickets"], counts["open"], counts["transferred_to_ff360"]), (3, 1, 1))
        self.assertEqual(counts["solved_yes_label"], "1 of 2")
        rows = {row["id"]: row for row in admin.data["tickets"]}
        self.assertEqual(rows[self.moved.pk]["handled_by"], "Tom Hayes → Lina Haddad")
        self.assertEqual(rows[self.moved.pk]["started_with"], "Prairie")
        self.assertEqual(rows[self.direct.pk]["channels"], ["call"])
        self.assertTrue(rows[self.own.pk]["read_only"])
        self.assertTrue(all(person["can_delete_data"] for person in admin.data["people"]))

        agent = self.history(self.lina)
        self.assertEqual(self.ids(agent), {self.moved.pk, self.direct.pk})
        self.assertEqual((agent.data["counts"]["tickets"], agent.data["counts"]["open"]), (2, 0))
        self.assertFalse(agent.data["can_set_distributor"])
        self.assertFalse(any(person["can_delete_data"] for person in agent.data["people"]))

        distributor = self.history(self.tom)
        self.assertEqual(self.ids(distributor), {self.own.pk, self.moved.pk})
        rows = {row["id"]: row for row in distributor.data["tickets"]}
        self.assertFalse(rows[self.own.pk]["read_only"])
        self.assertTrue(rows[self.moved.pk]["read_only"])
        self.assertEqual(distributor.data["counts"]["solved_yes_label"], "1 of 1")
        people = {person["name"]: person["tickets"] for person in distributor.data["people"]}
        self.assertEqual(people, {"Jo Keller": 0, "Sam Keller": 2})

        self.assertEqual(self.history(self.vic).status_code, 404)
        self.client.logout()
        self.assertEqual(self.client.get(reverse("customer-history", args=[self.org.pk])).status_code, 403)

    def test_calls_and_meetings_follow_ticket_access(self):
        CallLog.objects.create(
            ticket=self.own, author=self.tom, direction="inbound", length_minutes=20,
            talked=True, notes="Checked the pump", result="not_resolved",
        )
        PhoneCall.objects.create(
            ticket=self.direct, person=self.jo, agent=self.lina, direction="inbound",
            status=PhoneCall.Status.ENDED, length_seconds=80 * 60, recording="call.mp3",
            transcript="Hello", summary="Import help",
        )
        meeting = self.meeting(self.moved, self.lina, status="ended", summary="Shown the map")
        MeetingRecording.objects.create(meeting=meeting, recording="meet.mp4", transcript="Map talk")

        admin = self.history(self.root).data
        self.assertEqual(admin["counts"]["calls"], 2)
        self.assertEqual(admin["counts"]["call_minutes"], 100)
        self.assertEqual(admin["counts"]["calls_label"], "2 · 1 h 40")
        calls = {row["kind"]: row for row in admin["calls"]}
        self.assertEqual((calls["distributor"]["notes"], calls["distributor"]["result"]), ("Checked the pump", "not_resolved"))
        self.assertNotIn("recording", calls["distributor"])
        self.assertEqual(
            (calls["ff360"]["recording"], calls["ff360"]["transcript"], calls["ff360"]["summary"]),
            ("call.mp3", "Hello", "Import help"),
        )
        self.assertEqual(admin["counts"]["meetings"], 1)
        self.assertEqual(admin["meetings"][0]["recordings"][0]["recording"], "meet.mp4")
        self.assertEqual(admin["meetings"][0]["summary"], "Shown the map")
        self.assertNotIn("join_token", admin["meetings"][0])
        rows = {row["id"]: row for row in admin["tickets"]}
        self.assertEqual(rows[self.own.pk]["channels"], ["chat", "call"])
        self.assertEqual(rows[self.moved.pk]["channels"], ["chat", "meeting"])

        agent = self.history(self.lina).data
        self.assertEqual([row["kind"] for row in agent["calls"]], ["ff360"])
        distributor = self.history(self.tom).data
        self.assertEqual([row["kind"] for row in distributor["calls"]], ["distributor"])
        self.assertEqual(distributor["counts"]["call_minutes"], 20)
        self.assertTrue(distributor["meetings"][0]["read_only"])

    def test_person_who_left_keeps_past_tickets(self):
        self.jo.is_active = False
        self.jo.save(update_fields=["is_active"])
        admin = self.history(self.root).data
        self.assertIn(self.direct.pk, {row["id"] for row in admin["tickets"]})
        people = {person["id"]: person for person in admin["people"]}
        self.assertTrue(people[self.jo.pk]["left"])
        self.assertFalse(people[self.sam.pk]["left"])

        elsewhere = CustomerOrganization.objects.create(external_id="org-2", name="Other Farms")
        self.sam.organization = elsewhere
        self.sam.save(update_fields=["organization"])
        admin = self.history(self.root).data
        people = {person["id"]: person for person in admin["people"]}
        self.assertTrue(people[self.sam.pk]["left"])
        self.assertEqual(people[self.sam.pk]["tickets"], 2)
        self.assertIn(self.own.pk, {row["id"] for row in admin["tickets"]})

    def test_new_distributor_sees_only_what_it_handled(self):
        self.client.force_login(self.root)
        changed = self.client.patch(
            reverse("customer-details", args=[self.org.pk]), {"distributor_id": self.other.pk}, format="json",
        )
        self.assertEqual(changed.status_code, 200)
        fresh = self.ticket(origin=self.other, owner=self.other, assignee=self.vic)

        new = self.history(self.vic)
        self.assertEqual(self.ids(new), {fresh.pk})
        self.assertEqual(new.data["counts"]["tickets"], 1)

        old = self.history(self.tom)
        self.assertEqual(self.ids(old), {self.own.pk, self.moved.pk})
        self.assertIsNone(old.data["distributor"])
        self.assertEqual([person["id"] for person in old.data["people"]], [self.sam.pk])

        page = self.client.get(reverse("ticket-detail", args=[self.own.pk]))
        self.assertEqual(page.data["customer"]["organization_id"], self.org.pk)
        self.assertEqual([row["id"] for row in page.data["earlier_tickets"]], [self.moved.pk])


class RetentionTests(Day12Base):
    def setUp(self):
        super().setUp()
        media = tempfile.TemporaryDirectory()
        self.addCleanup(media.cleanup)
        override = override_settings(MEDIA_ROOT=media.name)
        override.enable()
        self.addCleanup(override.disable)

    def store(self, name):
        return default_storage.save(f"recordings/{name}", ContentFile(b"audio"))

    def test_recordings_are_deleted_after_two_years(self):
        old = recording_cutoff() - timedelta(days=1)
        recent = recording_cutoff() + timedelta(days=1)
        ticket = self.ticket(created_at=old)
        TicketEntry.objects.create(ticket=ticket, kind=TicketEntry.Kind.NOTE, body="Keep me", created_at=old)
        stored = self.store("old.mp3")
        call = PhoneCall.objects.create(
            ticket=ticket, person=self.sam, direction="inbound", status=PhoneCall.Status.ENDED,
            started_at=old, recording=stored, transcript="Old words", summary="Old summary",
        )
        attach_entry(call)
        voicemail = PhoneCall.objects.create(
            ticket=ticket, person=self.sam, direction="inbound", status=PhoneCall.Status.VOICEMAIL,
            started_at=old, transcript="Call me",
        )
        fresh = PhoneCall.objects.create(
            ticket=ticket, person=self.sam, direction="inbound", status=PhoneCall.Status.ENDED,
            started_at=recent, recording="fresh.mp3", summary="Fresh",
        )
        meeting = self.meeting(ticket, self.lina, status="ended", summary="Meeting summary")
        recording = MeetingRecording.objects.create(
            meeting=meeting, started_at=old, recording="old.mp4", transcript="Meeting words",
        )

        self.client.force_login(self.lina)
        self.assertEqual(self.client.get(reverse("retention")).status_code, 403)
        self.assertEqual(self.client.post(reverse("retention-debug-run")).status_code, 403)
        self.client.force_login(self.root)
        self.assertEqual(len(self.client.get(reverse("retention")).data["rules"]), 3)
        with self.captureOnCommitCallbacks(execute=True):
            run = self.client.post(reverse("retention-debug-run"))
        self.assertEqual(run.status_code, 200)
        self.assertEqual(run.data["call_recordings_deleted"], 2)
        self.assertEqual(run.data["meeting_recordings_deleted"], 1)
        self.assertFalse(default_storage.exists(stored))

        for item in (call, voicemail, fresh, recording):
            item.refresh_from_db()
        self.assertEqual((call.recording, call.transcript, call.summary), ("", "Old words", "Old summary"))
        self.assertIsNotNone(voicemail.recording_deleted_at)
        self.assertEqual(voicemail.transcript, "Call me")
        self.assertEqual(fresh.recording, "fresh.mp3")
        self.assertEqual((recording.recording, recording.transcript), ("", "Meeting words"))

        page = self.client.get(reverse("ticket-detail", args=[ticket.pk])).data
        entry = next(row for row in page["timeline"] if row["kind"] == "call")
        self.assertEqual(entry["recording"], RECORDING_DELETED)
        self.assertTrue(entry["recording_deleted"])
        self.assertTrue(any(row["body"] == "Keep me" for row in page["timeline"]))
        self.assertEqual(page["meetings"][0]["recordings"][0]["recording"], RECORDING_DELETED)
        self.assertEqual(page["meetings"][0]["summary"], "Meeting summary")

        customer = self.client.get(reverse("help-conversation", args=[ticket.pk]), **self.sam_headers)
        self.assertNotIn(RECORDING_DELETED, str(customer.data))

    def test_deleted_recording_is_not_filled_again(self):
        call = PhoneCall.objects.create(
            direction="inbound", status=PhoneCall.Status.ENDED,
            started_at=recording_cutoff() - timedelta(days=1),
            summary_ready_at=timezone.now() - timedelta(minutes=1),
            recording_deleted_at=timezone.now(),
        )
        fill_due_summaries()
        call.refresh_from_db()
        self.assertEqual(call.recording, "")

    def test_not_a_customer_calls_go_after_30_days(self):
        stored = self.store("unknown.mp3")
        due = PhoneCall.objects.create(
            direction="inbound", unmatched=True, hidden=True, recording=stored,
            hidden_at=timezone.now() - timedelta(days=30, minutes=1),
        )
        kept = PhoneCall.objects.create(
            direction="inbound", unmatched=True, hidden=True,
            hidden_at=timezone.now() - timedelta(days=29),
        )
        self.client.force_login(self.root)
        with self.captureOnCommitCallbacks(execute=True):
            run = self.client.post(reverse("retention-debug-run"))
        self.assertEqual(run.data["not_a_customer_calls_deleted"], 1)
        self.assertFalse(PhoneCall.objects.filter(pk=due.pk).exists())
        self.assertFalse(default_storage.exists(stored))
        self.assertTrue(PhoneCall.objects.filter(pk=kept.pk).exists())

    @override_settings(DEBUG=False)
    def test_scheduler_deletes_due_data_when_debug_is_off(self):
        old = recording_cutoff() - timedelta(days=1)
        stored = self.store("prod-old.mp3")
        call = PhoneCall.objects.create(
            ticket=self.ticket(created_at=old), person=self.sam, direction="inbound",
            status=PhoneCall.Status.ENDED, started_at=old, recording=stored,
            transcript="Keep transcript", summary="Keep summary",
        )
        hidden = PhoneCall.objects.create(
            direction="inbound", unmatched=True, hidden=True,
            hidden_at=timezone.now() - timedelta(days=30, minutes=1),
        )
        self.client.force_login(self.root)
        self.assertEqual(self.client.post(reverse("retention-debug-run")).status_code, 403)
        with self.captureOnCommitCallbacks(execute=True):
            call_command("run_scheduler", once=True)
        call.refresh_from_db()
        self.assertEqual((call.recording, call.transcript, call.summary), ("", "Keep transcript", "Keep summary"))
        self.assertIsNotNone(call.recording_deleted_at)
        self.assertFalse(default_storage.exists(stored))
        self.assertFalse(PhoneCall.objects.filter(pk=hidden.pk).exists())

    def delete_url(self, person=None):
        return reverse("customer-delete-data", args=[self.org.pk, (person or self.sam).pk])

    def test_only_ff360_admin_can_delete_data(self):
        ticket = self.ticket()
        for actor in (self.tom, self.boss, self.lina):
            self.client.force_login(actor)
            self.assertEqual(self.client.get(self.delete_url()).status_code, 403)
            self.assertEqual(self.client.post(self.delete_url(), {"confirm": True}, format="json").status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.post(self.delete_url(), {"confirm": True}, format="json").status_code, 403)
        self.assertTrue(Ticket.objects.filter(pk=ticket.pk).exists())

    def test_delete_data_removes_everything_of_the_person(self):
        started = self.client.post(
            reverse("help-conversations"),
            {"side": "distributor", "body": "Map", "files": SimpleUploadedFile("map.pdf", b"%PDF")},
            format="multipart", **self.sam_headers,
        )
        self.assertEqual(started.status_code, 201)
        ticket = Ticket.objects.get(pk=started.data["id"])
        attachment = TicketFile.objects.get(entry__ticket=ticket).file.name
        self.assertTrue(default_storage.exists(attachment))
        TicketEntry.objects.create(ticket=ticket, kind=TicketEntry.Kind.MESSAGE, body="Hi", author_person=self.sam)
        CallLog.objects.create(ticket=ticket, author=self.tom, direction="inbound", notes="n", result="resolved")
        stored = self.store("sam.mp3")
        call = PhoneCall.objects.create(
            ticket=ticket, person=self.sam, direction="inbound", status=PhoneCall.Status.ENDED, recording=stored,
        )
        attach_entry(call)
        meeting = self.meeting(ticket, self.tom)
        MeetingPerson.objects.create(meeting=meeting, person=self.sam, name=self.sam.name, role="customer")
        MeetingRecording.objects.create(meeting=meeting, recording="sam.mp4")
        RememberedNumber.objects.create(person=self.sam, digits="6415550173", phone="6415550173")
        self.org.default_side = "distributor"
        self.org.default_set_by_name = self.sam.name
        self.org.save()
        colleague = self.ticket(person=self.jo)

        self.client.force_login(self.root)
        preview = self.client.get(self.delete_url())
        self.assertEqual(preview.data["question"], "Delete all tickets, calls and recordings of Sam Keller?")
        self.assertIn("1 open ticket", preview.data["warning"])
        refused = self.client.post(self.delete_url(), {}, format="json")
        self.assertEqual(refused.status_code, 400)
        self.assertIn("1 open ticket", str(refused.data))
        self.assertTrue(Ticket.objects.filter(pk=ticket.pk).exists())

        with self.captureOnCommitCallbacks(execute=True):
            done = self.client.post(self.delete_url(), {"confirm": True}, format="json")
        self.assertEqual(done.status_code, 200)
        self.assertEqual(done.data, {"deleted": True, "tickets": 1, "calls": 2, "meetings": 1, "recordings": 2})
        self.assertFalse(CustomerPerson.objects.filter(pk=self.sam.pk).exists())
        self.assertEqual(list(Ticket.objects.values_list("pk", flat=True)), [colleague.pk])
        for model in (TicketEntry, TicketFile, CallLog, PhoneCall, Meeting, MeetingPerson,
                      MeetingRecording, RememberedNumber, Notification):
            self.assertFalse(model.objects.exists(), model.__name__)
        self.assertFalse(default_storage.exists(attachment))
        self.assertFalse(default_storage.exists(stored))
        self.org.refresh_from_db()
        self.assertEqual(self.org.default_set_by_name, "")
        self.assertEqual(self.client.get(reverse("ticket-detail", args=[ticket.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("help"), **self.sam_headers).status_code, 403)

    def test_delete_data_removes_calendar_events_first(self):
        ticket = self.ticket(origin=self.company, owner=self.company)
        meeting = self.meeting(ticket, self.tom, calendar_event_id="evt-1")
        CalendarAccount.objects.create(
            user=self.tom, provider="google", account_email="tom@prairie.test", refresh_token="r",
        )
        self.client.force_login(self.root)
        with patch("accounts.google_calendar.delete_meeting", side_effect=ValidationError({"calendar": "down"})):
            failed = self.client.post(self.delete_url(), {"confirm": True}, format="json")
        self.assertEqual(failed.status_code, 400)
        self.assertTrue(Meeting.objects.filter(pk=meeting.pk).exists())
        with patch("accounts.google_calendar.delete_meeting") as removed:
            done = self.client.post(self.delete_url(), {"confirm": True}, format="json")
        self.assertEqual(done.status_code, 200)
        removed.assert_called_once()
        self.assertFalse(Meeting.objects.exists())


class EndToEndTests(Day12Base):
    def test_chat_to_transfer_and_solve(self):
        started = self.client.post(
            reverse("help-conversations"), {"side": "distributor", "body": "Laterals won't snap"},
            format="json", **self.sam_headers,
        )
        self.assertEqual(started.status_code, 201)
        ticket_id = started.data["id"]

        self.client.force_login(self.tom)
        reply = self.client.post(reverse("ticket-message", args=[ticket_id]), {"body": "Checking"}, format="json")
        self.assertEqual(reply.status_code, 201)
        self.assertEqual(reply.data["status"], "open")
        moved = self.client.post(
            reverse("ticket-transfer", args=[ticket_id]),
            {"reason": "software_problem", "note": "Tried a restart"}, format="json",
        )
        self.assertEqual(moved.status_code, 200)
        self.assertTrue(moved.data["read_only"])

        self.client.force_login(self.lina)
        self.assertEqual(self.client.post(
            reverse("ticket-message", args=[ticket_id]), {"body": "Fixed it"}, format="json",
        ).status_code, 201)
        solved = self.client.patch(reverse("ticket-detail", args=[ticket_id]), {"status": "solved"}, format="json")
        self.assertEqual(solved.data["status"], "solved")
        rated = self.client.post(
            reverse("help-chat-rating", args=[ticket_id]), {"rating": "yes"}, format="json", **self.sam_headers,
        )
        self.assertEqual(rated.data["rating"], "yes")

        history = self.history(self.tom).data
        row = history["tickets"][0]
        self.assertEqual(row["number"], started.data["number"])
        self.assertEqual(row["handled_by"], "Tom Hayes → Lina Haddad")
        self.assertTrue(row["read_only"])
        self.assertIn("Solved by FieldFlow360", row["read_only_banner"])
        self.assertEqual(history["counts"]["transferred_to_ff360"], 1)
        self.assertEqual(history["counts"]["solved_yes_label"], "1 of 1")

    def test_call_now_and_callback_to_result(self):
        now = self.client.post(reverse("help-call-now"), {"side": "distributor"}, format="json", **self.sam_headers)
        self.assertEqual(now.status_code, 201)
        back = self.client.post(
            reverse("help-call-back"),
            {"side": "distributor", "phone": "(515) 555-0100", "when": "asap", "about": "Invoice"},
            format="json", **self.sam_headers,
        )
        self.assertEqual(back.status_code, 201)

        self.client.force_login(self.tom)
        for ticket_id, direction in ((now.data["ticket_id"], "inbound"), (back.data["ticket_id"], "outbound")):
            logged = self.client.post(reverse("calls"), {
                "person_id": self.sam.pk, "ticket_id": ticket_id, "direction": direction,
                "length_minutes": 5, "talked": True, "notes": "Sorted out", "result": "resolved",
            }, format="json")
            self.assertEqual(logged.status_code, 201)
            self.assertEqual(Ticket.objects.get(pk=ticket_id).status, Ticket.Status.SOLVED)

        self.client.force_login(self.root)
        incoming = self.client.post(reverse("ff360-call-debug"), {"from_number": "5155550100"}, format="json")
        self.assertEqual(incoming.status_code, 201)
        call_id = incoming.data["id"]
        self.client.force_login(self.lina)
        self.assertEqual(self.client.post(reverse("ff360-call-answer", args=[call_id])).status_code, 200)
        self.assertEqual(self.client.post(reverse("ff360-call-end", args=[call_id])).status_code, 200)
        result = self.client.post(
            reverse("ff360-call-result", args=[call_id]), {"notes": "Reset", "result": "resolved"}, format="json",
        )
        self.assertEqual(result.data["result"], "resolved")
        PhoneCall.objects.filter(pk=call_id).update(summary_ready_at=timezone.now())
        fill_due_summaries()

        history = self.history(self.root).data
        self.assertEqual(history["counts"]["calls"], 3)
        self.assertEqual(history["counts"]["call_minutes"], 10)
        self.assertTrue(all(row["result"] == "resolved" for row in history["calls"]))
        ff360 = next(row for row in history["calls"] if row["kind"] == "ff360")
        self.assertTrue(ff360["recording"] and ff360["transcript"] and ff360["summary"])

    def test_booking_to_meeting_and_timeline(self):
        self.client.force_login(self.tom)
        self.client.post(
            reverse("calendar-connect"), {"provider": "google", "account_email": "tom@prairie.test"}, format="json",
        )
        offered = self.client.get(reverse("help-meetings"), {"side": "distributor"}, **self.sam_headers)
        self.assertTrue(offered.data["available"])
        day = offered.data["days"][0]
        booked = self.client.post(reverse("help-meeting-book"), {
            "side": "distributor", "start": f"{day['date']}T{day['times'][0]}",
            "about": "The pump", "email": "sam@keller.test",
        }, format="json", **self.sam_headers)
        self.assertEqual(booked.status_code, 201)
        meeting_id, ticket_id = booked.data["id"], booked.data["ticket_id"]

        soon = timezone.now() + timedelta(minutes=5)
        Meeting.objects.filter(pk=meeting_id).update(starts_at=soon, ends_at=soon + timedelta(minutes=30))
        self.assertEqual(self.client.post(
            reverse("help-meeting-join", args=[meeting_id]), **self.sam_headers,
        ).status_code, 200)
        self.assertEqual(self.client.post(reverse("meeting-join", args=[meeting_id])).status_code, 200)
        self.client.post(
            reverse("help-meeting-share", args=[meeting_id]), {"mode": "tab"}, format="json", **self.sam_headers,
        )
        self.assertEqual(self.client.post(reverse("meeting-end", args=[meeting_id])).data["status"], "ended")
        self.client.post(reverse("meeting-summary", args=[meeting_id]), {"summary": "Pump fixed"}, format="json")
        self.client.force_login(self.root)
        self.client.post(
            reverse("meeting-debug-recording", args=[meeting_id]),
            {"recording": "meet.mp4", "transcript": "Look at the pump"}, format="json",
        )

        history = self.history(self.tom).data
        page = self.client.get(reverse("ticket-detail", args=[ticket_id])).data
        self.assertTrue(any(
            row["kind"] == "meeting" and "screen shared" in row["body"] for row in page["timeline"]
        ))
        self.assertEqual(history["counts"]["meetings"], 1)
        row = history["meetings"][0]
        self.assertEqual((row["status"], row["summary"]), ("ended", "Pump fixed"))
        self.assertEqual(row["recordings"][0]["transcript"], "Look at the pump")
        self.assertEqual(history["tickets"][0]["channels"], ["meeting"])
