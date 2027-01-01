from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.urls import reverse
from dotenv import set_key

from accounts import quo_client, quo_services
from accounts.models import FieldFlow360Hours


class Command(BaseCommand):
    help = "Register this server's QUO webhook for FieldFlow360's number and save its signing secret in .env."

    def add_arguments(self, parser):
        parser.add_argument("origin", help="Public https address of this server, such as https://support.example.com")

    def handle(self, *args, origin, **options):
        if not quo_client.api_configured():
            raise CommandError("Set QUO_API_KEY in .env first.")
        if quo_services.configured():
            raise CommandError("QUO_WEBHOOK_SECRET is already set. Clear it before registering another webhook.")
        if not origin.startswith("https://"):
            raise CommandError("QUO needs an https address.")
        phone = FieldFlow360Hours.load().phone
        if not phone:
            raise CommandError("Enter the FieldFlow360 phone number first.")
        url = origin.rstrip("/") + reverse("ff360-phone-quo")
        try:
            numbers = quo_client.list_phone_numbers()
            number_id = next(
                (item["id"] for item in numbers if quo_services.same_number(item.get("phoneNumber"), phone)), "",
            )
            if not number_id:
                raise CommandError(f"{phone} is not a number in this QUO workspace.")
            hook = quo_client.create_webhook(url, quo_services.EVENTS, number_id)
        except quo_client.QuoError as error:
            raise CommandError(str(error)) from error
        if not hook.get("key"):
            raise CommandError("QUO did not return a signing secret.")
        set_key(settings.BASE_DIR / ".env", "QUO_WEBHOOK_SECRET", hook["key"], quote_mode="never")
        self.stdout.write(f"QUO webhook {hook.get('id')} sends calls to {url}. Its secret is saved in .env. Restart the server.")
