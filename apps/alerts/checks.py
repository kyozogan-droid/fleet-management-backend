"""Scheduled checks: service due dates, document and licence expiry, and fuel-vs-tank verification.
Run with `python manage.py run_checks` (cron every 15 minutes) or via POST /api/system/run-checks/."""
from datetime import timedelta

from django.core.cache import cache
from django.utils import timezone

from apps.fleet.models import Document, Driver, Vehicle
from apps.fleet.status import ACTIVE_SILENCE
from apps.maintenance.models import MaintenanceTask

from .services import raise_alert


def task_state(task, today=None):
    """Returns Completed, Overdue, Due soon or On track for a maintenance task."""
    today = today or timezone.localdate()
    if task.completed_on:
        return "Completed"
    odo = task.vehicle.odometer
    if (task.due_date and task.due_date < today) or (task.due_odometer and odo >= task.due_odometer):
        return "Overdue"
    if (task.due_date and (task.due_date - today).days <= 14) or (task.due_odometer and task.due_odometer - odo <= 500):
        return "Due soon"
    return "On track"


def run_checks():
    from apps.fuel.detection import check_tank_vs_purchase
    from apps.fuel.models import FuelEntry

    today = timezone.localdate()
    created = 0
    for t in MaintenanceTask.objects.filter(completed_on__isnull=True).select_related("vehicle"):
        state = task_state(t, today)
        due = t.due_date.strftime("%d %b %Y") if t.due_date else f"{t.due_odometer} km"
        if state == "Overdue":
            created += bool(raise_alert("Service overdue", "High", t.vehicle, f"{t.job} was due on {due}.", f"task-overdue:{t.pk}"))
        elif state == "Due soon":
            created += bool(raise_alert("Service due soon", "Medium", t.vehicle, f"{t.job} is due on {due}.", f"task-soon:{t.pk}"))
    for d in Document.objects.filter(expiry__lte=today + timedelta(days=30)).select_related("vehicle", "driver"):
        owner = d.vehicle or d.driver
        veh = d.vehicle
        if d.expiry < today:
            created += bool(raise_alert("Document expired", "High", veh, f"{d.name} for {owner} expired on {d.expiry:%d %b %Y}.", f"doc-expired:{d.pk}"))
        else:
            created += bool(raise_alert("Document expiring", "Medium", veh, f"{d.name} for {owner} expires on {d.expiry:%d %b %Y}.", f"doc-soon:{d.pk}"))
    for dr in Driver.objects.filter(active=True, licence_expiry__isnull=False, licence_expiry__lte=today + timedelta(days=30)):
        veh = dr.vehicles.first()
        if dr.licence_expiry < today:
            created += bool(raise_alert("Licence expired", "High", veh, f"Driving licence for {dr.name} expired on {dr.licence_expiry:%d %b %Y}.", f"lic-expired:{dr.pk}"))
        else:
            created += bool(raise_alert("Licence expiring", "Medium", veh, f"Driving licence for {dr.name} expires on {dr.licence_expiry:%d %b %Y}.", f"lic-soon:{dr.pk}"))
    # A tracker that goes quiet while the engine was on may be unplugged, damaged or tampered with
    for v in Vehicle.objects.filter(archived=False, last_seen__lt=timezone.now() - ACTIVE_SILENCE, status__in=["Moving", "Idle"]):
        mins = int((timezone.now() - v.last_seen).total_seconds() // 60)
        created += bool(raise_alert("Tracker offline", "Medium", v, f"No report from {v.plate} for {mins // 60} h {mins % 60} min. Last known status: {v.status.lower()}.", f"offline:{v.pk}:{v.last_seen:%Y%m%d%H%M}"))
    for e in FuelEntry.objects.filter(tank_checked=False).select_related("vehicle"):
        check_tank_vs_purchase(e)
    return {"alerts_created": created}


def maybe_run_checks(max_age_seconds=300):
    """Cheap opportunistic scheduler: runs the checks at most once every few minutes when the dashboard is opened."""
    if cache.add("fleet:checks:last-run", 1, max_age_seconds):
        run_checks()
