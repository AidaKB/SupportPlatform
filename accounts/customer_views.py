from django.conf import settings
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response

from . import customer_serializers as schema
from . import customer_services as service
from .models import Role
from .team_views import FF360AdminOnly
from .views import AuthView

CUSTOMER_FILTERS = [
    OpenApiParameter("search", str, required=False),
    OpenApiParameter("distributor", int, required=False),
    OpenApiParameter("product", str, required=False),
    OpenApiParameter("no_distributor", bool, required=False),
    OpenApiParameter("page", int, required=False),
    OpenApiParameter("page_size", int, required=False),
]


class CustomerList(AuthView):
    @extend_schema(parameters=CUSTOMER_FILTERS, responses=schema.CustomerPage)
    def get(self, request):
        customers = service.filter_customers(
            service.annotate_customers(request.user, service.visible_customers(request.user)),
            request.query_params,
        )
        page = service.page_customers(customers, request.query_params)
        page["results"] = schema.CustomerRead(page["results"], many=True).data
        return Response(page)

    @extend_schema(request=schema.CustomerSeed, responses={201: schema.CustomerRead})
    def post(self, request):
        if not settings.DEBUG or request.user.role != Role.FF360_ADMIN:
            raise PermissionDenied()
        form = schema.CustomerSeed(data=request.data)
        form.is_valid(raise_exception=True)
        customer = service.seed_customer(form.validated_data)
        return Response(schema.CustomerRead(service.customer_or_404(request.user, customer.pk)).data, status=201)


class CustomerDetails(AuthView):
    @extend_schema(responses=schema.CustomerRead)
    def get(self, request, customer_id):
        return Response(schema.CustomerRead(service.customer_or_404(request.user, customer_id)).data)

    @extend_schema(request=schema.AssignDistributor, responses=schema.CustomerRead)
    def patch(self, request, customer_id):
        form = schema.AssignDistributor(data=request.data)
        form.is_valid(raise_exception=True)
        service.set_distributor(request.user, [customer_id], form.validated_data["distributor_id"])
        return Response(schema.CustomerRead(service.customer_or_404(request.user, customer_id)).data)


class CustomerAssignMany(AuthView):
    permission_classes = [FF360AdminOnly]

    @extend_schema(request=schema.AssignMany, responses=schema.CustomerRead(many=True))
    def post(self, request):
        form = schema.AssignMany(data=request.data)
        form.is_valid(raise_exception=True)
        service.set_distributor(
            request.user, form.validated_data["customer_ids"], form.validated_data["distributor_id"],
        )
        customers = service.annotate_customers(
            request.user,
            service.visible_customers(request.user).filter(pk__in=form.validated_data["customer_ids"]),
        )
        return Response(schema.CustomerRead(customers, many=True).data)
