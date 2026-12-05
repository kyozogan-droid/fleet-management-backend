from rest_framework import serializers

from apps.alerts.checks import task_state
from apps.fleet.models import Vehicle

from .models import MaintenanceTask


class TaskSerializer(serializers.ModelSerializer):
    vehicle = serializers.SlugRelatedField(slug_field="plate", queryset=Vehicle.objects.filter(archived=False))
    due = serializers.DateField(source="due_date", required=False, allow_null=True)
    status = serializers.SerializerMethodField()
    cost = serializers.FloatField(required=False, allow_null=True, min_value=0)

    class Meta:
        model = MaintenanceTask
        fields = ["id", "vehicle", "job", "due", "due_odometer", "status", "cost", "completed_on", "notes"]
        read_only_fields = ["completed_on"]

    def get_status(self, obj):
        return task_state(obj)

    def validate(self, a):
        if not self.instance and not a.get("due_date") and not a.get("due_odometer"):
            raise serializers.ValidationError({"due": "Set a due date or a due odometer reading."})
        return a
