from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.core.validators import validate_upload


class Driver(models.Model):
    name = models.CharField(max_length=150)
    phone = models.CharField(max_length=30, blank=True)
    licence_number = models.CharField(max_length=50, blank=True)
    licence_expiry = models.DateField(null=True, blank=True)
    user = models.OneToOneField(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="driver")
    badge_id = models.CharField(max_length=40, blank=True, db_index=True, help_text="RFID / iButton / PIN used by in-vehicle devices to identify the driver")
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Vehicle(models.Model):
    TYPES = [("Truck", "Truck"), ("Pickup", "Pickup"), ("Van", "Van")]
    STATUSES = [("Moving", "Moving"), ("Idle", "Idle"), ("Parked", "Parked")]
    plate = models.CharField(max_length=20, unique=True)
    make = models.CharField(max_length=60)
    model = models.CharField(max_length=60)
    type = models.CharField(max_length=10, choices=TYPES, default="Truck")
    year = models.PositiveSmallIntegerField(default=2020)
    tank_capacity = models.FloatField(default=0, help_text="Litres")
    odometer = models.PositiveIntegerField(default=0)
    driver = models.ForeignKey(Driver, null=True, blank=True, on_delete=models.SET_NULL, related_name="vehicles")
    status = models.CharField(max_length=10, choices=STATUSES, default="Parked")
    fuel_pct = models.FloatField(default=0)
    avg_kml = models.FloatField(default=0)
    lat = models.FloatField(null=True, blank=True)
    lng = models.FloatField(null=True, blank=True)
    last_seen = models.DateTimeField(null=True, blank=True)
    location_text = models.CharField(max_length=150, blank=True)
    ignition = models.BooleanField(default=False)
    speed = models.FloatField(default=0, help_text="km/h, from the latest reading")
    heading = models.FloatField(null=True, blank=True, help_text="Compass bearing in degrees")
    idle_since = models.DateTimeField(null=True, blank=True)
    inside_areas = models.JSONField(default=list, blank=True)
    archived = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["plate"]

    def __str__(self):
        return self.plate


class DriverEvent(models.Model):
    TYPES = [("harsh_braking", "Harsh braking"), ("speeding", "Speeding")]
    driver = models.ForeignKey(Driver, on_delete=models.CASCADE, related_name="events")
    vehicle = models.ForeignKey(Vehicle, on_delete=models.CASCADE, related_name="events")
    type = models.CharField(max_length=20, choices=TYPES)
    at = models.DateTimeField(default=timezone.now, db_index=True)


class Trip(models.Model):
    vehicle = models.ForeignKey(Vehicle, on_delete=models.CASCADE, related_name="trips")
    driver = models.ForeignKey(Driver, null=True, blank=True, on_delete=models.SET_NULL, related_name="trips")
    started_at = models.DateTimeField(db_index=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    origin = models.CharField(max_length=150, blank=True)
    destination = models.CharField(max_length=150, blank=True)
    distance_km = models.FloatField(default=0)
    fuel_used = models.FloatField(default=0)
    idle_minutes = models.PositiveIntegerField(default=0)
    start_odometer = models.PositiveIntegerField(null=True, blank=True)
    start_fuel_litres = models.FloatField(null=True, blank=True)
    last_point_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-started_at"]


class PositionLog(models.Model):
    vehicle = models.ForeignKey(Vehicle, on_delete=models.CASCADE, related_name="positions")
    lat = models.FloatField()
    lng = models.FloatField()
    speed = models.FloatField(default=0)
    at = models.DateTimeField(db_index=True)

    class Meta:
        ordering = ["at"]
        indexes = [models.Index(fields=["vehicle", "at"])]


class Area(models.Model):
    TYPES = [("Depot", "Depot"), ("Fuel station", "Fuel station"), ("Restricted", "Restricted")]
    RULES = [("Entry and exit", "Entry and exit"), ("Alert on entry", "Alert on entry"), ("Alert on exit", "Alert on exit"),
             ("Approved for fuel purchases", "Approved for fuel purchases")]
    name = models.CharField(max_length=120)
    type = models.CharField(max_length=15, choices=TYPES)
    radius_m = models.PositiveIntegerField(default=300)
    rule = models.CharField(max_length=40, choices=RULES, default="Entry and exit")
    lat = models.FloatField()
    lng = models.FloatField()

    class Meta:
        ordering = ["name"]


class Document(models.Model):
    TYPES = [(t, t) for t in ("Insurance", "Inspection", "Licence", "Permit", "Other")]
    name = models.CharField(max_length=150)
    type = models.CharField(max_length=15, choices=TYPES, default="Other")
    vehicle = models.ForeignKey(Vehicle, null=True, blank=True, on_delete=models.CASCADE, related_name="documents")
    driver = models.ForeignKey(Driver, null=True, blank=True, on_delete=models.CASCADE, related_name="documents")
    expiry = models.DateField()
    file = models.FileField(upload_to="documents/%Y/%m/", null=True, blank=True, validators=[validate_upload])
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["expiry"]


class Device(models.Model):
    """A tracker or fuel sensor (or a bridge such as Firebase) that is allowed to post telemetry."""
    KINDS = [("all", "Tracker, fuel sensor and alcohol tester"), ("telemetry", "Tracker and fuel sensor"), ("alcohol", "Alcohol tester")]
    name = models.CharField(max_length=100)
    kind = models.CharField(max_length=10, choices=KINDS, default="all")
    vehicle = models.ForeignKey(Vehicle, null=True, blank=True, on_delete=models.SET_NULL, related_name="devices")
    key_hash = models.CharField(max_length=64, unique=True)
    key_prefix = models.CharField(max_length=8)
    active = models.BooleanField(default=True)
    last_seen = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class DailyCheck(models.Model):
    vehicle = models.ForeignKey(Vehicle, on_delete=models.CASCADE, related_name="checks")
    driver = models.ForeignKey(Driver, null=True, blank=True, on_delete=models.SET_NULL, related_name="checks")
    items = models.JSONField(default=list)
    passed = models.BooleanField(default=True)
    notes = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
