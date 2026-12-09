from rest_framework import serializers

from apps.fleet.models import Vehicle

from .models import DetectionRule, FuelCard, FuelEntry


class FuelEntrySerializer(serializers.ModelSerializer):
    vehicle = serializers.SlugRelatedField(slug_field="plate", queryset=Vehicle.objects.filter(archived=False))
    driver = serializers.SerializerMethodField()
    odo = serializers.IntegerField(source="odometer", min_value=0, required=False)
    cost = serializers.FloatField(min_value=0)
    litres = serializers.FloatField(min_value=0.1)
    card = serializers.PrimaryKeyRelatedField(queryset=FuelCard.objects.all(), required=False, allow_null=True)

    class Meta:
        model = FuelEntry
        fields = ["id", "date", "vehicle", "driver", "card", "litres", "cost", "station", "odo", "source", "status", "reason",
                  "review_note", "kml", "lat", "lng", "receipt"]
        read_only_fields = ["status", "reason", "review_note", "kml"]
        extra_kwargs = {"receipt": {"required": False, "allow_null": True}}

    def get_driver(self, obj):
        return obj.driver.name if obj.driver_id else "-"


class FuelCardSerializer(serializers.ModelSerializer):
    vehicle = serializers.SlugRelatedField(slug_field="plate", queryset=Vehicle.objects.filter(archived=False), required=False, allow_null=True)
    limit = serializers.FloatField(source="monthly_limit", min_value=0)
    spent = serializers.SerializerMethodField()

    class Meta:
        model = FuelCard
        fields = ["id", "last4", "provider", "vehicle", "limit", "spent", "status"]

    def get_spent(self, obj):
        return float(getattr(obj, "spent", 0) or 0)

    def validate_last4(self, v):
        if not (len(v) == 4 and v.isdigit()):
            raise serializers.ValidationError("Enter the last 4 digits of the card.")
        return v


class RuleSerializer(serializers.ModelSerializer):
    id = serializers.CharField(source="key", read_only=True)

    class Meta:
        model = DetectionRule
        fields = ["id", "name", "description", "threshold", "unit", "enabled", "severity"]
        read_only_fields = ["name", "description", "unit"]

    def validate_threshold(self, v):
        if v < 0:
            raise serializers.ValidationError("Threshold cannot be negative.")
        return v
