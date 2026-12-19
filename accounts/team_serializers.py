import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from rest_framework import serializers

from .models import Distributor, Role, Ticket, standard_hours


class DistributorFields(serializers.ModelSerializer):
    time_zone = serializers.CharField(max_length=64)

    class Meta:
        model = Distributor
        fields = ["id", "name", "phone", "street", "city", "state", "postcode",
                  "time_zone", "open_24_7", "opening_hours", "is_active"]
        read_only_fields = ["id", "is_active"]

    def validate_time_zone(self, value):
        try:
            ZoneInfo(value)
        except (ValueError, ZoneInfoNotFoundError):
            raise serializers.ValidationError("Choose a valid time zone.")
        return value

    def validate_phone(self, value):
        if value and (not re.fullmatch(r"[+\d ().-]+", value) or not any(c.isdigit() for c in value)):
            raise serializers.ValidationError("Enter a full phone number, with the area code.")
        return value

    def validate_opening_hours(self, value):
        if not isinstance(value, dict) or set(value) != set(standard_hours()):
            raise serializers.ValidationError("Supply all seven weekdays, mon to sun.")
        for periods in value.values():
            if not isinstance(periods, list):
                raise serializers.ValidationError("Use a list of opening intervals.")
            for pair in periods:
                if not isinstance(pair, list) or len(pair) != 2 or not all(
                    isinstance(t, str) and re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d|24:00", t)
                    for t in pair
                ):
                    raise serializers.ValidationError("Use pairs of HH:MM times.")
                if pair[0] >= pair[1]:
                    raise serializers.ValidationError("The end must be after the start.")
            ordered = sorted(periods)
            if any(a[1] > b[0] for a, b in zip(ordered, ordered[1:])):
                raise serializers.ValidationError("These times overlap.")
        return value


class DistributorCreate(DistributorFields):
    owner_full_name = serializers.CharField(max_length=255)
    owner_email = serializers.EmailField()

    class Meta(DistributorFields.Meta):
        fields = DistributorFields.Meta.fields + ["owner_full_name", "owner_email"]


class DistributorRead(DistributorFields):
    owner_full_name = serializers.CharField(read_only=True, allow_null=True)
    owner_email = serializers.EmailField(read_only=True, allow_null=True)
    agents = serializers.IntegerField(read_only=True)
    open_tickets = serializers.IntegerField(read_only=True)
    waiting_over_10_minutes = serializers.IntegerField(read_only=True)

    class Meta(DistributorFields.Meta):
        fields = DistributorFields.Meta.fields + ["owner_full_name", "owner_email", "agents",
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
