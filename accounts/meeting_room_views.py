from django.conf import settings
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from .help_auth import person_from_request
from .help_views import HELP_TOKEN, HelpView
from .meeting_invite import (
    agent_free_times, cancel_meeting, change_meeting_time, change_times_payload, meet_now,
    meeting_by_token, schedule_from_ticket,
)
from .meeting_room import (
    add_chat, add_drawing, attach_debug_recording, clear_drawings, closes_at, decide_lobby, end_for_all,
    invite_person, join_window, join_with_agent, join_with_help, join_with_link, leave_meeting,
    lobby_status, refresh_room, room_payload, save_summary, set_customer_draw, set_share, start_recording,
    stop_drawing, stop_recording, ticket_meetings, undo_drawing,
)
from .meeting_services import meeting_payload
from .models import Meeting, Role
from .ticket_services import ticket_or_404
from .views import AuthView


class JoinWrite(serializers.Serializer):
    name = serializers.CharField(required=False, allow_blank=True)


class ChangeWrite(serializers.Serializer):
    start = serializers.CharField()
    customer_time_zone = serializers.CharField(required=False, allow_blank=True)


class ScheduleWrite(serializers.Serializer):
    start = serializers.CharField()
    about = serializers.CharField(required=False, allow_blank=True)
    email = serializers.EmailField(required=False)
    customer_time_zone = serializers.CharField(required=False, allow_blank=True)


class LobbyWrite(serializers.Serializer):
    admit = serializers.BooleanField()


class InviteWrite(serializers.Serializer):
    email = serializers.EmailField()
    name = serializers.CharField(required=False, allow_blank=True)
    ff360 = serializers.BooleanField(required=False, default=False)


class ChatWrite(serializers.Serializer):
    body = serializers.CharField()


class DrawWrite(serializers.Serializer):
    tool = serializers.CharField()
    color = serializers.CharField()
    data = serializers.JSONField(required=False)


class ShareWrite(serializers.Serializer):
    mode = serializers.CharField(required=False, allow_blank=True)
    phone = serializers.BooleanField(required=False, default=False)


class DrawSwitch(serializers.Serializer):
    allowed = serializers.BooleanField()


class SummaryWrite(serializers.Serializer):
    summary = serializers.CharField(required=False, allow_blank=True)


class DebugRecordWrite(serializers.Serializer):
    recording = serializers.CharField(required=False, allow_blank=True)
    transcript = serializers.CharField(required=False, allow_blank=True)


def meeting_or_404(meeting_id):
    meeting = Meeting.objects.select_related("ticket", "person", "agent", "ticket__owner", "ticket__origin").filter(pk=meeting_id).first()
    if meeting is None:
        raise ValidationError({"meeting": "This meeting link is not valid."})
    return meeting


def help_person(request):
    try:
        return person_from_request(request)
    except Exception:
        return None


class HelpMeetingJoin(HelpView):
    @extend_schema(parameters=[HELP_TOKEN], responses={200: dict})
    def get(self, request, meeting_id):
        meeting = meeting_or_404(meeting_id)
        if meeting.person_id != self.person(request).pk:
            raise PermissionDenied()
        zone = meeting.person.time_zone
        refresh_room(meeting)
        state, message = join_window(meeting, zone_name=zone)
        payload = meeting_payload(meeting, zone)
        payload.update({"state": state, "message": message, "join_opens_note": message})
        if state == "open" and meeting.room_opened_at:
            payload["room"] = room_payload(meeting)
        return Response(payload)

    @extend_schema(parameters=[HELP_TOKEN], responses={200: dict})
    def post(self, request, meeting_id):
        meeting = meeting_or_404(meeting_id)
        return Response(join_with_help(self.person(request), meeting))


class LinkMeeting(APIView):
    permission_classes = [AllowAny]

    @extend_schema(responses={200: dict})
    def get(self, request, token):
        meeting, moved = meeting_by_token(token)
        if moved:
            return Response({"state": "moved", "message": "The meeting moved"}, status=400)
        refresh_room(meeting)
        state, message = join_window(meeting)
        return Response({
            "state": state,
            "message": message,
            "agent": meeting.agent.full_name,
            "about": meeting.about,
            "starts_at": meeting.starts_at,
            "closes_at": closes_at(meeting),
        })

    @extend_schema(request=JoinWrite, responses={200: dict})
    def post(self, request, token):
        form = JoinWrite(data=request.data)
        form.is_valid(raise_exception=True)
        user = request.user if request.user.is_authenticated else None
        return Response(join_with_link(token, form.validated_data.get("name"), help_person(request), user))


class LinkMeetingChange(APIView):
    permission_classes = [AllowAny]

    @extend_schema(responses={200: dict})
    def get(self, request, token):
        meeting, moved = meeting_by_token(token)
        if moved:
            raise ValidationError({"meeting": "The meeting moved"})
        return Response(change_times_payload(meeting))

    @extend_schema(request=ChangeWrite, responses={200: dict})
    def post(self, request, token):
        meeting, moved = meeting_by_token(token)
        if moved:
            raise ValidationError({"meeting": "The meeting moved"})
        form = ChangeWrite(data=request.data)
        form.is_valid(raise_exception=True)
        meeting = change_meeting_time(meeting, form.validated_data["start"], form.validated_data.get("customer_time_zone"))
        return Response(meeting_payload(meeting, meeting.person.time_zone))


class LinkMeetingCancel(APIView):
    permission_classes = [AllowAny]

    @extend_schema(responses={200: dict})
    def post(self, request, token):
        meeting, moved = meeting_by_token(token)
        if moved:
            raise ValidationError({"meeting": "The meeting moved"})
        meeting = cancel_meeting(meeting, meeting.person.name)
        return Response({"status": meeting.status, "message": f"Cancelled by {meeting.cancelled_by} · Book another"})


class LobbyStatus(APIView):
    permission_classes = [AllowAny]

    @extend_schema(responses={200: dict})
    def get(self, request, lobby_token):
        return Response(lobby_status(lobby_token))


class AgentMeetingJoin(AuthView):
    @extend_schema(responses={200: dict})
    def get(self, request, meeting_id):
        meeting = meeting_or_404(meeting_id)
        invited = meeting.people.filter(user=request.user).exists()
        if not invited:
            ticket_or_404(request.user, meeting.ticket_id)
        refresh_room(meeting)
        state, message = join_window(meeting)
        return Response({"state": state, "message": message, "closes_at": closes_at(meeting), "room": room_payload(meeting) if meeting.room_opened_at else None})

    @extend_schema(responses={200: dict})
    def post(self, request, meeting_id):
        return Response(join_with_agent(request.user, meeting_or_404(meeting_id)))


class AgentLobbyDecide(AuthView):
    @extend_schema(request=LobbyWrite, responses={200: dict})
    def post(self, request, meeting_id, person_id):
        form = LobbyWrite(data=request.data)
        form.is_valid(raise_exception=True)
        return Response(decide_lobby(request.user, meeting_or_404(meeting_id), person_id, form.validated_data["admit"]))


class AgentMeetingInvite(AuthView):
    @extend_schema(request=InviteWrite, responses={200: dict})
    def post(self, request, meeting_id):
        form = InviteWrite(data=request.data)
        form.is_valid(raise_exception=True)
        data = form.validated_data
        return Response(invite_person(request.user, meeting_or_404(meeting_id), data["email"], data.get("name") or "", data.get("ff360")))


class MeetingLeave(APIView):
    permission_classes = [AllowAny]

    @extend_schema(responses={200: dict})
    def post(self, request, meeting_id):
        meeting = meeting_or_404(meeting_id)
        return Response(leave_meeting(
            meeting,
            user=request.user if request.user.is_authenticated else None,
            person=help_person(request),
            lobby_token=request.data.get("lobby_token") or "",
        ))


class MeetingEnd(AuthView):
    @extend_schema(responses={200: dict})
    def post(self, request, meeting_id):
        meeting = end_for_all(request.user, meeting_or_404(meeting_id))
        return Response({"status": meeting.status, "ended_at": meeting.ended_at})


class MeetingChatView(APIView):
    permission_classes = [AllowAny]

    @extend_schema(request=ChatWrite, responses={201: dict})
    def post(self, request, meeting_id):
        form = ChatWrite(data=request.data)
        form.is_valid(raise_exception=True)
        meeting = meeting_or_404(meeting_id)
        name = request.user.full_name if request.user.is_authenticated else (help_person(request).name if help_person(request) else request.data.get("name") or "Guest")
        item = add_chat(meeting, name, form.validated_data["body"])
        return Response({"id": item.pk, "author_name": item.author_name, "body": item.body}, status=201)


class MeetingShare(HelpView):
    @extend_schema(parameters=[HELP_TOKEN], request=ShareWrite, responses={200: dict})
    def post(self, request, meeting_id):
        form = ShareWrite(data=request.data)
        form.is_valid(raise_exception=True)
        meeting = meeting_or_404(meeting_id)
        if meeting.person_id != self.person(request).pk:
            raise PermissionDenied()
        return Response(set_share(meeting, form.validated_data.get("mode") or "", form.validated_data.get("phone")))


class MeetingStopShare(HelpView):
    @extend_schema(parameters=[HELP_TOKEN], responses={200: dict})
    def post(self, request, meeting_id):
        meeting = meeting_or_404(meeting_id)
        if meeting.person_id != self.person(request).pk:
            raise PermissionDenied()
        return Response(set_share(meeting, ""))


class MeetingStopDraw(HelpView):
    @extend_schema(parameters=[HELP_TOKEN], responses={200: dict})
    def post(self, request, meeting_id):
        meeting = meeting_or_404(meeting_id)
        if meeting.person_id != self.person(request).pk:
            raise PermissionDenied()
        return Response(stop_drawing(meeting))


class MeetingDraw(APIView):
    permission_classes = [AllowAny]

    @extend_schema(request=DrawWrite, responses={200: dict})
    def post(self, request, meeting_id):
        form = DrawWrite(data=request.data)
        form.is_valid(raise_exception=True)
        meeting = meeting_or_404(meeting_id)
        person = help_person(request)
        customer = person is not None
        name = person.name if person else (request.user.full_name if request.user.is_authenticated else "Guest")
        if not customer and not request.user.is_authenticated:
            raise PermissionDenied()
        return Response(add_drawing(
            meeting, name, form.validated_data["tool"], form.validated_data["color"],
            form.validated_data.get("data") or {}, customer=customer,
        ))


class MeetingDrawSwitch(AuthView):
    @extend_schema(request=DrawSwitch, responses={200: dict})
    def post(self, request, meeting_id):
        form = DrawSwitch(data=request.data)
        form.is_valid(raise_exception=True)
        return Response(set_customer_draw(request.user, meeting_or_404(meeting_id), form.validated_data["allowed"]))


class MeetingUndo(AuthView):
    @extend_schema(responses={200: dict})
    def post(self, request, meeting_id):
        join_with_agent(request.user, meeting_or_404(meeting_id))
        return Response(undo_drawing(meeting_or_404(meeting_id)))


class MeetingClear(AuthView):
    @extend_schema(responses={200: dict})
    def post(self, request, meeting_id):
        join_with_agent(request.user, meeting_or_404(meeting_id))
        return Response(clear_drawings(meeting_or_404(meeting_id)))


class MeetingRecord(AuthView):
    @extend_schema(responses={200: dict})
    def post(self, request, meeting_id):
        meeting = meeting_or_404(meeting_id)
        join_with_agent(request.user, meeting)
        return Response(start_recording(meeting, request.user))


class MeetingStopRecord(AuthView):
    @extend_schema(responses={200: dict})
    def post(self, request, meeting_id):
        meeting = meeting_or_404(meeting_id)
        join_with_agent(request.user, meeting)
        return Response(stop_recording(meeting))


class MeetingSummary(AuthView):
    @extend_schema(request=SummaryWrite, responses={200: dict})
    def post(self, request, meeting_id):
        form = SummaryWrite(data=request.data)
        form.is_valid(raise_exception=True)
        return Response(save_summary(request.user, meeting_or_404(meeting_id), form.validated_data.get("summary")))


class TicketMeetNow(AuthView):
    @extend_schema(responses={201: dict})
    def post(self, request, ticket_id):
        ticket = ticket_or_404(request.user, ticket_id)
        meeting = meet_now(request.user, ticket)
        return Response(meeting_payload(meeting, meeting.person.time_zone), status=201)


class TicketSchedule(AuthView):
    @extend_schema(responses={200: dict})
    def get(self, request, ticket_id):
        ticket = ticket_or_404(request.user, ticket_id)
        return Response(agent_free_times(request.user, ticket))

    @extend_schema(request=ScheduleWrite, responses={201: dict})
    def post(self, request, ticket_id):
        ticket = ticket_or_404(request.user, ticket_id)
        form = ScheduleWrite(data=request.data)
        form.is_valid(raise_exception=True)
        data = form.validated_data
        meeting = schedule_from_ticket(
            request.user, ticket, data["start"], data.get("about"), data.get("email"), data.get("customer_time_zone"),
        )
        return Response(meeting_payload(meeting, meeting.person.time_zone), status=201)


class TicketMeetingChange(AuthView):
    @extend_schema(request=ChangeWrite, responses={200: dict})
    def post(self, request, meeting_id):
        meeting = meeting_or_404(meeting_id)
        ticket_or_404(request.user, meeting.ticket_id)
        form = ChangeWrite(data=request.data)
        form.is_valid(raise_exception=True)
        meeting = change_meeting_time(meeting, form.validated_data["start"], form.validated_data.get("customer_time_zone"))
        return Response(meeting_payload(meeting, meeting.person.time_zone))


class TicketMeetingCancel(AuthView):
    @extend_schema(responses={200: dict})
    def post(self, request, meeting_id):
        meeting = meeting_or_404(meeting_id)
        ticket_or_404(request.user, meeting.ticket_id)
        meeting = cancel_meeting(meeting, request.user.full_name)
        return Response({"status": meeting.status, "message": f"Cancelled by {meeting.cancelled_by} · Book another"})


class DebugMeetingRecord(AuthView):
    @extend_schema(request=DebugRecordWrite, responses={200: dict})
    def post(self, request, meeting_id):
        if not settings.DEBUG or request.user.role != Role.FF360_ADMIN:
            raise PermissionDenied()
        form = DebugRecordWrite(data=request.data)
        form.is_valid(raise_exception=True)
        return Response(attach_debug_recording(
            meeting_or_404(meeting_id), form.validated_data.get("recording"), form.validated_data.get("transcript"),
        ))
