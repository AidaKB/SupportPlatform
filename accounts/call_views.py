from django.utils.dateparse import parse_datetime
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response

from . import call_services
from .help_views import HELP_SIDE, HELP_TOKEN, HelpView
from .models import CallLog, CustomerOrganization, FieldFlow360Hours, Role
from .ticket_services import ticket_or_404
from .views import AuthView


class HelpSide(serializers.Serializer):
    side = serializers.ChoiceField(choices=["distributor", "ff360"])


class CallbackWrite(HelpSide):
    phone = serializers.CharField()
    when = serializers.CharField(required=False, allow_blank=True, default="asap")
    about = serializers.CharField()


class CallWrite(serializers.Serializer):
    person_id = serializers.IntegerField(min_value=1)
    ticket_id = serializers.IntegerField(min_value=1, required=False)
    direction = serializers.CharField()
    when = serializers.CharField(required=False, allow_blank=True)
    length_minutes = serializers.IntegerField(min_value=0, required=False)
    talked = serializers.BooleanField()
    notes = serializers.CharField(required=False, allow_blank=True, default="")
    result = serializers.CharField()

    def validate(self, attrs):
        if attrs.get("when"):
            moment = parse_datetime(attrs["when"])
            if moment is None:
                raise serializers.ValidationError({"when": "Use a date and time."})
            attrs["when"] = moment
        return attrs


class CallEdit(serializers.Serializer):
    talked = serializers.BooleanField(required=False)
    notes = serializers.CharField(required=False, allow_blank=True)
    result = serializers.CharField(required=False, allow_blank=True)
    length_minutes = serializers.IntegerField(min_value=0, required=False)


class PhoneWrite(serializers.Serializer):
    phone = serializers.CharField(required=False, allow_blank=True)
    phone_note = serializers.CharField(required=False, allow_blank=True, max_length=255)
    closed_message = serializers.CharField(required=False, allow_blank=True, max_length=255)
    busy_message = serializers.CharField(required=False, allow_blank=True, max_length=255)


class HelpCallScreen(HelpView):
    @extend_schema(parameters=[HELP_TOKEN, HELP_SIDE], responses={200: dict})
    def get(self, request):
        form = HelpSide(data=request.query_params)
        form.is_valid(raise_exception=True)
        return Response(call_services.call_screen(self.person(request), form.validated_data["side"]))


class HelpCallNow(HelpView):
    @extend_schema(parameters=[HELP_TOKEN], request=HelpSide, responses={201: dict})
    def post(self, request):
        form = HelpSide(data=request.data)
        form.is_valid(raise_exception=True)
        payload = call_services.press_call_now(self.person(request), form.validated_data["side"])
        return Response(payload, status=201 if payload["created"] else 200)


class HelpCallback(HelpView):
    @extend_schema(parameters=[HELP_TOKEN], request=CallbackWrite, responses={201: dict})
    def post(self, request):
        form = CallbackWrite(data=request.data)
        form.is_valid(raise_exception=True)
        payload = call_services.request_callback(
            self.person(request), form.validated_data["side"], form.validated_data["phone"],
            form.validated_data["when"], form.validated_data["about"],
        )
        return Response(payload, status=201 if payload["created"] else 200)


class CallList(AuthView):
    @extend_schema(responses={200: dict})
    def get(self, request):
        call_services.require_distributor(request.user)
        people = [
            {"id": person.pk, "name": person.name, "organization": person.organization.name, "phone": person.phone}
            for person in call_services.own_people(request.user).order_by("organization__name", "name")
        ]
        return Response({"customers": people})

    @extend_schema(request=CallWrite, responses={201: dict})
    def post(self, request):
        form = CallWrite(data=request.data)
        form.is_valid(raise_exception=True)
        log = call_services.log_call(request.user, form.validated_data)
        return Response(call_services.log_payload(log), status=201)


class CallDetail(AuthView):
    def log(self, request, call_id):
        log = CallLog.objects.select_related("ticket", "ticket__person", "entry", "author").filter(pk=call_id).first()
        if log is None or log.ticket.origin_id != request.user.distributor_id:
            from rest_framework.exceptions import NotFound
            raise NotFound()
        return log

    @extend_schema(request=CallEdit, responses={200: dict})
    def patch(self, request, call_id):
        form = CallEdit(data=request.data)
        form.is_valid(raise_exception=True)
        log = call_services.edit_call(request.user, self.log(request, call_id), form.validated_data)
        return Response(call_services.log_payload(log))

    @extend_schema(responses={204: None})
    def delete(self, request, call_id):
        call_services.delete_call(request.user, self.log(request, call_id))
        return Response(status=204)


class TicketDial(AuthView):
    @extend_schema(responses={200: dict})
    def get(self, request, ticket_id):
        ticket = ticket_or_404(request.user, ticket_id)
        return Response(call_services.dial_sheet(request.user, ticket))


def ff360_phone_payload():
    from .phone_services import quo_configured, service_configured
    record = FieldFlow360Hours.load()
    return {
        "phone": record.phone,
        "connected": record.phone_connected,
        "service_configured": service_configured(),
        "provider": "quo" if quo_configured() else "",
        "closed_message": record.closed_message,
        "busy_message": record.busy_message,
    }


class FieldFlow360Phone(AuthView):
    @extend_schema(responses={200: dict})
    def get(self, request):
        if request.user.distributor_id:
            raise PermissionDenied()
        from .phone_services import phone_desk
        payload = ff360_phone_payload()
        payload.update(phone_desk())
        return Response(payload)

    @extend_schema(request=PhoneWrite, responses={200: dict})
    def patch(self, request):
        if request.user.role != Role.FF360_ADMIN:
            raise PermissionDenied()
        form = PhoneWrite(data=request.data)
        form.is_valid(raise_exception=True)
        record = FieldFlow360Hours.load()
        data = form.validated_data
        if "phone" in data:
            record.phone = call_services.clean_phone(data["phone"])
        for field in ("closed_message", "busy_message"):
            if field in data:
                setattr(record, field, data[field])
        record.save()
        return Response(ff360_phone_payload())


class FieldFlow360PhoneConnect(AuthView):
    @extend_schema(request=None, responses={200: dict})
    def post(self, request):
        if request.user.role != Role.FF360_ADMIN:
            raise PermissionDenied()
        record = FieldFlow360Hours.load()
        if not (record.phone or "").strip():
            from rest_framework.exceptions import ValidationError
            raise ValidationError({"phone": "Enter the FieldFlow360 phone number first."})
        from django.conf import settings
        from .phone_services import service_configured
        if not settings.DEBUG and not service_configured():
            from rest_framework.exceptions import ValidationError
            raise ValidationError({"phone": "The phone service is not configured."})
        record.phone_connected = True
        record.save(update_fields=["phone_connected"])
        return Response(ff360_phone_payload())


class FieldFlow360PhoneDisconnect(AuthView):
    @extend_schema(request=None, responses={200: dict})
    def post(self, request):
        if request.user.role != Role.FF360_ADMIN:
            raise PermissionDenied()
        record = FieldFlow360Hours.load()
        record.phone_connected = False
        record.save(update_fields=["phone_connected"])
        return Response(ff360_phone_payload())


class DistributorPhone(AuthView):
    def company(self, request, distributor_id):
        from .models import Distributor
        from django.shortcuts import get_object_or_404
        company = get_object_or_404(Distributor, pk=distributor_id)
        if request.user.role != Role.FF360_ADMIN and request.user.distributor_id != company.pk:
            raise PermissionDenied()
        return company

    @extend_schema(responses={200: dict})
    def get(self, request, distributor_id):
        company = self.company(request, distributor_id)
        return Response({
            "phone": company.phone,
            "phone_note": company.phone_note,
            "preview": {
                "phone": company.phone,
                "note": company.phone_note,
                "recorded": False,
            },
        })

    @extend_schema(request=PhoneWrite, responses={200: dict})
    def patch(self, request, distributor_id):
        company = self.company(request, distributor_id)
        if request.user.role not in (Role.FF360_ADMIN, Role.DISTRIBUTOR_ADMIN):
            raise PermissionDenied()
        form = PhoneWrite(data=request.data)
        form.is_valid(raise_exception=True)
        data = form.validated_data
        if "phone" in data:
            company.phone = call_services.clean_phone(data["phone"])
        if "phone_note" in data:
            company.phone_note = data["phone_note"]
        company.save()
        return self.get(request, distributor_id)
