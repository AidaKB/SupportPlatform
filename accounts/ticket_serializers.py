from rest_framework import serializers

from .models import SavedReply, Ticket


class TicketStart(serializers.Serializer):
    side = serializers.ChoiceField(choices=["distributor", "ff360"])
    body = serializers.CharField(required=False, allow_blank=True, default="")
    subject = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")
    product = serializers.CharField(max_length=16, required=False, allow_blank=True, default="")
    app = serializers.CharField(max_length=32, required=False, allow_blank=True, default="")
    page = serializers.CharField(max_length=128, required=False, allow_blank=True, default="")
    job = serializers.CharField(max_length=128, required=False, allow_blank=True, default="")
    client_id = serializers.CharField(max_length=64, required=False, allow_blank=True, default="")


class TicketMessageWrite(serializers.Serializer):
    body = serializers.CharField(required=False, allow_blank=True, default="")
    client_id = serializers.CharField(max_length=64, required=False, allow_blank=True, default="")
    internal = serializers.BooleanField(required=False, default=False)


class TicketStatusWrite(serializers.Serializer):
    status = serializers.ChoiceField(choices=Ticket.Status.choices, required=False)
    assignee_id = serializers.IntegerField(min_value=1, required=False)

    def validate(self, attrs):
        if not attrs:
            raise serializers.ValidationError("Supply a status or an assignee.")
        return attrs


class TicketRatingWrite(serializers.Serializer):
    rating = serializers.ChoiceField(choices=["yes", "no"])


class TicketPopupWrite(serializers.Serializer):
    open = serializers.BooleanField()


class TicketEmailWrite(serializers.Serializer):
    token = serializers.CharField(max_length=64)
    body = serializers.CharField()


class TicketChatRead(serializers.Serializer):
    id = serializers.IntegerField()
    number = serializers.IntegerField(allow_null=True)
    about = serializers.CharField()
    status = serializers.CharField()
    header = serializers.CharField()
    messages = serializers.ListField()
    rating = serializers.CharField(allow_blank=True)
    ask_rating = serializers.BooleanField()
    offer_ff360 = serializers.BooleanField()


class TicketPageRead(serializers.Serializer):
    id = serializers.IntegerField()
    number = serializers.IntegerField(allow_null=True)
    subject = serializers.CharField()
    status = serializers.CharField()
    read_only = serializers.BooleanField()
    timeline = serializers.ListField()
    customer = serializers.DictField(allow_null=True)


class TicketPopupRead(serializers.Serializer):
    id = serializers.IntegerField()
    popup_open = serializers.BooleanField()


class SavedReplyRead(serializers.Serializer):
    id = serializers.IntegerField()
    title = serializers.CharField()
    body = serializers.CharField()
    scope = serializers.ChoiceField(choices=["shared", "personal"])


class SavedReplyWrite(serializers.ModelSerializer):
    scope = serializers.ChoiceField(choices=["shared", "personal"], required=False)

    class Meta:
        model = SavedReply
        fields = ["title", "body", "scope"]
