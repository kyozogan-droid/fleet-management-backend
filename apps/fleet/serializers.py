from datetime import timedelta

from django.db.models import Count, Sum
from django.utils import timezone
from rest_framework import serializers
from rest_framework.validators import UniqueValidator

from .status import display_status
from .models import Area, DailyCheck, Device, Document, Driver, DriverEvent, Trip, Vehicle


def driver_stats(days=30):
    since = timezone.now() - timedelta(days=days)
    stats = {}
    for row in DriverEvent.objects.filter(at__gte=since).values("driver_id", "type").annotate(n=Count("id")):
        stats.setdefault(row["driver_id"], {})[row["type"]] = row["n"]
    for row in Trip.objects.filter(started_at__gte=since).values("driver_id").annotate(n=Count("id"), idle=Sum("idle_minutes")):
        s = stats.setdefault(row["driver_id"], {})
        s["trips"], s["idle"] = row["n"], row["idle"] or 0
    return stats


def safety_score(s):
    """100 minus penalties: 2 per harsh braking, 1 per speeding event, 1 per 30 idle minutes (last 30 days)."""
    return max(0, min(100, round(100 - 2 * s.get("harsh_braking", 0) - s.get("speeding", 0) - s.get("idle", 0) / 30)))


class VehicleSerializer(serializers.ModelSerializer):
    # The public identifier of a vehicle is its plate number
    id = serializers.CharField(source="plate", max_length=20, validators=[UniqueValidator(queryset=Vehicle.objects.all(), message="A vehicle with this plate number already exists.")])
    tank = serializers.FloatField(source="tank_capacity", min_value=1)
    odo = serializers.IntegerField(source="odometer", min_value=0)
    kml = serializers.FloatField(source="avg_kml", read_only=True)
    location = serializers.CharField(source="location_text", read_only=True)
    driver = serializers.SerializerMethodField()
    driver_id = serializers.PrimaryKeyRelatedField(queryset=Driver.objects.all(), source="driver", required=False, allow_null=True)
    next_service = serializers.SerializerMethodField()
    status = serializers.SerializerMethodField()

    class Meta:
        model = Vehicle
        fields = ["id", "make", "model", "type", "year", "tank", "odo", "kml", "fuel_pct", "status", "driver", "driver_id",
                  "next_service", "location", "lat", "lng", "last_seen", "ignition", "speed", "heading"]
        read_only_fields = ["fuel_pct", "status", "lat", "lng", "last_seen", "ignition", "speed", "heading"]

    def validate_id(self, value):
        return value.strip().upper()

    def get_status(self, obj):
        return display_status(obj)

    def get_driver(self, obj):
        return obj.driver.name if obj.driver_id else "Unassigned"

    def get_next_service(self, obj):
        return getattr(obj, "next_due", None)


class DriverSerializer(serializers.ModelSerializer):
    licence = serializers.CharField(source="licence_number", required=False, allow_blank=True)
    vehicle = serializers.SerializerMethodField()
    assign_vehicle = serializers.CharField(write_only=True, required=False, allow_blank=True)
    score = serializers.SerializerMethodField()
    trips30d = serializers.SerializerMethodField()
    badge = serializers.CharField(source="badge_id", required=False, allow_blank=True, max_length=40)

    class Meta:
        model = Driver
        fields = ["id", "name", "phone", "licence", "licence_expiry", "badge", "vehicle", "assign_vehicle", "score", "trips30d", "user", "active"]
        extra_kwargs = {"licence_expiry": {"required": False, "allow_null": True}, "user": {"required": False, "allow_null": True}}

    def _stats(self, obj):
        cache = self.context.setdefault("_driver_stats", driver_stats())
        return cache.get(obj.id, {})

    def get_vehicle(self, obj):
        vs = list(obj.vehicles.all())
        return vs[0].plate if vs else "Unassigned"

    def get_score(self, obj):
        return safety_score(self._stats(obj))

    def get_trips30d(self, obj):
        return self._stats(obj).get("trips", 0)

    def validate_badge(self, value):
        value = value.strip()
        if value and Driver.objects.filter(badge_id=value).exclude(pk=self.instance.pk if self.instance else None).exists():
            raise serializers.ValidationError("This badge or PIN is already assigned to another driver.")
        return value

    def validate_assign_vehicle(self, value):
        if value and value != "Unassigned" and not Vehicle.objects.filter(plate=value, archived=False).exists():
            raise serializers.ValidationError("Vehicle not found.")
        return value

    def _assign(self, driver, plate):
        if plate is None:
            return
        Vehicle.objects.filter(driver=driver).update(driver=None)
        if plate and plate != "Unassigned":
            Vehicle.objects.filter(plate=plate).update(driver=driver)

    def create(self, validated):
        plate = validated.pop("assign_vehicle", None)
        driver = super().create(validated)
        self._assign(driver, plate)
        return driver

    def update(self, instance, validated):
        plate = validated.pop("assign_vehicle", None)
        driver = super().update(instance, validated)
        self._assign(driver, plate)
        return driver


class TripSerializer(serializers.ModelSerializer):
    vehicle = serializers.SlugRelatedField(slug_field="plate", read_only=True)
    driver = serializers.SerializerMethodField()
    date = serializers.SerializerMethodField()
    distance = serializers.FloatField(source="distance_km")
    fuel = serializers.FloatField(source="fuel_used")
    idle = serializers.IntegerField(source="idle_minutes")
    duration = serializers.SerializerMethodField()
    in_progress = serializers.SerializerMethodField()

    class Meta:
        model = Trip
        fields = ["id", "date", "vehicle", "driver", "distance", "fuel", "idle", "duration", "started_at", "ended_at", "in_progress"]

    def to_representation(self, obj):
        rep = super().to_representation(obj)
        rep["from"], rep["to"] = obj.origin, obj.destination or ("In progress" if not obj.ended_at else "")
        rep["distance"], rep["fuel"] = round(rep["distance"], 1), round(rep["fuel"], 1)
        return rep

    def get_driver(self, obj):
        return obj.driver.name if obj.driver_id else "-"

    def get_date(self, obj):
        return timezone.localtime(obj.started_at).date()

    def get_duration(self, obj):
        end = obj.ended_at or timezone.now()
        mins = int((end - obj.started_at).total_seconds() // 60)
        return f"{mins // 60} h {mins % 60:02d} min"

    def get_in_progress(self, obj):
        return obj.ended_at is None


class AreaSerializer(serializers.ModelSerializer):
    radius = serializers.IntegerField(source="radius_m", min_value=20, max_value=100000)
    alerts = serializers.ChoiceField(source="rule", choices=Area.RULES, required=False)

    class Meta:
        model = Area
        fields = ["id", "name", "type", "radius", "alerts", "lat", "lng"]

    def validate_lat(self, v):
        if not -90 <= v <= 90:
            raise serializers.ValidationError("Latitude must be between -90 and 90.")
        return v

    def validate_lng(self, v):
        if not -180 <= v <= 180:
            raise serializers.ValidationError("Longitude must be between -180 and 180.")
        return v


class DocumentSerializer(serializers.ModelSerializer):
    owner = serializers.CharField(write_only=True, required=False)
    status = serializers.SerializerMethodField()

    class Meta:
        model = Document
        fields = ["id", "name", "type", "owner", "expiry", "file", "status"]
        extra_kwargs = {"file": {"required": False, "allow_null": True}}

    def to_representation(self, obj):
        rep = super().to_representation(obj)
        rep["owner"] = obj.vehicle.plate if obj.vehicle_id else (obj.driver.name if obj.driver_id else "")
        return rep

    def get_status(self, obj):
        days = (obj.expiry - timezone.localdate()).days
        return "Expired" if days < 0 else "Expiring soon" if days <= 60 else "Valid"

    def validate(self, attrs):
        owner = attrs.pop("owner", None)
        if owner is not None:
            v = Vehicle.objects.filter(plate__iexact=owner.strip()).first()
            d = None if v else Driver.objects.filter(name__iexact=owner.strip()).first()
            if not v and not d:
                raise serializers.ValidationError({"owner": "Choose an existing vehicle plate or driver name."})
            attrs["vehicle"], attrs["driver"] = v, d
        elif not self.instance:
            raise serializers.ValidationError({"owner": "This field is required."})
        return attrs


class DeviceSerializer(serializers.ModelSerializer):
    vehicle = serializers.SlugRelatedField(slug_field="plate", queryset=Vehicle.objects.all(), required=False, allow_null=True)

    class Meta:
        model = Device
        fields = ["id", "name", "kind", "vehicle", "key_prefix", "active", "last_seen", "created_at"]
        read_only_fields = ["key_prefix", "last_seen", "created_at"]


class DailyCheckSerializer(serializers.ModelSerializer):
    vehicle = serializers.SlugRelatedField(slug_field="plate", queryset=Vehicle.objects.filter(archived=False))
    driver = serializers.SerializerMethodField()

    class Meta:
        model = DailyCheck
        fields = ["id", "vehicle", "driver", "items", "passed", "notes", "created_at"]
        read_only_fields = ["driver", "created_at"]

    def get_driver(self, obj):
        return obj.driver.name if obj.driver_id else "-"


class TelemetrySerializer(serializers.Serializer):
    plate = serializers.CharField(required=False)
    at = serializers.DateTimeField(required=False)
    lat = serializers.FloatField(required=False, min_value=-90, max_value=90)
    lng = serializers.FloatField(required=False, min_value=-180, max_value=180)
    speed = serializers.FloatField(required=False, min_value=0)
    ignition = serializers.BooleanField(required=False, allow_null=True)
    odometer = serializers.IntegerField(required=False, min_value=0)
    fuel_pct = serializers.FloatField(required=False, min_value=0, max_value=100)
    fuel_litres = serializers.FloatField(required=False, min_value=0)
    heading = serializers.FloatField(required=False, min_value=0, max_value=360)
    event = serializers.ChoiceField(choices=["harsh_braking", "speeding"], required=False)

    def validate(self, a):
        if ("lat" in a) != ("lng" in a):
            raise serializers.ValidationError("Send lat and lng together.")
        return a
