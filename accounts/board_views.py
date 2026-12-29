from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.response import Response

from . import board_services
from .models import Notification
from .ticket_services import customer_detail, ticket_or_404
from .transfer_services import transfer_by_agent, transfer_by_customer
from .views import AuthView
from .help_views import HELP_TOKEN, HelpView
from rest_framework import serializers


class TransferWrite(serializers.Serializer):
    note = serializers.CharField(required=False, allow_blank=True, default="")
    reason = serializers.CharField(required=False, allow_blank=True, default="")


BOARD_FILTERS = [
    OpenApiParameter("q", str, required=False, description="Search number, customer, email, phone, organization, or chat text."),
    OpenApiParameter("mine", str, required=False, description="Use 1 to show only tickets assigned to you."),
    OpenApiParameter("channel", str, required=False, description="chat, call, call-back, or meeting."),
    OpenApiParameter("product", str, required=False, description="cms or tile_design."),
    OpenApiParameter("agent", int, required=False, description="Assignee user id."),
    OpenApiParameter(
        "distributor", str, required=False,
        description="FieldFlow360 only. Distributor id, or direct.",
    ),
]
BOARD_LIST_FILTERS = BOARD_FILTERS + [
    OpenApiParameter(
        "sort", str, required=False,
        description="number, customer, organization, product, status, agent, distributor, started_with, waiting_since, or last_activity. Prefix with - for descending. Default -last_activity.",
    ),
]


class BoardView(AuthView):
    @extend_schema(parameters=BOARD_FILTERS, responses={200: dict})
    def get(self, request):
        return Response(board_services.board_payload(request.user, request.query_params))


class BoardListView(AuthView):
    @extend_schema(parameters=BOARD_LIST_FILTERS, responses={200: dict})
    def get(self, request):
        return Response({"results": board_services.list_rows(request.user, request.query_params)})


class BoardClosedView(AuthView):
    @extend_schema(
        parameters=BOARD_LIST_FILTERS + [
            OpenApiParameter("page", int, required=False),
            OpenApiParameter("page_size", int, required=False, description="Default 50, at most 100."),
        ],
        responses={200: dict},
    )
    def get(self, request):
        return Response(board_services.closed_page(request.user, request.query_params))


class BoardExportView(AuthView):
    @extend_schema(parameters=BOARD_LIST_FILTERS, responses={200: bytes})
    def get(self, request):
        return board_services.csv_response(request.user, request.query_params)


class TicketTransfer(AuthView):
    @extend_schema(request=TransferWrite, responses={200: dict})
    def post(self, request, ticket_id):
        ticket = ticket_or_404(request.user, ticket_id)
        form = TransferWrite(data=request.data)
        form.is_valid(raise_exception=True)
        ticket = transfer_by_agent(
            request.user, ticket, form.validated_data["note"], form.validated_data["reason"],
        )
        from .ticket_services import agent_detail
        return Response(agent_detail(request.user, ticket))


class HelpTransfer(HelpView):
    @extend_schema(parameters=[HELP_TOKEN], request=None, responses={200: dict})
    def post(self, request, ticket_id):
        person = self.person(request)
        ticket = person.tickets.filter(pk=ticket_id).first()
        if ticket is None:
            from rest_framework.exceptions import NotFound
            raise NotFound()
        ticket = transfer_by_customer(person, ticket)
        return Response(customer_detail(ticket))


class NotificationList(AuthView):
    @extend_schema(responses={200: dict})
    def get(self, request):
        rows = [board_services.notification_payload(item) for item in request.user.notifications.all()[:50]]
        return Response({"results": rows})


class NotificationRead(AuthView):
    @extend_schema(request=None, responses={200: dict})
    def post(self, request, pk):
        item = request.user.notifications.filter(pk=pk).first()
        if item is None:
            from rest_framework.exceptions import NotFound
            raise NotFound()
        if item.read_at is None:
            from django.utils import timezone
            item.read_at = timezone.now()
            item.save(update_fields=["read_at"])
        return Response(board_services.notification_payload(item))
