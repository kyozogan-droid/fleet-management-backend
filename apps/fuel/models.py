from django.conf import settings
from django.db import models

from apps.core.validators import validate_upload
from apps.fleet.models import Driver, Vehicle


class FuelCard(models.Model):
    last4 = models.CharField(max_length=4)
    provider = models.CharField(max_length=60)
    vehicle = models.ForeignKey(Vehicle, null=True, blank=True, on_delete=models.SET_NULL, related_name="cards")
    monthly_limit = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    status = models.CharField(max_length=10, choices=[("Active", "Active"), ("Suspended", "Suspended")], default="Active")

    class Meta:
        ordering = ["provider", "last4"]
        unique_together = [("provider", "last4")]


class FuelEntry(models.Model):
    SOURCES = [("Manual", "Manual"), ("Fuel card", "Fuel card"), ("Sensor", "Sensor")]
    STATUSES = [("Verified", "Verified"), ("Flagged", "Flagged"), ("Reviewed", "Reviewed")]
    vehicle = models.ForeignKey(Vehicle, on_delete=models.CASCADE, related_name="fuel_entries")
    driver = models.ForeignKey(Driver, null=True, blank=True, on_delete=models.SET_NULL, related_name="fuel_entries")
    card = models.ForeignKey(FuelCard, null=True, blank=True, on_delete=models.SET_NULL, related_name="entries")
    date = models.DateField(db_index=True)
    recorded_at = models.DateTimeField(auto_now_add=True)
    litres = models.FloatField()
    cost = models.DecimalField(max_digits=12, decimal_places=2)
    station = models.CharField(max_length=150, blank=True)
    odometer = models.PositiveIntegerField(default=0)
    source = models.CharField(max_length=10, choices=SOURCES, default="Manual")
    status = models.CharField(max_length=10, choices=STATUSES, default="Verified")
    reason = models.CharField(max_length=400, blank=True)
    review_note = models.CharField(max_length=300, blank=True)
    kml = models.FloatField(null=True, blank=True)
    lat = models.FloatField(null=True, blank=True)
    lng = models.FloatField(null=True, blank=True)
    receipt = models.FileField(upload_to="receipts/%Y/%m/", null=True, blank=True, validators=[validate_upload])
    tank_checked = models.BooleanField(default=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-date", "-id"]
        verbose_name_plural = "fuel entries"


class TankReading(models.Model):
    vehicle = models.ForeignKey(Vehicle, on_delete=models.CASCADE, related_name="tank_readings")
    at = models.DateTimeField(db_index=True)
    level_pct = models.FloatField()
    litres = models.FloatField()

    class Meta:
        ordering = ["at"]
        indexes = [models.Index(fields=["vehicle", "at"])]


class DetectionRule(models.Model):
    key = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=80)
    description = models.CharField(max_length=250)
    threshold = models.FloatField(default=0)
    unit = models.CharField(max_length=40, blank=True)
    enabled = models.BooleanField(default=True)
    severity = models.CharField(max_length=10, choices=[("High", "High"), ("Medium", "Medium"), ("Low", "Low")], default="Medium")
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["order"]


DEFAULT_RULES = [
    ("drop", "Sudden fuel drop", "Tank level falls while the vehicle is parked or the engine is off.", 15, "litres", True, "High"),
    ("tank", "Purchase larger than tank", "Litres purchased exceed the vehicle's tank capacity.", 100, "% of tank", True, "High"),
    ("nofill", "Fuel not reaching the tank", "Fuel bought but the tank level does not rise by a similar amount.", 20, "% difference", True, "High"),
    ("card", "Card used away from vehicle", "Card transaction takes place far from the vehicle's position.", 5, "km", True, "Medium"),
    ("multi", "One card, several vehicles", "Same card used on different vehicles within a short period.", 24, "hours", True, "Medium"),
    ("station", "Unapproved station", "Fuel purchased outside approved areas.", 0, "approved areas only", False, "Medium"),
    ("idle", "Long idling", "Engine running without movement for too long.", 30, "minutes", True, "Low"),
    ("eff", "Unusual consumption", "Efficiency falls below the vehicle's normal range.", 15, "% below average", True, "Low"),
]


def ensure_default_rules():
    for i, (key, name, desc, th, unit, en, sev) in enumerate(DEFAULT_RULES):
        DetectionRule.objects.get_or_create(key=key, defaults=dict(name=name, description=desc, threshold=th, unit=unit, enabled=en, severity=sev, order=i))
