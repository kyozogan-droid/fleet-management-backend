from django.conf import settings
from django.core.mail import send_mail


def send_invite_email(user):
    link = f"{settings.FRONTEND_URL}/accept-invite?token={user.invite_token}"
    send_mail(
        "You have been invited to Fleet Manager",
        f"Hello {user.full_name},\n\nYou have been invited to join Fleet Manager as {user.role}.\n"
        f"Set your password and sign in here:\n{link}\n\nIf you were not expecting this, you can ignore this email.",
        settings.DEFAULT_FROM_EMAIL, [user.email], fail_silently=True)


def send_reset_email(user, uid, token):
    link = f"{settings.FRONTEND_URL}/reset-password?uid={uid}&token={token}"
    send_mail(
        "Reset your Fleet Manager password",
        f"Hello {user.full_name},\n\nUse this link to choose a new password:\n{link}\n\n"
        "If you did not request this, you can ignore this email.",
        settings.DEFAULT_FROM_EMAIL, [user.email], fail_silently=True)
