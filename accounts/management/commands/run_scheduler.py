import time

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import close_old_connections

from accounts.scheduler import run_due_jobs


class Command(BaseCommand):
    help = "Run retention cleanup and other due jobs on a schedule. Use this in production."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Run one pass and exit.")

    def handle(self, *args, **options):
        if options["once"]:
            self._run_once()
            return
        self.stdout.write(
            f"Scheduler started. Checking every {settings.SCHEDULER_SECONDS} second(s)."
        )
        while True:
            close_old_connections()
            try:
                self._run_once()
            except Exception as error:
                self.stderr.write(f"Scheduled job check failed: {error}")
            time.sleep(settings.SCHEDULER_SECONDS)

    def _run_once(self):
        result = run_due_jobs()
        if result is None:
            self.stdout.write("Scheduler skipped this pass; another process is already running it.")
            return
        self.stdout.write(
            f"Deleted {result['call_recordings_deleted']} call recording(s), "
            f"{result['meeting_recordings_deleted']} meeting recording(s) and "
            f"{result['not_a_customer_calls_deleted']} 'Not a customer' call(s)."
        )
