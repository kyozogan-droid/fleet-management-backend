from .models import AuditLog


def log(request_or_user, action: str):
    user = getattr(request_or_user, "user", request_or_user)
    AuditLog.objects.create(user=user if getattr(user, "is_authenticated", False) else None, action=action[:300])
