from django.conf import settings
from django.http import FileResponse
from drf_spectacular.utils import extend_schema
from rest_framework.exceptions import PermissionDenied
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response

from . import ticket_serializers as schema
from . import ticket_services as service
from .help_auth import person_from_request
from .help_views import HELP_TOKEN, HelpView, require_debug_admin
from .models import Role, SavedReply, TicketFile
from .views import AuthView


def request_files(request):
    return request.FILES.getlist("files") or request.FILES.getlist("file")


class HelpChatStart(HelpView):
    parser_classes = [JSONParser, MultiPartParser, FormParser]

    @extend_schema(parameters=[HELP_TOKEN], request=schema.TicketStart, responses={201: schema.TicketChatRead})
    def post(self, request):
        form = schema.TicketStart(data=request.data)
        form.is_valid(raise_exception=True)
        ticket = service.start_chat(self.person(request), form.validated_data, request_files(request))
        return Response(service.customer_detail(ticket), status=201)


class HelpChatMessage(HelpView):
    parser_classes = [JSONParser, MultiPartParser, FormParser]

    @extend_schema(parameters=[HELP_TOKEN], request=schema.TicketMessageWrite, responses={201: schema.TicketChatRead})
    def post(self, request, ticket_id):
        person = self.person(request)
        ticket = person.tickets.filter(pk=ticket_id).first()
        if ticket is None:
            from rest_framework.exceptions import NotFound
            raise NotFound()
        form = schema.TicketMessageWrite(data=request.data)
        form.is_valid(raise_exception=True)
        ticket = service.reopen_or_new(
            person, ticket, form.validated_data["body"], request_files(request),
            form.validated_data["client_id"], {},
        )
        return Response(service.customer_detail(ticket), status=201)


class HelpChatRating(HelpView):
    @extend_schema(parameters=[HELP_TOKEN], request=schema.TicketRatingWrite, responses=schema.TicketChatRead)
    def post(self, request, ticket_id):
        person = self.person(request)
        ticket = person.tickets.filter(pk=ticket_id).first()
        if ticket is None:
            from rest_framework.exceptions import NotFound
            raise NotFound()
        form = schema.TicketRatingWrite(data=request.data)
        form.is_valid(raise_exception=True)
        ticket = service.set_rating(person, ticket, form.validated_data["rating"])
        return Response(service.customer_detail(ticket))


class HelpChatPopup(HelpView):
    @extend_schema(parameters=[HELP_TOKEN], request=schema.TicketPopupWrite, responses=schema.TicketPopupRead)
    def post(self, request, ticket_id):
        person = self.person(request)
        ticket = person.tickets.filter(pk=ticket_id).first()
        if ticket is None:
            from rest_framework.exceptions import NotFound
            raise NotFound()
        form = schema.TicketPopupWrite(data=request.data)
        form.is_valid(raise_exception=True)
        ticket = service.set_popup(person, ticket, form.validated_data["open"])
        return Response({"id": ticket.pk, "popup_open": ticket.popup_open})


class TicketDetail(AuthView):
    @extend_schema(responses=schema.TicketPageRead)
    def get(self, request, ticket_id):
        ticket = service.ticket_or_404(request.user, ticket_id)
        return Response(service.agent_detail(request.user, ticket))

    @extend_schema(request=schema.TicketStatusWrite, responses=schema.TicketPageRead)
    def patch(self, request, ticket_id):
        ticket = service.ticket_or_404(request.user, ticket_id)
        form = schema.TicketStatusWrite(data=request.data)
        form.is_valid(raise_exception=True)
        if "status" in form.validated_data:
            ticket = service.set_status(request.user, ticket, form.validated_data["status"])
        if "assignee_id" in form.validated_data:
            ticket = service.assign_ticket(request.user, ticket, form.validated_data["assignee_id"])
        return Response(service.agent_detail(request.user, ticket))


class TicketMessage(AuthView):
    parser_classes = [JSONParser, MultiPartParser, FormParser]

    @extend_schema(request=schema.TicketMessageWrite, responses={201: schema.TicketPageRead})
    def post(self, request, ticket_id):
        ticket = service.ticket_or_404(request.user, ticket_id)
        form = schema.TicketMessageWrite(data=request.data)
        form.is_valid(raise_exception=True)
        ticket = service.add_agent_entry(
            request.user, ticket, form.validated_data["body"], request_files(request),
            internal=form.validated_data["internal"], client_id=form.validated_data["client_id"],
        )
        return Response(service.agent_detail(request.user, ticket), status=201)


class SavedReplyList(AuthView):
    @extend_schema(responses=schema.SavedReplyRead(many=True))
    def get(self, request):
        return Response(service.saved_reply_rows(request.user))

    @extend_schema(request=schema.SavedReplyWrite, responses={201: schema.SavedReplyRead})
    def post(self, request):
        form = schema.SavedReplyWrite(data=request.data)
        form.is_valid(raise_exception=True)
        admin = request.user.role in (Role.FF360_ADMIN, Role.DISTRIBUTOR_ADMIN)
        scope = form.validated_data.get("scope") or ("shared" if admin else "personal")
        if scope == "shared" and not admin:
            raise PermissionDenied()
        reply = SavedReply.objects.create(
            distributor=request.user.distributor,
            owner=None if scope == "shared" else request.user,
            title=form.validated_data["title"],
            body=form.validated_data["body"],
            created_by=request.user,
        )
        return Response({
            "id": reply.pk, "title": reply.title, "body": reply.body, "scope": scope,
        }, status=201)


class TicketFileDownload(AuthView):
    @extend_schema(responses={200: bytes})
    def get(self, request, file_id):
        item = TicketFile.objects.select_related("entry", "entry__ticket").filter(pk=file_id).first()
        if item is None or not Ticket.visible_to(request.user).filter(pk=item.entry.ticket_id).exists():
            raise PermissionDenied()
        return FileResponse(item.file.open("rb"), as_attachment=True, filename=item.original_name)


class HelpFileDownload(HelpView):
    @extend_schema(parameters=[HELP_TOKEN], responses={200: bytes})
    def get(self, request, file_id):
        person = person_from_request(request)
        item = TicketFile.objects.select_related("entry", "entry__ticket").filter(pk=file_id).first()
        if (
            item is None
            or item.entry.ticket.person_id != person.pk
            or item.entry.kind == "note"
        ):
            raise PermissionDenied()
        return FileResponse(item.file.open("rb"), as_attachment=True, filename=item.original_name)


class TicketEmailDebug(AuthView):
    @extend_schema(request=schema.TicketEmailWrite, responses=schema.TicketChatRead)
    def post(self, request):
        require_debug_admin(request)
        form = schema.TicketEmailWrite(data=request.data)
        form.is_valid(raise_exception=True)
        ticket = service.inbound_email(form.validated_data["token"], form.validated_data["body"])
        return Response(service.customer_detail(ticket))
