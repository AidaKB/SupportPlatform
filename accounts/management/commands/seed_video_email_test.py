from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from accounts.help_auth import issue_help_token
from accounts.models import CustomerOrganization, CustomerPerson, Distributor, Meeting, Role, Ticket, User


class Command(BaseCommand):
    help = "Create local sample data for inbound email, phone decline, and LiveKit meeting tests."

    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError("This command is for local development only.")
        company, _ = Distributor.objects.get_or_create(
            name="Prairie Video",
            defaults={"time_zone": "UTC", "open_24_7": True},
        )
        agent, created = User.objects.get_or_create(
            email="video.agent@example.test",
            defaults={
                "full_name": "Video Agent",
                "role": Role.FF360_AGENT,
                "presence": User.Presence.AVAILABLE,
            },
        )
        if created:
            agent.set_password("TestPassword2")
            agent.save()
        admin = User.objects.filter(email="admin03@example.test").first()
        org, _ = CustomerOrganization.objects.get_or_create(
            external_id="org-video",
            defaults={"name": "Keller Video", "distributor": company, "products": ["cms"]},
        )
        person, _ = CustomerPerson.objects.get_or_create(
            organization=org,
            external_id="sam-video",
            defaults={"name": "Sam Keller", "email": "sam.video@keller.test", "time_zone": "UTC"},
        )
        ticket, _ = Ticket.objects.get_or_create(
            number=9101,
            defaults={
                "customer": org,
                "person": person,
                "origin": None,
                "owner": None,
                "assignee": agent,
                "subject": "Video and email sample",
                "status": Ticket.Status.OPEN,
                "email_token": "aabbccddeeff00112233445566778899",
            },
        )
        if not ticket.email_token:
            ticket.email_token = "aabbccddeeff00112233445566778899"
            ticket.save(update_fields=["email_token"])
        now = timezone.now()
        meeting, _ = Meeting.objects.get_or_create(
            ticket=ticket,
            kind="meet_now",
            defaults={
                "person": person,
                "agent": agent,
                "side": "ff360",
                "starts_at": now,
                "ends_at": now + timedelta(minutes=30),
                "about": "Local video test",
                "invite_email": person.email,
                "join_token": "video-join-token",
                "room_opened_at": now,
                "notice_shown_at": now,
            },
        )
        self.stdout.write(f"ticket_id={ticket.pk}")
        self.stdout.write(f"email_token={ticket.email_token}")
        self.stdout.write(f"meeting_id={meeting.pk}")
        self.stdout.write(f"join_token={meeting.join_token}")
        self.stdout.write(f"help_token={issue_help_token(person)}")
        self.stdout.write("agent=video.agent@example.test / TestPassword2")
        if admin:
            self.stdout.write("admin=admin03@example.test")
