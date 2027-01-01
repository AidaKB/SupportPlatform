import json
import os

from django.conf import settings
from django.core.files.storage import default_storage
from django.http import FileResponse
from django.utils.crypto import constant_time_compare
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import serializers
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.renderers import JSONRenderer
from rest_framework.response import Response
from rest_framework.views import APIView

from . import phone_services, quo_services
from .models import CustomerPerson, PhoneRecording, Role, Ticket
from .retention_services import recording_cutoff, stored_recording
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


PHONE_SECRET_HEADER = "X-Phone-Secret"


class ServiceEventWrite(serializers.Serializer):
    event = serializers.ChoiceField(choices=["incoming", "answered", "ended", "voicemail", "media"])
    call_id = serializers.CharField(max_length=128)
    from_number = serializers.CharField(max_length=64, required=False, allow_blank=True)
    agent_email = serializers.EmailField(required=False, allow_blank=True)
    length_seconds = serializers.IntegerField(min_value=0, max_value=7 * 24 * 3600, required=False)
    recording = serializers.CharField(max_length=255, required=False, allow_blank=True)
    transcript = serializers.CharField(required=False, allow_blank=True)
    summary = serializers.CharField(required=False, allow_blank=True)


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


class PhoneServiceEvent(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    @extend_schema(
        parameters=[OpenApiParameter(PHONE_SECRET_HEADER, str, OpenApiParameter.HEADER, required=True)],
        request=ServiceEventWrite, responses={200: dict, 201: dict},
    )
    def post(self, request):
        if not settings.PHONE_WEBHOOK_SECRET:
            raise PermissionDenied("The phone service is not configured.")
        if not constant_time_compare(request.headers.get(PHONE_SECRET_HEADER, ""), settings.PHONE_WEBHOOK_SECRET):
            raise PermissionDenied()
        form = ServiceEventWrite(data=request.data)
        form.is_valid(raise_exception=True)
        call, created = phone_services.receive_service_event(form.validated_data)
        payload = phone_services.call_payload(call)
        payload["call_id"] = call.provider_call_id
        payload["spoken"] = getattr(call, "spoken", "")
        return Response(payload, status=201 if created else 200)


class QuoEventWrite(serializers.Serializer):
    id = serializers.CharField()
    apiVersion = serializers.CharField()
    createdAt = serializers.DateTimeField()
    type = serializers.ChoiceField(choices=quo_services.EVENTS)
    data = serializers.DictField()


class QuoWebhook(APIView):
    """Receives signed call events from QUO."""
    authentication_classes = []
    permission_classes = [AllowAny]

    @extend_schema(
        parameters=[
            OpenApiParameter(name, str, OpenApiParameter.HEADER, required=True)
            for name in ("webhook-id", "webhook-timestamp", "webhook-signature")
        ],
        request=QuoEventWrite, responses={200: dict},
    )
    def post(self, request):
        # The signature covers the raw bytes, so read them before anything parses the body.
        body = request._request.body
        delivery_id = request.headers.get("webhook-id", "")
        quo_services.verify(
            delivery_id, request.headers.get("webhook-timestamp", ""),
            request.headers.get("webhook-signature", ""), body,
        )
        try:
            event = json.loads(body)
        except ValueError as error:
            raise ValidationError({"body": "Send JSON."}) from error
        return Response(quo_services.receive(delivery_id, event))


class CallRecording(AuthView):
    renderer_classes = [JSONRenderer]

    def perform_content_negotiation(self, request, force=False):
        renderer = self.get_renderers()[0]
        return renderer, renderer.media_type

    @extend_schema(responses={(200, "audio/mpeg"): bytes, (200, "audio/wav"): bytes})
    def get(self, request, call_id, recording_id):
        item = PhoneRecording.objects.select_related("call").filter(pk=recording_id, call_id=call_id).first()
        if item is None:
            raise NotFound()
        call = item.call
        if call.ticket_id:
            if not Ticket.visible_to(request.user).filter(pk=call.ticket_id).exists():
                raise NotFound()
        else:
            phone_services.require_ff360(request.user)
        name = stored_recording(item.file)
        if call.recording_deleted_at or call.started_at <= recording_cutoff() or not name or not default_storage.exists(name):
            raise NotFound()
        return FileResponse(
            default_storage.open(name, "rb"), content_type=item.content_type or "audio/mpeg",
            filename=f"call-{call.pk}-{item.pk}{os.path.splitext(name)[1]}",
        )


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
