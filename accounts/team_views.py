from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import extend_schema
from rest_framework.permissions import BasePermission
from rest_framework.response import Response

from . import team_serializers as schema
from . import team_services as service
from .models import Distributor, Invitation, Role, Ticket, User
from .views import AuthView


class FF360AdminOnly(BasePermission):
    def has_permission(self, request, view):
        return request.user.is_authenticated and request.user.role == Role.FF360_ADMIN


class DistributorList(AuthView):
    permission_classes = [FF360AdminOnly]

    @extend_schema(responses=schema.DistributorRead(many=True))
    def get(self, request):
        return Response(schema.DistributorRead(service.distributors(), many=True).data)

    @extend_schema(request=schema.DistributorCreate, responses={201: schema.DistributorRead})
    def post(self, request):
        form = schema.DistributorCreate(data=request.data)
        form.is_valid(raise_exception=True)
        company = service.create_distributor(request.user, form.validated_data)
        return Response(schema.DistributorRead(service.distributors().get(pk=company.pk)).data, status=201)


class DistributorDetails(AuthView):
    permission_classes = [FF360AdminOnly]

    @extend_schema(responses=schema.DistributorRead)
    def get(self, request, distributor_id):
        company = get_object_or_404(service.distributors(), pk=distributor_id)
        return Response(schema.DistributorRead(company).data)

    @extend_schema(request=schema.DistributorFields, responses=schema.DistributorRead)
    def patch(self, request, distributor_id):
        with transaction.atomic():
            company = get_object_or_404(Distributor.objects.select_for_update(), pk=distributor_id)
            form = schema.DistributorFields(company, data=request.data, partial=True)
            form.is_valid(raise_exception=True)
            form.save()
        return self.get(request, distributor_id)


class DistributorStatus(AuthView):
    permission_classes = [FF360AdminOnly]

    @extend_schema(request=schema.ActiveInput, responses={204: None})
    def patch(self, request, distributor_id):
        form = schema.ActiveInput(data=request.data)
        form.is_valid(raise_exception=True)
        service.set_distributor_active(distributor_id, form.validated_data["is_active"])
        return Response(status=204)


class TeamList(AuthView):
    @extend_schema(responses=schema.TeamRow(many=True))
    def get(self, request, distributor_id=None):
        team = service.team_scope(request.user, distributor_id)
        users = User.objects.filter(distributor_id=team).order_by("email")
        invites = Invitation.objects.filter(distributor_id=team, used_at__isnull=True).filter(
            Q(revoked_at__isnull=True) | Q(deactivated=True)).order_by("email")
        return Response([service.team_row(item) for group in (users, invites) for item in group])


class TeamMember(AuthView):
    @extend_schema(request=schema.MemberInput, responses=schema.TeamRow)
    def patch(self, request, pk, kind, distributor_id=None):
        team = service.team_scope(request.user, distributor_id, write=True)
        form = schema.MemberInput(data=request.data, partial=True)
        form.is_valid(raise_exception=True)
        item = service.edit_member(request.user, team, kind, pk, form.validated_data)
        return Response(service.team_row(item))


class DistributorTickets(AuthView):
    permission_classes = [FF360AdminOnly]

    @extend_schema(responses=schema.TicketRead(many=True))
    def get(self, request, distributor_id):
        service.team_scope(request.user, distributor_id)
        tickets = Ticket.visible_to(request.user).filter(origin_id=distributor_id).order_by("-pk")
        return Response(schema.TicketRead(tickets, many=True).data)
