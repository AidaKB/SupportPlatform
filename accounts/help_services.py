from datetime import timedelta
from zoneinfo import ZoneInfo

import secrets

from django.db import transaction
from django.db.models import Max
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from .hours_serializers import validate_time_zone
from .hours_services import closed_days_for, hours_status
from .models import CustomerOrganization, CustomerPerson, FieldFlow360Hours, Role, Ticket, User

FINISHED = [Ticket.Status.SOLVED, Ticket.Status.CLOSED]
FF360_NAME = "FieldFlow360 team"
FF360_PHONE = "(800) 555-0360"
FF360_EMAIL = "support@fieldflow360.com"
FALLBACK = {
    "phone": FF360_PHONE,
    "email": FF360_EMAIL,
    "message": "Call FieldFlow360: (800) 555-0360 or email support@fieldflow360.com",
    "timeout_seconds": 8,
}
DISTRIBUTOR_BLURB = "Your distributor · sells and supports your software"


def fallback_payload():
    return dict(FALLBACK)


def customer_zone(value, person=None):
    if not value and person is not None:
        value = person.time_zone
    if not value:
        from django.conf import settings
        value = settings.CUSTOMER_TIME_ZONE
    try:
        return validate_time_zone(value)
    except Exception as error:
        raise ValidationError({"customer_time_zone": "Choose a valid time zone."}) from error


def active_distributor(organization):
    company = organization.distributor
    if company and company.is_active:
        return company
    return None


def side_schedule(side, distributor):
    if side == CustomerOrganization.DefaultSide.FF360:
        return FieldFlow360Hours.load(), None
    return distributor, distributor.pk


def popup_hours(side, distributor, customer_time_zone):
    schedule, distributor_id = side_schedule(side, distributor)
    status = hours_status(schedule, list(closed_days_for(distributor_id)), customer_time_zone)
    label = status["label"]
    if not status["is_open"] and status["next_opens_at"]:
        zone = customer_time_zone or schedule.time_zone or "UTC"
        abbrev = timezone.now().astimezone(ZoneInfo(zone)).tzname()
        if abbrev:
            label = f"{label} {abbrev}"
    return {
        "is_open": status["is_open"],
        "label": label,
        "next_opens_at": status["next_opens_at"],
        "time_zone": schedule.time_zone,
        "customer_time_zone": customer_time_zone,
    }


def can_book(side, distributor):
    people = User.objects.filter(is_active=True, booking_enabled=True).exclude(calendar_provider="")
    if side == CustomerOrganization.DefaultSide.FF360:
        return people.filter(role__in=(Role.FF360_ADMIN, Role.FF360_AGENT), distributor__isnull=True).exists()
    return people.filter(distributor=distributor).exists()


def side_phone(side, distributor):
    if side == CustomerOrganization.DefaultSide.FF360:
        number = (FieldFlow360Hours.load().phone or "").strip()
        return number or FF360_PHONE
    return (distributor.phone or "").strip()


def side_name(side, distributor):
    if side == CustomerOrganization.DefaultSide.FF360:
        return FF360_NAME
    return distributor.name


def person_tickets(person):
    return Ticket.objects.filter(person=person).select_related("owner", "origin", "customer")


def continue_ticket(person):
    return person_tickets(person).exclude(status__in=FINISHED).order_by("-last_activity_at", "-pk").first()


def ticket_with(ticket):
    if ticket.owner_id is None:
        return FF360_NAME
    return ticket.owner.name


def ticket_preview(ticket):
    if ticket is None:
        return None
    return {
        "id": ticket.pk,
        "number": ticket.number,
        "subject": ticket.subject,
        "status": ticket.status,
        "last_reply": ticket.last_reply,
        "with": ticket_with(ticket),
    }


def conversation_row(ticket):
    return {
        "id": ticket.pk,
        "number": ticket.number,
        "about": ticket.subject,
        "with": ticket_with(ticket),
        "status": ticket.status,
        "last_activity_at": ticket.last_activity_at,
    }


def is_read_only(ticket):
    if ticket.status == Ticket.Status.SOLVED and ticket.solved_at:
        return ticket.solved_at <= timezone.now() - timedelta(days=7)
    return ticket.status == Ticket.Status.CLOSED and ticket.close_reason == "solved"


def conversation_detail(ticket):
    from .ticket_services import customer_detail
    payload = customer_detail(ticket)
    payload["origin"]["label"] = origin_label(ticket)
    payload["last_activity_at"] = ticket.last_activity_at
    return payload


def origin_label(ticket):
    parts = []
    if ticket.origin_app == "tile_design":
        parts.append("Tile Design")
    elif ticket.origin_app == "cms":
        parts.append("CMS")
    if ticket.origin_job:
        parts.append(f"Job {ticket.origin_job}")
    if ticket.origin_page:
        parts.append(ticket.origin_page)
    return " · ".join(parts)


def default_payload(organization, distributor):
    if not organization.default_side:
        return None
    follows = organization.default_side == CustomerOrganization.DefaultSide.DISTRIBUTOR
    name = distributor.name if follows and distributor else (
        FF360_NAME if organization.default_side == CustomerOrganization.DefaultSide.FF360 else ""
    )
    return {
        "side": organization.default_side,
        "name": name,
        "set_by": organization.default_set_by_name,
        "set_at": organization.default_set_at,
        "available": bool(distributor) if follows else True,
    }


def card_payload(side, distributor, customer_time_zone, default_side):
    hours = popup_hours(side, distributor, customer_time_zone)
    schedule = FieldFlow360Hours.load() if side == CustomerOrganization.DefaultSide.FF360 else distributor
    return {
        "side": side,
        "name": side_name(side, distributor),
        "subtitle": DISTRIBUTOR_BLURB if side == CustomerOrganization.DefaultSide.DISTRIBUTOR else "",
        "hours": hours,
        "usual_reply_time": schedule.usual_reply_time or None,
        "is_default": default_side == side,
        "highlighted": False,
        "greyed": not hours["is_open"],
    }


def ordered_cards(distributor, customer_time_zone, default_side):
    cards = []
    if distributor:
        cards.append(card_payload(
            CustomerOrganization.DefaultSide.DISTRIBUTOR, distributor, customer_time_zone, default_side,
        ))
    cards.append(card_payload(
        CustomerOrganization.DefaultSide.FF360, distributor, customer_time_zone, default_side,
    ))
    open_cards = [card for card in cards if card["hours"]["is_open"]]
    closed_cards = [card for card in cards if not card["hours"]["is_open"]]
    if open_cards and closed_cards:
        ordered = open_cards + closed_cards
        ordered[0]["highlighted"] = True
        return ordered
    return cards


def resolve_open_side(organization, distributor):
    if distributor is None:
        return CustomerOrganization.DefaultSide.FF360
    if organization.default_side == CustomerOrganization.DefaultSide.DISTRIBUTOR:
        return CustomerOrganization.DefaultSide.DISTRIBUTOR
    if organization.default_side == CustomerOrganization.DefaultSide.FF360:
        return CustomerOrganization.DefaultSide.FF360
    return None


def how_payload(person, side, customer_time_zone):
    organization = person.organization
    distributor = active_distributor(organization)
    if side == CustomerOrganization.DefaultSide.DISTRIBUTOR and distributor is None:
        raise ValidationError({"side": "This organization has no active distributor."})
    hours = popup_hours(side, distributor, customer_time_zone)
    phone = side_phone(side, distributor)
    other = None
    if distributor:
        other_side = (
            CustomerOrganization.DefaultSide.FF360
            if side == CustomerOrganization.DefaultSide.DISTRIBUTOR
            else CustomerOrganization.DefaultSide.DISTRIBUTOR
        )
        other_hours = popup_hours(other_side, distributor, customer_time_zone)
        if not hours["is_open"] and other_hours["is_open"]:
            other = {
                "side": other_side,
                "label": f"{side_name(other_side, distributor)} is open now · Talk to them",
            }
    return {
        "side": side,
        "name": side_name(side, distributor),
        "hours": hours,
        "phone": phone,
        "options": {
            "chat": {"available": True},
            "call_now": {
                "available": bool(phone),
                "greyed": bool(phone) and not hours["is_open"],
                "phone": phone,
                "note": distributor.phone_note if side != CustomerOrganization.DefaultSide.FF360 and distributor else "",
                "recorded": side == CustomerOrganization.DefaultSide.FF360,
            },
            "call_me_back": {"available": bool(phone)},
            "book_meeting": {"available": can_book(side, distributor)},
        },
        "other_side_open": other,
        "continue": ticket_preview(continue_ticket(person)),
    }


def bootstrap(person, origin):
    organization = person.organization
    distributor = active_distributor(organization)
    zone = customer_zone(origin.get("customer_time_zone"), person)
    default = default_payload(organization, distributor)
    open_side = resolve_open_side(organization, distributor)
    tickets = person_tickets(person)
    return {
        "person": {
            "id": person.pk,
            "name": person.name,
            "email": person.email,
            "phone": person.phone,
            "role": person.role,
            "time_zone": person.time_zone,
            "organization": organization.name,
            "organization_id": organization.pk,
        },
        "origin": {
            "app": origin.get("app") or "",
            "page": origin.get("page") or "",
            "job": origin.get("job") or "",
        },
        "skip_who": distributor is None,
        "ask_who": distributor is not None and open_side is None,
        "open_side": open_side,
        "show_default_tick": distributor is not None,
        "default": default,
        "cards": [] if distributor is None else ordered_cards(
            distributor, zone, organization.default_side,
        ),
        "how": how_payload(person, open_side, zone) if open_side else None,
        "continue": ticket_preview(continue_ticket(person)),
        "past_conversations": tickets.count(),
        "has_unread": tickets.filter(customer_unread=True).exists(),
        "fallback": fallback_payload(),
        "note": "Not sure? Start with your distributor: they can hand it to FieldFlow360 at any time; you never start again.",
    }


@transaction.atomic
def save_default(person, side, save_for_organization):
    organization = CustomerOrganization.objects.select_for_update().get(pk=person.organization_id)
    distributor = active_distributor(organization)
    if side == CustomerOrganization.DefaultSide.DISTRIBUTOR and distributor is None:
        raise ValidationError({"side": "This organization has no active distributor."})
    if save_for_organization:
        if distributor is None:
            raise ValidationError({"save_for_organization": "The default tick is not shown without a distributor."})
        organization.default_side = side
        organization.default_set_by_name = person.name
        organization.default_set_at = timezone.now()
        organization.save(update_fields=["default_side", "default_set_by_name", "default_set_at"])
    return organization


@transaction.atomic
def clear_default(person):
    organization = CustomerOrganization.objects.select_for_update().get(pk=person.organization_id)
    organization.default_side = ""
    organization.default_set_by_name = ""
    organization.default_set_at = None
    organization.save(update_fields=["default_side", "default_set_by_name", "default_set_at"])
    return organization


def conversation_or_404(person, ticket_id):
    ticket = get_object_or_404(person_tickets(person), pk=ticket_id)
    if ticket.customer_unread:
        ticket.customer_unread = False
        ticket.save(update_fields=["customer_unread"])
    return ticket


def seed_person_lookup(external_id):
    return get_object_or_404(
        CustomerPerson.objects.select_related("organization", "organization__distributor"),
        external_id=external_id, is_active=True, organization__is_listed=True,
    )


def seed_person(data):
    organization = get_object_or_404(
        CustomerOrganization, external_id=data["organization_external_id"], is_listed=True,
    )
    person, _ = CustomerPerson.objects.update_or_create(
        external_id=data["external_id"],
        defaults={
            "organization": organization,
            "name": data["name"],
            "email": data["email"].strip().lower(),
            "phone": data.get("phone", ""),
            "role": data.get("role", ""),
            "is_active": data.get("is_active", True),
        },
    )
    return person


def next_ticket_number():
    last = Ticket.objects.aggregate(Max("number"))["number__max"] or 1000
    return last + 1


@transaction.atomic
def seed_ticket(data):
    person = get_object_or_404(
        CustomerPerson.objects.select_related("organization", "organization__distributor"),
        external_id=data["person_external_id"],
    )
    organization = person.organization
    distributor = organization.distributor
    if data.get("owner") == "ff360" or distributor is None:
        origin = distributor
        owner = None
    else:
        origin = distributor
        owner = distributor
    status = data.get("status") or Ticket.Status.NEW
    solved_at = None
    if status == Ticket.Status.SOLVED:
        days = data.get("solved_days_ago") or 0
        solved_at = timezone.now() - timedelta(days=days)
    ticket = Ticket.objects.create(
        customer=organization,
        person=person,
        origin=origin,
        owner=owner,
        number=next_ticket_number(),
        subject=data.get("subject") or "",
        status=status,
        product=data.get("product") or "",
        origin_app=data.get("origin_app") or "",
        origin_page=data.get("origin_page") or "",
        origin_job=data.get("origin_job") or "",
        last_reply=data.get("last_reply") or "",
        customer_unread=data.get("customer_unread") or False,
        solved_at=solved_at,
        email_token=secrets.token_hex(16),
    )
    return ticket
