import os
import sys
import threading
import time

from django.apps import AppConfig
from django.conf import settings


class AccountsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "accounts"

    def ready(self):
        if not settings.DEBUG or "runserver" not in sys.argv:
            return
        if os.environ.get("RUN_MAIN") != "true" and "--noreload" not in sys.argv:
            return
        thread = threading.Thread(target=watch_due_ticket_mail, name="ticket-mail", daemon=True)
        thread.start()


def watch_due_ticket_mail():
    from django.db import close_old_connections

    from .ticket_services import run_due_ticket_mail

    while True:
        close_old_connections()
        try:
            run_due_ticket_mail()
            from .board_services import mark_closed_portals, email_unanswered_tickets
            from .meeting_invite import send_due_reminders
            mark_closed_portals()
            email_unanswered_tickets()
            send_due_reminders()
        except Exception as error:
            print(f"Ticket mail check failed: {error}", file=sys.stderr)
        time.sleep(settings.TICKET_MAIL_CHECK_SECONDS)
