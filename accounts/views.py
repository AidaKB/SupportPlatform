import time

from django.contrib.auth import login, logout, update_session_auth_hash
from django.db import transaction
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from drf_spectacular.utils import extend_schema
from rest_framework import serializers as drf_serializers
from rest_framework import status
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from . import serializers, services
from .middleware import inactive_message
from .models import Distributor, Role, User


@method_decorator([never_cache, csrf_protect], name="dispatch")
class AuthView(APIView):
    pass


class PublicAuthView(AuthView):
    permission_classes = [AllowAny]


def account_data(user):
    return {
        "email": user.email,
        "full_name": user.full_name,
        "role": user.role,
        "distributor_id": user.distributor_id,
        "presence": user.presence,
    }


def sign_in(request, user, next_path=""):
    login(request, user)
    request.session["portal_last_active"] = int(time.time())
    seen = {"portal_seen_at": timezone.now()}
    if user.presence == User.Presence.OFFLINE:
        seen["presence"] = User.Presence.AVAILABLE
        user.presence = User.Presence.AVAILABLE
    User.objects.filter(pk=user.pk).update(**seen)
    board = "/board/distributor/" if user.distributor_id else "/board/fieldflow360/"
    if not (
        next_path.startswith("/")
        and not next_path.startswith("//")
        and url_has_allowed_host_and_scheme(next_path, allowed_hosts=set())
    ):
        next_path = board
    return Response({
        "account": account_data(user),
        "redirect_to": next_path,
        "csrf_token": get_token(request),
    })


class CSRFView(PublicAuthView):
    @extend_schema(responses={200: serializers.CSRFResponse})
    def get(self, request):
        return Response({"csrf_token": get_token(request)})


class LoginView(PublicAuthView):
    @extend_schema(request=serializers.LoginSerializer, responses={200: serializers.SignInResponse})
    def post(self, request):
        form = serializers.LoginSerializer(data=request.data)
        form.is_valid(raise_exception=True)
        data = form.validated_data
        user = services.verify_login(data["email"], data["password"])
        message = inactive_message(user)
        if message:
            raise PermissionDenied(message)
        return sign_in(request, user, data.get("next", ""))


class LogoutView(AuthView):
    @extend_schema(request=None, responses={204: None})
    def post(self, request):
        User.objects.filter(pk=request.user.pk).update(presence=User.Presence.OFFLINE)
        logout(request)
        return Response(status=status.HTTP_204_NO_CONTENT)


class AccountView(AuthView):
    @extend_schema(responses={200: serializers.AccountResponse})
    def get(self, request):
        return Response(account_data(request.user))


class PresenceWrite(drf_serializers.Serializer):
    presence = drf_serializers.ChoiceField(choices=["available", "away"])


class PresenceView(AuthView):
    @extend_schema(request=PresenceWrite, responses={200: serializers.AccountResponse})
    def post(self, request):
        form = PresenceWrite(data=request.data)
        form.is_valid(raise_exception=True)
        request.user.presence = form.validated_data["presence"]
        request.user.portal_seen_at = timezone.now()
        request.user.save(update_fields=["presence", "portal_seen_at"])
        return Response(account_data(request.user))


class HeartbeatView(AuthView):
    @extend_schema(request=None, responses={200: serializers.AccountResponse})
    def post(self, request):
        request.user.portal_seen_at = timezone.now()
        request.user.save(update_fields=["portal_seen_at"])
        return Response(account_data(request.user))


class CreateInvitationView(AuthView):
    @extend_schema(request=serializers.InvitationSerializer, responses={201: serializers.InvitationResponse})
    def post(self, request):
        if request.user.role not in (Role.FF360_ADMIN, Role.DISTRIBUTOR_ADMIN):
            raise PermissionDenied()
        form = serializers.InvitationSerializer(data=request.data)
        form.is_valid(raise_exception=True)
        data = form.validated_data
        distributor_id = data.get("distributor_id")
        if request.user.role == Role.DISTRIBUTOR_ADMIN:
            if distributor_id and distributor_id != request.user.distributor_id:
                raise PermissionDenied()
            distributor_id = request.user.distributor_id
        distributor = get_object_or_404(Distributor, pk=distributor_id) if distributor_id else None
        invitation = services.issue_invitation(
            request.user, data["email"], data.get("full_name", ""), data["role"], distributor,
            booking_enabled=data["booking_enabled"],
        )
        return Response({"id": invitation.pk}, status=status.HTTP_201_CREATED)


class ResendInvitationView(AuthView):
    @extend_schema(request=None, responses={200: serializers.InvitationResponse})
    def post(self, request, pk):
        if request.user.role not in (Role.FF360_ADMIN, Role.DISTRIBUTOR_ADMIN):
            raise PermissionDenied()
        invitation = services.resend_invitation(request.user, pk)
        return Response({"id": invitation.pk})


class SetupInvitationView(PublicAuthView):
    @extend_schema(responses={200: serializers.InvitationPreview})
    def get(self, request, token):
        invitation = services.get_invitation(token)
        return Response({
            "email": invitation.email,
            "full_name": invitation.full_name,
            "csrf_token": get_token(request),
        })

    @extend_schema(request=serializers.SetupSerializer, responses={200: serializers.SignInResponse})
    def post(self, request, token):
        services.get_invitation(token)
        form = serializers.SetupSerializer(data=request.data)
        form.is_valid(raise_exception=True)
        data = form.validated_data
        user = services.accept_invitation(token, data["full_name"], data["password"])
        return sign_in(request, user)


class ForgotPasswordView(PublicAuthView):
    @extend_schema(request=serializers.EmailSerializer, responses={200: serializers.DetailResponse})
    def post(self, request):
        form = serializers.EmailSerializer(data=request.data)
        form.is_valid(raise_exception=True)
        services.send_password_reset(form.validated_data["email"])
        return Response({"detail": services.RESET_SENT})


class ResetPasswordView(PublicAuthView):
    @extend_schema(responses={200: serializers.CSRFResponse})
    def get(self, request, pk, token):
        services.get_reset_user(pk, token)
        return Response({"csrf_token": get_token(request)})

    @extend_schema(request=serializers.NewPasswordSerializer, responses={200: serializers.RedirectResponse})
    def post(self, request, pk, token):
        form = serializers.NewPasswordSerializer(data=request.data)
        form.is_valid(raise_exception=True)
        services.reset_password(pk, token, form.validated_data["password"])
        logout(request)
        return Response({"redirect_to": "/sign-in/"})


class ChangePasswordView(AuthView):
    @transaction.atomic
    @extend_schema(request=serializers.ChangePasswordSerializer, responses={204: None})
    def post(self, request):
        form = serializers.ChangePasswordSerializer(data=request.data)
        form.is_valid(raise_exception=True)
        data = form.validated_data
        user = User.objects.select_for_update().get(pk=request.user.pk)
        if not user.check_password(data["current_password"]):
            raise ValidationError({"current_password": "The current password is wrong."})
        user.set_password(data["password"])
        user.save(update_fields=["password"])
        update_session_auth_hash(request, user)
        return Response(status=status.HTTP_204_NO_CONTENT)
