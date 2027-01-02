import json

from django.conf import settings
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from .help_views import HELP_TOKEN, HelpView
from .livekit_client import LiveKitError, verify_webhook
from .meeting_room import meeting_ticket_payload
from .meeting_room_views import meeting_or_404
from .models import Role
from .video_services import apply_webhook, join_payload, local_finish
from .views import AuthView


class DebugVideoWrite(serializers.Serializer):
    recording = serializers.CharField(required=False, allow_blank=True)
    transcript = serializers.CharField(required=False, allow_blank=True)


class AgentMeetingVideo(AuthView):
    @extend_schema(responses={200: dict})
    def get(self, request, meeting_id):
        meeting = meeting_or_404(meeting_id)
        return Response(join_payload(meeting, user=request.user))


class HelpMeetingVideo(HelpView):
    @extend_schema(parameters=[HELP_TOKEN], responses={200: dict})
    def get(self, request, meeting_id):
        meeting = meeting_or_404(meeting_id)
        return Response(join_payload(meeting, person=self.person(request)))


class LobbyMeetingVideo(APIView):
    permission_classes = [AllowAny]

    @extend_schema(responses={200: dict})
    def get(self, request, lobby_token):
        from .models import MeetingPerson
        guest = MeetingPerson.objects.select_related("meeting").filter(lobby_token=lobby_token).first()
        if guest is None:
            raise ValidationError({"lobby": "This lobby link is not valid."})
        return Response(join_payload(guest.meeting, lobby_token=lobby_token))


class LiveKitWebhook(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    @extend_schema(request=dict, responses={200: dict})
    def post(self, request):
        raw = request.body or b"{}"
        try:
            verify_webhook(raw, request.headers.get("Authorization", ""))
        except LiveKitError as error:
            raise PermissionDenied(str(error))
        try:
            payload = json.loads(raw.decode() or "{}")
        except ValueError:
            payload = request.data if isinstance(request.data, dict) else {}
        return Response(apply_webhook(payload if isinstance(payload, dict) else {}))


class DebugMeetingVideo(AuthView):
    @extend_schema(request=DebugVideoWrite, responses={200: dict})
    def post(self, request, meeting_id):
        if not settings.DEBUG or request.user.role != Role.FF360_ADMIN:
            raise PermissionDenied()
        form = DebugVideoWrite(data=request.data)
        form.is_valid(raise_exception=True)
        meeting = meeting_or_404(meeting_id)
        item = local_finish(
            meeting,
            form.validated_data.get("recording") or "",
            form.validated_data.get("transcript") or "",
        )
        payload = meeting_ticket_payload(meeting, customer=False)
        payload["debug_recording_id"] = item.pk
        return Response(payload)
