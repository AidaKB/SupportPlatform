from rest_framework import serializers

from .models import CustomerOrganization, Ticket


class HelpOrigin(serializers.Serializer):
    app = serializers.ChoiceField(choices=["cms", "tile_design"], required=False)
    page = serializers.CharField(max_length=128, required=False, allow_blank=True)
    job = serializers.CharField(max_length=128, required=False, allow_blank=True)
    customer_time_zone = serializers.CharField(max_length=64, required=False, allow_blank=True)


class HelpDefaultWrite(serializers.Serializer):
    side = serializers.ChoiceField(choices=CustomerOrganization.DefaultSide.choices)
    save_for_organization = serializers.BooleanField()


class HelpPersonSeed(serializers.Serializer):
    external_id = serializers.CharField(max_length=64)
    organization_external_id = serializers.CharField(max_length=64)
    name = serializers.CharField(max_length=255)
    email = serializers.EmailField()
    phone = serializers.CharField(max_length=64, required=False, allow_blank=True, default="")
    role = serializers.CharField(max_length=128, required=False, allow_blank=True, default="")
    is_active = serializers.BooleanField(required=False, default=True)


class HelpTimeZoneWrite(serializers.Serializer):
    time_zone = serializers.CharField(max_length=64)

    def validate_time_zone(self, value):
        from .hours_serializers import validate_time_zone
        return validate_time_zone(value)


class HelpTimeZoneRead(serializers.Serializer):
    time_zone = serializers.CharField()


class HelpSessionSeed(serializers.Serializer):
    person_external_id = serializers.CharField(max_length=64)


class HelpFallbackRead(serializers.Serializer):
    phone = serializers.CharField()
    email = serializers.EmailField()
    message = serializers.CharField()
    timeout_seconds = serializers.IntegerField()


class HelpBootstrapRead(serializers.Serializer):
    person = serializers.DictField()
    origin = serializers.DictField()
    skip_who = serializers.BooleanField()
    ask_who = serializers.BooleanField()
    open_side = serializers.CharField(allow_null=True)
    show_default_tick = serializers.BooleanField()
    default = serializers.DictField(allow_null=True)
    cards = serializers.ListField()
    how = serializers.DictField(allow_null=True)
    continue_ticket = serializers.DictField(allow_null=True)
    past_conversations = serializers.IntegerField()
    has_unread = serializers.BooleanField()
    fallback = HelpFallbackRead()
    note = serializers.CharField()

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["continue"] = data.pop("continue_ticket")
        return data


class HelpHowRead(serializers.Serializer):
    side = serializers.CharField()
    name = serializers.CharField()
    hours = serializers.DictField()
    phone = serializers.CharField()
    options = serializers.DictField()
    other_side_open = serializers.DictField(allow_null=True)
    continue_ticket = serializers.DictField(allow_null=True)

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["continue"] = data.pop("continue_ticket")
        return data


class HelpDefaultRead(serializers.Serializer):
    saved = serializers.BooleanField()
    default = serializers.DictField(allow_null=True)
    how = serializers.DictField()


class HelpDefaultDeleteRead(serializers.Serializer):
    default = serializers.DictField(allow_null=True)
    ask_who = serializers.BooleanField()


class HelpConversationRow(serializers.Serializer):
    id = serializers.IntegerField()
    number = serializers.IntegerField(allow_null=True)
    about = serializers.CharField()
    with_side = serializers.CharField()
    status = serializers.CharField()
    last_activity_at = serializers.DateTimeField()

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["with"] = data.pop("with_side")
        return data


class HelpConversationPage(serializers.Serializer):
    count = serializers.IntegerField()
    results = HelpConversationRow(many=True)


class HelpConversationRead(HelpConversationRow):
    read_only = serializers.BooleanField()
    read_only_message = serializers.CharField()
    origin = serializers.DictField()
    messages = serializers.ListField()
    calls = serializers.ListField()
    meetings = serializers.ListField()
    header = serializers.CharField(required=False)
    rating = serializers.CharField(required=False, allow_blank=True)
    ask_rating = serializers.BooleanField(required=False)
    offer_ff360 = serializers.BooleanField(required=False)


class HelpPersonRead(serializers.Serializer):
    id = serializers.IntegerField()
    external_id = serializers.CharField()
    name = serializers.CharField()
    email = serializers.EmailField()
    organization_id = serializers.IntegerField()


class HelpSessionRead(serializers.Serializer):
    help_token = serializers.CharField()
    person_id = serializers.IntegerField()
    name = serializers.CharField()


class HelpTicketSeed(serializers.Serializer):
    person_external_id = serializers.CharField(max_length=64)
    subject = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")
    status = serializers.ChoiceField(choices=Ticket.Status.choices, required=False, default=Ticket.Status.NEW)
    owner = serializers.ChoiceField(choices=["distributor", "ff360"], required=False, default="distributor")
    last_reply = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")
    customer_unread = serializers.BooleanField(required=False, default=False)
    product = serializers.ChoiceField(
        choices=CustomerOrganization.Product.choices, required=False, default=CustomerOrganization.Product.CMS,
    )
    origin_app = serializers.CharField(max_length=32, required=False, allow_blank=True, default="")
    origin_page = serializers.CharField(max_length=128, required=False, allow_blank=True, default="")
    origin_job = serializers.CharField(max_length=128, required=False, allow_blank=True, default="")
    solved_days_ago = serializers.IntegerField(min_value=0, required=False, allow_null=True, default=None)
