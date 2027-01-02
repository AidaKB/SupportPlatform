"""LiveKit room, token, and recording calls. Local tests skip the network."""
import base64
import hashlib
import hmac
import json
import logging
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from django.conf import settings

logger = logging.getLogger(__name__)


class LiveKitError(Exception):
    pass


def configured():
    return bool(settings.LIVEKIT_API_KEY and settings.LIVEKIT_API_SECRET)


def room_name(meeting):
    return f"ff360-meeting-{meeting.pk}"


def http_url():
    url = (settings.LIVEKIT_URL or "").rstrip("/")
    if url.startswith("wss://"):
        return "https://" + url[6:]
    if url.startswith("ws://"):
        return "http://" + url[5:]
    return url


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def jwt_token(payload, secret):
    header = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    body = _b64(json.dumps(payload, separators=(",", ":")).encode())
    signed = hmac.new(secret.encode(), f"{header}.{body}".encode(), hashlib.sha256).digest()
    return f"{header}.{body}.{_b64(signed)}"


def decode_jwt(token, secret):
    try:
        header, body, signature = token.split(".")
    except ValueError as error:
        raise LiveKitError("The LiveKit token is not valid.") from error
    expected = _b64(hmac.new(secret.encode(), f"{header}.{body}".encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(signature, expected):
        raise LiveKitError("The LiveKit token is not valid.")
    padded = body + "=" * (-len(body) % 4)
    return json.loads(base64.urlsafe_b64decode(padded.encode()))


def join_token(identity, name, room, ttl=6 * 60 * 60):
    now = int(time.time())
    return jwt_token({
        "iss": settings.LIVEKIT_API_KEY,
        "sub": identity,
        "name": name,
        "nbf": now - 10,
        "exp": now + ttl,
        "video": {
            "room": room,
            "roomJoin": True,
            "canPublish": True,
            "canSubscribe": True,
            "canPublishData": True,
        },
    }, settings.LIVEKIT_API_SECRET)


def admin_token(ttl=10 * 60):
    now = int(time.time())
    return jwt_token({
        "iss": settings.LIVEKIT_API_KEY,
        "sub": "ff360-backend",
        "nbf": now - 10,
        "exp": now + ttl,
        "video": {
            "roomCreate": True,
            "roomAdmin": True,
            "roomRecord": True,
            "roomList": True,
        },
    }, settings.LIVEKIT_API_SECRET)


def twirp(service, method, payload):
    if not configured():
        raise LiveKitError("LiveKit is not configured.")
    request = Request(
        f"{http_url()}/twirp/{service}/{method}",
        data=json.dumps(payload).encode(),
        headers={
            "Authorization": f"Bearer {admin_token()}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=15) as response:
            raw = response.read().decode() or "{}"
    except HTTPError as error:
        detail = error.read().decode() if error.fp else str(error)
        raise LiveKitError(detail or str(error)) from error
    except URLError as error:
        raise LiveKitError(str(error.reason or error)) from error
    try:
        return json.loads(raw)
    except ValueError:
        return {}


def ensure_room(room):
    if not configured():
        return {"name": room, "mode": "local"}
    try:
        return twirp("livekit.RoomService", "CreateRoom", {"name": room, "empty_timeout": 300})
    except LiveKitError as error:
        logger.info("LiveKit room %s: %s", room, error)
        return {"name": room}


def recording_output(filepath):
    output = {"file": {"filepath": filepath}}
    bucket = getattr(settings, "FF360_RECORDING_S3_BUCKET", "") or ""
    storage = {}
    if bucket:
        storage = {
            "s3": {
                "access_key": settings.AWS_ACCESS_KEY_ID,
                "secret": settings.AWS_SECRET_ACCESS_KEY,
                "bucket": bucket,
                "region": settings.AWS_SES_REGION_NAME,
            }
        }
    return output, storage


def start_recording(room, filepath):
    if not configured():
        return {"egress_id": "", "mode": "local"}
    output, storage = recording_output(filepath)
    payload = {
        "room_name": room,
        "template": {"layout": "grid"},
        "outputs": [output],
    }
    if storage:
        payload["storage"] = storage
    try:
        return twirp("livekit.Egress", "StartEgress", payload)
    except LiveKitError:
        fallback = {"room_name": room, "layout": "grid", "file": {"filepath": filepath}}
        if storage:
            fallback["file"].update(storage)
        return twirp("livekit.Egress", "StartRoomCompositeEgress", fallback)


def stop_recording(egress_id):
    if not configured() or not egress_id:
        return {}
    try:
        return twirp("livekit.Egress", "StopEgress", {"egress_id": egress_id})
    except LiveKitError as error:
        logger.info("LiveKit stop recording %s: %s", egress_id, error)
        return {}


def verify_webhook(body, authorization):
    if not configured():
        if settings.DEBUG:
            return True
        raise LiveKitError("LiveKit is not configured.")
    token = (authorization or "").replace("Bearer ", "").strip()
    if not token:
        raise LiveKitError("The LiveKit webhook is not signed.")
    claims = decode_jwt(token, settings.LIVEKIT_API_SECRET)
    digest = claims.get("sha256") or claims.get("sha256?")
    if digest:
        expected = hashlib.sha256(body).hexdigest()
        # LiveKit stores the hash as base64 in some versions and hex in others.
        raw = hashlib.sha256(body).digest()
        as_b64 = base64.b64encode(raw).decode()
        if digest not in (expected, as_b64):
            raise LiveKitError("The LiveKit webhook body does not match.")
    return True
