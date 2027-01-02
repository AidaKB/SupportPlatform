"""Meeting video join data, recording, and transcript storage."""
from django.conf import settings
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from . import livekit_client
from .models import Meeting, MeetingPerson, MeetingRecording


def recording_enabled():
    return bool(getattr(settings, "FF360_MEETING_RECORDING_ENABLED", True))


def video_mode():
    return "livekit" if livekit_client.configured() else "local"


def identity_for(row):
    if row.user_id:
        return f"user-{row.user_id}"
    if row.person_id:
        return f"person-{row.person_id}"
    return f"guest-{row.pk}"


def seated_row(meeting, user=None, person=None, lobby_token=""):
    row = None
    if user is not None and getattr(user, "is_authenticated", False):
        row = meeting.people.filter(user=user, status="in_room").first()
    elif person is not None:
        row = meeting.people.filter(person=person, status="in_room").first()
    elif lobby_token:
        row = meeting.people.filter(lobby_token=lobby_token, status="in_room").first()
    if row is None:
        raise PermissionDenied("Join the meeting first.")
    return row


def video_credentials(meeting, row):
    room = meeting.video_room or livekit_client.room_name(meeting)
    if meeting.video_room != room:
        meeting.video_room = room
        meeting.save(update_fields=["video_room"])
    livekit_client.ensure_room(room)
    identity = identity_for(row)
    if livekit_client.configured():
        token = livekit_client.join_token(identity, row.name, room)
        mode = "livekit"
    else:
        token = f"local-{meeting.pk}-{identity}"
        mode = "local"
    return {
        "provider": "livekit",
        "mode": mode,
        "url": settings.LIVEKIT_URL,
        "room": room,
        "identity": identity,
        "token": token,
        "recording_enabled": recording_enabled(),
        "includes": ["video", "audio", "screen", "drawings"],
        "transcript_from": "livekit-recording",
    }


def join_payload(meeting, user=None, person=None, lobby_token=""):
    row = seated_row(meeting, user=user, person=person, lobby_token=lobby_token)
    return video_credentials(meeting, row)


def drawing_snapshot(meeting):
    return [
        {
            "id": item.pk,
            "author_name": item.author_name,
            "tool": item.tool,
            "color": item.color,
            "data": item.data,
        }
        for item in meeting.drawings.order_by("id")
    ]


def start_live_recording(meeting):
    if not recording_enabled():
        raise ValidationError({"recording": "Meeting recording is turned off."})
    room = meeting.video_room or livekit_client.room_name(meeting)
    filepath = f"meetings/meeting-{meeting.pk}-{int(timezone.now().timestamp())}.mp4"
    try:
        result = livekit_client.start_recording(room, filepath)
    except livekit_client.LiveKitError:
        result = {"egress_id": ""}
    egress_id = result.get("egress_id") or result.get("egressId") or ""
    if egress_id and meeting.egress_id != egress_id:
        meeting.egress_id = egress_id
        meeting.save(update_fields=["egress_id"])
    recording = meeting.recordings.filter(ended_at__isnull=True).order_by("-id").first()
    if recording and not recording.recording:
        recording.recording = filepath
        recording.save(update_fields=["recording"])
    return result


def stop_live_recording(meeting):
    if meeting.egress_id:
        livekit_client.stop_recording(meeting.egress_id)
        meeting.egress_id = ""
        meeting.save(update_fields=["egress_id"])
    recording = meeting.recordings.filter(ended_at__isnull=True).order_by("-id").first()
    if recording:
        recording.drawings = drawing_snapshot(meeting)
        recording.ended_at = recording.ended_at or timezone.now()
        recording.save(update_fields=["drawings", "ended_at"])
    return recording


def meeting_from_room(room):
    if not room:
        return None
    meeting = Meeting.objects.filter(video_room=room).first()
    if meeting:
        return meeting
    if room.startswith("ff360-meeting-"):
        try:
            return Meeting.objects.filter(pk=int(room.rsplit("-", 1)[-1])).first()
        except ValueError:
            return None
    return None


def file_from_egress(info):
    results = info.get("file_results") or info.get("fileResults") or []
    if results:
        first = results[0] if isinstance(results[0], dict) else {}
        return first.get("filename") or first.get("location") or first.get("filepath") or ""
    file_info = info.get("file") if isinstance(info.get("file"), dict) else {}
    return file_info.get("filename") or file_info.get("location") or ""


def apply_webhook(payload):
    event = payload.get("event") or ""
    info = payload.get("egress_info") or payload.get("egressInfo") or {}
    room = (
        payload.get("room", {}).get("name")
        if isinstance(payload.get("room"), dict)
        else payload.get("room_name") or info.get("room_name") or info.get("roomName") or ""
    )
    meeting = meeting_from_room(room)
    if meeting is None:
        return {"status": "ignored"}
    if event in ("egress_ended", "egress_updated") or info:
        recording = meeting.recordings.order_by("-id").first()
        if recording is None:
            recording = MeetingRecording.objects.create(meeting=meeting)
        path = file_from_egress(info) or payload.get("recording") or recording.recording
        transcript = payload.get("transcript") or info.get("transcript") or recording.transcript
        recording.recording = path or recording.recording
        recording.transcript = transcript or recording.transcript
        recording.drawings = recording.drawings or drawing_snapshot(meeting)
        if event == "egress_ended" or payload.get("ended"):
            recording.ended_at = recording.ended_at or timezone.now()
            meeting.recording_active = False
            meeting.egress_id = ""
            meeting.save(update_fields=["recording_active", "egress_id"])
        recording.save()
        return {
            "status": "saved",
            "meeting_id": meeting.pk,
            "recording": recording.recording,
            "transcript": recording.transcript,
        }
    return {"status": "ignored", "meeting_id": meeting.pk}


def local_finish(meeting, recording="", transcript=""):
    item = meeting.recordings.filter(recording_deleted_at__isnull=True).order_by("-id").first()
    if item is None:
        item = MeetingRecording.objects.create(meeting=meeting)
    item.recording = recording or item.recording or f"meeting-{meeting.pk}.mp4"
    item.transcript = transcript or item.transcript
    item.drawings = drawing_snapshot(meeting)
    item.ended_at = item.ended_at or timezone.now()
    item.save()
    meeting.recording_active = False
    meeting.save(update_fields=["recording_active"])
    return item
