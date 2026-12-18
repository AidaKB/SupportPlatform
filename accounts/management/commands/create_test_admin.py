from getpass import getpass

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError

from accounts.models import Role, User
from accounts.serializers import NewPasswordSerializer


class Command(BaseCommand):
    help = "Create the local FF360 admin used for Swagger tests."

    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError("This command is for local development only.")

        email = "admin03@example.test"
        if User.objects.filter(email__iexact=email).exists():
            raise CommandError(f"{email} already exists.")

        while True:
            form = NewPasswordSerializer(data={
                "password": getpass("Password: "),
                "repeat_password": getpass("Repeat password: "),
            })
            if form.is_valid():
                break
            for messages in form.errors.values():
                self.stderr.write(" ".join(str(message) for message in messages))

        try:
            User.objects.create_user(
                email=email,
                password=form.validated_data["password"],
                full_name="Swagger Test Admin",
                role=Role.FF360_ADMIN,
            )
        except IntegrityError:
            if User.objects.filter(email=email).exists():
                raise CommandError(f"{email} already exists.")
            raise
        self.stdout.write(self.style.SUCCESS(f"Created: {email}"))
