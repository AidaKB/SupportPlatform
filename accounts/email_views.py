from django.conf import settings
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import serializers
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from .mail_inbound import INBOUND_HEADER, receive_inbound, require_inbound_secret


class InboundEmailWrite(serializers.Serializer):
    token = serializers.CharField(required=False, allow_blank=True)
    to = serializers.CharField(required=False, allow_blank=True)
    text = serializers.CharField(required=False, allow_blank=True)
    body = serializers.CharField(required=False, allow_blank=True)
    Type = serializers.CharField(required=False, allow_blank=True)
    Message = serializers.CharField(required=False, allow_blank=True)
    SubscribeURL = serializers.CharField(required=False, allow_blank=True)


class InboundEmail(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    @extend_schema(
        parameters=[OpenApiParameter(INBOUND_HEADER, str, OpenApiParameter.HEADER, required=False)],
        request=InboundEmailWrite,
        responses={200: dict},
    )
    def post(self, request):
        require_inbound_secret(request)
        payload = request.data if isinstance(request.data, dict) else {}
        return Response(receive_inbound(payload))
