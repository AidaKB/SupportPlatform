from django.db.models import Count, Max, Q
from django.shortcuts import get_object_or_404
from rest_framework.exceptions import PermissionDenied, ValidationError

from .models import CustomerOrganization, Distributor, Role, Ticket

FINISHED = [Ticket.Status.SOLVED, Ticket.Status.CLOSED]
PAGE_SIZE = 50


def visible_customers(actor):
    customers = CustomerOrganization.objects.filter(is_listed=True).select_related("distributor")
    if actor.role in (Role.FF360_ADMIN, Role.FF360_AGENT):
        return customers
    if actor.distributor_id:
        return customers.filter(distributor_id=actor.distributor_id)
    raise PermissionDenied()


def annotate_customers(actor, customers):
    visible = Ticket.visible_to(actor)
    return customers.annotate(
        open_tickets=Count(
            "tickets",
            filter=Q(tickets__in=visible) & ~Q(tickets__status__in=FINISHED),
            distinct=True,
        ),
        last_contact=Max("tickets__last_activity_at", filter=Q(tickets__in=visible)),
    )


def filter_customers(customers, params):
    search = (params.get("search") or "").strip()
    if search:
        customers = customers.filter(Q(name__icontains=search) | Q(owner_name__icontains=search))
    product = params.get("product")
    if product:
        if product not in CustomerOrganization.Product.values:
            raise ValidationError({"product": "Use cms or tile_design."})
        customers = customers.filter(products__contains=[product])
    if params.get("no_distributor") in ("1", "true", "True"):
        customers = customers.filter(distributor__isnull=True)
    elif params.get("distributor"):
        customers = customers.filter(distributor_id=params.get("distributor"))
    return customers.order_by("name", "pk")


def page_customers(customers, params):
    try:
        page = max(int(params.get("page") or 1), 1)
        page_size = min(max(int(params.get("page_size") or PAGE_SIZE), 1), 100)
    except ValueError as error:
        raise ValidationError("Use numeric page and page_size.") from error
    total = customers.count()
    start = (page - 1) * page_size
    return {
        "count": total,
        "page": page,
        "page_size": page_size,
        "results": list(customers[start:start + page_size]),
    }


def customer_or_404(actor, pk):
    return get_object_or_404(annotate_customers(actor, visible_customers(actor)), pk=pk)


def resolve_distributor(distributor_id):
    if distributor_id is None:
        return None
    company = Distributor.objects.filter(pk=distributor_id, is_active=True).first()
    if company is None:
        raise ValidationError({"distributor_id": "Choose an active distributor, or none."})
    return company


def set_distributor(actor, customer_ids, distributor_id):
    if actor.role != Role.FF360_ADMIN:
        raise PermissionDenied()
    company = resolve_distributor(distributor_id)
    customers = list(CustomerOrganization.objects.filter(pk__in=customer_ids, is_listed=True))
    if len(customers) != len(set(customer_ids)):
        raise ValidationError({"customer_ids": "One or more organizations were not found."})
    CustomerOrganization.objects.filter(pk__in=customer_ids).update(distributor=company)
    return customers


def seed_customer(data):
    customer, _ = CustomerOrganization.objects.update_or_create(
        external_id=data["external_id"],
        defaults={
            "name": data["name"],
            "owner_name": data.get("owner_name", ""),
            "products": data.get("products", []),
            "is_listed": data.get("is_listed", True),
        },
    )
    return customer
