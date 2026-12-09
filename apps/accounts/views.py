import secrets

from django.conf import settings
from django.contrib.auth.tokens import default_token_generator
from django.utils import timezone
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode
from google.auth.transport import requests as g_requests
from google.oauth2 import id_token as g_id_token
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.views import TokenObtainPairView

from apps.core.audit import log as audit

from .emails import send_invite_email, send_reset_email
from .models import Role, User
from .serializers import (AcceptInviteSerializer, ChangePasswordSerializer, ForgotPasswordSerializer, GoogleSerializer,
                          LoginSerializer, MeSerializer, ResetPasswordSerializer, UserSerializer)


def tokens_for(user):
    refresh = RefreshToken.for_user(user)
    user.last_login = timezone.now()
    user.save(update_fields=["last_login"])
    return {"access": str(refresh.access_token), "refresh": str(refresh), "user": MeSerializer(user).data}


class AuthThrottled:
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"
    permission_classes = [AllowAny]
    authentication_classes: list = []


class LoginView(AuthThrottled, TokenObtainPairView):
    serializer_class = LoginSerializer


class PublicConfigView(AuthThrottled, APIView):
    """Public, non-secret settings the frontend needs at start-up. Serving the Google client ID from here means it only has to
    be configured on the server, and it works on any frontend host without rebuilding."""

    def get(self, request):
        return Response({"googleClientId": settings.GOOGLE_CLIENT_ID})


class GoogleLoginView(AuthThrottled, APIView):
    def post(self, request):
        s = GoogleSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        if not settings.GOOGLE_CLIENT_ID:
            return Response({"detail": "Google sign-in is not configured on the server."}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        try:
            info = g_id_token.verify_oauth2_token(s.validated_data["credential"], g_requests.Request(), settings.GOOGLE_CLIENT_ID)
        except ValueError:
            return Response({"detail": "Google sign-in could not be verified."}, status=status.HTTP_401_UNAUTHORIZED)
        if not info.get("email_verified"):
            return Response({"detail": "Your Google email address is not verified."}, status=status.HTTP_401_UNAUTHORIZED)
        email = info["email"].lower()
        user = User.objects.filter(email=email).first()
        if user is None:
            if not settings.GOOGLE_AUTO_CREATE:
                return Response({"detail": "No account exists for this Google email. Ask your administrator to invite you."}, status=status.HTTP_403_FORBIDDEN)
            user = User.objects.create_user(email=email, full_name=info.get("name") or email, role=Role.VIEWER)
        if not user.is_active:
            return Response({"detail": "This account has been deactivated."}, status=status.HTTP_403_FORBIDDEN)
        if user.invite_token:  # signing in with Google accepts a pending invitation
            user.invite_token = None
            user.save(update_fields=["invite_token"])
        return Response(tokens_for(user))


class MeView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(MeSerializer(request.user).data)

    def patch(self, request):
        data = {k: v for k, v in request.data.items() if k in ("name", "phone")}
        s = MeSerializer(request.user, data=data, partial=True)
        s.is_valid(raise_exception=True)
        s.save()
        return Response(s.data)


class ChangePasswordView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        s = ChangePasswordSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        if not request.user.check_password(s.validated_data["current_password"]):
            return Response({"current_password": ["Current password is incorrect."]}, status=400)
        request.user.set_password(s.validated_data["new_password"])
        request.user.save()
        return Response({"detail": "Password updated."})


class ForgotPasswordView(AuthThrottled, APIView):
    def post(self, request):
        s = ForgotPasswordSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        user = User.objects.filter(email=s.validated_data["email"].lower(), is_active=True, invite_token__isnull=True).first()
        if user:
            send_reset_email(user, urlsafe_base64_encode(force_bytes(user.pk)), default_token_generator.make_token(user))
        return Response({"detail": "If an account exists for that email, a reset link has been sent."})


class ResetPasswordView(AuthThrottled, APIView):
    def post(self, request):
        s = ResetPasswordSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        try:
            user = User.objects.get(pk=force_str(urlsafe_base64_decode(s.validated_data["uid"])))
        except (User.DoesNotExist, ValueError, TypeError, OverflowError):
            user = None
        if not user or not default_token_generator.check_token(user, s.validated_data["token"]):
            return Response({"detail": "This reset link is invalid or has expired."}, status=400)
        user.set_password(s.validated_data["password"])
        user.save()
        return Response({"detail": "Password updated. You can now sign in."})


class AcceptInviteView(AuthThrottled, APIView):
    def post(self, request):
        s = AcceptInviteSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        user = User.objects.filter(invite_token=s.validated_data["token"], is_active=True).first()
        if not user:
            return Response({"detail": "This invitation is invalid or has already been used."}, status=400)
        user.set_password(s.validated_data["password"])
        if s.validated_data.get("name"):
            user.full_name = s.validated_data["name"]
        user.invite_token = None
        user.save()
        return Response(tokens_for(user))


class UserViewSet(viewsets.ModelViewSet):
    resource = "users"
    serializer_class = UserSerializer
    queryset = User.objects.all()

    def perform_create(self, serializer):
        user = serializer.save()
        send_invite_email(user)
        audit(self.request, f"Invited {user.email} as {user.role}")

    def perform_update(self, serializer):
        user = serializer.instance
        if user == self.request.user and serializer.validated_data.get("role", user.role) != user.role:
            raise ValidationError({"role": "You cannot change your own role."})
        serializer.save()
        audit(self.request, f"Updated user {user.email}")

    def destroy(self, request, *args, **kwargs):
        user = self.get_object()
        if user == request.user:
            return Response({"detail": "You cannot deactivate your own account."}, status=400)
        user.is_active = False
        user.save(update_fields=["is_active"])
        audit(request, f"Deactivated user {user.email}")
        return Response(status=204)

    @action(detail=True, methods=["post"])
    def resend_invite(self, request, pk=None):
        user = self.get_object()
        if not user.invite_token:
            return Response({"detail": "This user has already accepted the invitation."}, status=400)
        user.invite_token = secrets.token_urlsafe(32)
        user.save(update_fields=["invite_token"])
        send_invite_email(user)
        return Response({"detail": "Invitation sent."})

    @action(detail=True, methods=["post"])
    def reactivate(self, request, pk=None):
        user = self.get_object()
        user.is_active = True
        user.save(update_fields=["is_active"])
        audit(request, f"Reactivated user {user.email}")
        return Response(UserSerializer(user).data)
