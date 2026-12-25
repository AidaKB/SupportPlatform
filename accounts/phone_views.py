from django.conf import settings
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response

from . import phone_services
from .models import CustomerPerson, Role
from .ticket_services import ticket_or_404
from .views import AuthView


class ResultWrite(serializers.Serializer):
    notes = serializers.CharField(required=False, allow_blank=True, default="")
    result = serializers.CharField(required=False, allow_blank=True, default="")


class IncomingWrite(serializers.Serializer):
    from_number = serializers.CharField()
    voicemail = serializers.CharField(required=False, allow_blank=True, default="")


class LinkWrite(serializers.Serializer):
    ticket_number = serializers.IntegerField(required=False)
    person_id = serializers.IntegerField(required=False)
    new_ticket = serializers.BooleanField(required=False, default=False)
    remember = serializers.BooleanField(required=False, default=False)
    not_a_customer = serializers.BooleanField(required=False, default=False)
    call_ids = serializers.ListField(child=serializers.IntegerField(), required=False)


class OutboundWrite(serializers.Serializer):
    ticket_id = serializers.IntegerField(required=False)
    person_id = serializers.IntegerField(required=False)


def require_debug_ff360(request):
    if not settings.DEBUG or request.user.role != Role.FF360_ADMIN:
        raise PermissionDenied()


class PhoneDesk(AuthView):
    @extend_schema(responses={200: dict})
    def get(self, request):
        phone_services.require_ff360(request.user)
        from .call_views import ff360_phone_payload
        payload = ff360_phone_payload()
        payload.update(phone_services.phone_desk())
        return Response(payload)


class LiveCalls(AuthView):
    @extend_schema(responses={200: dict})
    def get(self, request):
        return Response(phone_services.live_for(request.user))


class AnswerCall(AuthView):
    @extend_schema(request=None, responses={200: dict})
    def post(self, request, call_id):
        return Response(phone_services.call_payload(phone_services.answer_call(request.user, call_id)))


class DeclineCall(AuthView):
    @extend_schema(request=None, responses={200: dict})
    def post(self, request, call_id):
        return Response(phone_services.call_payload(phone_services.decline_call(request.user, call_id)))


class EndCall(AuthView):
    @extend_schema(request=None, responses={200: dict})
    def post(self, request, call_id):
        return Response(phone_services.call_payload(phone_services.end_call(request.user, call_id)))


class CallResult(AuthView):
    @extend_schema(request=ResultWrite, responses={200: dict})
    def post(self, request, call_id):
        form = ResultWrite(data=request.data)
        form.is_valid(raise_exception=True)
        call = phone_services.save_result(
            request.user, call_id, form.validated_data["notes"], form.validated_data["result"],
        )
        return Response(phone_services.call_payload(call))


class OutboundCall(AuthView):
    @extend_schema(request=OutboundWrite, responses={201: dict})
    def post(self, request):
        form = OutboundWrite(data=request.data)
        form.is_valid(raise_exception=True)
        ticket = None
        person = None
        if form.validated_data.get("ticket_id"):
            ticket = ticket_or_404(request.user, form.validated_data["ticket_id"])
        elif form.validated_data.get("person_id"):
            person = CustomerPerson.objects.filter(pk=form.validated_data["person_id"], is_active=True).first()
        call = phone_services.start_outbound(request.user, ticket=ticket, person=person)
        return Response(phone_services.call_payload(call), status=201)


class UnmatchedList(AuthView):
    @extend_schema(responses={200: dict})
    def get(self, request):
        phone_services.require_ff360(request.user)
        return Response({"results": phone_services.unmatched_rows()})


class UnmatchedLink(AuthView):
    @extend_schema(request=LinkWrite, responses={200: dict})
    def post(self, request, call_id):
        form = LinkWrite(data=request.data)
        form.is_valid(raise_exception=True)
        call = phone_services.link_unmatched(request.user, call_id, form.validated_data)
        return Response(phone_services.call_payload(call))


class DebugIncoming(AuthView):
    @extend_schema(request=IncomingWrite, responses={201: dict})
    def post(self, request):
        require_debug_ff360(request)
        form = IncomingWrite(data=request.data)
        form.is_valid(raise_exception=True)
        call = phone_services.start_incoming(form.validated_data["from_number"], form.validated_data["voicemail"])
        payload = phone_services.call_payload(call)
        payload["spoken"] = getattr(call, "spoken", "")
        return Response(payload, status=201)
