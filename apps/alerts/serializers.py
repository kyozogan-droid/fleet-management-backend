from rest_framework import serializers

from .models import Alert
from .services import category


class AlertSerializer(serializers.ModelSerializer):
    vehicle = serializers.SerializerMethodField()
    time = serializers.DateTimeField(source="created_at", read_only=True)
    category = serializers.SerializerMethodField()
    resolved_by = serializers.SerializerMethodField()

    class Meta:
        model = Alert
        fields = ["id", "type", "severity", "vehicle", "message", "time", "status", "note", "category", "resolved_by", "resolved_at"]

    def get_vehicle(self, obj):
        return obj.vehicle.plate if obj.vehicle_id else ""

    def get_category(self, obj):
        return category(obj.type)

    def get_resolved_by(self, obj):
        return obj.resolved_by.full_name if obj.resolved_by_id else ""
