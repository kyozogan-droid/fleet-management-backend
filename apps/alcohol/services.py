"""Alcohol test handling. All readings are stored in micrograms of alcohol per 100 ml of breath, the unit used in Kenya's
drink-driving rules (35 for private drivers; zero for commercial, PSV and school-transport drivers)."""
from datetime import timedelta

from django.utils import timezone

from apps.alerts.models import Alert
from apps.alerts.services import raise_alert
from apps.core.models import CompanySettings

from .models import AlcoholTest

UNITS = {"ug100": "µg/100 ml breath", "mgl": "mg/L breath", "bac": "% BAC", "permille": "‰ (g/L blood)"}
BAC_PER_UG = 0.0021  # breath-to-blood ratio of 2100:1 => 35 µg/100 ml of breath is about 0.0735 % BAC


def to_ug(value: float, unit: str) -> float:
    if unit == "ug100":
        return value
    if unit == "mgl":
        return value * 100
    if unit == "bac":
        return value / BAC_PER_UG
    if unit == "permille":
        return value / 10 / BAC_PER_UG
    raise ValueError(f"Unknown unit {unit}")


def bac_percent(ug: float) -> float:
    return round(ug * BAC_PER_UG, 4)


def classify(ug: float) -> str:
    cs = CompanySettings.load()
    return "Fail" if ug >= cs.alcohol_fail_ug else "Caution" if ug >= cs.alcohol_warn_ug else "Pass"


def record_test(driver, tested_at, *, reading=None, unit="ug100", refused=False, vehicle=None, device=None, **extra):
    """Store a test, classify it and raise alerts. `extra` may include test_type, method, identity, ignition_blocked,
    photo, lat, lng, external_id, notes, recorded_by."""
    if refused:
        ug, result = None, "Refused"
    else:
        ug = round(to_ug(float(reading), unit), 1)
        result = classify(ug)
    test = AlcoholTest.objects.create(driver=driver, vehicle=vehicle, device=device, tested_at=tested_at, reading_ug=ug,
                                      raw_value=None if refused else float(reading), raw_unit="" if refused else unit, result=result, **extra)
    kind = extra.get("test_type", "Pre-trip").lower()
    blocked = " The ignition was blocked." if extra.get("ignition_blocked") else ""
    alert = None
    if result == "Fail":
        alert = raise_alert("Alcohol detected", "High", vehicle, f"{driver.name} failed a {kind} alcohol test: {ug:g} µg/100 ml of breath (about {bac_percent(ug):.3f}% BAC).{blocked}", f"alc:{test.pk}")
    elif result == "Caution":
        alert = raise_alert("Alcohol detected", "Medium", vehicle, f"A trace of alcohol was recorded for {driver.name} in a {kind} test: {ug:g} µg/100 ml of breath, below the fail limit.", f"alc:{test.pk}")
    elif result == "Refused":
        alert = raise_alert("Alcohol test refused", "High", vehicle, f"{driver.name} did not complete the {kind} alcohol test.", f"alc:{test.pk}")
    if alert and tested_at < timezone.now() - timedelta(hours=1):  # a device that syncs late should not make the alert look new
        Alert.objects.filter(pk=alert.pk).update(created_at=tested_at)
    return test


def check_pretrip(vehicle, driver, at, minutes=120):
    """When the policy requires it, alert if a trip starts without a recent passing alcohol test."""
    cs = CompanySettings.load()
    if not cs.alcohol_require_pretrip or driver is None:
        return
    last = AlcoholTest.objects.filter(driver=driver, tested_at__gte=at - timedelta(minutes=minutes), tested_at__lte=at + timedelta(minutes=5)).order_by("-tested_at").first()
    if last and last.result in ("Pass", "Caution"):
        return
    msg = (f"{vehicle.plate} started a trip with {driver.name} after a {last.result.lower()} alcohol test." if last
           else f"{vehicle.plate} started a trip with {driver.name} but no alcohol test was recorded in the previous {minutes // 60} hours.")
    raise_alert("Trip without alcohol test", "High" if last else "Medium", vehicle, msg, f"alc-trip:{vehicle.id}:{at:%Y%m%d%H%M}")
