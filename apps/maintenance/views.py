from django.utils import timezone
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from apps.core.audit import log as audit
from apps.core.viewsets import AuditedViewSet

from .models import MaintenanceTask
from .serializers import TaskSerializer


class TaskViewSet(AuditedViewSet):
    resource, noun = "maintenance", "maintenance task"
    serializer_class = TaskSerializer

    def get_queryset(self):
        qs = MaintenanceTask.objects.select_related("vehicle")
        if self.request.query_params.get("vehicle"):
            qs = qs.filter(vehicle__plate=self.request.query_params["vehicle"])
        return qs

    def label(self, obj):
        return f"“{obj.job}” for {obj.vehicle.plate}"

    @action(detail=True, methods=["post"])
    def complete(self, request, pk=None):
        task = self.get_object()
        if task.completed_on:
            raise ValidationError("This task is already completed.")
        try:
            cost = float(request.data.get("cost") or 0)
        except (TypeError, ValueError):
            raise ValidationError({"cost": "Enter a valid amount."})
        task.completed_on, task.cost, task.notes = timezone.localdate(), cost, str(request.data.get("notes", ""))[:300]
        task.save()
        # Resolve open alerts that referred to this task
        from apps.alerts.models import Alert
        Alert.objects.filter(dedupe_key__in=[f"task-overdue:{task.pk}", f"task-soon:{task.pk}"], status="Open").update(
            status="Resolved", note="Task completed", resolved_by=request.user, resolved_at=timezone.now())
        audit(request, f"Completed maintenance task {self.label(task)}")
        return Response(self.get_serializer(task).data)
