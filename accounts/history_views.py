from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.response import Response

from . import history_services, retention_services
from .help_views import require_debug_admin
from .team_views import FF360AdminOnly
from .views import AuthView


class HistoryCounts(serializers.Serializer):
    tickets = serializers.IntegerField()
    open = serializers.IntegerField()
    calls = serializers.IntegerField()
    call_minutes = serializers.IntegerField()
    calls_label = serializers.CharField()
    meetings = serializers.IntegerField()
    transferred_to_ff360 = serializers.IntegerField()
    solved_yes = serializers.IntegerField()
    rated = serializers.IntegerField()
    solved_yes_label = serializers.CharField()


class HistoryRead(serializers.Serializer):
    organization = serializers.DictField()
    distributor = serializers.DictField(allow_null=True)
    can_set_distributor = serializers.BooleanField()
    counts = HistoryCounts()
    tabs = serializers.DictField()
    tickets = serializers.ListField(child=serializers.DictField())
    calls = serializers.ListField(child=serializers.DictField())
    meetings = serializers.ListField(child=serializers.DictField())
    people = serializers.ListField(child=serializers.DictField())


class DeleteDataWrite(serializers.Serializer):
    confirm = serializers.BooleanField(required=False, default=False)


class DeleteDataPreview(serializers.Serializer):
    person_id = serializers.IntegerField()
    name = serializers.CharField()
    question = serializers.CharField()
    warning = serializers.CharField(allow_blank=True)
    open_tickets = serializers.IntegerField()
    tickets = serializers.IntegerField()
    calls = serializers.IntegerField()
    meetings = serializers.IntegerField()
    recordings = serializers.IntegerField()


class DeleteDataResult(serializers.Serializer):
    deleted = serializers.BooleanField()
    tickets = serializers.IntegerField()
    calls = serializers.IntegerField()
    meetings = serializers.IntegerField()
    recordings = serializers.IntegerField()


class RetentionRule(serializers.Serializer):
    what = serializers.CharField()
    kept = serializers.CharField()


class RetentionRead(serializers.Serializer):
    rules = RetentionRule(many=True)


class RetentionRun(serializers.Serializer):
    call_recordings_deleted = serializers.IntegerField()
    meeting_recordings_deleted = serializers.IntegerField()
    not_a_customer_calls_deleted = serializers.IntegerField()


class CustomerHistory(AuthView):
    @extend_schema(responses=HistoryRead)
    def get(self, request, customer_id):
        return Response(history_services.history_payload(request.user, customer_id))


class DeletePersonData(AuthView):
    permission_classes = [FF360AdminOnly]

    @extend_schema(responses=DeleteDataPreview)
    def get(self, request, customer_id, person_id):
        person = retention_services.person_or_404(request.user, customer_id, person_id)
        return Response(retention_services.delete_preview(person))

    @extend_schema(request=DeleteDataWrite, responses=DeleteDataResult)
    def post(self, request, customer_id, person_id):
        form = DeleteDataWrite(data=request.data)
        form.is_valid(raise_exception=True)
        return Response(retention_services.delete_person_data(
            request.user, customer_id, person_id, form.validated_data["confirm"],
        ))


class RetentionPolicy(AuthView):
    permission_classes = [FF360AdminOnly]

    @extend_schema(responses=RetentionRead)
    def get(self, request):
        return Response(retention_services.retention_policy(request.user))


class RetentionDebugRun(AuthView):
    @extend_schema(request=None, responses=RetentionRun)
    def post(self, request):
        require_debug_admin(request)
        return Response(retention_services.apply_retention())
