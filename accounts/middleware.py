import time

from django.conf import settings
from django.contrib.auth import SESSION_KEY, logout

from .models import User


INACTIVE_ACCOUNT = (
    "This account is no longer active. Ask your Distributor Admin, "
    "or FieldFlow360 at (800) 555-0360."
)


def inactive_message(user):
    if not user.is_active:
        return INACTIVE_ACCOUNT
    if user.distributor_id and not user.distributor.is_active:
        return f"{user.distributor.name} is no longer active."
    return None


class PortalSessionMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.user.is_authenticated:
            now = int(time.time())
            last_active = request.session.get("portal_last_active", now)
            if inactive_message(request.user) or now - last_active >= settings.SESSION_COOKIE_AGE:
                User.objects.filter(pk=request.user.pk).update(presence="offline")
                logout(request)
            else:
                request.session["portal_last_active"] = now
                from django.utils import timezone
                seen = request.user.portal_seen_at
                if seen is None or (timezone.now() - seen).total_seconds() >= 60:
                    User.objects.filter(pk=request.user.pk).update(portal_seen_at=timezone.now())
        elif SESSION_KEY in request.session:
            request.session.flush()
        response = self.get_response(request)
        return response
