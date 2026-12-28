from datetime import timedelta

from django.db import IntegrityError, transaction
from django.db.models import Count, OuterRef, Q, Subquery
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from .models import CalendarAccount, DISTRIBUTOR_ROLES, Distributor, Invitation, Role, Ticket, User
from .services import issue_invitation, make_invitation

FINISHED = [Ticket.Status.SOLVED, Ticket.Status.CLOSED]


def distributors():
    owner = Invitation.objects.filter(distributor=OuterRef("pk"), is_owner=True).order_by("-pk")
    active = ~Q(owned_tickets__status__in=FINISHED)
    return Distributor.objects.annotate(
        owner_full_name=Subquery(owner.values("full_name")[:1]),
        owner_email=Subquery(owner.values("email")[:1]),
        agents=Count("user", filter=Q(user__is_active=True), distinct=True),
        invited=Count("invitation", filter=Q(
            invitation__used_at__isnull=True, invitation__revoked_at__isnull=True,
        ), distinct=True),
        open_tickets=Count("owned_tickets", filter=active, distinct=True),
        waiting_over_10_minutes=Count("owned_tickets", distinct=True, filter=active & Q(
            owned_tickets__waiting_since__lt=timezone.now() - timedelta(minutes=10))),
    ).order_by("name")


@transaction.atomic
def create_distributor(actor, data):
    data = dict(data)
    name = data.pop("owner_full_name")
    email = data.pop("owner_email")
    try:
        with transaction.atomic():
            company = Distributor.objects.create(**data)
    except IntegrityError as error:
        if not Distributor.objects.filter(name=data['name']).exists():
            raise
        raise ValidationError({'name': 'Names are unique.'}) from error
    issue_invitation(actor, email, name, Role.DISTRIBUTOR_ADMIN, company, is_owner=True)
    return company


@transaction.atomic
def set_distributor_active(pk, active):
    company = get_object_or_404(Distributor.objects.select_for_update(), pk=pk)
    if active == company.is_active:
        return
    company.is_active = active
    company.access_version += 1
    company.save(update_fields=["is_active", "access_version"])
    if not active:
        from .transfer_services import transfer_company_tickets
        transfer_company_tickets(company)
        User.objects.filter(distributor=company).update(presence=User.Presence.OFFLINE)


def team_scope(actor, distributor_id, write=False):
    if distributor_id is None:
        distributor_id = actor.distributor_id
    if actor.role != Role.FF360_ADMIN and distributor_id != actor.distributor_id:
        raise PermissionDenied()
    if write and actor.role not in (Role.FF360_ADMIN, Role.DISTRIBUTOR_ADMIN):
        raise PermissionDenied()
    if distributor_id is not None:
        get_object_or_404(Distributor, pk=distributor_id)
    return distributor_id


def team_row(item):
    invited = isinstance(item, Invitation)
    calendar = ""
    if not invited:
        account = CalendarAccount.objects.filter(user=item, connected=True).first()
        calendar = account.provider if account else ""
    if invited:
        status = "deactivated" if item.deactivated else "invited"
    else:
        status = "active" if item.is_active else "deactivated"
    return dict(id=item.pk, kind="invitation" if invited else "member", full_name=item.full_name,
                email=item.email, role=item.role, status=status, calendar=calendar or "not connected",
                booking_enabled=item.booking_enabled,
                can_be_booked=bool(calendar and item.booking_enabled and status == "active"),
                presence=User.Presence.OFFLINE if invited else item.presence)


@transaction.atomic
def edit_member(actor, distributor_id, kind, pk, data):
    if distributor_id:
        # Serialize changes to the admin count, including simultaneous demotions.
        Distributor.objects.select_for_update().get(pk=distributor_id)
    actor.refresh_from_db()
    if not actor.is_active or (actor.distributor_id and not actor.distributor.is_active):
        raise PermissionDenied()
    team_scope(actor, distributor_id, write=True)
    if actor.role != Role.FF360_ADMIN and actor.distributor_id != distributor_id:
        raise PermissionDenied()
    invited = kind == "invitations"
    items = Invitation.objects.filter(used_at__isnull=True).filter(
        Q(revoked_at__isnull=True) | Q(deactivated=True)) if invited else User.objects.all()
    item = get_object_or_404(items.select_for_update(), pk=pk, distributor_id=distributor_id)
    role = data.get("role", item.role)
    if (role in DISTRIBUTOR_ROLES) != (distributor_id is not None):
        raise ValidationError("The role must match the team.")
    active = data.get("is_active", not item.deactivated if invited else item.is_active)
    if invited and item.deactivated and active:
        if User.objects.filter(email=item.email, is_active=True).exists() or Invitation.objects.filter(
            email=item.email, used_at__isnull=True, revoked_at__isnull=True).exists():
            raise ValidationError("This email already belongs to a team.")
        item.deactivated = False
        item.save(update_fields=["deactivated"])
        return make_invitation(item.email, item.full_name, role, item.distributor,
                               is_owner=item.is_owner, booking_enabled=data.get("booking_enabled", item.booking_enabled))
    if not invited and item.is_active and item.role == Role.DISTRIBUTOR_ADMIN and (
        not active or role != Role.DISTRIBUTOR_ADMIN
    ) and not User.objects.filter(distributor_id=distributor_id, role=Role.DISTRIBUTOR_ADMIN,
                                  is_active=True).exclude(pk=item.pk).exists():
        raise ValidationError("The last Distributor Admin cannot be deactivated or demoted.")
    if invited and not active:
        item.deactivated = True
        item.revoked_at = timezone.now()
    if not invited and active != item.is_active:
        if active and Invitation.objects.filter(email=item.email, used_at__isnull=True, revoked_at__isnull=True).exists():
            raise ValidationError("This email has a pending invitation.")
        item.is_active = active
        item.access_version += 1
        if not active:
            item.presence = User.Presence.OFFLINE
            item.calendar_provider = ""
            item.booking_enabled = False
            CalendarAccount.objects.filter(user=item).update(connected=False, warning="Your calendar is disconnected. Reconnect")
            Ticket.objects.filter(assignee=item).exclude(status__in=FINISHED).update(
                status=Ticket.Status.NEW, assignee=None)
            from .meeting_invite import move_agent_meetings
            move_agent_meetings(item)
    item.role = role
    item.booking_enabled = data.get("booking_enabled", item.booking_enabled)
    item.save()
    return item
