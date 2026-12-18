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


class Distributor(models.Model):
    name = models.CharField(max_length=255, unique=True)
    is_active = models.BooleanField(default=True)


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
