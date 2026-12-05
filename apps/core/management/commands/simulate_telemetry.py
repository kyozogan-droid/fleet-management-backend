import random
import time

from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.fleet.models import Vehicle
from apps.fleet.telemetry import process_telemetry


class Command(BaseCommand):
    help = "Simulates GPS and fuel-sensor readings so live tracking and detection can be demonstrated without hardware."

    def add_arguments(self, p):
        p.add_argument("--interval", type=int, default=5, help="Seconds between updates")
        p.add_argument("--count", type=int, default=0, help="Number of rounds (0 = run until stopped)")
        p.add_argument("--steal", help="Plate of a parked vehicle to drain fuel from, to demonstrate theft detection")

    def handle(self, *a, **o):
        rounds = 0
        while True:
            for v in Vehicle.objects.filter(archived=False):
                if v.lat is None:
                    continue
                moving = v.status == "Moving"
                pct = v.fuel_pct - (0.15 if moving else 0)
                if o["steal"] and v.plate == o["steal"].upper():
                    pct, moving = pct - 25, False
                    v.ignition = False
                process_telemetry(v, {
                    "at": timezone.now(), "lat": v.lat + (random.uniform(-0.0012, 0.0012) if moving else 0),
                    "lng": v.lng + (random.uniform(-0.0012, 0.0012) if moving else 0),
                    "speed": random.uniform(40, 80) if moving else 0, "ignition": moving or v.status == "Idle",
                    "fuel_pct": max(pct, 2), "odometer": v.odometer + (1 if moving else 0)})
            rounds += 1
            self.stdout.write(f"Round {rounds} sent")
            if o["count"] and rounds >= o["count"]:
                break
            time.sleep(o["interval"])
