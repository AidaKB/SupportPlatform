from django.core.management.base import BaseCommand

from accounts.ticket_services import run_due_ticket_mail


class Command(BaseCommand):
    help = "Close overdue waiting tickets and send due customer emails."

    def handle(self, *args, **options):
        closed, emailed = run_due_ticket_mail()
        self.stdout.write(f"Closed {closed} waiting ticket(s). Emailed {emailed} reply(ies).")
