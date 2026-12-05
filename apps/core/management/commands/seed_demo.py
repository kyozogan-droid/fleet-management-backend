import random
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import Role, User
from apps.alerts.checks import run_checks
from apps.alerts.models import Alert
from apps.core.models import CompanySettings
from apps.fleet.models import Area, DailyCheck, Document, Driver, DriverEvent, Trip, Vehicle
from apps.fleet.telemetry import process_telemetry
from apps.fuel.models import FuelCard, FuelEntry, TankReading, ensure_default_rules
from apps.fuel.views import create_entry
from apps.maintenance.models import MaintenanceTask

PASSWORD = "FleetDemo2026!"
VEHICLES = [  # plate, make, model, type, year, tank, odo, kml, lat, lng, driver
    ("KDA 214X", "Isuzu", "FRR", "Truck", 2021, 100, 84210, 6.1, -0.30, 36.08, "Peter Kamau"),
    ("KCB 880M", "Toyota", "Hilux", "Pickup", 2022, 80, 61032, 9.4, -0.72, 36.43, "Mary Wanjiku"),
    ("KDG 042T", "Scania", "R410", "Truck", 2019, 400, 212540, 2.9, -0.4967, 36.3167, "John Otieno"),
    ("KCY 551P", "Toyota", "Hiace", "Van", 2023, 70, 47880, 8.2, -1.2921, 36.8219, "Grace Njeri"),
    ("KBZ 903Q", "Nissan", "Navara", "Pickup", 2020, 80, 93410, 8.8, -1.03, 37.08, "David Mwangi"),
    ("KDD 117S", "Mitsubishi", "Canter", "Truck", 2020, 100, 129900, 5.4, 0.5143, 35.2698, "Samuel Kiprop"),
    ("KDE 305R", "Isuzu", "NPR", "Truck", 2022, 100, 71150, 6.8, -0.09, 34.77, "Lucy Achieng"),
    ("KCF 778N", "Toyota", "Land Cruiser", "Pickup", 2021, 90, 58420, 7.9, -1.2864, 36.8172, "Brian Omondi"),
]
DRIVERS = {"Peter Kamau": (3, 2), "Mary Wanjiku": (2, 0), "John Otieno": (6, 10), "Grace Njeri": (4, 3),
           "David Mwangi": (5, 7), "Samuel Kiprop": (10, 14), "Lucy Achieng": (3, 4), "Brian Omondi": (6, 10)}  # braking, speeding events
STATIONS = ["Shell Nakuru", "Total Naivasha", "Rubis Gilgil", "Shell Thika", "Total Kisumu", "Shell Westlands", "Total Upper Hill"]


class Command(BaseCommand):
    help = "Loads realistic demo data (vehicles, drivers, fuel history, devices readings, alerts) and demo users."

    def add_arguments(self, p):
        p.add_argument("--force", action="store_true", help="Delete existing fleet data first")

    @transaction.atomic
    def handle(self, *a, **o):
        if Vehicle.objects.exists() and not o["force"]:
            self.stdout.write("Data already exists. Use --force to replace it.")
            return
        for m in (Alert, FuelEntry, TankReading, Trip, DriverEvent, DailyCheck, Document, MaintenanceTask, FuelCard, Vehicle, Driver, Area):
            m.objects.all().delete()
        random.seed(7)
        now, today = timezone.now(), timezone.localdate()
        cs = CompanySettings.load()
        cs.company_name = "Example Logistics Ltd"
        cs.save()
        ensure_default_rules()

        # Users, one per role
        users = {}
        for email, name, role in [("admin@example.com", "Amina Hassan", Role.ADMIN), ("manager@example.com", "Daniel Mutiso", Role.MANAGER),
                                  ("workshop@example.com", "Faith Chebet", Role.WORKSHOP), ("finance@example.com", "Kevin Ouma", Role.FINANCE),
                                  ("viewer@example.com", "Sarah Wambui", Role.VIEWER), ("driver@example.com", "Peter Kamau", Role.DRIVER)]:
            u, _ = User.objects.get_or_create(email=email, defaults=dict(full_name=name, role=role, is_staff=role == Role.ADMIN, is_superuser=False))
            u.set_password(PASSWORD)
            u.save()
            users[email] = u

        # Areas
        Area.objects.bulk_create([
            Area(name="Nairobi HQ Depot", type="Depot", radius_m=400, rule="Entry and exit", lat=-1.2921, lng=36.8219),
            Area(name="Gilgil Depot", type="Depot", radius_m=350, rule="Entry and exit", lat=-0.4967, lng=36.3167),
            Area(name="Shell Nakuru", type="Fuel station", radius_m=150, rule="Approved for fuel purchases", lat=-0.3031, lng=36.0800),
            Area(name="Total Naivasha", type="Fuel station", radius_m=150, rule="Approved for fuel purchases", lat=-0.7167, lng=36.4333),
            Area(name="Northern Boundary Zone", type="Restricted", radius_m=5000, rule="Alert on entry", lat=3.12, lng=35.6)])

        # Drivers and vehicles
        licence_days = {"Peter Kamau": 500, "Mary Wanjiku": 640, "John Otieno": 35, "Grace Njeri": 320, "David Mwangi": 200,
                        "Samuel Kiprop": 20, "Lucy Achieng": 640, "Brian Omondi": -8}
        drivers = {}
        for name in DRIVERS:
            drivers[name] = Driver.objects.create(
                name=name, phone=f"+254 712 345 {len(drivers) + 1:03d}", licence_number=f"DL-{random.randint(1000000, 2999999)}",
                licence_expiry=today + timedelta(days=licence_days[name]),
                user=users["driver@example.com"] if name == "Peter Kamau" else None)
        vehicles = {}
        for plate, make, model, typ, year, tank, odo, kml, lat, lng, drv in VEHICLES:
            vehicles[plate] = Vehicle.objects.create(plate=plate, make=make, model=model, type=typ, year=year, tank_capacity=tank,
                                                     odometer=odo - 6000, avg_kml=0, driver=drivers[drv])
        # Cards
        cards = {p: FuelCard.objects.create(last4=l4, provider=prov, vehicle=vehicles[p], monthly_limit=lim)
                 for p, l4, prov, lim in [("KDD 117S", "4471", "Total Energies", 60000), ("KDA 214X", "2208", "Shell Fleet", 50000),
                                           ("KDG 042T", "9135", "Total Energies", 120000), ("KCB 880M", "6602", "Shell Fleet", 35000)]}

        # Six months of fuel history, in date order so efficiency is derived from odometer readings
        kml_by_plate = {v[0]: v[7] for v in VEHICLES}
        odo_now = {p: vehicles[p].odometer for p in vehicles}
        entries = []
        for p, v in vehicles.items():
            d = today - timedelta(days=180)
            while d < today:
                litres = round(random.uniform(0.45, 0.85) * v.tank_capacity)
                odo_now[p] += round(litres * kml_by_plate[p] * random.uniform(0.94, 1.06))
                entries.append((d, p, litres, odo_now[p]))
                d += timedelta(days=random.randint(3, 6))
        for d, p, litres, odo in sorted(entries, key=lambda e: (e[0], e[1])):
            price = 185 + (today - d).days * -0.02 + random.uniform(-3, 3)
            create_entry(vehicle=vehicles[p], driver=vehicles[p].driver, card=cards.get(p) if random.random() < .6 else None, date=d, litres=litres,
                         cost=round(litres * price), station=random.choice(STATIONS), odometer=odo,
                         source="Fuel card" if p in cards and random.random() < .6 else "Manual")
        for p, v in vehicles.items():
            Vehicle.objects.filter(pk=v.pk).update(odometer=odo_now[p])
        FuelEntry.objects.update(recorded_at=now - timedelta(days=1))
        FuelCard.objects.filter(vehicle__plate="KDD 117S").update(monthly_limit=60000)

        # Maintenance
        for p, job, days, done, cost in [
            ("KDG 042T", "Full service and brake inspection", -26, False, 0), ("KDD 117S", "Oil and filter change", 4, False, 0),
            ("KBZ 903Q", "Full service", 7, False, 0), ("KCB 880M", "Oil and filter change", 17, False, 0),
            ("KDA 214X", "Tyre rotation and alignment", 22, False, 0), ("KCY 551P", "Insurance renewal", 43, False, 0),
            ("KDE 305R", "Full service", -41, True, 28500), ("KCF 778N", "Brake pads replacement", -29, True, 14200), ("KDA 214X", "Oil and filter change", -64, True, 9800)]:
            MaintenanceTask.objects.create(vehicle=vehicles[p], job=job, due_date=today + timedelta(days=days),
                                           completed_on=today + timedelta(days=days - 1) if done else None, cost=cost if done else None)
        # Documents
        for name, typ, owner, days in [("Comprehensive insurance", "Insurance", "KDA 214X", 106), ("Comprehensive insurance", "Insurance", "KDG 042T", 11),
                                       ("Annual inspection certificate", "Inspection", "KCB 880M", 63), ("Annual inspection certificate", "Inspection", "KDD 117S", -13),
                                       ("Goods in transit permit", "Permit", "KDE 305R", 155)]:
            Document.objects.create(name=name, type=typ, vehicle=vehicles[owner], expiry=today + timedelta(days=days))

        # Driver behaviour events (they drive the safety score)
        for name, (brake, speed) in DRIVERS.items():
            v = vehicles[next(x[0] for x in VEHICLES if x[10] == name)]
            for kind, n in (("harsh_braking", brake), ("speeding", speed)):
                DriverEvent.objects.bulk_create([DriverEvent(driver=drivers[name], vehicle=v, type=kind, at=now - timedelta(days=random.uniform(0, 28))) for _ in range(n)])

        # Past trips
        for p, a, b, km, hrs, idle in [("KDA 214X", "Nairobi HQ", "Nakuru", 158, 3.1, 14), ("KCB 880M", "Naivasha", "Nairobi HQ", 92, 1.8, 6), ("KDG 042T", "Gilgil Depot", "Mombasa", 486, 8.7, 52),
                                       ("KDE 305R", "Nairobi HQ", "Kisumu", 345, 5.9, 22), ("KBZ 903Q", "Nairobi HQ", "Thika", 44, 1.1, 9), ("KCF 778N", "Nairobi CBD", "Nairobi HQ", 18, 1.3, 31),
                                       ("KDD 117S", "Eldoret Yard", "Kitale", 72, 1.8, 17), ("KCY 551P", "Nairobi HQ", "Machakos", 64, 1.5, 12)]:
            start = now - timedelta(days=random.randint(2, 9), hours=random.randint(0, 6))
            Trip.objects.create(vehicle=vehicles[p], driver=vehicles[p].driver, started_at=start, ended_at=start + timedelta(hours=hrs), origin=a, destination=b,
                                distance_km=km, fuel_used=round(km / kml_by_plate[p], 1), idle_minutes=idle)

        # Last 24 hours of device readings through the real pipeline (positions, tank levels, trips, detection)
        for p, v in vehicles.items():
            _, _, _, typ, _, tank, _, kml, lat, lng, _ = next(x for x in VEHICLES if x[0] == p)
            pct = {"KDA 214X": 72, "KCB 880M": 48, "KDG 042T": 88, "KCY 551P": 88, "KBZ 903Q": 61, "KDD 117S": 34, "KDE 305R": 66, "KCF 778N": 55}[p]
            moving = p in ("KDA 214X", "KCB 880M", "KBZ 903Q", "KDE 305R")
            for i in range(24, -1, -1):
                at = now - timedelta(hours=i)
                if p == "KDG 042T":
                    level, ign, spd = (88 if i > 21 else 50 if i > 3 else 50), (i <= 2), 0  # drains 38% (152 L) at about 03:00 while parked, then idles
                elif moving:
                    level, ign, spd = pct + i * 0.3, True, random.uniform(45, 80)
                elif p == "KCF 778N":
                    level, ign, spd = pct, i <= 1, 0
                else:
                    level, ign, spd = pct, False, 0
                jitter = (24 - i) * 0.002 if moving else 0
                process_telemetry(Vehicle.objects.get(pk=v.pk), {"at": at, "lat": lat + jitter, "lng": lng + jitter, "speed": spd, "ignition": ign, "fuel_pct": level})
            # idle readings every 15 minutes for the idling truck
        for m in (60, 45, 30, 15, 0):
            process_telemetry(Vehicle.objects.get(plate="KDG 042T"), {"at": now - timedelta(minutes=m), "lat": -0.4967, "lng": 36.3167, "speed": 0, "ignition": True, "fuel_pct": 50})

        # Incidents handled through the same detection pipeline
        kdd = Vehicle.objects.get(plate="KDD 117S")
        create_entry(vehicle=kdd, driver=kdd.driver, card=cards["KDD 117S"], date=today - timedelta(days=1), litres=118, cost=22420, station="Rubis Gilgil",
                     odometer=kdd.odometer + 600, source="Fuel card", lat=kdd.lat + 0.13, lng=kdd.lng)
        DailyCheck.objects.create(vehicle=vehicles["KDA 214X"], driver=drivers["Peter Kamau"], items=[{"label": "Tyres in good condition", "ok": True}], passed=True)

        run_checks()
        for alert in Alert.objects.filter(type__in=["Area entered", "Area left"]):
            alert.status, alert.note = "Resolved", "Routine movement"
            alert.save()
        self.stdout.write(self.style.SUCCESS(f"Demo data loaded. Sign in with admin@example.com / {PASSWORD}"))
        self.stdout.write("Other demo users: manager@, workshop@, finance@, viewer@, driver@example.com (same password).")
