"""Fuel theft and misuse detection rules. Thresholds come from the DetectionRule table."""
from datetime import timedelta

from django.utils import timezone

from apps.alerts.services import raise_alert
from apps.fleet.geo import haversine_km
from apps.fleet.models import Area

from .models import DetectionRule, FuelEntry, TankReading


def active_rules():
    return {r.key: r for r in DetectionRule.objects.filter(enabled=True)}


def _fmt(n):
    return f"{n:g}"


def evaluate_fuel_entry(entry):
    """Check a new fuel purchase, set its status and raise alerts. Safe to call once per entry."""
    rules = active_rules()
    v = entry.vehicle
    flags = []  # (rule, alert type, message)
    where = entry.station or "an unknown station"

    r = rules.get("tank")
    if r and v.tank_capacity and entry.litres > v.tank_capacity * r.threshold / 100:
        flags.append((r, "Purchase exceeds tank", f"{_fmt(entry.litres)} L purchased for a {_fmt(v.tank_capacity)} L tank at {where}."))

    r = rules.get("card")
    if r and entry.card and None not in (entry.lat, entry.lng, v.lat, v.lng):
        d = haversine_km(entry.lat, entry.lng, v.lat, v.lng)
        if d > r.threshold:
            flags.append((r, "Card used away from vehicle", f"Card ending {entry.card.last4} used {d:.0f} km from the vehicle's position."))

    r = rules.get("multi")
    if r and entry.card:
        since = entry.recorded_at - timedelta(hours=r.threshold)
        if FuelEntry.objects.filter(card=entry.card, recorded_at__gte=since).exclude(vehicle=v).exclude(pk=entry.pk).exists():
            flags.append((r, "Card used on several vehicles", f"Card ending {entry.card.last4} used on more than one vehicle within {_fmt(r.threshold)} hours."))

    r = rules.get("station")
    stations = list(Area.objects.filter(type="Fuel station"))
    if r and stations:
        if entry.lat is not None and entry.lng is not None:
            ok = any(haversine_km(entry.lat, entry.lng, a.lat, a.lng) * 1000 <= a.radius_m for a in stations)
        else:
            name = entry.station.lower().strip()
            ok = bool(name) and any(a.name.lower() in name or name in a.name.lower() for a in stations)
        if not ok:
            flags.append((r, "Unapproved fuel station", f"Fuel bought at {where}, which is not an approved fuel station."))

    # Efficiency since the previous fill (assumes fill-to-full, as is standard practice)
    prev = (FuelEntry.objects.filter(vehicle=v, odometer__gt=0, odometer__lt=entry.odometer).exclude(pk=entry.pk)
            .order_by("-odometer").first())
    if prev and entry.litres > 0 and entry.odometer > prev.odometer:
        entry.kml = round((entry.odometer - prev.odometer) / entry.litres, 2)
        r = rules.get("eff")
        if r and v.avg_kml > 0 and entry.kml < v.avg_kml * (1 - r.threshold / 100):
            below = (1 - entry.kml / v.avg_kml) * 100
            flags.append((r, "Unusual fuel use", f"Efficiency of {entry.kml} km/L is {below:.0f}% below this vehicle's average."))
        recent = list(FuelEntry.objects.filter(vehicle=v, kml__isnull=False).exclude(pk=entry.pk).order_by("-date", "-id").values_list("kml", flat=True)[:4]) + [entry.kml]
        v.avg_kml = round(sum(recent) / len(recent), 2)

    serious = [f for f in flags if f[0].key != "eff"]
    if serious:
        entry.status = "Flagged"
    entry.reason = " ".join(f[2] for f in serious)[:400]
    entry.tank_checked = entry.date != timezone.localdate() or not v.tank_readings.exists()
    entry.save(update_fields=["status", "reason", "kml", "tank_checked"])
    if entry.odometer > v.odometer:
        v.odometer = entry.odometer
    v.save(update_fields=["avg_kml", "odometer"])
    for rule, type_, msg in flags:
        raise_alert(type_, rule.severity, v, msg, f"fuel:{entry.pk}:{rule.key}")
    return entry


def check_tank_vs_purchase(entry):
    """Once a purchase has settled, compare it with the rise in tank level reported by the sensor."""
    if entry.tank_checked:
        return
    now = timezone.now()
    age = now - entry.recorded_at
    r = active_rules().get("nofill")
    if not r or age > timedelta(hours=3):
        entry.tank_checked = True
        entry.save(update_fields=["tank_checked"])
        return
    if age < timedelta(minutes=10):
        return
    readings = TankReading.objects.filter(vehicle=entry.vehicle)
    before = readings.filter(at__lte=entry.recorded_at).order_by("-at").first()
    after = readings.filter(at__gte=entry.recorded_at + timedelta(minutes=10)).order_by("-litres").first()
    if not before or not after:
        return
    rise = after.litres - before.litres
    if rise < entry.litres * (1 - r.threshold / 100):
        msg = f"{_fmt(entry.litres)} L was bought but the tank level rose by only {_fmt(round(max(rise, 0), 1))} L."
        entry.status = "Flagged"
        entry.reason = f"{entry.reason} {msg}".strip()[:400]
        raise_alert("Fuel not reaching the tank", r.severity, entry.vehicle, msg, f"fuel:{entry.pk}:nofill")
    entry.tank_checked = True
    entry.save(update_fields=["tank_checked", "status", "reason"])
