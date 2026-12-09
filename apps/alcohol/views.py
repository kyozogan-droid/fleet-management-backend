from datetime import timedelta

from django.db.models import Count, Q
from django.utils import timezone
from rest_framework import mixins, serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from apps.accounts.permissions import level_for
from apps.core.audit import log as audit
from apps.core.models import CompanySettings
from apps.fleet.auth import DeviceKeyAuthentication, HasDeviceKey
from apps.fleet.models import Driver, Vehicle

from .models import AlcoholTest
from .serializers import AlcoholTestSerializer, DeviceTestSerializer, ManualTestSerializer
from .services import record_test


def is_driver(user):
    return user.role == "Driver" and not user.is_superuser


class AlcoholTestViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, mixins.CreateModelMixin, viewsets.GenericViewSet):
    resource = "alcohol"
    serializer_class = AlcoholTestSerializer
    parser_classes = [JSONParser, MultiPartParser, FormParser]

    def get_queryset(self):
        qs = AlcoholTest.objects.select_related("driver", "vehicle", "reviewed_by")
        if is_driver(self.request.user):  # drivers see only their own results
            qs = qs.filter(driver__user=self.request.user)
        p = self.request.query_params
        for key, field in (("driver", "driver_id"), ("result", "result"), ("vehicle", "vehicle__plate"), ("type", "test_type")):
            if p.get(key):
                qs = qs.filter(**{field: p[key]})
        if p.get("from"):
            qs = qs.filter(tested_at__date__gte=p["from"])
        if p.get("to"):
            qs = qs.filter(tested_at__date__lte=p["to"])
        if p.get("needs_review") == "1":
            qs = qs.filter(result__in=["Caution", "Fail", "Refused"], reviewed_at__isnull=True)
        return qs[: int(p.get("limit", 500))] if self.action == "list" else qs

    def create(self, request, *args, **kwargs):
        s = ManualTestSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        vehicle = d.get("vehicle") or d["driver"].vehicles.filter(archived=False).first()
        test = record_test(d["driver"], d.get("tested_at") or timezone.now(), reading=d.get("reading"), unit=d["unit"], refused=d["refused"], vehicle=vehicle,
                           test_type=d["test_type"], method="Supervisor entry", identity="Entered by supervisor", notes=d.get("notes", ""),
                           photo=d.get("photo"), recorded_by=request.user)
        audit(request, f"Recorded alcohol test for {d['driver'].name}: {test.result}")
        return Response(AlcoholTestSerializer(test).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"])
    def review(self, request, pk=None):
        test = self.get_object()
        note = str(request.data.get("note", "")).strip()
        if not note:
            raise ValidationError({"note": "Describe the action taken."})
        test.review_note, test.reviewed_by, test.reviewed_at = note[:300], request.user, timezone.now()
        test.save(update_fields=["review_note", "reviewed_by", "reviewed_at"])
        audit(request, f"Reviewed alcohol test for {test.driver.name} ({test.result})")
        return Response(self.get_serializer(test).data)


class SummaryView(APIView):
    resource = "alcohol"

    def get(self, request):
        if is_driver(request.user):
            raise PermissionDenied()
        days = min(int(request.query_params.get("days", 30)), 365)
        since = timezone.now() - timedelta(days=days)
        qs = AlcoholTest.objects.filter(tested_at__gte=since)
        n = lambda **f: qs.filter(**f).count()
        total, passed = qs.count(), n(result="Pass")
        by_day = {}
        for t in qs.filter(tested_at__gte=timezone.now() - timedelta(days=13)).values_list("tested_at", "result"):
            day = timezone.localtime(t[0]).date()
            row = by_day.setdefault(day, {"pass": 0, "flagged": 0})
            row["pass" if t[1] == "Pass" else "flagged"] += 1
        today = timezone.localdate()
        series = [{"d": (today - timedelta(days=i)).strftime("%d %b"), **by_day.get(today - timedelta(days=i), {"pass": 0, "flagged": 0})} for i in range(13, -1, -1)]
        drivers = []
        for d in Driver.objects.filter(active=True).annotate(
                tests=Count("alcohol_tests", filter=Q(alcohol_tests__tested_at__gte=since)),
                bad=Count("alcohol_tests", filter=Q(alcohol_tests__tested_at__gte=since, alcohol_tests__result__in=["Caution", "Fail", "Refused"]))):
            last = d.alcohol_tests.first()
            drivers.append({"id": d.id, "name": d.name, "tests": d.tests, "flagged": d.bad, "passRate": round(100 * (d.tests - d.bad) / d.tests) if d.tests else None,
                            "lastTest": last.tested_at if last else None, "lastResult": last.result if last else None})
        drivers.sort(key=lambda r: (-r["flagged"], r["name"]))
        return Response({"days": days, "total": total, "passRate": round(100 * passed / total) if total else None, "fail": n(result="Fail"), "caution": n(result="Caution"),
                         "refused": n(result="Refused"), "needReview": AlcoholTest.objects.filter(result__in=["Caution", "Fail", "Refused"], reviewed_at__isnull=True).count(),
                         "series": series, "drivers": drivers})


class PolicyView(APIView):
    resource = "alcohol"

    def get(self, request):
        cs = CompanySettings.load()
        return Response({"warnUg": cs.alcohol_warn_ug, "failUg": cs.alcohol_fail_ug, "requirePretrip": cs.alcohol_require_pretrip})

    def put(self, request):
        if level_for(request.user, "settings") != "w":
            raise PermissionDenied("Only administrators can change the alcohol policy.")
        warn, fail = request.data.get("warnUg", request.data.get("warn_ug")), request.data.get("failUg", request.data.get("fail_ug"))
        try:
            warn, fail = float(warn), float(fail)
        except (TypeError, ValueError):
            raise ValidationError("Enter valid numbers for both limits.")
        if warn < 0 or fail <= 0 or warn > fail:
            raise ValidationError("The caution level must not be above the fail level, and the fail level must be above zero.")
        cs = CompanySettings.load()
        cs.alcohol_warn_ug, cs.alcohol_fail_ug = warn, fail
        cs.alcohol_require_pretrip = bool(request.data.get("requirePretrip", request.data.get("require_pretrip", False)))
        cs.save(update_fields=["alcohol_warn_ug", "alcohol_fail_ug", "alcohol_require_pretrip"])
        audit(request, f"Updated alcohol policy (caution {warn:g}, fail {fail:g} µg/100 ml, pre-trip test {'required' if cs.alcohol_require_pretrip else 'not required'})")
        return Response({"warnUg": warn, "failUg": fail, "requirePretrip": cs.alcohol_require_pretrip})


class AlcoholIngestView(APIView):
    """POST results from an alcohol tester or gateway: one test, or a list (`{"readings": [...]}`, up to 100).
    Identify the driver with `badge` (RFID, iButton or PIN registered on the driver profile). Without a badge the vehicle's
    assigned driver is used and the test is marked as unverified. Re-sending the same `external_id` is ignored."""
    authentication_classes = [DeviceKeyAuthentication]
    permission_classes = [HasDeviceKey]
    parser_classes = [JSONParser, MultiPartParser, FormParser]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "ingest"

    def post(self, request):
        device = request.auth
        if device.kind == "telemetry":
            raise PermissionDenied("This device key is not allowed to send alcohol tests.")
        items = request.data.get("readings") if isinstance(request.data, dict) and "readings" in request.data else request.data
        items = items if isinstance(items, list) else [items]
        if len(items) > 100:
            raise ValidationError("Send at most 100 tests per request.")
        accepted, duplicates, errors = 0, 0, []
        for i, raw in enumerate(items):
            s = DeviceTestSerializer(data=raw)
            if not s.is_valid():
                errors.append({"index": i, "errors": s.errors})
                continue
            d = s.validated_data
            plate = d.get("plate")
            vehicle = device.vehicle or (Vehicle.objects.filter(plate__iexact=plate, archived=False).first() if plate else None)
            driver, identity = None, ""
            if d.get("badge"):
                driver = Driver.objects.filter(badge_id=d["badge"], active=True).first()
                identity = "Badge / PIN"
                if not driver:
                    errors.append({"index": i, "errors": {"badge": ["No driver has this badge."]}})
                    continue
            elif vehicle and vehicle.driver_id:
                driver, identity = vehicle.driver, "Assigned driver (unverified)"
            if driver is None:
                errors.append({"index": i, "errors": {"driver": ["Send a badge, or a plate for a vehicle with an assigned driver."]}})
                continue
            ext = d.get("external_id", "")
            if ext and AlcoholTest.objects.filter(device=device, external_id=ext).exists():
                duplicates += 1
                continue
            record_test(driver, d.get("at") or timezone.now(), reading=d.get("reading"), unit=d["unit"], refused=d["refused"], vehicle=vehicle, device=device,
                        test_type=d["test_type"], method="Device", identity=identity, ignition_blocked=d["ignition_blocked"], external_id=ext,
                        lat=d.get("lat"), lng=d.get("lng"), photo=request.FILES.get("photo") if len(items) == 1 else None)
            accepted += 1
        device.last_seen = timezone.now()
        device.save(update_fields=["last_seen"])
        code = status.HTTP_202_ACCEPTED if (accepted or duplicates) else status.HTTP_400_BAD_REQUEST
        return Response({"accepted": accepted, "duplicates": duplicates, "errors": errors}, status=code)
