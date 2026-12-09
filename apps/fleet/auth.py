import hashlib
import secrets

from django.contrib.auth.models import AnonymousUser
from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.permissions import BasePermission

from .models import Device


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def new_device_key():
    key = "fmk_" + secrets.token_urlsafe(32)
    return key, hash_key(key), key[:8]


class DeviceKeyAuthentication(BaseAuthentication):
    """Devices authenticate with `X-Device-Key: <key>`. Keys are stored hashed and can be revoked."""

    def authenticate(self, request):
        key = request.headers.get("X-Device-Key")
        if not key:
            return None
        device = Device.objects.select_related("vehicle").filter(key_hash=hash_key(key), active=True).first()
        if not device:
            raise AuthenticationFailed("Invalid or revoked device key.")
        return (AnonymousUser(), device)

    def authenticate_header(self, request):
        return "X-Device-Key"


class HasDeviceKey(BasePermission):
    def has_permission(self, request, view):
        return isinstance(request.auth, Device)
