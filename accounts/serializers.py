from rest_framework import serializers

from .models import Role


class EmailSerializer(serializers.Serializer):
    email = serializers.EmailField()

    def validate_email(self, value):
        return value.lower()


class InvitationSerializer(EmailSerializer):
    booking_enabled = serializers.BooleanField(required=False, default=False)
    full_name = serializers.CharField(max_length=255, required=False, allow_blank=True)
    role = serializers.ChoiceField(choices=Role.choices)
    distributor_id = serializers.IntegerField(min_value=1, required=False, allow_null=True)


class NewPasswordSerializer(serializers.Serializer):
    password = serializers.CharField(write_only=True, trim_whitespace=False, max_length=4096)
    repeat_password = serializers.CharField(write_only=True, trim_whitespace=False, max_length=4096)

    def validate(self, attrs):
        password = attrs["password"]
        if password != attrs["repeat_password"]:
            raise serializers.ValidationError("The passwords do not match")
        if len(password) < 8 or not any(c.isalpha() for c in password) or not any(
            c.isdecimal() for c in password
        ):
            raise serializers.ValidationError("At least 8 characters, with a letter and a number")
        return attrs


class SetupSerializer(NewPasswordSerializer):
    full_name = serializers.CharField(max_length=255)


class LoginSerializer(EmailSerializer):
    password = serializers.CharField(write_only=True, trim_whitespace=False, max_length=4096)
    next = serializers.CharField(required=False, allow_blank=True, max_length=2048)


class ChangePasswordSerializer(NewPasswordSerializer):
    current_password = serializers.CharField(
        write_only=True, trim_whitespace=False, max_length=4096,
    )


class CSRFResponse(serializers.Serializer):
    csrf_token = serializers.CharField()


class AccountResponse(serializers.Serializer):
    email = serializers.EmailField()
    full_name = serializers.CharField()
    role = serializers.ChoiceField(choices=Role.choices)
    distributor_id = serializers.IntegerField(allow_null=True)
    presence = serializers.CharField()


class SignInResponse(CSRFResponse):
    account = AccountResponse()
    redirect_to = serializers.CharField()


class InvitationResponse(serializers.Serializer):
    id = serializers.IntegerField()


class InvitationPreview(CSRFResponse):
    email = serializers.EmailField()
    full_name = serializers.CharField()


class DetailResponse(serializers.Serializer):
    detail = serializers.CharField()


class RedirectResponse(serializers.Serializer):
    redirect_to = serializers.CharField()
