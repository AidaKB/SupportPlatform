from django.core.management.base import BaseCommand

from accounts.retention_services import apply_retention


class Command(BaseCommand):
    help = "Delete recordings older than 2 years and 'Not a customer' calls older than 30 days."

    def handle(self, *args, **options):
        result = apply_retention()
        self.stdout.write(
            f"Deleted {result['call_recordings_deleted']} call recording(s), "
            f"{result['meeting_recordings_deleted']} meeting recording(s) and "
            f"{result['not_a_customer_calls_deleted']} 'Not a customer' call(s)."
        )
