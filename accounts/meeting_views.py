from django.conf import settings
from django.http import HttpResponse
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from . import meeting_services
from .google_calendar import user_from_state as google_user_from_state
from .outlook_calendar import user_from_state as outlook_user_from_state
from .help_views import HELP_TOKEN, HelpView
from .models import Role
from .views import AuthView

HELP_SIDE = OpenApiParameter("side", str, required=True)
HELP_ZONE = OpenApiParameter("customer_time_zone", str, required=False)


class SettingsWrite(serializers.Serializer):
    booking_enabled = serializers.BooleanField(required=False)
    use_team_hours = serializers.BooleanField(required=False)
    meeting_hours = serializers.JSONField(required=False)
    length_minutes = serializers.IntegerField(required=False, min_value=1)
    gap_minutes = serializers.IntegerField(required=False, min_value=0)
    earliest_hours = serializers.IntegerField(required=False, min_value=0)
    furthest_days = serializers.IntegerField(required=False, min_value=1)
    record_every_meeting = serializers.BooleanField(required=False)


class ConnectWrite(serializers.Serializer):
    provider = serializers.ChoiceField(choices=["google", "outlook"])
    account_email = serializers.EmailField(required=False)


class BusyWrite(serializers.Serializer):
    starts_at = serializers.DateTimeField()
    ends_at = serializers.DateTimeField()
    all_day = serializers.BooleanField(required=False, default=False)
    busy = serializers.BooleanField(required=False, default=True)


class BookWrite(serializers.Serializer):
    side = serializers.ChoiceField(choices=["distributor", "ff360"])
    start = serializers.CharField()
    about = serializers.CharField()
    email = serializers.EmailField()
    confirm = serializers.BooleanField(required=False, default=False)
    customer_time_zone = serializers.CharField(required=False, allow_blank=True)


class MeetingSettings(AuthView):
    @extend_schema(responses={200: dict})
    def get(self, request):
        return Response(meeting_services.settings_payload(request.user))

    @extend_schema(request=SettingsWrite, responses={200: dict})
    def patch(self, request):
        form = SettingsWrite(data=request.data)
        form.is_valid(raise_exception=True)
        return Response(meeting_services.save_settings(request.user, form.validated_data))


class CalendarConnect(AuthView):
    @extend_schema(request=ConnectWrite, responses={200: dict})
    def post(self, request):
        form = ConnectWrite(data=request.data)
        form.is_valid(raise_exception=True)
        provider = form.validated_data["provider"]
        email = form.validated_data.get("account_email")
        if not email:
            if provider == "google":
                return Response(meeting_services.start_google_connect(request.user))
            if provider == "outlook":
                return Response(meeting_services.start_outlook_connect(request.user))
        if not settings.DEBUG:
            raise PermissionDenied("Calendar connection is not configured.")
        if not email:
            raise ValidationError({"account_email": "Enter the calendar email."})
        meeting_services.connect_calendar(request.user, provider, email)
        return Response(meeting_services.settings_payload(request.user))


class GoogleCalendarCallback(APIView):
    permission_classes = [AllowAny]

    @extend_schema(responses={200: dict})
    def get(self, request):
        error = request.query_params.get("error")
        if error:
            return HttpResponse("Google Calendar connection was cancelled.", status=400)
        code = request.query_params.get("code")
        state = request.query_params.get("state")
        if not code or not state:
            raise ValidationError({"calendar": "Google did not return a connection code."})
        user = google_user_from_state(state)
        meeting_services.finish_google_connect(user, code)
        return HttpResponse("Google Calendar connected. You can close this tab and return to the portal.")


class OutlookCalendarCallback(APIView):
    permission_classes = [AllowAny]

    @extend_schema(responses={200: dict})
    def get(self, request):
        error = request.query_params.get("error")
        if error:
            return HttpResponse("Outlook Calendar connection was cancelled.", status=400)
        code = request.query_params.get("code")
        state = request.query_params.get("state")
        if not code or not state:
            raise ValidationError({"calendar": "Outlook did not return a connection code."})
        user = outlook_user_from_state(state)
        meeting_services.finish_outlook_connect(user, code)
        return HttpResponse("Outlook Calendar connected. You can close this tab and return to the portal.")


class CalendarDisconnect(AuthView):
    @extend_schema(request=None, responses={200: dict})
    def post(self, request):
        return Response(meeting_services.disconnect_calendar(request.user))


class CalendarBusyWrite(AuthView):
    @extend_schema(request=BusyWrite, responses={201: dict})
    def post(self, request):
        if not settings.DEBUG:
            raise PermissionDenied()
        form = BusyWrite(data=request.data)
        form.is_valid(raise_exception=True)
        from .models import CalendarBusy
        block = CalendarBusy.objects.create(user=request.user, **form.validated_data)
        warning = ""
        if block.busy:
            warning = meeting_services.overlap_warning(request.user, block.starts_at, block.ends_at)
        return Response({"id": block.pk, "warning": warning}, status=201)


class CalendarDrop(AuthView):
    @extend_schema(request=None, responses={200: dict})
    def post(self, request):
        if not settings.DEBUG:
            raise PermissionDenied()
        meeting_services.mark_disconnected(request.user)
        return Response(meeting_services.settings_payload(request.user))


class HelpMeetingTimes(HelpView):
    @extend_schema(parameters=[HELP_TOKEN, HELP_SIDE, HELP_ZONE], responses={200: dict})
    def get(self, request):
        side = request.query_params.get("side")
        if side not in ("distributor", "ff360"):
            from rest_framework.exceptions import ValidationError
            raise ValidationError({"side": "Use distributor or ff360."})
        return Response(meeting_services.offered_times(
            self.person(request), side, request.query_params.get("customer_time_zone"),
        ))


class HelpMeetingBook(HelpView):
    @extend_schema(parameters=[HELP_TOKEN], request=BookWrite, responses={201: dict})
    def post(self, request):
        form = BookWrite(data=request.data)
        form.is_valid(raise_exception=True)
        person = self.person(request)
        zone = form.validated_data.get("customer_time_zone") or person.time_zone
        start = meeting_services.parse_start(form.validated_data["start"], zone)
        meeting = meeting_services.book_meeting(
            person, form.validated_data["side"], start, form.validated_data["about"],
            form.validated_data["email"], form.validated_data["confirm"],
        )
        return Response(meeting_services.meeting_payload(meeting, zone), status=201)
