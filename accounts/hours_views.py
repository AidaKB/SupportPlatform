from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from . import hours_serializers as schema
from . import hours_services as service
from .hours_serializers import validate_time_zone
from .views import AuthView

CUSTOMER_ZONE = OpenApiParameter("customer_time_zone", str, required=False)


def customer_zone(request):
    value = request.query_params.get("customer_time_zone")
    if not value:
        return None
    try:
        return validate_time_zone(value)
    except Exception as error:
        raise ValidationError({"customer_time_zone": "Choose a valid time zone."}) from error


class HoursView(AuthView):
    distributor_from_url = False
    force_ff360 = False

    def target(self, request, write=False, distributor_id=None):
        if self.force_ff360:
            distributor_id = None
            if request.user.distributor_id:
                from rest_framework.exceptions import PermissionDenied
                raise PermissionDenied()
        elif not self.distributor_from_url:
            distributor_id = request.user.distributor_id
        return service.hours_scope(
            request.user, distributor_id, write=write, ff360=self.force_ff360,
        )

    @extend_schema(parameters=[CUSTOMER_ZONE], responses=schema.HoursRead)
    def get(self, request, distributor_id=None):
        target = self.target(request, distributor_id=distributor_id)
        return Response(schema.HoursRead(service.hours_payload(target, customer_zone(request))).data)

    @extend_schema(request=schema.HoursWrite, responses=schema.HoursRead)
    def patch(self, request, distributor_id=None):
        target = self.target(request, write=True, distributor_id=distributor_id)
        form = schema.HoursWrite(data=request.data)
        form.is_valid(raise_exception=True)
        service.save_hours(target, form.validated_data)
        return Response(schema.HoursRead(service.hours_payload(target, customer_zone(request))).data)


class DistributorHoursView(HoursView):
    distributor_from_url = True


class FieldFlow360HoursView(HoursView):
    force_ff360 = True


class HoursActionView(AuthView):
    distributor_from_url = False
    force_ff360 = False

    def target(self, request, write=False, distributor_id=None):
        if self.force_ff360:
            distributor_id = None
            if request.user.distributor_id:
                from rest_framework.exceptions import PermissionDenied
                raise PermissionDenied()
        elif not self.distributor_from_url:
            distributor_id = request.user.distributor_id
        return service.hours_scope(
            request.user, distributor_id, write=write, ff360=self.force_ff360,
        )


class HoursCopyView(HoursActionView):
    @extend_schema(request=schema.HoursCopy, responses=schema.HoursRead)
    def post(self, request, distributor_id=None):
        target = self.target(request, write=True, distributor_id=distributor_id)
        form = schema.HoursCopy(data=request.data)
        form.is_valid(raise_exception=True)
        service.copy_hours(target, form.validated_data["from_day"], form.validated_data["to_days"])
        return Response(schema.HoursRead(service.hours_payload(target)).data)


class DistributorHoursCopyView(HoursCopyView):
    distributor_from_url = True


class FieldFlow360HoursCopyView(HoursCopyView):
    force_ff360 = True


class ClosedDayList(HoursActionView):
    @extend_schema(request=schema.ClosedDayWrite, responses={201: schema.ClosedDayRead})
    def post(self, request, distributor_id=None):
        target = self.target(request, write=True, distributor_id=distributor_id)
        form = schema.ClosedDayWrite(data=request.data)
        form.is_valid(raise_exception=True)
        day = service.add_closed_day(target, form.validated_data["date"], form.validated_data["reason"])
        return Response(schema.ClosedDayRead(day).data, status=201)


class DistributorClosedDayList(ClosedDayList):
    distributor_from_url = True


class FieldFlow360ClosedDayList(ClosedDayList):
    force_ff360 = True


class ClosedDayDetail(HoursActionView):
    @extend_schema(responses={204: None})
    def delete(self, request, pk, distributor_id=None):
        target = self.target(request, write=True, distributor_id=distributor_id)
        service.delete_closed_day(target, pk)
        return Response(status=204)


class DistributorClosedDayDetail(ClosedDayDetail):
    distributor_from_url = True


class FieldFlow360ClosedDayDetail(ClosedDayDetail):
    force_ff360 = True
