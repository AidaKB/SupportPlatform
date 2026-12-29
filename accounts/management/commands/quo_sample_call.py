import io
import json
import time
import uuid
import wave
from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from rest_framework.exceptions import APIException

from accounts import quo_client, quo_services
from accounts.models import FieldFlow360Hours, PhoneCall
from accounts.phone_services import call_payload


def sample_audio(url, name, content_type):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as sound:
        sound.setnchannels(1)
        sound.setsampwidth(1)
        sound.setframerate(8000)
        sound.writeframes(b"\x80" * 8000)
    buffer.seek(0)
    return quo_client.save_audio(buffer, name, "audio/wav")


class Command(BaseCommand):
    help = "DEBUG only: run a locally signed sample QUO call through the webhook handler."

    def add_arguments(self, parser):
        parser.add_argument("number", nargs="?", default="+15155550301")
        parser.add_argument("--voicemail", action="store_true")

    def send(self, kind, resource, context):
        delivery_id, stamp = f"sample_{uuid.uuid4().hex}", str(int(time.time()))
        body = json.dumps({
            "id": f"EV{uuid.uuid4().hex}", "apiVersion": quo_client.API_VERSION,
            "createdAt": timezone.now().isoformat(), "type": kind,
            "data": {"resource": resource, "context": context, "links": {"quo": None}},
        }).encode()
        quo_services.verify(delivery_id, stamp, quo_services.sign(delivery_id, stamp, body), body)
        outcome = quo_services.receive(delivery_id, json.loads(body), download=sample_audio)
        self.stdout.write(f"{kind}: {json.dumps(outcome)}")
        return outcome

    def handle(self, *args, number, voicemail, **options):
        if not settings.DEBUG:
            raise CommandError("Sample calls only run in DEBUG.")
        if not quo_services.configured():
            raise CommandError("Set QUO_WEBHOOK_SECRET in .env first.")
        call_id = f"ACsample{uuid.uuid4().hex[:12]}"
        ours = "+" + quo_services.number_key(FieldFlow360Hours.load().phone)
        end = timezone.now()
        start = (end - timedelta(seconds=125)).isoformat()
        answered = (end - timedelta(seconds=120)).isoformat()
        context = {"userId": "", "participants": {"workspace": [ours], "external": [number], "resolution": "available"}}
        call = {"id": call_id, "direction": "incoming", "createdAt": start}
        try:
            if voicemail:
                self.send("call.missed", {"id": call_id, "createdAt": start, "updatedAt": end.isoformat()}, context)
                outcome = self.send("call.voicemail.completed", {
                    "id": f"{call_id}vm", "voicemailId": "VMsample", "callId": call_id, "direction": "incoming",
                    "duration": 18, "from": number, "to": ours, "createdAt": end.isoformat(),
                    "transcript": "Please call me back about the pump.", "recordingUrl": "https://sample.invalid/vm.wav",
                }, context)
            else:
                self.send("call.ringing", call, context)
                self.send("call.answered", {**call, "answeredAt": answered, "answeredByUserId": None}, context)
                done = {**call, "answeredAt": answered, "completedAt": end.isoformat(), "duration": 120}
                self.send("call.completed", {**done, "status": "answered", "hasVoicemail": False}, context)
                self.send("call.recording.completed", {**done, "recordings": [{
                    "id": "CRsample", "duration": 120, "startTime": answered, "type": "audio/wav",
                    "url": "https://sample.invalid/call.wav",
                }]}, context)
                self.send("call.transcript.completed", {"callId": call_id, "processingStatus": "completed", "dialogue": [
                    {"userId": "sample", "identifier": None, "content": "FieldFlow360, how can I help?", "start": 0, "end": 3},
                    {"userId": None, "identifier": number, "content": "My map will not load.", "start": 3, "end": 6},
                ]}, context)
                outcome = self.send("call.summary.completed", {
                    "callId": call_id, "processingStatus": "completed",
                    "summary": ["The map did not load. Clearing the cache fixed it."], "nextSteps": [],
                }, context)
        except APIException as error:
            raise CommandError(str(error.detail)) from error
        if outcome["call_id"]:
            self.stdout.write(json.dumps(call_payload(PhoneCall.objects.get(pk=outcome["call_id"]))))
