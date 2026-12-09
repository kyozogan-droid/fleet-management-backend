"""Processes a reading from a tracker or fuel sensor. This is the single entry point for device data:
the HTTP ingest endpoint, the demo simulator and any future bridge (for example Firebase) all call process_telemetry()."""
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from apps.alcohol.services import check_pretrip
from apps.alerts.models import Alert
from apps.alerts.services import raise_alert
from apps.fuel.detection import active_rules, check_tank_vs_purchase
from apps.fuel.models import FuelEntry, TankReading

from .geo import bearing, haversine_km
from .models import Area, DriverEvent, PositionLog, Trip


def _describe(lat, lng, inside_areas):
    return inside_areas[0].name if inside_areas else f"{lat:.4f}, {lng:.4f}"


@transaction.atomic
def process_telemetry(vehicle, d):
    """d keys: at, lat, lng, speed, ignition, odometer, fuel_pct, fuel_litres, event"""
    at = d.get("at") or timezone.now()
    lat, lng = d.get("lat"), d.get("lng")
    speed = float(d.get("speed") or 0)
    ignition = bool(d["ignition"]) if d.get("ignition") is not None else speed > 0
    rules = active_rules()

    # Fuel level (always stored, even for late-arriving readings)
    litres = pct = None
    if d.get("fuel_pct") is not None:
        pct = max(0.0, min(100.0, float(d["fuel_pct"])))
        litres = pct * vehicle.tank_capacity / 100
    elif d.get("fuel_litres") is not None:
        litres = max(0.0, float(d["fuel_litres"]))
        pct = min(100.0, litres / vehicle.tank_capacity * 100) if vehicle.tank_capacity else 0.0
    prev_reading = vehicle.tank_readings.filter(at__lt=at).order_by("-at").first() if litres is not None else None
    if litres is not None:
        TankReading.objects.create(vehicle=vehicle, at=at, level_pct=round(pct, 1), litres=round(litres, 1))
    if lat is not None and lng is not None:
        PositionLog.objects.create(vehicle=vehicle, lat=lat, lng=lng, speed=speed, at=at)

    if vehicle.last_seen and at < vehicle.last_seen:  # late reading: keep history but do not rewind current state
        return {"stored": True, "stale": True}

    first_contact = vehicle.last_seen is None
    prev_ignition = vehicle.ignition
    status = "Moving" if speed > 3 else ("Idle" if ignition else "Parked")

    # Position, location name and geofences
    if lat is not None and lng is not None:
        areas = list(Area.objects.all())
        inside = [a for a in areas if haversine_km(lat, lng, a.lat, a.lng) * 1000 <= a.radius_m]
        before = set(vehicle.inside_areas or [])
        now_ids = {a.id for a in inside}
        if not first_contact:
            for a in inside:
                if a.id not in before:
                    if a.type == "Restricted" and a.rule in ("Entry and exit", "Alert on entry"):
                        raise_alert("Restricted area entered", "High", vehicle, f"{vehicle.plate} entered restricted area {a.name}.", f"geo:{vehicle.id}:{a.id}:in:{at:%Y%m%d%H%M}")
                    elif a.type == "Depot" and a.rule in ("Entry and exit", "Alert on entry"):
                        raise_alert("Area entered", "Low", vehicle, f"{vehicle.plate} arrived at {a.name}.", f"geo:{vehicle.id}:{a.id}:in:{at:%Y%m%d%H%M}")
            for a in areas:
                if a.id in before and a.id not in now_ids and a.type in ("Depot", "Restricted") and a.rule in ("Entry and exit", "Alert on exit"):
                    raise_alert("Area left", "Low", vehicle, f"{vehicle.plate} left {a.name}.", f"geo:{vehicle.id}:{a.id}:out:{at:%Y%m%d%H%M}")
        vehicle.inside_areas = sorted(now_ids)
        if d.get("heading") is not None:
            vehicle.heading = float(d["heading"])
        elif vehicle.lat is not None and haversine_km(vehicle.lat, vehicle.lng, lat, lng) * 1000 > 8:
            vehicle.heading = round(bearing(vehicle.lat, vehicle.lng, lat, lng), 1)
        vehicle.lat, vehicle.lng = lat, lng
        vehicle.location_text = _describe(lat, lng, inside)

    # Sudden drop while parked or engine off
    if litres is not None:
        vehicle.fuel_pct = round(pct, 1)
        r = rules.get("drop")
        if r and prev_reading and not ignition and speed <= 3:
            drop = prev_reading.litres - litres
            if drop >= r.threshold:
                raise_alert("Possible fuel theft", r.severity, vehicle, f"Tank level dropped by {drop:.0f} L while the vehicle was parked.", f"drop:{vehicle.id}:{at:%Y%m%d%H}")

    # Idling
    if ignition and speed <= 3:
        if not vehicle.idle_since:
            vehicle.idle_since = at
        r = rules.get("idle")
        mins = (at - vehicle.idle_since).total_seconds() / 60
        if r and mins >= r.threshold:
            raise_alert("Long idling", r.severity, vehicle, f"Engine idling for {int(mins)} minutes.", f"idle:{vehicle.id}:{vehicle.idle_since:%Y%m%d%H%M}")
    else:
        vehicle.idle_since = None

    odo = d.get("odometer")
    if odo is not None and int(odo) > vehicle.odometer:
        vehicle.odometer = int(odo)

    # Trips: opened when the ignition comes on, closed when it goes off
    trip = Trip.objects.filter(vehicle=vehicle, ended_at__isnull=True).first()
    if trip:
        if prev_reading and litres is not None and litres < prev_reading.litres:
            trip.fuel_used += prev_reading.litres - litres
        if trip.last_point_at and ignition and speed <= 3:
            trip.idle_minutes += round((at - trip.last_point_at).total_seconds() / 60)
        trip.last_point_at = at
        if not ignition:
            trip.ended_at = at
            trip.destination = vehicle.location_text
            if trip.start_odometer is not None and odo is not None:
                trip.distance_km = max(0, int(odo) - trip.start_odometer)
            else:
                pts = list(PositionLog.objects.filter(vehicle=vehicle, at__gte=trip.started_at, at__lte=at).values_list("lat", "lng"))
                trip.distance_km = round(sum(haversine_km(*a, *b) for a, b in zip(pts, pts[1:])), 1)
        trip.save()
    elif ignition and (not prev_ignition or status == "Moving"):
        Trip.objects.create(vehicle=vehicle, driver=vehicle.driver, started_at=at, origin=vehicle.location_text,
                            start_odometer=vehicle.odometer, start_fuel_litres=litres, last_point_at=at)
        check_pretrip(vehicle, vehicle.driver, at)

    # Driver behaviour
    if d.get("event") in ("harsh_braking", "speeding") and vehicle.driver_id:
        DriverEvent.objects.create(driver=vehicle.driver, vehicle=vehicle, type=d["event"], at=at)

    vehicle.status, vehicle.ignition, vehicle.last_seen, vehicle.speed = status, ignition, at, round(speed, 1)
    Alert.objects.filter(vehicle=vehicle, type="Tracker offline", status="Open").update(status="Resolved", note="Tracker reconnected", resolved_at=timezone.now())
    vehicle.save()
    if litres is not None:
        for e in FuelEntry.objects.filter(vehicle=vehicle, tank_checked=False, recorded_at__gte=timezone.now() - timedelta(hours=3)):
            check_tank_vs_purchase(e)
    return {"stored": True, "status": status}
