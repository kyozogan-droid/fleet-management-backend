import csv
import io
from datetime import date, timedelta

from django.conf import settings
from django.core.mail import EmailMessage
from django.db.models import Count, Sum
from django.http import HttpResponse
from django.utils import timezone

from apps.alerts.models import Alert
from apps.fleet.models import Driver
from apps.fleet.serializers import driver_stats, safety_score
from apps.fuel.models import FuelEntry
from apps.maintenance.models import MaintenanceTask

from .models import CompanySettings, ReportSchedule

PERIODS = {"7d": "Last 7 days", "30d": "Last 30 days", "90d": "Last 90 days", "ytd": "This year"}
TITLES = {"fuel": "Fuel report", "maintenance": "Maintenance report", "drivers": "Driver performance", "alerts": "Alerts summary"}


def period_start(period):
    today = timezone.localdate()
    if period == "ytd":
        return date(today.year, 1, 1)
    return today - timedelta(days=({"7d": 7, "30d": 30, "90d": 90}.get(period, 30)) - 1)


def build_report(kind, period="30d", plate=None):
    from apps.fleet.models import Vehicle

    start, cur = period_start(period), CompanySettings.load().currency
    vehicles = Vehicle.objects.filter(archived=False)
    if plate:
        vehicles = vehicles.filter(plate=plate)
    if kind == "fuel":
        head = ["Vehicle", "Purchases", "Litres", f"Cost ({cur})", "Avg price per litre"]
        agg = {r["vehicle_id"]: r for r in FuelEntry.objects.filter(date__gte=start).values("vehicle_id").annotate(n=Count("id"), l=Sum("litres"), c=Sum("cost"))}
        rows = []
        for v in vehicles:
            a = agg.get(v.id, {})
            litres, cost = round(a.get("l") or 0, 1), round(float(a.get("c") or 0))
            rows.append([v.plate, a.get("n", 0), litres, cost, round(cost / litres) if litres else 0])
    elif kind == "maintenance":
        head = ["Vehicle", "Task", "Completed", f"Cost ({cur})"]
        qs = MaintenanceTask.objects.filter(completed_on__gte=start, vehicle__in=vehicles).select_related("vehicle").order_by("-completed_on")
        rows = [[t.vehicle.plate, t.job, t.completed_on.strftime("%d %b %Y"), round(float(t.cost or 0))] for t in qs]
    elif kind == "drivers":
        head = ["Driver", "Vehicle", "Safety score", "Trips (30 days)"]
        stats = driver_stats()
        rows = []
        for d in Driver.objects.filter(active=True).prefetch_related("vehicles"):
            veh = d.vehicles.first()
            if plate and (not veh or veh.plate != plate):
                continue
            rows.append([d.name, veh.plate if veh else "Unassigned", safety_score(stats.get(d.id, {})), stats.get(d.id, {}).get("trips", 0)])
    elif kind == "alerts":
        head = ["Type", "Vehicle", "Severity", "Status", "Raised"]
        qs = Alert.objects.filter(created_at__date__gte=start).select_related("vehicle")
        if plate:
            qs = qs.filter(vehicle__plate=plate)
        rows = [[a.type, a.vehicle.plate if a.vehicle_id else "-", a.severity, a.status, timezone.localtime(a.created_at).strftime("%d %b %Y")] for a in qs]
    else:
        raise ValueError(kind)
    return {"type": kind, "title": TITLES[kind], "period": PERIODS.get(period, PERIODS["30d"]), "vehicle": plate or "All vehicles", "head": head, "rows": rows}


def to_csv_bytes(rep):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(rep["head"])
    w.writerows(rep["rows"])
    return buf.getvalue().encode("utf-8-sig")


def export_response(rep, fmt):
    name = f"{rep['type']}-report"
    if fmt == "csv":
        r = HttpResponse(to_csv_bytes(rep), content_type="text/csv")
    elif fmt == "xlsx":
        from openpyxl import Workbook
        from openpyxl.styles import Font

        wb = Workbook()
        ws = wb.active
        ws.title = rep["title"][:30]
        ws.append(rep["head"])
        for c in ws[1]:
            c.font = Font(bold=True)
        for row in rep["rows"]:
            ws.append(row)
        for col in ws.columns:
            ws.column_dimensions[col[0].column_letter].width = min(40, max(len(str(c.value or "")) for c in col) + 3)
        out = io.BytesIO()
        wb.save(out)
        r = HttpResponse(out.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    elif fmt == "pdf":
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4, landscape
        from reportlab.lib.styles import getSampleStyleSheet
        from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

        out, styles = io.BytesIO(), getSampleStyleSheet()
        doc = SimpleDocTemplate(out, pagesize=landscape(A4), leftMargin=30, rightMargin=30, topMargin=30, bottomMargin=30)
        table = Table([rep["head"]] + [[str(c) for c in r] for r in rep["rows"]] or [rep["head"]], repeatRows=1)
        table.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1d4f91")), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                                   ("FONTSIZE", (0, 0), (-1, -1), 9), ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cfd7e2")),
                                   ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f4f6f9")])]))
        doc.build([Paragraph(rep["title"], styles["Title"]), Paragraph(f"{rep['period']} · {rep['vehicle']}", styles["Normal"]), Spacer(1, 12), table])
        r = HttpResponse(out.getvalue(), content_type="application/pdf")
    else:
        raise ValueError(fmt)
    r["Content-Disposition"] = f'attachment; filename="{name}.{fmt}"'
    return r


def send_scheduled_report(schedule):
    from apps.accounts.models import Role, User

    period = "30d" if schedule.frequency == "Monthly" else "7d"
    rep = build_report(schedule.report_type, period)
    emails = [e.strip() for e in schedule.recipients.split(",") if e.strip()] or list(
        User.objects.filter(is_active=True, invite_token__isnull=True, role__in=[Role.ADMIN, Role.MANAGER]).values_list("email", flat=True))
    if not emails:
        return 0
    msg = EmailMessage(f"{rep['title']} ({rep['period']})", f"Your {schedule.frequency.lower()} {rep['title'].lower()} is attached.", settings.DEFAULT_FROM_EMAIL, emails)
    msg.attach(f"{schedule.report_type}-report.csv", to_csv_bytes(rep), "text/csv")
    msg.send(fail_silently=True)
    schedule.last_sent = timezone.now()
    schedule.save(update_fields=["last_sent"])
    return len(emails)


def due_schedules():
    now = timezone.now()
    gap = {"Daily": timedelta(hours=23), "Weekly": timedelta(days=6, hours=23), "Monthly": timedelta(days=27)}
    return [s for s in ReportSchedule.objects.filter(enabled=True) if not s.last_sent or now - s.last_sent >= gap[s.frequency]]
