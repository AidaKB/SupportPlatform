from rest_framework import serializers

from .models import CustomerOrganization


class CustomerRead(serializers.ModelSerializer):
    distributor_id = serializers.IntegerField(allow_null=True)
    distributor_name = serializers.CharField(source="distributor.name", allow_null=True)
    open_tickets = serializers.IntegerField()
    last_contact = serializers.DateTimeField(allow_null=True)

    class Meta:
        model = CustomerOrganization
        fields = ["id", "external_id", "name", "owner_name", "products",
                  "distributor_id", "distributor_name", "open_tickets", "last_contact"]


class CustomerPage(serializers.Serializer):
    count = serializers.IntegerField()
    page = serializers.IntegerField()
    page_size = serializers.IntegerField()
    results = CustomerRead(many=True)


class AssignDistributor(serializers.Serializer):
    distributor_id = serializers.IntegerField(min_value=1, allow_null=True)


class AssignMany(AssignDistributor):
    customer_ids = serializers.ListField(child=serializers.IntegerField(min_value=1), allow_empty=False)


class CustomerSeed(serializers.Serializer):
    external_id = serializers.CharField(max_length=64)
    name = serializers.CharField(max_length=255)
    owner_name = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")
    products = serializers.ListField(
        child=serializers.ChoiceField(choices=CustomerOrganization.Product.choices),
        required=False, default=list,
    )
    is_listed = serializers.BooleanField(required=False, default=True)
