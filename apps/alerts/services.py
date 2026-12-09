import logging

from django.conf import settings
from django.core.mail import send_mail

from .models import Alert
from .sms import send_sms

logger = logging.getLogger(__name__)

CATEGORY = {
    "Possible fuel theft": "fuel", "Purchase exceeds tank": "fuel", "Fuel not reaching the tank": "fuel",
    "Card used away from vehicle": "fuel", "Card used on several vehicles": "fuel", "Unapproved fuel station": "fuel",
    "Unusual fuel use": "fuel",
    "Long idling": "activity", "Tracker offline": "activity", "Restricted area entered": "activity", "Area entered": "activity", "Area left": "activity",
    "Service overdue": "maintenance", "Service due soon": "maintenance",
    "Document expiring": "compliance", "Document expired": "compliance", "Licence expiring": "compliance", "Licence expired": "compliance",
    "Alcohol detected": "safety", "Alcohol test refused": "safety", "Trip without alcohol test": "safety",
}
# Maps an alert type to a row of the notification settings matrix
NOTIFY_KEY = {
    "Possible fuel theft": "Possible fuel theft", "Fuel not reaching the tank": "Possible fuel theft",
    "Purchase exceeds tank": "Purchase exceeds tank",
    "Card used away from vehicle": "Card misuse", "Card used on several vehicles": "Card misuse", "Unapproved fuel station": "Card misuse",
    "Service overdue": "Service overdue", "Service due soon": "Service overdue",
    "Document expiring": "Document expiring", "Document expired": "Document expiring",
    "Licence expiring": "Document expiring", "Licence expired": "Document expiring",
    "Long idling": "Long idling",
    "Alcohol detected": "Alcohol detected", "Alcohol test refused": "Alcohol detected", "Trip without alcohol test": "Alcohol detected",
}


def category(alert_type: str) -> str:
    return CATEGORY.get(alert_type, "activity")


def raise_alert(type_, severity, vehicle=None, message="", dedupe_key=""):
    """Create an alert unless an open alert with the same dedupe key already exists."""
    if dedupe_key and Alert.objects.filter(dedupe_key=dedupe_key, status="Open").exists():
        return None
    alert = Alert.objects.create(type=type_, severity=severity, vehicle=vehicle, message=message[:400], dedupe_key=dedupe_key)
    try:
        notify(alert)
    except Exception:  # notifications must never break data capture
        logger.exception("Could not send notifications for alert %s", alert.pk)
    return alert


def notify(alert):
    from apps.accounts.models import Role, User
    from apps.core.models import CompanySettings

    row = CompanySettings.load().notification_matrix.get(NOTIFY_KEY.get(alert.type, ""), {})
    people = User.objects.filter(is_active=True, invite_token__isnull=True, role__in=[Role.ADMIN, Role.MANAGER])
    where = f" ({alert.vehicle.plate})" if alert.vehicle_id else ""
    subject = f"[{alert.severity}] {alert.type}{where}"
    if row.get("email"):
        emails = [u.email for u in people]
        if emails:
            send_mail(subject, alert.message, settings.DEFAULT_FROM_EMAIL, emails, fail_silently=True)
    if row.get("sms"):
        for u in people.exclude(phone=""):
            send_sms(u.phone, f"{subject}: {alert.message}")
