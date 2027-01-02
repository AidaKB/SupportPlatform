from django.contrib.auth.models import AbstractBaseUser, BaseUserManager
from django.db import models
from django.db.models import Q
from django.utils import timezone


class Role(models.TextChoices):
    DISTRIBUTOR_AGENT = "distributor_agent", "Distributor Agent"
    DISTRIBUTOR_ADMIN = "distributor_admin", "Distributor Admin"
    FF360_AGENT = "ff360_agent", "FF360 Agent"
    FF360_ADMIN = "ff360_admin", "FF360 Admin"


DISTRIBUTOR_ROLES = (Role.DISTRIBUTOR_AGENT, Role.DISTRIBUTOR_ADMIN)
FF360_ROLES = (Role.FF360_AGENT, Role.FF360_ADMIN)


def standard_hours():
    return {day: ([["07:00", "17:00"]] if day in ("mon", "tue", "wed", "thu", "fri") else [])
            for day in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")}


class HoursSchedule(models.Model):
    time_zone = models.CharField(max_length=64, blank=True)
    open_24_7 = models.BooleanField(default=False)
    opening_hours = models.JSONField(default=standard_hours)

    class Meta:
        abstract = True


class Distributor(HoursSchedule):
    phone = models.CharField(max_length=64, blank=True)
    phone_note = models.CharField(max_length=255, blank=True)
    street = models.CharField(max_length=255, blank=True)
    city = models.CharField(max_length=128, blank=True)
    state = models.CharField(max_length=128, blank=True)
    postcode = models.CharField(max_length=32, blank=True)
    access_version = models.PositiveIntegerField(default=0)
    name = models.CharField(max_length=255, unique=True)
    is_active = models.BooleanField(default=True)
    usual_reply_time = models.CharField(max_length=255, blank=True)


class FieldFlow360Hours(HoursSchedule):
    """Singleton schedule for FieldFlow360. Document default is Open 24/7."""

    open_24_7 = models.BooleanField(default=True)
    time_zone = models.CharField(max_length=64, default="UTC")
    usual_reply_time = models.CharField(max_length=255, blank=True)
    phone = models.CharField(max_length=64, blank=True, default="(800) 555-0360")
    phone_connected = models.BooleanField(default=False)
    closed_message = models.CharField(
        max_length=255, blank=True, default="FieldFlow360 is closed. Leave a message and we call you back.",
    )
    busy_message = models.CharField(
        max_length=255, blank=True, default="All our people are busy. Leave a message and we call you back.",
    )

    @classmethod
    def load(cls):
        from django.conf import settings
        schedule, _ = cls.objects.get_or_create(pk=1, defaults={"time_zone": settings.FF360_TIME_ZONE})
        return schedule


class ClosedDay(models.Model):
    distributor = models.ForeignKey(
        Distributor, null=True, blank=True, on_delete=models.CASCADE, related_name="closed_days",
    )
    date = models.DateField()
    reason = models.CharField(max_length=255, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["distributor", "date"],
                condition=Q(distributor__isnull=False),
                name="one_closed_day_per_distributor_date",
            ),
            models.UniqueConstraint(
                fields=["date"],
                condition=Q(distributor__isnull=True),
                name="one_ff360_closed_day_per_date",
            ),
        ]


class CustomerOrganization(models.Model):
    """Local copy of a CMS / Tile Design organization. The live host contract is not defined yet."""

    class Product(models.TextChoices):
        CMS = "cms", "CMS"
        TILE_DESIGN = "tile_design", "Tile Design"

    class DefaultSide(models.TextChoices):
        DISTRIBUTOR = "distributor", "Distributor"
        FF360 = "ff360", "FieldFlow360"

    external_id = models.CharField(max_length=64, unique=True)
    name = models.CharField(max_length=255)
    owner_name = models.CharField(max_length=255, blank=True)
    products = models.JSONField(default=list)
    distributor = models.ForeignKey(
        Distributor, null=True, blank=True, on_delete=models.PROTECT, related_name="customers",
    )
    is_listed = models.BooleanField(default=True)
    default_side = models.CharField(max_length=16, choices=DefaultSide.choices, blank=True)
    default_set_by_name = models.CharField(max_length=255, blank=True)
    default_set_at = models.DateTimeField(null=True, blank=True)


class CustomerPerson(models.Model):
    """Local copy of a CMS / Tile Design person. The live identity contract is not defined yet."""

    organization = models.ForeignKey(
        CustomerOrganization, on_delete=models.PROTECT, related_name="people",
    )
    external_id = models.CharField(max_length=64, unique=True)
    name = models.CharField(max_length=255)
    email = models.EmailField()
    phone = models.CharField(max_length=64, blank=True)
    role = models.CharField(max_length=128, blank=True)
    is_active = models.BooleanField(default=True)
    time_zone = models.CharField(max_length=64, default="America/Chicago")


class UserManager(BaseUserManager):
    def create_user(self, email, password, **fields):
        user = self.model(email=email.strip().lower(), **fields)
        user.set_password(password)
        user.save(using=self._db)
        return user


class User(AbstractBaseUser):
    class Presence(models.TextChoices):
        AVAILABLE = "available", "Available"
        AWAY = "away", "Away"
        OFFLINE = "offline", "Offline"

    email = models.EmailField(unique=True)
    full_name = models.CharField(max_length=255)
    role = models.CharField(max_length=20, choices=Role.choices)
    distributor = models.ForeignKey(Distributor, null=True, blank=True, on_delete=models.PROTECT)
    is_active = models.BooleanField(default=True)
    presence = models.CharField(max_length=10, choices=Presence.choices, default=Presence.OFFLINE)

    booking_enabled = models.BooleanField(default=False)
    calendar_provider = models.CharField(max_length=10, blank=True,
                                         choices=[("google", "Google"), ("outlook", "Outlook")])
    access_version = models.PositiveIntegerField(default=0)
    portal_seen_at = models.DateTimeField(null=True, blank=True)

    def _get_session_auth_hash(self, secret=None):
        from django.utils.crypto import salted_hmac
        version = self.distributor.access_version if self.distributor_id else 0
        base = super()._get_session_auth_hash(secret)
        if not self.access_version and not version:
            return base
        return salted_hmac("accounts.session", f"{base}:{self.access_version}:{version}",
                           secret=secret, algorithm="sha256").hexdigest()

    USERNAME_FIELD = "email"
    objects = UserManager()

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(
                        Q(role__in=DISTRIBUTOR_ROLES, distributor__isnull=False)
                        | Q(role__in=FF360_ROLES, distributor__isnull=True)
                ),
                name="account_role_matches_side",
            ),
        ]


class Invitation(models.Model):
    email = models.EmailField()
    full_name = models.CharField(max_length=255, blank=True)
    role = models.CharField(max_length=20, choices=Role.choices)
    distributor = models.ForeignKey(Distributor, null=True, blank=True, on_delete=models.PROTECT)
    is_owner = models.BooleanField(default=False)
    booking_enabled = models.BooleanField(default=False)
    deactivated = models.BooleanField(default=False)
    token_digest = models.CharField(max_length=64, unique=True)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    def revoke(self):
        return type(self).objects.filter(
            pk=self.pk, used_at__isnull=True, revoked_at__isnull=True,
        ).update(revoked_at=timezone.now())

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["email"],
                condition=Q(used_at__isnull=True, revoked_at__isnull=True),
                name="one_pending_invitation_per_email",
            ),
            models.CheckConstraint(
                condition=(
                        Q(role__in=DISTRIBUTOR_ROLES, distributor__isnull=False)
                        | Q(role__in=FF360_ROLES, distributor__isnull=True)
                ),
                name="invitation_role_matches_side",
            ),
        ]


class LoginAttempt(models.Model):
    email = models.EmailField(primary_key=True)
    failures = models.PositiveSmallIntegerField(default=0)
    locked_until = models.DateTimeField(null=True)


class Ticket(models.Model):
    """Ownership fields shared by team administration and the future board."""

    class Status(models.TextChoices):
        NEW = "new", "New"
        OPEN = "open", "Open"
        WAITING = "waiting", "Waiting on customer"
        SOLVED = "solved", "Solved"
        CLOSED = "closed", "Closed"

    origin = models.ForeignKey(Distributor, null=True, on_delete=models.PROTECT, related_name="started_tickets")
    owner = models.ForeignKey(Distributor, null=True, on_delete=models.PROTECT, related_name="owned_tickets")
    assignee = models.ForeignKey(User, null=True, on_delete=models.PROTECT)
    customer = models.ForeignKey(
        CustomerOrganization, null=True, blank=True, on_delete=models.PROTECT, related_name="tickets",
    )
    person = models.ForeignKey(
        "CustomerPerson", null=True, blank=True, on_delete=models.PROTECT, related_name="tickets",
    )
    number = models.PositiveIntegerField(unique=True, null=True, blank=True)
    subject = models.CharField(max_length=255, blank=True)
    product = models.CharField(max_length=16, blank=True)
    origin_app = models.CharField(max_length=32, blank=True)
    origin_page = models.CharField(max_length=128, blank=True)
    origin_job = models.CharField(max_length=128, blank=True)
    last_reply = models.CharField(max_length=255, blank=True)
    customer_unread = models.BooleanField(default=False)
    solved_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    close_reason = models.CharField(max_length=20, blank=True)
    rating = models.CharField(max_length=3, blank=True)
    popup_open = models.BooleanField(default=False)
    popup_closed_at = models.DateTimeField(null=True, blank=True)
    last_agent_reply_at = models.DateTimeField(null=True, blank=True)
    emailed_reply_at = models.DateTimeField(null=True, blank=True)
    email_token = models.CharField(max_length=64, unique=True, null=True, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.NEW)
    waiting_since = models.DateTimeField(null=True)
    transferred_at = models.DateTimeField(null=True)
    transfer_reason = models.CharField(max_length=32, blank=True)
    transfer_note = models.TextField(blank=True)
    transferred_from = models.ForeignKey(
        User, null=True, blank=True, on_delete=models.PROTECT, related_name="handed_tickets",
    )
    ff360_replied_at = models.DateTimeField(null=True, blank=True)
    no_reply_alerted_at = models.DateTimeField(null=True, blank=True)
    channel = models.CharField(max_length=16, blank=True)
    call_due_at = models.DateTimeField(null=True, blank=True)
    callback_phone = models.CharField(max_length=64, blank=True)
    call_alert = models.CharField(max_length=16, blank=True)
    call_alert_text = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    last_activity_at = models.DateTimeField(default=timezone.now)

    @classmethod
    def visible_to(cls, actor):
        if actor.role == Role.FF360_ADMIN:
            return cls.objects.all()
        if actor.distributor_id:
            return cls.objects.filter(origin_id=actor.distributor_id)
        return cls.objects.filter(owner__isnull=True)


class TicketEntry(models.Model):
    class Kind(models.TextChoices):
        MESSAGE = "message", "Message"
        NOTE = "note", "Internal note"
        STATUS = "status", "Status change"
        TRANSFER = "transfer", "Transfer"
        CALL = "call", "Call"
        MEETING = "meeting", "Meeting"

    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name="entries")
    kind = models.CharField(max_length=10, choices=Kind.choices)
    body = models.TextField(blank=True)
    author_name = models.CharField(max_length=255, blank=True)
    author_side = models.CharField(max_length=32, blank=True)
    author_user = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT)
    author_person = models.ForeignKey(CustomerPerson, null=True, blank=True, on_delete=models.PROTECT)
    client_id = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["ticket", "client_id"],
                condition=~Q(client_id=""),
                name="one_client_id_per_ticket",
            ),
        ]


class TicketFile(models.Model):
    entry = models.ForeignKey(TicketEntry, on_delete=models.CASCADE, related_name="files")
    file = models.FileField(upload_to="tickets/%Y/%m/")
    original_name = models.CharField(max_length=255)
    size = models.PositiveIntegerField()
    content_type = models.CharField(max_length=128, blank=True)


class CallLog(models.Model):
    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name="calls")
    entry = models.OneToOneField(TicketEntry, null=True, blank=True, on_delete=models.CASCADE, related_name="call_log")
    author = models.ForeignKey(User, null=True, on_delete=models.PROTECT)
    direction = models.CharField(max_length=16)
    happened_at = models.DateTimeField(default=timezone.now)
    length_minutes = models.PositiveIntegerField(null=True, blank=True)
    talked = models.BooleanField(default=False)
    notes = models.TextField(blank=True)
    result = models.CharField(max_length=16)
    edited_at = models.DateTimeField(null=True, blank=True)


class Notification(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="notifications")
    ticket = models.ForeignKey(Ticket, null=True, blank=True, on_delete=models.CASCADE)
    kind = models.CharField(max_length=32)
    body = models.CharField(max_length=255)
    sound = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]


class SavedReply(models.Model):
    distributor = models.ForeignKey(
        Distributor, null=True, blank=True, on_delete=models.CASCADE, related_name="saved_replies",
    )
    owner = models.ForeignKey(
        User, null=True, blank=True, on_delete=models.CASCADE, related_name="saved_replies",
    )
    title = models.CharField(max_length=120)
    body = models.TextField()
    created_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL)


class RememberedNumber(models.Model):
    person = models.ForeignKey(CustomerPerson, on_delete=models.CASCADE, related_name="remembered_numbers")
    digits = models.CharField(max_length=32, unique=True)
    phone = models.CharField(max_length=64)
    created_at = models.DateTimeField(default=timezone.now)


class PhoneCall(models.Model):
    class Status(models.TextChoices):
        RINGING = "ringing", "Ringing"
        ANSWERED = "answered", "Answered"
        ENDED = "ended", "Ended"
        VOICEMAIL = "voicemail", "Voicemail"
        MISSED = "missed", "Missed"
        BUSY = "busy", "Busy"
        CLOSED = "closed", "Closed"

    ticket = models.ForeignKey(Ticket, null=True, blank=True, on_delete=models.SET_NULL, related_name="phone_calls")
    entry = models.OneToOneField(TicketEntry, null=True, blank=True, on_delete=models.SET_NULL, related_name="phone_call")
    person = models.ForeignKey(CustomerPerson, null=True, blank=True, on_delete=models.SET_NULL)
    agent = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="phone_calls")
    provider_call_id = models.CharField(max_length=128, unique=True, null=True, blank=True)
    provider = models.CharField(max_length=16, blank=True)
    direction = models.CharField(max_length=16)
    from_number = models.CharField(max_length=64, blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.RINGING)
    unmatched = models.BooleanField(default=False)
    hidden = models.BooleanField(default=False)
    hidden_at = models.DateTimeField(null=True, blank=True)
    started_at = models.DateTimeField(default=timezone.now)
    ring_until = models.DateTimeField(null=True, blank=True)
    answered_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    length_seconds = models.PositiveIntegerField(null=True, blank=True)
    notes = models.TextField(blank=True)
    result = models.CharField(max_length=16, blank=True)
    recording = models.CharField(max_length=255, blank=True)
    recording_deleted_at = models.DateTimeField(null=True, blank=True)
    transcript = models.TextField(blank=True)
    summary = models.TextField(blank=True)
    summary_ready_at = models.DateTimeField(null=True, blank=True)
    declined_by = models.JSONField(default=list)

    class Meta:
        ordering = ["-started_at", "-id"]


class PhoneRecording(models.Model):
    """One stored audio file of a call. A paused and resumed call has several."""
    call = models.ForeignKey(PhoneCall, on_delete=models.CASCADE, related_name="recordings")
    provider_id = models.CharField(max_length=128)
    file = models.CharField(max_length=255)
    content_type = models.CharField(max_length=64, blank=True)
    length_seconds = models.PositiveIntegerField(null=True, blank=True)
    started_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["started_at", "id"]
        constraints = [models.UniqueConstraint(fields=["call", "provider_id"], name="unique_phone_recording")]


class QuoDelivery(models.Model):
    """A QUO webhook delivery that was already applied."""
    delivery_id = models.CharField(max_length=128, unique=True)
    call_id = models.CharField(max_length=128, db_index=True)
    received_at = models.DateTimeField(default=timezone.now, db_index=True)


class CalendarAccount(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="calendar_account")
    provider = models.CharField(max_length=10, choices=[("google", "Google"), ("outlook", "Outlook")])
    account_email = models.EmailField()
    connected = models.BooleanField(default=True)
    warning = models.CharField(max_length=255, blank=True)
    checked_at = models.DateTimeField(null=True, blank=True)
    access_token = models.TextField(blank=True)
    refresh_token = models.TextField(blank=True)
    token_expiry = models.DateTimeField(null=True, blank=True)


class CalendarBusy(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="calendar_busy")
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    all_day = models.BooleanField(default=False)
    busy = models.BooleanField(default=True)
    source = models.CharField(max_length=16, default="debug")


class MeetingProfile(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="meeting_profile")
    use_team_hours = models.BooleanField(default=True)
    meeting_hours = models.JSONField(default=standard_hours)
    length_minutes = models.PositiveIntegerField(default=30)
    gap_minutes = models.PositiveIntegerField(default=10)
    earliest_hours = models.PositiveIntegerField(default=2)
    furthest_days = models.PositiveIntegerField(default=14)
    record_every_meeting = models.BooleanField(default=True)


class Meeting(models.Model):
    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name="meetings")
    person = models.ForeignKey(CustomerPerson, on_delete=models.PROTECT, related_name="meetings")
    agent = models.ForeignKey(User, on_delete=models.PROTECT, related_name="meetings")
    side = models.CharField(max_length=16)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    about = models.TextField()
    invite_email = models.EmailField()
    status = models.CharField(max_length=16, default="booked")
    kind = models.CharField(max_length=16, default="booked")
    calendar_event_id = models.CharField(max_length=255, blank=True)
    join_token = models.CharField(max_length=64, unique=True, null=True, blank=True)
    previous_join_token = models.CharField(max_length=64, blank=True)
    cancelled_by = models.CharField(max_length=255, blank=True)
    room_opened_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    customer_joined_at = models.DateTimeField(null=True, blank=True)
    agent_joined_at = models.DateTimeField(null=True, blank=True)
    empty_since = models.DateTimeField(null=True, blank=True)
    last_drop_at = models.DateTimeField(null=True, blank=True)
    notice_shown_at = models.DateTimeField(null=True, blank=True)
    recording_active = models.BooleanField(default=False)
    video_room = models.CharField(max_length=64, blank=True)
    egress_id = models.CharField(max_length=64, blank=True)
    customer_can_draw = models.BooleanField(default=False)
    drawing_stopped = models.BooleanField(default=False)
    share_mode = models.CharField(max_length=16, blank=True)
    summary = models.TextField(blank=True)
    screen_shared = models.BooleanField(default=False)
    reminder_hour_sent_at = models.DateTimeField(null=True, blank=True)
    reminder_soon_sent_at = models.DateTimeField(null=True, blank=True)
    card_red = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["starts_at", "id"]


class MeetingPerson(models.Model):
    meeting = models.ForeignKey(Meeting, on_delete=models.CASCADE, related_name="people")
    user = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT)
    person = models.ForeignKey(CustomerPerson, null=True, blank=True, on_delete=models.PROTECT)
    name = models.CharField(max_length=255)
    email = models.EmailField(blank=True)
    role = models.CharField(max_length=16)
    status = models.CharField(max_length=16, default="waiting")
    lobby_token = models.CharField(max_length=64, blank=True)
    joined_at = models.DateTimeField(null=True, blank=True)
    left_at = models.DateTimeField(null=True, blank=True)


class MeetingDrawing(models.Model):
    meeting = models.ForeignKey(Meeting, on_delete=models.CASCADE, related_name="drawings")
    author_name = models.CharField(max_length=255)
    tool = models.CharField(max_length=16)
    color = models.CharField(max_length=16)
    data = models.JSONField(default=dict)
    created_at = models.DateTimeField(default=timezone.now)


class MeetingChat(models.Model):
    meeting = models.ForeignKey(Meeting, on_delete=models.CASCADE, related_name="chats")
    author_name = models.CharField(max_length=255)
    body = models.TextField()
    created_at = models.DateTimeField(default=timezone.now)


class MeetingRecording(models.Model):
    meeting = models.ForeignKey(Meeting, on_delete=models.CASCADE, related_name="recordings")
    started_at = models.DateTimeField(default=timezone.now)
    ended_at = models.DateTimeField(null=True, blank=True)
    recording = models.CharField(max_length=255, blank=True)
    recording_deleted_at = models.DateTimeField(null=True, blank=True)
    transcript = models.TextField(blank=True)
    drawings = models.JSONField(default=list, blank=True)
