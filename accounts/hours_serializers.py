import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from rest_framework import serializers

from .models import ClosedDay, standard_hours

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
TIME_PATTERN = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d|24:00")


def validate_time_zone(value):
    try:
        ZoneInfo(value)
    except (ValueError, ZoneInfoNotFoundError):
        raise serializers.ValidationError("Choose a valid time zone.")
    return value


def validate_opening_hours(value):
    if not isinstance(value, dict) or set(value) != set(standard_hours()):
        raise serializers.ValidationError("Supply all seven weekdays, mon to sun.")
    for periods in value.values():
        if not isinstance(periods, list):
            raise serializers.ValidationError("Use a list of opening intervals.")
        for pair in periods:
            if not isinstance(pair, list) or len(pair) != 2 or not all(
                isinstance(t, str) and TIME_PATTERN.fullmatch(t) for t in pair
            ):
                raise serializers.ValidationError("Use pairs of HH:MM times.")
            if pair[0] >= pair[1]:
                raise serializers.ValidationError("The end must be after the start.")
        ordered = sorted(periods)
        if any(a[1] > b[0] for a, b in zip(ordered, ordered[1:])):
            raise serializers.ValidationError("These times overlap.")
    return value


class HoursStatus(serializers.Serializer):
    is_open = serializers.BooleanField()
    label = serializers.CharField()
    next_opens_at = serializers.CharField(allow_null=True)
    time_zone = serializers.CharField()
    customer_time_zone = serializers.CharField(allow_null=True)


class ClosedDayRead(serializers.ModelSerializer):
    class Meta:
        model = ClosedDay
        fields = ["id", "date", "reason"]


class HoursRead(serializers.Serializer):
    open_24_7 = serializers.BooleanField()
    time_zone = serializers.CharField()
    opening_hours = serializers.JSONField()
    usual_reply_time = serializers.CharField(allow_blank=True)
    closed_days = ClosedDayRead(many=True)
    status = HoursStatus()


class HoursWrite(serializers.Serializer):
    open_24_7 = serializers.BooleanField(required=False)
    time_zone = serializers.CharField(max_length=64, required=False)
    opening_hours = serializers.JSONField(required=False)
    usual_reply_time = serializers.CharField(max_length=255, required=False, allow_blank=True)

    def validate_time_zone(self, value):
        return validate_time_zone(value)

    def validate_opening_hours(self, value):
        return validate_opening_hours(value)

    def validate(self, attrs):
        if not attrs:
            raise serializers.ValidationError("Supply opening hours, a time zone, Open 24/7, or usual reply time.")
        return attrs


class ClosedDayWrite(serializers.Serializer):
    date = serializers.DateField()
    reason = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")


class HoursCopy(serializers.Serializer):
    from_day = serializers.ChoiceField(choices=WEEKDAYS)
    to_days = serializers.ListField(child=serializers.ChoiceField(choices=WEEKDAYS), allow_empty=False)
