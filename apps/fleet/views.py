from datetime import datetime, timedelta
from datetime import timezone as dt_tz

from django.db.models import Min, Q
from django.utils import timezone
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from apps.accounts.permissions import level_for
from apps.core.audit import log as audit
from apps.core.viewsets import AuditedViewSet

from .auth import DeviceKeyAuthentication, HasDeviceKey, new_device_key
from .geo import path_km
from .models import Area, DailyCheck, Device, Document, Driver, PositionLog, Trip, Vehicle
from .serializers import (AreaSerializer, DailyCheckSerializer, DeviceSerializer, DocumentSerializer, DriverSerializer,
                          TelemetrySerializer, TripSerializer, VehicleSerializer)
from .telemetry import process_telemetry


def driver_profile(user):
    return getattr(user, "driver", None)


class VehicleViewSet(AuditedViewSet):
    resource, noun = "vehicles", "vehicle"
    serializer_class = VehicleSerializer
    lookup_field, lookup_value_regex = "plate", "[^/]+"

    def get_queryset(self):
        qs = Vehicle.objects.select_related("driver").annotate(next_due=Min("tasks__due_date", filter=Q(tasks__completed_on__isnull=True)))
        if self.request.query_params.get("archived") != "1" and self.action == "list":
            qs = qs.filter(archived=False)
        return qs

    def label(self, obj):
        return obj.plate

    def perform_destroy(self, instance):  # vehicles are archived, never deleted, so history is preserved
        instance.archived = True
        instance.save(update_fields=["archived"])
        audit(self.request, f"Archived vehicle {instance.plate}")

    @action(detail=True, methods=["get"], url_path="tank-history")
    def tank_history(self, request, plate=None):
        vehicle = self.get_object()
        hours = min(int(request.query_params.get("hours", 24) or 24), 24 * 14)
        since = timezone.now() - timedelta(hours=hours)
        rows = vehicle.tank_readings.filter(at__gte=since).order_by("at").values("at", "level_pct")
        return Response([{"t": r["at"], "l": r["level_pct"]} for r in rows[:1500]])

    @action(detail=True, methods=["get"])
    def route(self, request, plate=None):
        """Recorded positions for a day (?date=YYYY-MM-DD) or the most recent minutes (?minutes=60)."""
        vehicle = self.get_object()
        if request.query_params.get("minutes"):
            end = timezone.now()
            start = end - timedelta(minutes=min(int(request.query_params["minutes"]), 24 * 60))
            day = timezone.localdate()
        else:
            try:
                day = datetime.strptime(request.query_params.get("date", ""), "%Y-%m-%d").date()
            except ValueError:
                day = timezone.localdate()
            # ?tz=<minutes east of UTC> lets the browser ask for its own local day; default is the server's time zone
            try:
                offset = timedelta(minutes=int(request.query_params["tz"]))
                start = datetime.combine(day, datetime.min.time(), tzinfo=dt_tz.utc) - offset
            except (KeyError, ValueError):
                start = timezone.make_aware(datetime.combine(day, datetime.min.time()))
            end = start + timedelta(days=1)
        return Response(route_payload(vehicle.positions.filter(at__gte=start, at__lt=end), day))


def route_payload(qs, day=None):
    pts = list(qs.values_list("lat", "lng", "speed", "at"))
    step = max(1, len(pts) // 3000)  # keep the response light but accurate
    return {"date": day, "count": len(pts), "distanceKm": round(path_km([(p[0], p[1]) for p in pts]), 2),
            "points": [{"lat": a, "lng": b, "speed": s, "at": t} for a, b, s, t in pts[::step]]}


class DriverViewSet(AuditedViewSet):
    resource, noun = "drivers", "driver"
    serializer_class = DriverSerializer

    def get_queryset(self):
        return Driver.objects.filter(active=True).prefetch_related("vehicles")

    def perform_destroy(self, instance):
        instance.active = False
        instance.save(update_fields=["active"])
        instance.vehicles.update(driver=None)
        audit(self.request, f"Removed driver {instance.name}")


class TripViewSet(viewsets.ReadOnlyModelViewSet):
    resource = "trips"
    serializer_class = TripSerializer

    @action(detail=True, methods=["get"])
    def route(self, request, pk=None):
        trip = self.get_object()
        qs = PositionLog.objects.filter(vehicle=trip.vehicle, at__gte=trip.started_at, at__lte=trip.ended_at or timezone.now())
        return Response(route_payload(qs, timezone.localtime(trip.started_at).date()))

    def get_queryset(self):
        qs = Trip.objects.select_related("vehicle", "driver")
        p = self.request.query_params
        if p.get("vehicle"):
            qs = qs.filter(vehicle__plate=p["vehicle"])
        return qs[:500] if self.action == "list" else qs


class AreaViewSet(AuditedViewSet):
    resource, noun = "areas", "area"
    serializer_class = AreaSerializer
    queryset = Area.objects.all()


class DocumentViewSet(AuditedViewSet):
    resource, noun = "documents", "document"
    serializer_class = DocumentSerializer
    parser_classes = [MultiPartParser, FormParser, JSONParser]
    queryset = Document.objects.select_related("vehicle", "driver")


class DeviceViewSet(mixins.ListModelMixin, mixins.CreateModelMixin, mixins.UpdateModelMixin, mixins.DestroyModelMixin, viewsets.GenericViewSet):
    resource = "devices"
    serializer_class = DeviceSerializer
    queryset = Device.objects.select_related("vehicle")

    def create(self, request, *args, **kwargs):
        s = self.get_serializer(data=request.data)
        s.is_valid(raise_exception=True)
        key, hashed, prefix = new_device_key()
        device = s.save(key_hash=hashed, key_prefix=prefix)
        audit(request, f"Created device key {device.name}")
        return Response({**DeviceSerializer(device).data, "key": key}, status=status.HTTP_201_CREATED)  # shown once

    def perform_destroy(self, instance):
        audit(self.request, f"Revoked device key {instance.name}")
        instance.delete()


class DailyCheckViewSet(mixins.ListModelMixin, mixins.CreateModelMixin, viewsets.GenericViewSet):
    resource = "checks"
    serializer_class = DailyCheckSerializer

    def get_queryset(self):
        qs = DailyCheck.objects.select_related("vehicle", "driver")
        if self.request.user.role == "Driver" and not self.request.user.is_superuser:
            qs = qs.filter(driver=driver_profile(self.request.user))
        return qs[:200]

    def perform_create(self, serializer):
        user = self.request.user
        vehicle = serializer.validated_data["vehicle"]
        driver = vehicle.driver
        if user.role == "Driver" and not user.is_superuser:
            driver = driver_profile(user)
            if not driver or vehicle.driver_id != driver.id:
                raise PermissionDenied("You can only submit checks for your own vehicle.")
        items = serializer.validated_data.get("items", [])
        serializer.save(driver=driver, passed=all(i.get("ok") for i in items) if items else True)


class PortalView(APIView):
    """What a driver sees on their phone: their profile, vehicle and today's check status."""
    resource = "portal"

    def get(self, request):
        driver = driver_profile(request.user)
        if request.query_params.get("driver") and level_for(request.user, "settings") == "w":
            driver = Driver.objects.filter(pk=request.query_params["driver"]).first()  # administrators can preview any driver
        if not driver:
            return Response({"driver": None, "vehicle": None, "checkedToday": False})
        vehicle = driver.vehicles.filter(archived=False).annotate(next_due=Min("tasks__due_date", filter=Q(tasks__completed_on__isnull=True))).first()
        from .serializers import driver_stats, safety_score
        d = DriverSerializer(driver, context={"_driver_stats": driver_stats()}).data
        return Response({
            "driver": d, "score": safety_score(driver_stats().get(driver.id, {})),
            "vehicle": VehicleSerializer(vehicle).data if vehicle else None,
            "checkedToday": bool(vehicle and vehicle.checks.filter(created_at__date=timezone.localdate()).exists()),
        })


class TelemetryIngestView(APIView):
    """POST telemetry from a tracker, fuel sensor or bridge (e.g. Firebase). Accepts one reading or a list."""
    authentication_classes = [DeviceKeyAuthentication]
    permission_classes = [HasDeviceKey]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "ingest"

    def post(self, request):
        items = request.data.get("readings") if isinstance(request.data, dict) and "readings" in request.data else request.data
        items = items if isinstance(items, list) else [items]
        if len(items) > 500:
            raise ValidationError("Send at most 500 readings per request.")
        device, valid, errors = request.auth, [], []
        if device.kind == "alcohol":
            raise PermissionDenied("This device key is only allowed to send alcohol tests.")
        for i, raw in enumerate(items):
            s = TelemetrySerializer(data=raw)
            if not s.is_valid():
                errors.append({"index": i, "errors": s.errors})
                continue
            plate = s.validated_data.get("plate")
            vehicle = device.vehicle or (Vehicle.objects.filter(plate__iexact=plate, archived=False).first() if plate else None)
            if vehicle is None or (plate and device.vehicle and device.vehicle.plate.lower() != plate.lower()):
                errors.append({"index": i, "errors": {"plate": ["Unknown vehicle, or it does not match this device."]}})
                continue
            valid.append((s.validated_data.get("at") or timezone.now(), vehicle, s.validated_data))
        for _, vehicle, data in sorted(valid, key=lambda x: x[0]):
            data["at"] = data.get("at") or timezone.now()
            process_telemetry(Vehicle.objects.get(pk=vehicle.pk), data)
        device.last_seen = timezone.now()
        device.save(update_fields=["last_seen"])
        return Response({"accepted": len(valid), "errors": errors}, status=status.HTTP_202_ACCEPTED if valid else status.HTTP_400_BAD_REQUEST)
