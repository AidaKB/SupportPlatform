import os
from pathlib import Path

from django.core.management.utils import get_random_secret_key
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")
DEBUG = os.getenv("FF360_DEBUG", "1") == "1"
SECRET_KEY = os.getenv("FF360_SECRET_KEY")
if not SECRET_KEY and DEBUG:
    key_path = BASE_DIR / ".secret-key"
    try:
        with key_path.open("x", encoding="ascii") as key_file:
            key_file.write(get_random_secret_key())
    except FileExistsError:
        pass
    SECRET_KEY = key_path.read_text(encoding="ascii")

ALLOWED_HOSTS = ["localhost", "127.0.0.1", "[::1]"]
ROOT_URLCONF = "support.urls"
WSGI_APPLICATION = "support.wsgi.application"
ASGI_APPLICATION = "support.asgi.application"
INSTALLED_APPS = [
    "daphne",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "rest_framework",
    "django.contrib.staticfiles",
    "drf_spectacular",
    "drf_spectacular_sidecar",
    "accounts",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "accounts.middleware.PortalSessionMiddleware",
]
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.getenv("POSTGRES_DB", "ff360_support"),
        "USER": os.getenv("POSTGRES_USER", "ff360_support"),
        "PASSWORD": os.getenv("POSTGRES_PASSWORD", ""),
        "HOST": os.getenv("POSTGRES_HOST", "127.0.0.1"),
        "PORT": os.getenv("POSTGRES_PORT", "5433"),
    }
}
AUTH_USER_MODEL = "accounts.User"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
USE_TZ = True
TIME_ZONE = "UTC"
PASSWORD_RESET_TIMEOUT = 60 * 60
SESSION_COOKIE_AGE = 12 * 60 * 60
SESSION_SAVE_EVERY_REQUEST = True
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG
AWS_ACCESS_KEY_ID = os.getenv("AWS_ACCESS_KEY_ID", "")
AWS_SECRET_ACCESS_KEY = os.getenv("AWS_SECRET_ACCESS_KEY", "")
AWS_SES_REGION_NAME = os.getenv("AWS_SES_REGION_NAME", "us-east-1")
AWS_SES_AUTO_THROTTLE = None
if AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY:
    EMAIL_BACKEND = "django_ses.SESBackend"
else:
    EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
DEFAULT_FROM_EMAIL = os.getenv("FF360_FROM_EMAIL", "FF360 Support <no-reply@fieldflow360.com>")
REDIS_URL = os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0")
if "test" in __import__("sys").argv:
    CHANNEL_LAYERS = {"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}}
else:
    CHANNEL_LAYERS = {
        "default": {
            "BACKEND": "channels_redis.core.RedisChannelLayer",
            "CONFIG": {
                "hosts": [{"address": REDIS_URL, "socket_timeout": 20}],
            },
        }
    }
PORTAL_ORIGIN = os.getenv("FF360_PORTAL_ORIGIN", "http://127.0.0.1:8000").rstrip("/")
GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "")
GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET", "")
GOOGLE_REDIRECT_URI = os.getenv(
    "GOOGLE_REDIRECT_URI",
    "http://127.0.0.1:8000/api/meetings/calendar/google/callback/",
)
OUTLOOK_CLIENT_ID = os.getenv("OUTLOOK_CLIENT_ID", "")
OUTLOOK_CLIENT_SECRET = os.getenv("OUTLOOK_CLIENT_SECRET", "")
OUTLOOK_REDIRECT_URI = os.getenv(
    "OUTLOOK_REDIRECT_URI",
    "http://127.0.0.1:8000/api/meetings/calendar/outlook/callback/",
)
OUTLOOK_TENANT = os.getenv("OUTLOOK_TENANT", "common")
PHONE_WEBHOOK_SECRET = os.getenv("FF360_PHONE_WEBHOOK_SECRET", "")
QUO_API_KEY = os.getenv("QUO_API_KEY", "")
QUO_WEBHOOK_SECRET = os.getenv("QUO_WEBHOOK_SECRET", "")
FF360_INBOUND_EMAIL = os.getenv("FF360_INBOUND_EMAIL", "")
FF360_EMAIL_DOMAIN = os.getenv("FF360_EMAIL_DOMAIN", "")
FF360_INBOUND_SECRET = os.getenv("FF360_INBOUND_SECRET", "")
LIVEKIT_URL = os.getenv("LIVEKIT_URL", "ws://127.0.0.1:7880")
LIVEKIT_API_KEY = os.getenv("LIVEKIT_API_KEY", "")
LIVEKIT_API_SECRET = os.getenv("LIVEKIT_API_SECRET", "")
FF360_MEETING_RECORDING_ENABLED = os.getenv("FF360_MEETING_RECORDING_ENABLED", "1") == "1"
FF360_RECORDING_S3_BUCKET = os.getenv("FF360_RECORDING_S3_BUCKET", "")
if "test" in __import__("sys").argv:
    # Tests must never reach a real QUO account or LiveKit server.
    QUO_API_KEY = QUO_WEBHOOK_SECRET = ""
    LIVEKIT_API_KEY = LIVEKIT_API_SECRET = ""
    FF360_INBOUND_SECRET = ""
FF360_TIME_ZONE = os.getenv("FF360_TIME_ZONE", "UTC")
CUSTOMER_TIME_ZONE = os.getenv("FF360_CUSTOMER_TIME_ZONE", "America/Chicago")
WAITING_CLOSE_SECONDS = int(os.getenv("FF360_WAITING_CLOSE_SECONDS", str(3 * 24 * 60 * 60)))
TICKET_MAIL_CHECK_SECONDS = int(os.getenv("FF360_TICKET_MAIL_CHECK_SECONDS", "60"))
SCHEDULER_SECONDS = int(os.getenv("FF360_SCHEDULER_SECONDS", str(TICKET_MAIL_CHECK_SECONDS)))
PORTAL_OFFLINE_SECONDS = int(os.getenv("FF360_PORTAL_OFFLINE_SECONDS", str(15 * 60)))
REST_FRAMEWORK = {
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework.authentication.SessionAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
}

STATIC_URL = "/static/"
MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"
TEMPLATES = [{"BACKEND": "django.template.backends.django.DjangoTemplates", "APP_DIRS": True}]
SPECTACULAR_SETTINGS = {
    "TITLE": "FF360 Support",
    "VERSION": "1.0",
    "SERVE_INCLUDE_SCHEMA": False,
    "SWAGGER_UI_DIST": "SIDECAR",
    "SWAGGER_UI_FAVICON_HREF": "SIDECAR",
    "COMPONENT_SPLIT_REQUEST": True,
    # Login rotates the CSRF cookie while the Swagger page stays open.
    "SWAGGER_UI_SETTINGS": """{
        deepLinking: true,
        requestInterceptor(request) {
            const url = new URL(request.url, window.location.href);
            const method = (request.method || "GET").toUpperCase();
            if (url.origin === window.location.origin && !["GET", "HEAD", "OPTIONS", "TRACE"].includes(method)) {
                const token = document.cookie.split("; ").find(item => item.startsWith("csrftoken="));
                if (token) request.headers["X-CSRFToken"] = token.slice("csrftoken=".length);
            }
            return request;
        }
    }""",
}
