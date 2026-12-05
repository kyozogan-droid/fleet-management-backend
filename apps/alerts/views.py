from django.utils import timezone
from rest_framework import mixins, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from apps.core.audit import log as audit

from .models import Alert
from .serializers import AlertSerializer
from .services import CATEGORY


class AlertViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    resource = "alerts"
    serializer_class = AlertSerializer

    def get_queryset(self):
        qs = Alert.objects.select_related("vehicle", "resolved_by")
        p = self.request.query_params
        for key in ("status", "severity"):
            if p.get(key):
                qs = qs.filter(**{key: p[key]})
        if p.get("vehicle"):
            qs = qs.filter(vehicle__plate=p["vehicle"])
        if p.get("category"):
            qs = qs.filter(type__in=[t for t, c in CATEGORY.items() if c == p["category"]])
        return qs[: int(p.get("limit", 500))] if self.action == "list" else qs

    @action(detail=True, methods=["post"])
    def resolve(self, request, pk=None):
        alert = self.get_object()
        if alert.status == "Resolved":
            raise ValidationError("This alert is already resolved.")
        alert.status, alert.note = "Resolved", str(request.data.get("note", ""))[:300]
        alert.resolved_by, alert.resolved_at = request.user, timezone.now()
        alert.save()
        audit(request, f"Resolved alert: {alert.type}" + (f" ({alert.vehicle.plate})" if alert.vehicle_id else ""))
        return Response(self.get_serializer(alert).data)
