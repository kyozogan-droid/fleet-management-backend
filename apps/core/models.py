from django.conf import settings
from django.db import models


def default_matrix():
    # Keys match the alert categories used by apps.alerts.services.NOTIFY_CATEGORY
    return {
        "Possible fuel theft": {"in_app": True, "email": True, "sms": True},
        "Purchase exceeds tank": {"in_app": True, "email": True, "sms": False},
        "Card misuse": {"in_app": True, "email": True, "sms": False},
        "Service overdue": {"in_app": True, "email": False, "sms": False},
        "Document expiring": {"in_app": True, "email": False, "sms": False},
        "Long idling": {"in_app": True, "email": False, "sms": False},
    }


class CompanySettings(models.Model):
    """Single-row table holding organisation-wide preferences."""
    company_name = models.CharField(max_length=150, default="My Company")
    currency = models.CharField(max_length=5, default="KES")
    timezone = models.CharField(max_length=50, default="Africa/Nairobi")
    distance_unit = models.CharField(max_length=10, default="Kilometres")
    fuel_unit = models.CharField(max_length=10, default="Litres")
    notification_matrix = models.JSONField(default=default_matrix)

    class Meta:
        verbose_name_plural = "company settings"

    @classmethod
    def load(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class AuditLog(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    action = models.CharField(max_length=300)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]


class ReportSchedule(models.Model):
    REPORTS = [("fuel", "Fuel"), ("maintenance", "Maintenance"), ("drivers", "Driver performance"), ("alerts", "Alerts summary")]
    report_type = models.CharField(max_length=20, choices=REPORTS, unique=True)
    frequency = models.CharField(max_length=10, choices=[("Daily", "Daily"), ("Weekly", "Weekly"), ("Monthly", "Monthly")], default="Weekly")
    enabled = models.BooleanField(default=False)
    recipients = models.TextField(blank=True, help_text="Comma-separated emails. Empty = all administrators and managers.")
    last_sent = models.DateTimeField(null=True, blank=True)
