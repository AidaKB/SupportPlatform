import os
import sys
import threading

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
        from .scheduler import watch_due_jobs

        thread = threading.Thread(target=watch_due_jobs, name="due-jobs", daemon=True)
        thread.start()
