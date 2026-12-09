import csv
from collections import Counter
from datetime import timedelta

from django.db.models import Avg, Count, Sum
from django.db.models.functions import TruncMonth
from django.http import HttpResponse
from django.utils import timezone
from rest_framework import serializers, viewsets
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.permissions import REPORT_ACCESS, level_for
from apps.alerts.checks import maybe_run_checks, run_checks
from apps.alerts.models import Alert
from apps.fleet.models import Driver, Vehicle
from apps.fleet.status import display_status
from apps.fuel.models import FuelEntry

from .audit import log as audit
from .models import AuditLog, CompanySettings, ReportSchedule, default_matrix
from .reports import PERIODS, TITLES, build_report, export_response, send_scheduled_report


def pct_change(cur, prev):
    return round((cur - prev) / prev * 100, 1) if prev else None


def sum_between(start, end):
    a = FuelEntry.objects.filter(date__gte=start, date__lte=end).aggregate(c=Sum("cost"), l=Sum("litres"))
    return float(a["c"] or 0), float(a["l"] or 0)


def month_start(d, back=0):
    m = d.year * 12 + d.month - 1 - back
    return d.replace(year=m // 12, month=m % 12 + 1, day=1)


class DashboardView(APIView):
    resource = "dashboard"

    def get(self, request):
        maybe_run_checks()
        today = timezone.localdate()
        start = today - timedelta(days=13)
        by_day = {r["date"]: r for r in FuelEntry.objects.filter(date__gte=start).values("date").annotate(c=Sum("cost"), l=Sum("litres"))}
        series = [{"d": (start + timedelta(days=i)).strftime("%d %b"), "cost": float(by_day.get(start + timedelta(days=i), {}).get("c") or 0),
                   "litres": float(by_day.get(start + timedelta(days=i), {}).get("l") or 0)} for i in range(14)]
        cost, litres = sum_between(start, today)
        prev_cost, _ = sum_between(start - timedelta(days=14), start - timedelta(days=1))
        this_m, last_m = month_start(today), month_start(today, 1)
        kml = lambda a, b: FuelEntry.objects.filter(date__gte=a, date__lt=b, kml__isnull=False).aggregate(k=Avg("kml"))["k"] or 0
        vs = Vehicle.objects.filter(archived=False)
        open_alerts = Alert.objects.filter(status="Open")
        return Response({
            "vehicles": {"total": vs.count(), **{k.lower(): v for k, v in Counter(display_status(x) for x in vs).items()}},
            "fuel": {"cost14d": cost, "litres14d": litres, "changePct": pct_change(cost, prev_cost), "series": series},
            "avgKml": round(kml(this_m, today + timedelta(days=1)), 1), "avgKmlPrev": round(kml(last_m, this_m), 1),
            "alerts": {"open": open_alerts.count(), "high": open_alerts.filter(severity="High").count()},
        })


class FuelOverviewView(APIView):
    resource = "fuel"

    def get(self, request):
        if request.user.role == "Driver" and not request.user.is_superuser:
            raise PermissionDenied()
        today = timezone.localdate()
        monthly = []
        for back in range(5, -1, -1):
            a, b = month_start(today, back), month_start(today, back - 1)
            agg = FuelEntry.objects.filter(date__gte=a, date__lt=b).aggregate(c=Sum("cost"), l=Sum("litres"), k=Avg("kml"))
            monthly.append({"m": a.strftime("%b"), "cost": float(agg["c"] or 0), "litres": float(agg["l"] or 0), "kml": round(agg["k"] or 0, 2)})
        since = today - timedelta(days=29)
        by_vehicle = [{"id": r["vehicle__plate"], "cost": float(r["c"] or 0)} for r in
                      FuelEntry.objects.filter(date__gte=since).values("vehicle__plate").annotate(c=Sum("cost")).order_by("-c")]
        cost, litres = sum_between(since, today)
        # Like-for-like: month so far against the same number of days last month
        prev_start = month_start(today, 1)
        mtd, _ = sum_between(month_start(today), today)
        prev_same, _ = sum_between(prev_start, prev_start + timedelta(days=today.day - 1))
        return Response({"monthly": monthly, "byVehicle": by_vehicle, "avgPrice": round(cost / litres, 1) if litres else 0,
                         "monthCost": monthly[-1]["cost"], "monthLitres": monthly[-1]["litres"],
                         "monthChangePct": pct_change(mtd, prev_same),
                         "flagged": FuelEntry.objects.filter(status="Flagged").count()})


class CompanySerializer(serializers.ModelSerializer):
    class Meta:
        model = CompanySettings
        fields = ["company_name", "currency", "timezone", "distance_unit", "fuel_unit"]


class CompanyView(APIView):
    permission_classes = [IsAuthenticated]  # everyone needs the currency to format money

    def get(self, request):
        return Response(CompanySerializer(CompanySettings.load()).data)

    def put(self, request):
        if level_for(request.user, "settings") != "w":
            raise PermissionDenied()
        s = CompanySerializer(CompanySettings.load(), data=request.data, partial=True)
        s.is_valid(raise_exception=True)
        s.save()
        audit(request, "Updated company settings")
        return Response(s.data)


class NotificationView(APIView):
    resource = "settings"

    def get(self, request):
        # Merge with the defaults so rows added in newer versions appear for existing installations
        return Response({"matrix": {**default_matrix(), **CompanySettings.load().notification_matrix}})

    def put(self, request):
        matrix, base = request.data.get("matrix"), default_matrix()
        if not isinstance(matrix, dict):
            raise serializers.ValidationError({"matrix": "Expected an object."})
        clean = {k: {c: bool((matrix.get(k) or {}).get(c, False)) for c in ("in_app", "email", "sms")} for k in base}
        cs = CompanySettings.load()
        cs.notification_matrix = clean
        cs.save(update_fields=["notification_matrix"])
        audit(request, "Updated notification settings")
        return Response({"matrix": clean})


class AuditView(APIView):
    resource = "audit"

    def get(self, request):
        rows = AuditLog.objects.select_related("user")[:200]
        return Response([{"id": r.id, "time": r.created_at, "user": r.user.full_name if r.user else "System", "action": r.action} for r in rows])


class ReportView(APIView):
    resource = "reports"

    def get(self, request, kind):
        if kind not in TITLES:
            raise NotFound()
        allowed = REPORT_ACCESS.get(request.user.role)
        if allowed is not None and kind not in allowed and not request.user.is_superuser:
            raise PermissionDenied("Your role cannot open this report.")
        period = request.query_params.get("period", "30d")
        plate = request.query_params.get("vehicle") or None
        rep = build_report(kind, period if period in PERIODS else "30d", plate if plate != "All" else None)
        export = request.query_params.get("export")
        if export in ("csv", "xlsx", "pdf"):
            audit(request, f"Exported {rep['title']} as {export.upper()}")
            return export_response(rep, export)
        return Response(rep)


class ScheduleSerializer(serializers.ModelSerializer):
    class Meta:
        model = ReportSchedule
        fields = ["report_type", "frequency", "enabled", "recipients", "last_sent"]
        read_only_fields = ["report_type", "last_sent"]


class ReportScheduleViewSet(viewsets.GenericViewSet):
    resource = "reports"
    serializer_class = ScheduleSerializer
    lookup_field = "report_type"

    def get_queryset(self):
        for k in TITLES:
            ReportSchedule.objects.get_or_create(report_type=k)
        return ReportSchedule.objects.all()

    def list(self, request):
        return Response(self.get_serializer(self.get_queryset(), many=True).data)

    def partial_update(self, request, report_type=None):
        if level_for(request.user, "vehicles") != "w":
            raise PermissionDenied()
        obj = self.get_object()
        s = self.get_serializer(obj, data=request.data, partial=True)
        s.is_valid(raise_exception=True)
        s.save()
        audit(request, f"{'Enabled' if obj.enabled else 'Disabled'} scheduled {TITLES[obj.report_type].lower()} ({obj.frequency})")
        return Response(s.data)

    def send_now(self, request, report_type=None):
        if level_for(request.user, "vehicles") != "w":
            raise PermissionDenied()
        n = send_scheduled_report(self.get_object())
        return Response({"sent": n})


class ExportView(APIView):
    """Plain CSV exports of core records."""
    resource = "reports"

    def get(self, request, kind):
        need = {"vehicles": "vehicles", "drivers": "drivers", "fuel": "fuel"}.get(kind)
        if not need or level_for(request.user, need) not in ("r", "w"):
            raise PermissionDenied()
        if kind == "vehicles":
            head = ["Plate", "Make", "Model", "Type", "Year", "Driver", "Odometer", "Tank (L)"]
            rows = [[v.plate, v.make, v.model, v.type, v.year, v.driver.name if v.driver else "", v.odometer, v.tank_capacity]
                    for v in Vehicle.objects.filter(archived=False).select_related("driver")]
        elif kind == "drivers":
            head = ["Name", "Phone", "Licence", "Licence expiry"]
            rows = [[d.name, d.phone, d.licence_number, d.licence_expiry or ""] for d in Driver.objects.filter(active=True)]
        else:
            head = ["Date", "Vehicle", "Driver", "Station", "Source", "Litres", "Cost", "Status"]
            rows = [[e.date, e.vehicle.plate, e.driver.name if e.driver else "", e.station, e.source, e.litres, e.cost, e.status]
                    for e in FuelEntry.objects.select_related("vehicle", "driver")]
        r = HttpResponse(content_type="text/csv")
        r["Content-Disposition"] = f'attachment; filename="{kind}.csv"'
        r.write("\ufeff")
        w = csv.writer(r)
        w.writerow(head)
        w.writerows(rows)
        audit(request, f"Exported {kind} data")
        return r


class RunChecksView(APIView):
    resource = "settings"

    def post(self, request):
        return Response(run_checks())
