import hashlib
import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.contrib.auth.tokens import PasswordResetTokenGenerator
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone
from rest_framework.exceptions import APIException, NotFound, PermissionDenied, ValidationError

from .middleware import inactive_message
from .models import DISTRIBUTOR_ROLES, Invitation, LoginAttempt, Role, User

INVITATION_EXPIRED = "This invitation has expired. Ask for a new one."
INVITATION_USED = "This account is already set up. Sign in instead."
BAD_LOGIN = "Email or password is wrong."
LOCKED = "Too many tries. Try again in 15 minutes, or reset your password."
RESET_SENT = "If this email has an account, we sent a link. It works for 1 hour."


class LoginLocked(APIException):
    status_code = 429
    default_detail = LOCKED


class WrongCredentials(APIException):
    status_code = 401
    default_detail = BAD_LOGIN


class PortalResetTokenGenerator(PasswordResetTokenGenerator):
    def _make_hash_value(self, user, timestamp):
        return f"{user.pk}{user.password}{user.email}{user.is_active}{timestamp}"


reset_tokens = PortalResetTokenGenerator()


def ensure_can_invite(actor, role, distributor):
    if (role in DISTRIBUTOR_ROLES) != (distributor is not None):
        raise ValidationError("The invitation role must match the team.")
    if actor.role == Role.FF360_ADMIN:
        return
    if actor.role == Role.DISTRIBUTOR_ADMIN and distributor and actor.distributor_id == distributor.pk:
        return
    raise PermissionDenied()


def token_digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def get_invitation(token, *, lock=False):
    invitations = Invitation.objects.select_related("distributor")
    if lock:
        invitations = invitations.select_for_update(of=("self",))
    invitation = invitations.filter(
        token_digest=token_digest(token),
    ).first()
    if invitation and invitation.used_at:
        raise ValidationError(INVITATION_USED)
    if (
        not invitation
        or invitation.revoked_at
        or invitation.expires_at <= timezone.now()
        or (invitation.distributor_id and not invitation.distributor.is_active)
    ):
        raise ValidationError(INVITATION_EXPIRED)
    return invitation


def make_invitation(email, full_name, role, distributor, *, is_owner, booking_enabled=False):
    token = secrets.token_urlsafe(32)
    invitation = Invitation.objects.create(
        email=email, full_name=full_name, role=role, distributor=distributor, is_owner=is_owner,
        booking_enabled=booking_enabled, token_digest=token_digest(token), expires_at=timezone.now() + timedelta(days=7),
    )
    side = distributor.name if distributor else "FieldFlow360"
    link = settings.PORTAL_ORIGIN + reverse("invitation-setup", args=[token])
    if is_owner:
        introduction = f"FieldFlow360 has opened {side} on FF360 Support and invited you as its {Role(role).label}."
    else:
        introduction = f"You’re invited to {side} on FF360 Support as {Role(role).label}."
    body = (
        f"Hello {full_name or email},\n\n{introduction}\n\n"
        f"Set up my account: {link}\n\nThis link works for 7 days."
    )
    transaction.on_commit(lambda: send_mail(
        f"You’re invited to {side} on FF360 Support", body, settings.DEFAULT_FROM_EMAIL, [email],
    ))
    return invitation


@transaction.atomic
def issue_invitation(actor, email, full_name, role, distributor, *, is_owner=False, booking_enabled=False):
    email = email.strip().lower()
    ensure_can_invite(actor, role, distributor)
    if is_owner and (actor.role != Role.FF360_ADMIN or role != Role.DISTRIBUTOR_ADMIN):
        raise PermissionDenied()
    if distributor and not distributor.is_active:
        raise ValidationError(f"{distributor.name} is no longer active.")
    duplicate_message = "This email is already a member of a team or has an invitation."
    if Invitation.objects.filter(
        email=email, used_at__isnull=True, revoked_at__isnull=True,
    ).exists() or User.objects.filter(email=email, is_active=True).exists():
        raise ValidationError(duplicate_message)
    try:
        return make_invitation(email, full_name, role, distributor, is_owner=is_owner, booking_enabled=booking_enabled)
    except IntegrityError as error:
        if getattr(getattr(error.__cause__, "diag", None), "constraint_name", None) != (
            "one_pending_invitation_per_email"
        ):
            raise
        raise ValidationError(duplicate_message) from error


@transaction.atomic
def resend_invitation(actor, pk):
    invitations = Invitation.objects.select_related("distributor").select_for_update(of=("self",))
    if actor.role == Role.DISTRIBUTOR_ADMIN:
        invitations = invitations.filter(distributor_id=actor.distributor_id)
    invitation = invitations.filter(pk=pk).first()
    if not invitation:
        raise NotFound()
    ensure_can_invite(actor, invitation.role, invitation.distributor)
    if invitation.used_at:
        raise ValidationError(INVITATION_USED)
    if invitation.revoked_at or (invitation.distributor_id and not invitation.distributor.is_active):
        raise ValidationError(INVITATION_EXPIRED)
    invitation.revoke()
    return make_invitation(
        invitation.email, invitation.full_name, invitation.role, invitation.distributor,
        is_owner=invitation.is_owner, booking_enabled=invitation.booking_enabled,
    )


@transaction.atomic
def accept_invitation(token, full_name, password):
    invitation = get_invitation(token, lock=True)
    user = User.objects.select_for_update().filter(email=invitation.email).first()
    if user and user.is_active:
        raise ValidationError(INVITATION_USED)
    if user is None:
        user = User(email=invitation.email)
    user.full_name = full_name
    user.role = invitation.role
    user.distributor = invitation.distributor
    user.booking_enabled = invitation.booking_enabled
    user.is_active = True
    user.set_password(password)
    user.save()
    invitation.used_at = timezone.now()
    invitation.save(update_fields=["used_at"])
    return user


def verify_login(email, password):
    # Raise outside the transaction so a failed attempt is committed.
    with transaction.atomic():
        attempts, _ = LoginAttempt.objects.select_for_update().get_or_create(email=email)
        now = timezone.now()
        if attempts.locked_until and attempts.locked_until > now:
            raise LoginLocked()
        if attempts.locked_until:
            attempts.failures = 0
        user = User.objects.select_related("distributor").filter(email=email).first()
        if user is None:
            make_password(password)
        elif user.check_password(password):
            attempts.failures = 0
            attempts.locked_until = None
            attempts.save(update_fields=["failures", "locked_until"])
            return user
        attempts.failures += 1
        attempts.locked_until = now + timedelta(minutes=15) if attempts.failures >= 5 else None
        attempts.save(update_fields=["failures", "locked_until"])
    if attempts.locked_until:
        raise LoginLocked()
    raise WrongCredentials()


def send_password_reset(email):
    user = User.objects.select_related("distributor").filter(email=email).first()
    if user and not inactive_message(user):
        token = reset_tokens.make_token(user)
        link = settings.PORTAL_ORIGIN + reverse("reset-password", args=[user.pk, token])
        send_mail(
            "Reset your FF360 Support password",
            f"Choose a new password: {link}\n\nThis link works for 1 hour.",
            settings.DEFAULT_FROM_EMAIL, [user.email],
        )


def get_reset_user(pk, token, *, lock=False):
    users = User.objects.select_related("distributor")
    if lock:
        users = users.select_for_update(of=("self",))
    user = users.filter(pk=pk).first()
    if not user or inactive_message(user) or not reset_tokens.check_token(user, token):
        raise ValidationError("This password reset link is invalid or has expired.")
    return user


@transaction.atomic
def reset_password(pk, token, password):
    user = get_reset_user(pk, token)
    attempts, _ = LoginAttempt.objects.select_for_update().get_or_create(email=user.email)
    user = get_reset_user(pk, token, lock=True)
    user.set_password(password)
    user.save(update_fields=["password"])
    attempts.failures = 0
    attempts.locked_until = None
    attempts.save(update_fields=["failures", "locked_until"])
