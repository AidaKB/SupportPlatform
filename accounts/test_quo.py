import base64
import hashlib
import hmac
import io
import json
import tempfile
import time
import uuid
from datetime import timedelta
from pathlib import Path
from unittest import mock

from django.core.cache import cache
from django.core.files.storage import default_storage
from django.core.management import CommandError, call_command
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient, APITestCase

from . import quo_client
from .help_auth import TOKEN_HEADER, issue_help_token
from .models import (
    CustomerOrganization, CustomerPerson, Distributor, FieldFlow360Hours, PhoneCall, PhoneRecording,
    QuoDelivery, Role, Ticket, User,
)
from .retention_services import apply_retention, delete_person_data, recording_cutoff

KEY = b"quo-test-signing-key-0123456789"
SECRET = "whsec_" + base64.b64encode(KEY).decode()


def ago(seconds):
    return (timezone.now() - timedelta(seconds=seconds)).isoformat()


@override_settings(
    PASSWORD_HASHERS=["accounts.tests.TestPasswordHasher"], DEBUG=False,
    PHONE_WEBHOOK_SECRET="", QUO_WEBHOOK_SECRET=SECRET, QUO_API_KEY="test-key",
)
class QuoTests(APITestCase):
    def setUp(self):
        cache.clear()
        media = tempfile.TemporaryDirectory()
        self.addCleanup(media.cleanup)
        override = override_settings(MEDIA_ROOT=media.name)
        override.enable()
        self.addCleanup(override.disable)

        self.company = Distributor.objects.create(name="Prairie", time_zone="UTC", open_24_7=True)
        self.tom = User.objects.create_user(
            "tom@example.test", "TestPassword2", full_name="Tom Hayes",
            role=Role.DISTRIBUTOR_AGENT, distributor=self.company,
        )
        self.lina = User.objects.create_user(
            "lina@example.test", "TestPassword2", full_name="Lina Haddad", role=Role.FF360_AGENT,
            presence=User.Presence.AVAILABLE,
        )
        self.root = User.objects.create_user(
            "root@example.test", "TestPassword2", full_name="Nora Admin", role=Role.FF360_ADMIN,
        )
        hours = FieldFlow360Hours.load()
        hours.open_24_7 = True
        hours.phone = "(800) 555-0360"
        hours.phone_connected = True
        hours.save()
        self.org = CustomerOrganization.objects.create(
            external_id="org-1", name="Keller", distributor=self.company, products=["cms"],
        )
        self.sam = CustomerPerson.objects.create(
            organization=self.org, external_id="sam", name="Sam Keller", email="sam@keller.test",
            phone="5155550100", time_zone="UTC",
        )
        self.api = {
            "/users/USlina": {"data": {"id": "USlina", "email": "Lina@example.test"}},
            "/phone-numbers": {"data": [{"id": "PNff", "phoneNumber": "+18005550360"}]},
            "/calls/AC1/transcripts": {"data": []},
        }
        self.downloads = []
        self.patch("_request", self.fake_api)
        self.patch("download_audio", self.fake_download)

    def patch(self, name, fake):
        patcher = mock.patch.object(quo_client, name, side_effect=fake)
        patcher.start()
        self.addCleanup(patcher.stop)

    def fake_api(self, path, query=None, body=None):
        answer = self.api.get(path, quo_client.QuoError("missing", 404))
        if isinstance(answer, Exception):
            raise answer
        return answer

    def fake_download(self, url, name, content_type=""):
        self.downloads.append(url)
        if "expired" in url:
            raise quo_client.QuoError("expired", 403)
        return quo_client.save_audio(io.BytesIO(b"audio"), name, content_type)

    def deliver(self, kind, resource, caller="+15155550100", ours="+18005550360", delivery=None, stamp=None, key=KEY):
        body = json.dumps({
            "id": "EV1", "apiVersion": "2026-03-30", "createdAt": ago(0), "type": kind,
            "data": {"resource": resource, "context": {
                "orgId": "OR1", "phoneNumberId": "PNff", "userId": "USlina",
                "participants": {
                    "workspace": [ours] if ours else [], "external": [caller] if caller else [],
                    "resolution": "available" if caller else "unavailable",
                },
            }},
        }).encode()
        delivery = delivery or f"msg_{uuid.uuid4().hex}"
        stamp = str(stamp or int(time.time()))
        digest = base64.b64encode(hmac.new(key, f"{delivery}.{stamp}.".encode() + body, hashlib.sha256).digest())
        return APIClient(enforce_csrf_checks=True).post(
            reverse("ff360-phone-quo"), body, content_type="application/json",
            HTTP_WEBHOOK_ID=delivery, HTTP_WEBHOOK_TIMESTAMP=stamp,
            HTTP_WEBHOOK_SIGNATURE=f"v1,b2xk v1,{digest.decode()}",
        )

    def completed(self, call_id="AC1", status="answered", direction="incoming", **extra):
        fields = extra.pop("fields", {})
        return self.deliver("call.completed", {
            "id": call_id, "direction": direction, "status": status, "createdAt": ago(130),
            "answeredAt": ago(125) if status == "answered" else None, "completedAt": ago(5),
            "duration": 120 if status == "answered" else None, "hasVoicemail": False, **fields,
        }, **extra)

    def recording(self, *parts, call_id="AC1"):
        return self.deliver("call.recording.completed", {
            "id": call_id, "direction": "incoming", "createdAt": ago(130), "answeredAt": ago(125),
            "completedAt": ago(5), "duration": 120,
            "recordings": [
                {"id": f"CR{i}", "duration": 60, "startTime": ago(125 - i), "type": "audio/mpeg", "url": url}
                for i, url in enumerate(parts or ["https://files.example/a.mp3"])
            ],
        })

    def summary(self, call_id="AC1", status="completed"):
        return self.deliver("call.summary.completed", {
            "callId": call_id, "processingStatus": status,
            "summary": ["Map fixed."] if status == "completed" else None, "nextSteps": ["Send guide."],
        })

    def test_signature_is_required(self):
        ring = {"id": "AC1", "direction": "incoming", "createdAt": ago(1)}
        self.assertEqual(self.client.post(reverse("ff360-phone-quo"), {}, format="json").status_code, 403)
        self.assertEqual(self.deliver("call.ringing", ring, key=b"wrong").status_code, 403)
        self.assertEqual(self.deliver("call.ringing", ring, stamp=int(time.time()) - 301).status_code, 403)
        self.assertEqual(self.deliver("call.ringing", ring, stamp="soon").status_code, 403)
        with override_settings(QUO_WEBHOOK_SECRET=""):
            self.assertEqual(self.deliver("call.ringing", ring).status_code, 403)
        with override_settings(QUO_WEBHOOK_SECRET="whsec_***"):
            self.assertEqual(self.deliver("call.ringing", ring).status_code, 403)
        # QUO being configured must not open the generic endpoint.
        generic = self.client.post(reverse("ff360-phone-events"), {"event": "incoming", "call_id": "x"}, format="json")
        self.assertEqual(generic.status_code, 403)
        self.assertFalse(PhoneCall.objects.exists())

        self.client.force_login(self.root)
        connected = self.client.post(reverse("ff360-phone-connect")).data
        self.assertEqual((connected["service_configured"], connected["provider"]), (True, "quo"))

    def test_full_call_lands_on_the_ticket(self):
        ticket = Ticket.objects.create(customer=self.org, person=self.sam, number=4001, subject="Map", channel="call")
        ring = {"id": "AC1", "direction": "incoming", "createdAt": ago(40)}
        self.assertEqual(self.deliver("call.ringing", ring, delivery="msg_1").data["status"], "ringing")
        self.assertEqual(self.deliver("call.ringing", ring, delivery="msg_1").data["result"], "duplicate")
        call = PhoneCall.objects.get()
        self.assertEqual((call.ticket, call.provider, call.provider_call_id), (ticket, "quo", "AC1"))

        self.client.force_login(self.lina)
        live = self.client.get(reverse("ff360-calls-live")).data["ringing"]
        self.assertEqual([(row["id"], row["provider"]) for row in live], [(call.pk, "quo")])
        self.assertEqual(self.client.post(reverse("ff360-call-answer", args=[call.pk])).status_code, 400)
        self.assertEqual(self.client.post(reverse("ff360-call-out"), {"ticket_id": ticket.pk}).status_code, 400)

        answered = self.deliver("call.answered", {**ring, "answeredAt": ago(10), "answeredByUserId": "USlina"})
        self.assertEqual(answered.data["status"], "answered")
        self.assertEqual(self.client.post(reverse("ff360-call-end", args=[call.pk])).status_code, 400)
        ticket.refresh_from_db()
        self.assertEqual((ticket.assignee, ticket.status), (self.lina, "open"))

        self.assertEqual(self.completed().data["status"], "ended")
        self.recording("https://files.example/a.mp3", "https://files.example/b.mp3")
        self.recording("https://files.example/a.mp3", "https://files.example/b.mp3")
        self.assertEqual(len(self.downloads), 2)
        self.deliver("call.transcript.completed", {"callId": "AC1", "processingStatus": "completed", "dialogue": [
            {"userId": "USlina", "identifier": None, "content": "Hello", "start": 0, "end": 1},
            {"userId": None, "identifier": "+15155550100", "content": "Map is blank", "start": 1, "end": 3},
        ]})
        self.assertEqual(self.summary(status="failed").data["result"], "ignored")
        self.summary()

        call.refresh_from_db()
        self.assertEqual((call.status, call.length_seconds, call.agent), ("ended", 120, self.lina))
        self.assertEqual(call.transcript, "Lina Haddad: Hello\nSam Keller: Map is blank")
        self.assertEqual(call.summary, "Map fixed.\nNext steps:\n- Send guide.")
        self.assertTrue(call.recording.startswith("recordings/quo/"))

        timeline = self.client.get(reverse("ticket-detail", args=[ticket.pk])).data["timeline"]
        entry = next(row for row in timeline if row["kind"] == "call")
        self.assertEqual(len(entry["recordings"]), 2)
        self.assertEqual(entry["recording"], entry["recordings"][0]["url"])
        audio = self.client.get(entry["recording"])
        self.assertEqual((audio.status_code, audio["Content-Type"]), (200, "audio/mpeg"))
        self.assertEqual(b"".join(audio.streaming_content), b"audio")
        swagger_audio = self.client.get(entry["recording"], HTTP_ACCEPT="audio/mpeg")
        self.assertEqual((swagger_audio.status_code, swagger_audio["Content-Type"]), (200, "audio/mpeg"))
        self.assertEqual(b"".join(swagger_audio.streaming_content), b"audio")
        history = self.client.get(reverse("customer-history", args=[self.org.pk])).data["calls"][0]
        self.assertEqual(history["recordings"], entry["recordings"])

        headers = {f"HTTP_{TOKEN_HEADER.upper().replace('-', '_')}": issue_help_token(self.sam)}
        customer = APIClient().get(reverse("help-conversation", args=[ticket.pk]), **headers)
        self.assertNotIn("recordings", str(customer.data))
        self.assertEqual(APIClient().get(entry["recording"]).status_code, 403)
        self.client.force_login(self.tom)
        self.assertEqual(self.client.get(entry["recording"]).status_code, 404)

    def test_events_out_of_order(self):
        self.api["/calls/AC1"] = {"data": {
            "id": "AC1", "phoneNumberId": "PNff", "direction": "incoming", "status": "completed",
            "createdAt": ago(130), "answeredAt": ago(125), "completedAt": ago(5), "duration": 120,
            "answeredBy": "USlina",
            "participants": [{"phoneNumber": "+18005550360", "actorId": "USlina"}, {"phoneNumber": "+15155550100", "actorId": None}],
        }}
        self.assertEqual(self.summary().data["status"], "ended")
        self.deliver("call.ringing", {"id": "AC1", "direction": "incoming", "createdAt": ago(1)})
        self.deliver("call.answered", {"id": "AC1", "direction": "incoming", "answeredAt": ago(125)})
        self.deliver("call.missed", {"id": "AC1", "createdAt": ago(130)})
        self.completed()
        call = PhoneCall.objects.get()
        self.assertEqual((call.status, call.agent, call.person), ("ended", self.lina, self.sam))
        self.assertEqual(call.ticket.entries.filter(kind="call").count(), 1)

        self.assertEqual(self.summary("AC9").data["result"], "ignored")
        self.api["/calls/AC9"] = quo_client.QuoError("busy", 429)
        self.assertEqual(self.summary("AC9").status_code, 503)
        with override_settings(QUO_API_KEY=""):
            self.assertEqual(self.summary("AC9").status_code, 503)

    def test_missed_call_and_voicemail(self):
        self.deliver("call.missed", {"id": "AC1", "createdAt": ago(60), "updatedAt": ago(30)})
        call = PhoneCall.objects.get()
        self.assertEqual((call.status, call.ticket.call_alert), ("missed", "missed"))
        self.completed(status="unanswered", fields={"hasVoicemail": True})
        call.refresh_from_db()
        self.assertEqual((call.status, call.ticket.call_alert_text), ("voicemail", "Voicemail from Sam Keller"))

        voicemail = {
            "id": "ACvm", "voicemailId": "VM1", "callId": "AC1", "direction": "incoming", "duration": 18,
            "from": "+15155550100", "to": "+18005550360", "transcript": None,
            "recordingUrl": "https://files.example/vm.mp3", "createdAt": ago(20),
        }
        self.deliver("call.voicemail.completed", voicemail)
        self.deliver("call.voicemail.completed", {**voicemail, "transcript": "Call me back"})
        self.completed(status="unanswered")
        call.refresh_from_db()
        self.assertEqual((call.status, call.transcript, call.ticket.call_alert_text), ("voicemail", "Call me back", "Call me back"))
        self.assertEqual(call.recordings.count(), 1)

        self.deliver("call.voicemail.completed", {**voicemail, "id": "ACvm2", "callId": None}, caller=None, ours=None)
        self.assertEqual(PhoneCall.objects.get(provider_call_id="ACvm2").person, self.sam)

    def test_outbound_and_unknown_calls(self):
        callback = Ticket.objects.create(
            customer=self.org, person=self.sam, number=4002, subject="Back", channel="callback",
            status="open", callback_phone="6415550188",
        )
        ring = {"id": "AC1", "direction": "outgoing", "createdAt": ago(1)}
        self.assertEqual(self.deliver("call.ringing", ring).data["result"], "ignored")
        self.completed(direction="outgoing", caller="+16415550188")
        call = PhoneCall.objects.get()
        self.assertEqual((call.direction, call.ticket, call.agent, call.status), ("outbound", callback, self.lina, "ended"))

        self.completed("AC2", status="unanswered", direction="outgoing", caller="+16415550188")
        callback.refresh_from_db()
        self.assertEqual(callback.call_alert, "")

        self.completed("AC3", status="abandoned", caller=None)
        unknown = PhoneCall.objects.get(provider_call_id="AC3")
        self.assertTrue(unknown.unmatched)
        self.completed("AC3", status="abandoned")
        unknown.refresh_from_db()
        self.assertEqual((unknown.unmatched, unknown.person), (False, self.sam))

    def test_other_numbers_and_disconnected_phone_are_ignored(self):
        self.assertEqual(self.completed(ours="+13125550000").data["result"], "ignored")
        self.api["/phone-numbers"] = {"data": [{"id": "PNother", "phoneNumber": "+18005550360"}]}
        self.assertEqual(self.completed(ours=None).data["result"], "ignored")
        self.assertEqual(self.deliver("message.received", {"id": "AC1"}).data["result"], "ignored")
        self.assertEqual(self.deliver("call.completed", {}).status_code, 400)
        FieldFlow360Hours.objects.update(phone_connected=False)
        skipped = self.completed()
        self.assertEqual((skipped.status_code, skipped.data["reason"]), (200, "Phone not connected"))
        self.assertFalse(PhoneCall.objects.exists())

    def test_recording_download_failures(self):
        self.completed()
        self.assertEqual(self.recording("https://files.example/ok.mp3", "https://files.example/expired.mp3").status_code, 503)
        self.assertFalse(PhoneRecording.objects.exists())
        self.assertEqual(default_storage.listdir("recordings/quo")[1], [])
        self.api["/calls/AC1/recordings"] = {"data": [{"id": "CR0", "url": "https://files.example/new.mp3"}]}
        self.assertEqual(self.recording("https://files.example/expired.mp3").status_code, 200)
        self.assertEqual(self.downloads[-1], "https://files.example/new.mp3")
        for url in ("http://files.example/a.mp3", "https://127.0.0.1/a.mp3", "file:///etc/passwd"):
            with self.assertRaises(quo_client.QuoError):
                quo_client.check_audio_url(url)

    def test_retention_and_deletion_remove_every_file(self):
        self.completed()
        self.recording("https://files.example/a.mp3", "https://files.example/b.mp3")
        files = list(PhoneRecording.objects.values_list("file", flat=True))
        PhoneCall.objects.update(started_at=recording_cutoff() - timedelta(days=1))
        with self.captureOnCommitCallbacks(execute=True):
            apply_retention()
        self.assertFalse(any(default_storage.exists(name) for name in files))
        self.assertFalse(PhoneRecording.objects.exists())
        self.recording()
        self.assertEqual(len(self.downloads), 2)

        self.completed("AC2")
        self.recording("https://files.example/c.mp3", "https://files.example/d.mp3", call_id="AC2")
        files = list(PhoneRecording.objects.values_list("file", flat=True))
        self.assertEqual(len(files), 2)
        with self.captureOnCommitCallbacks(execute=True):
            delete_person_data(self.root, self.org.pk, self.sam.pk, True)
        self.assertFalse(any(default_storage.exists(name) for name in files))
        self.assertEqual(self.completed("AC2").data["reason"], "This call was deleted.")
        QuoDelivery.objects.update(received_at=timezone.now() - timedelta(days=31))
        apply_retention()
        self.assertFalse(QuoDelivery.objects.exists())

    def test_api_client_headers_and_paging(self):
        mock.patch.stopall()
        pages = [b'{"data": [{"id": "CR1"}], "nextCursor": "next"}', b'{"data": [{"id": "CR2"}], "nextCursor": null}']
        with mock.patch.object(quo_client, "urlopen", side_effect=[io.BytesIO(page) for page in pages]) as opened:
            self.assertEqual([row["id"] for row in quo_client.get_recordings("AC1")], ["CR1", "CR2"])
        first, second = [item.args[0] for item in opened.call_args_list]
        self.assertEqual(first.full_url, "https://api.quo.com/calls/AC1/recordings?limit=50")
        self.assertTrue(second.full_url.endswith("&after=next"))
        self.assertEqual(first.get_header("Authorization"), "test-key")
        self.assertEqual(first.get_header("Quo-api-version"), "2026-03-30")

        response = io.BytesIO(b"audio")
        response.headers = {"Content-Type": "audio/wav"}
        with mock.patch.object(quo_client, "build_opener") as opener:
            opener.return_value.open.return_value = response
            name, kind = quo_client.download_audio("https://files.example/a", "abc")
            self.assertIsNone(opener.return_value.open.call_args.args[0].get_header("Authorization"))
        self.assertEqual((name, kind), ("recordings/quo/abc.wav", "audio/wav"))

    def test_setup_and_sample_commands(self):
        with tempfile.TemporaryDirectory() as folder, override_settings(BASE_DIR=Path(folder), QUO_WEBHOOK_SECRET=""):
            self.api["/webhooks"] = {"data": {"id": "77", "key": SECRET}}
            out = io.StringIO()
            call_command("quo_setup_webhook", "https://support.example.com/", stdout=out)
            sent = quo_client._request.call_args.kwargs["body"]
            self.assertEqual((sent["url"], sent["resourceIds"]), ("https://support.example.com/api/fieldflow360/phone/quo/", ["PNff"]))
            self.assertIn(SECRET, (Path(folder) / ".env").read_text())
            self.assertNotIn(SECRET, out.getvalue())
        with self.assertRaises(CommandError):
            call_command("quo_sample_call", stdout=io.StringIO())
        with override_settings(DEBUG=True, QUO_API_KEY=""):
            call_command("quo_sample_call", "+15155550100", stdout=io.StringIO())
            call_command("quo_sample_call", "+15155550100", "--voicemail", stdout=io.StringIO())
        self.assertEqual(sorted(PhoneCall.objects.values_list("status", flat=True)), ["ended", "voicemail"])
        self.assertEqual(PhoneRecording.objects.count(), 2)
