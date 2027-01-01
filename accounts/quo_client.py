"""HTTP access to the QUO API and to the audio files QUO links to."""
import ipaddress
import json
import tempfile
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

from django.conf import settings
from django.core.cache import cache
from django.core.files import File
from django.core.files.storage import default_storage

API_URL = "https://api.quo.com"
API_VERSION = "2026-03-30"
USER_AGENT = "FF360-Support/1.0"
MAX_AUDIO_BYTES = 200 * 1024 * 1024
AUDIO_TYPES = {
    "audio/mpeg": ".mp3", "audio/mp3": ".mp3", "audio/wav": ".wav", "audio/x-wav": ".wav",
    "audio/wave": ".wav", "audio/ogg": ".ogg", "audio/mp4": ".m4a", "audio/webm": ".webm",
}


class QuoError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status

    @property
    def temporary(self):
        return self.status is None or self.status == 429 or self.status >= 500


def api_configured():
    return bool(settings.QUO_API_KEY)


def _request(path, query=None, body=None):
    if not api_configured():
        raise QuoError("QUO_API_KEY is not set.", 401)
    url = API_URL + path + (f"?{urlencode(query, safe=',')}" if query else "")
    headers = {
        "Authorization": settings.QUO_API_KEY,
        "Quo-Api-Version": API_VERSION,
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
    }
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    try:
        with urlopen(Request(url, data=data, headers=headers), timeout=10) as response:
            return json.loads(response.read().decode() or "{}")
    except HTTPError as error:
        raise QuoError(f"QUO answered {error.code} for {path}.", error.code) from error
    except (URLError, OSError, ValueError) as error:
        raise QuoError(f"QUO could not be reached for {path}.") from error


def _list(path, query=None):
    rows, after = [], None
    while True:
        params = {"limit": 50, **(query or {})}
        if after:
            params["after"] = after
        page = _request(path, params)
        rows += page.get("data") or []
        after = page.get("nextCursor")
        if not after:
            return rows


def get_call(call_id, include=""):
    query = {"include": include} if include else None
    return _request(f"/calls/{quote(call_id, safe='')}", query).get("data") or {}


def get_recordings(call_id):
    return _list(f"/calls/{quote(call_id, safe='')}/recordings")


def get_transcripts(call_id):
    return _list(f"/calls/{quote(call_id, safe='')}/transcripts")


def list_phone_numbers():
    return _list("/phone-numbers")


def create_webhook(url, events, phone_number_id):
    body = {
        "url": url, "events": list(events), "resourceIds": [phone_number_id],
        "status": "enabled", "label": "FF360 Support",
    }
    return _request("/webhooks", body=body).get("data") or {}


def user_email(user_id):
    key = f"quo-user:{quote(user_id, safe='')}"
    email = cache.get(key)
    if email is None:
        user = _request(f"/users/{quote(user_id, safe='')}").get("data") or {}
        email = user.get("email") or ""
        cache.set(key, email, 3600)
    return email


def check_audio_url(url):
    parts = urlsplit(url or "")
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not host or host == "localhost":
        raise QuoError("The recording link is not a public https address.", 400)
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return
    if not address.is_global:
        raise QuoError("The recording link is not a public https address.", 400)


class _HttpsOnlyRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_audio_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def save_audio(content, name, content_type):
    """Store audio under media/recordings/quo/, where retention cleanup finds it."""
    content_type = (content_type or "").split(";")[0].strip().lower()
    if content_type not in AUDIO_TYPES:
        content_type = "audio/mpeg"
    stored = default_storage.save(f"recordings/quo/{name}{AUDIO_TYPES[content_type]}", File(content))
    return stored, content_type


def download_audio(url, name, content_type=""):
    """Download a signed QUO link. The API key is never sent to this host."""
    check_audio_url(url)
    opener = build_opener(_HttpsOnlyRedirects)
    with tempfile.TemporaryFile() as buffer:
        try:
            with opener.open(Request(url, headers={"User-Agent": USER_AGENT}), timeout=20) as response:
                content_type = content_type or response.headers.get("Content-Type", "")
                size = 0
                while chunk := response.read(64 * 1024):
                    size += len(chunk)
                    if size > MAX_AUDIO_BYTES:
                        raise QuoError("The recording is too large.", 413)
                    buffer.write(chunk)
        except HTTPError as error:
            raise QuoError(f"The recording download answered {error.code}.", error.code) from error
        except (URLError, OSError, ValueError) as error:
            raise QuoError("The recording could not be downloaded.") from error
        buffer.seek(0)
        return save_audio(buffer, name, content_type)
