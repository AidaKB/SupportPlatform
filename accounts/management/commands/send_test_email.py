from django.conf import settings
from django.core.mail import send_mail
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Send one test email with the configured email backend."

    def add_arguments(self, parser):
        parser.add_argument("to_email")

    def handle(self, *args, **options):
        to_email = options["to_email"]
        if "@" not in to_email:
            raise CommandError("Enter a real email address.")
        sent = send_mail(
            "FF360 Support test",
            "This is a test email from FF360 Support.",
            settings.DEFAULT_FROM_EMAIL,
            [to_email],
            fail_silently=False,
        )
        self.stdout.write(f"Sent {sent} message with {settings.EMAIL_BACKEND}.")
