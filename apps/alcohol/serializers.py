from datetime import timedelta

from django.utils import timezone
from rest_framework import serializers

from apps.fleet.models import Driver, Vehicle

from .models import AlcoholTest
from .services import UNITS, bac_percent


class AlcoholTestSerializer(serializers.ModelSerializer):
    driver = serializers.CharField(source="driver.name", read_only=True)
    driver_id = serializers.IntegerField(read_only=True)
    vehicle = serializers.SerializerMethodField()
    reading = serializers.FloatField(source="reading_ug", read_only=True)
    bac = serializers.SerializerMethodField()
    reviewed_by = serializers.SerializerMethodField()
    needs_review = serializers.SerializerMethodField()

    class Meta:
        model = AlcoholTest
        fields = ["id", "driver", "driver_id", "vehicle", "tested_at", "reading", "bac", "raw_value", "raw_unit", "result", "test_type", "method",
                  "identity", "ignition_blocked", "photo", "lat", "lng", "notes", "review_note", "reviewed_by", "reviewed_at", "needs_review"]

    def get_vehicle(self, o):
        return o.vehicle.plate if o.vehicle_id else ""

    def get_bac(self, o):
        return bac_percent(o.reading_ug) if o.reading_ug is not None else None

    def get_reviewed_by(self, o):
        return o.reviewed_by.full_name if o.reviewed_by_id else ""

    def get_needs_review(self, o):
        return o.result in ("Caution", "Fail", "Refused") and not o.reviewed_at


class ManualTestSerializer(serializers.Serializer):
    """A test entered by a supervisor (for example with a handheld breathalyser)."""
    driver_id = serializers.PrimaryKeyRelatedField(queryset=Driver.objects.filter(active=True), source="driver")
    vehicle = serializers.SlugRelatedField(slug_field="plate", queryset=Vehicle.objects.filter(archived=False), required=False, allow_null=True)
    test_type = serializers.ChoiceField(choices=[t[0] for t in AlcoholTest.TYPES], default="Random")
    reading = serializers.FloatField(required=False, allow_null=True, min_value=0)
    unit = serializers.ChoiceField(choices=list(UNITS), default="ug100")
    refused = serializers.BooleanField(default=False)
    tested_at = serializers.DateTimeField(required=False)
    notes = serializers.CharField(required=False, allow_blank=True, max_length=300)
    photo = serializers.FileField(required=False, allow_null=True)

    def validate_tested_at(self, v):
        if v > timezone.now() + timedelta(minutes=5):
            raise serializers.ValidationError("The test time cannot be in the future.")
        return v

    def validate(self, a):
        if not a.get("refused") and a.get("reading") is None:
            raise serializers.ValidationError({"reading": "Enter the reading, or tick “refused”."})
        return a


class DeviceTestSerializer(serializers.Serializer):
    """A test uploaded by an alcohol tester (or the gateway it is connected to)."""
    plate = serializers.CharField(required=False)
    badge = serializers.CharField(required=False, allow_blank=True)
    at = serializers.DateTimeField(required=False)
    reading = serializers.FloatField(required=False, min_value=0)
    unit = serializers.ChoiceField(choices=list(UNITS), default="ug100")
    refused = serializers.BooleanField(default=False)
    test_type = serializers.ChoiceField(choices=[t[0] for t in AlcoholTest.TYPES], default="Interlock start")
    ignition_blocked = serializers.BooleanField(default=False)
    external_id = serializers.CharField(required=False, allow_blank=True, max_length=80)
    lat = serializers.FloatField(required=False, min_value=-90, max_value=90)
    lng = serializers.FloatField(required=False, min_value=-180, max_value=180)

    def validate(self, a):
        if not a.get("refused") and a.get("reading") is None:
            raise serializers.ValidationError({"reading": "Send the reading, or refused=true."})
        return a
