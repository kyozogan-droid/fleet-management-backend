import secrets

from django.contrib.auth.password_validation import validate_password
from rest_framework import serializers
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer

from .models import Role, User
from .permissions import permissions_for


class UserSerializer(serializers.ModelSerializer):
    name = serializers.CharField(source="full_name")
    status = serializers.CharField(read_only=True)
    last_active = serializers.DateTimeField(source="last_login", read_only=True)
    driver_id = serializers.IntegerField(write_only=True, required=False, allow_null=True)

    class Meta:
        model = User
        fields = ["id", "name", "email", "phone", "role", "status", "is_active", "last_active", "driver_id"]
        read_only_fields = ["is_active"]

    def validate_email(self, value):
        value = value.lower()
        qs = User.objects.filter(email=value)
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError("A user with this email already exists.")
        return value

    def validate(self, attrs):
        from apps.fleet.models import Driver
        did = attrs.get("driver_id")
        if did:
            if attrs.get("role", getattr(self.instance, "role", None)) != Role.DRIVER:
                raise serializers.ValidationError({"driver_id": "Only users with the Driver role can be linked to a driver profile."})
            d = Driver.objects.filter(pk=did, active=True).first()
            if not d:
                raise serializers.ValidationError({"driver_id": "Driver profile not found."})
            if d.user_id and (not self.instance or d.user_id != self.instance.pk):
                raise serializers.ValidationError({"driver_id": "This driver profile is already linked to another account."})
        return attrs

    def _link(self, user, driver_id):
        from apps.fleet.models import Driver
        if driver_id:
            Driver.objects.filter(user=user).update(user=None)
            Driver.objects.filter(pk=driver_id).update(user=user)

    def create(self, validated):
        # Creating a user through the API sends an invitation; the person sets their own password.
        did = validated.pop("driver_id", None)
        user = User.objects.create_user(email=validated.pop("email"), password=None, invite_token=secrets.token_urlsafe(32), **validated)
        self._link(user, did)
        return user

    def update(self, instance, validated):
        did = validated.pop("driver_id", None)
        user = super().update(instance, validated)
        self._link(user, did)
        return user


class MeSerializer(UserSerializer):
    permissions = serializers.SerializerMethodField()

    class Meta(UserSerializer.Meta):
        fields = UserSerializer.Meta.fields + ["permissions"]

    def get_permissions(self, obj):
        return permissions_for(obj)


class LoginSerializer(TokenObtainPairSerializer):
    def validate(self, attrs):
        data = super().validate(attrs)
        data["user"] = MeSerializer(self.user).data
        return data


class PasswordField(serializers.CharField):
    def __init__(self, **kw):
        kw.setdefault("write_only", True)
        kw.setdefault("trim_whitespace", False)
        super().__init__(**kw)

    def run_validation(self, data=serializers.empty):
        value = super().run_validation(data)
        validate_password(value)
        return value


class ChangePasswordSerializer(serializers.Serializer):
    current_password = serializers.CharField(write_only=True)
    new_password = PasswordField()


class ForgotPasswordSerializer(serializers.Serializer):
    email = serializers.EmailField()


class ResetPasswordSerializer(serializers.Serializer):
    uid = serializers.CharField()
    token = serializers.CharField()
    password = PasswordField()


class AcceptInviteSerializer(serializers.Serializer):
    token = serializers.CharField()
    password = PasswordField()
    name = serializers.CharField(required=False, allow_blank=True)


class GoogleSerializer(serializers.Serializer):
    credential = serializers.CharField()


ROLE_CHOICES = [r.value for r in Role]
