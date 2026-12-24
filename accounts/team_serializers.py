import re

from rest_framework import serializers

from .hours_serializers import validate_opening_hours, validate_time_zone
from .models import Distributor, Role, Ticket


class DistributorFields(serializers.ModelSerializer):
    time_zone = serializers.CharField(max_length=64)

    class Meta:
        model = Distributor
        fields = ["id", "name", "phone", "phone_note", "street", "city", "state", "postcode",
                  "time_zone", "open_24_7", "opening_hours", "is_active"]
        read_only_fields = ["id", "is_active"]

    def validate_time_zone(self, value):
        return validate_time_zone(value)

    def validate_phone(self, value):
        from .call_services import PHONE_INVALID, clean_phone
        try:
            return clean_phone(value)
        except Exception as error:
            detail = getattr(error, "detail", None)
            message = detail.get("phone") if isinstance(detail, dict) else PHONE_INVALID
            if isinstance(message, list):
                message = message[0]
            raise serializers.ValidationError(str(message)) from error

    def validate_opening_hours(self, value):
        return validate_opening_hours(value)


class DistributorCreate(DistributorFields):
    owner_full_name = serializers.CharField(max_length=255)
    owner_email = serializers.EmailField()

    class Meta(DistributorFields.Meta):
        fields = DistributorFields.Meta.fields + ["owner_full_name", "owner_email"]


class DistributorRead(DistributorFields):
    owner_full_name = serializers.CharField(read_only=True, allow_null=True)
    owner_email = serializers.EmailField(read_only=True, allow_null=True)
    agents = serializers.IntegerField(read_only=True)
    invited = serializers.IntegerField(read_only=True)
    open_tickets = serializers.IntegerField(read_only=True)
    waiting_over_10_minutes = serializers.IntegerField(read_only=True)

    class Meta(DistributorFields.Meta):
        fields = DistributorFields.Meta.fields + ["owner_full_name", "owner_email", "agents", "invited",
                                                  "open_tickets", "waiting_over_10_minutes"]


class ActiveInput(serializers.Serializer):
    is_active = serializers.BooleanField()


class MemberInput(serializers.Serializer):
    role = serializers.ChoiceField(choices=Role.choices, required=False)
    is_active = serializers.BooleanField(required=False)
    booking_enabled = serializers.BooleanField(required=False)

    def validate(self, attrs):
        if not attrs:
            raise serializers.ValidationError("Supply a role, status or booking preference.")
        return attrs


class TeamRow(serializers.Serializer):
    id = serializers.IntegerField()
    kind = serializers.ChoiceField(choices=["member", "invitation"])
    full_name = serializers.CharField()
    email = serializers.EmailField()
    role = serializers.ChoiceField(choices=Role.choices)
    status = serializers.CharField()
    calendar = serializers.CharField()
    booking_enabled = serializers.BooleanField()
    can_be_booked = serializers.BooleanField()
    presence = serializers.CharField()


class TicketRead(serializers.ModelSerializer):
    class Meta:
        model = Ticket
        fields = ["id", "origin", "owner", "assignee", "status", "transferred_at"]
