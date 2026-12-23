from django.conf import settings
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from . import help_serializers as schema
from . import help_services as service
from .help_auth import TOKEN_HEADER, issue_help_token, person_from_request
from .models import Role
from .views import AuthView
from . import ticket_serializers as ticket_schema
from . import ticket_services
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser

HELP_TOKEN = OpenApiParameter(TOKEN_HEADER, str, OpenApiParameter.HEADER, required=True)
HELP_ZONE = OpenApiParameter("customer_time_zone", str, required=False)
HELP_APP = OpenApiParameter("app", str, required=False)
HELP_PAGE = OpenApiParameter("page", str, required=False)
HELP_JOB = OpenApiParameter("job", str, required=False)
HELP_SIDE = OpenApiParameter("side", str, required=True)


class HelpView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def person(self, request):
        return person_from_request(request)


class HelpFallback(HelpView):
    @extend_schema(responses=schema.HelpFallbackRead)
    def get(self, request):
        return Response(service.fallback_payload())


class HelpBootstrap(HelpView):
    @extend_schema(parameters=[HELP_TOKEN, HELP_ZONE, HELP_APP, HELP_PAGE, HELP_JOB], responses=schema.HelpBootstrapRead)
    def get(self, request):
        origin = schema.HelpOrigin(data=request.query_params)
        origin.is_valid(raise_exception=True)
        payload = service.bootstrap(self.person(request), origin.validated_data)
        payload["continue_ticket"] = payload.pop("continue")
        return Response(schema.HelpBootstrapRead(payload).data)


class HelpHow(HelpView):
    @extend_schema(parameters=[HELP_TOKEN, HELP_SIDE, HELP_ZONE], responses=schema.HelpHowRead)
    def get(self, request):
        side = request.query_params.get("side")
        if side not in ("distributor", "ff360"):
            from rest_framework.exceptions import ValidationError
            raise ValidationError({"side": "Use distributor or ff360."})
        person = self.person(request)
        zone = service.customer_zone(request.query_params.get("customer_time_zone"), person)
        payload = service.how_payload(person, side, zone)
        payload["continue_ticket"] = payload.pop("continue")
        return Response(schema.HelpHowRead(payload).data)


class HelpTimeZone(HelpView):
    @extend_schema(parameters=[HELP_TOKEN], request=schema.HelpTimeZoneWrite, responses=schema.HelpTimeZoneRead)
    def patch(self, request):
        form = schema.HelpTimeZoneWrite(data=request.data)
        form.is_valid(raise_exception=True)
        person = self.person(request)
        person.time_zone = form.validated_data["time_zone"]
        person.save(update_fields=["time_zone"])
        return Response({"time_zone": person.time_zone})


class HelpDefault(HelpView):
    @extend_schema(parameters=[HELP_TOKEN, HELP_ZONE], request=schema.HelpDefaultWrite, responses=schema.HelpDefaultRead)
    def patch(self, request):
        form = schema.HelpDefaultWrite(data=request.data)
        form.is_valid(raise_exception=True)
        person = self.person(request)
        organization = service.save_default(
            person, form.validated_data["side"], form.validated_data["save_for_organization"],
        )
        zone = service.customer_zone(request.query_params.get("customer_time_zone"), person)
        return Response({
            "saved": form.validated_data["save_for_organization"],
            "default": service.default_payload(organization, service.active_distributor(organization)),
            "how": service.how_payload(person, form.validated_data["side"], zone),
        })

    @extend_schema(parameters=[HELP_TOKEN], responses=schema.HelpDefaultDeleteRead)
    def delete(self, request):
        person = self.person(request)
        organization = service.clear_default(person)
        return Response({
            "default": None,
            "ask_who": service.active_distributor(organization) is not None,
        })


class HelpConversationList(HelpView):
    parser_classes = [JSONParser, MultiPartParser, FormParser]

    @extend_schema(parameters=[HELP_TOKEN], responses=schema.HelpConversationPage)
    def get(self, request):
        person = self.person(request)
        tickets = service.person_tickets(person).order_by("-last_activity_at", "-pk")
        rows = []
        for ticket in tickets:
            row = service.conversation_row(ticket)
            row["with_side"] = row.pop("with")
            rows.append(row)
        return Response(schema.HelpConversationPage({"count": tickets.count(), "results": rows}).data)

    @extend_schema(parameters=[HELP_TOKEN], request=ticket_schema.TicketStart, responses={201: ticket_schema.TicketChatRead})
    def post(self, request):
        form = ticket_schema.TicketStart(data=request.data)
        form.is_valid(raise_exception=True)
        files = request.FILES.getlist("files") or request.FILES.getlist("file")
        ticket = ticket_services.start_chat(self.person(request), form.validated_data, files)
        return Response(ticket_services.customer_detail(ticket), status=201)


class HelpConversationDetail(HelpView):
    @extend_schema(parameters=[HELP_TOKEN], responses=schema.HelpConversationRead)
    def get(self, request, ticket_id):
        ticket = service.conversation_or_404(self.person(request), ticket_id)
        return Response(service.conversation_detail(ticket))


def require_debug_admin(request):
    if not settings.DEBUG or request.user.role != Role.FF360_ADMIN:
        raise PermissionDenied()


class HelpPersonSeed(AuthView):
    @extend_schema(request=schema.HelpPersonSeed, responses={201: schema.HelpPersonRead})
    def post(self, request):
        require_debug_admin(request)
        form = schema.HelpPersonSeed(data=request.data)
        form.is_valid(raise_exception=True)
        person = service.seed_person(form.validated_data)
        return Response({
            "id": person.pk,
            "external_id": person.external_id,
            "name": person.name,
            "email": person.email,
            "organization_id": person.organization_id,
        }, status=201)


class HelpSessionSeed(AuthView):
    @extend_schema(request=schema.HelpSessionSeed, responses=schema.HelpSessionRead)
    def post(self, request):
        require_debug_admin(request)
        form = schema.HelpSessionSeed(data=request.data)
        form.is_valid(raise_exception=True)
        person = service.seed_person_lookup(form.validated_data["person_external_id"])
        return Response({"help_token": issue_help_token(person), "person_id": person.pk, "name": person.name})


class HelpTicketSeed(AuthView):
    @extend_schema(request=schema.HelpTicketSeed, responses={201: schema.HelpConversationRead})
    def post(self, request):
        require_debug_admin(request)
        form = schema.HelpTicketSeed(data=request.data)
        form.is_valid(raise_exception=True)
        ticket = service.seed_ticket(form.validated_data)
        payload = service.conversation_detail(ticket)
        payload["with_side"] = payload.pop("with")
        return Response(schema.HelpConversationRead(payload).data, status=201)
