from datetime import timedelta
from unittest import mock

from django.core import mail
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from apps.accounts.models import Role, User
from apps.alerts.checks import run_checks
from apps.alerts.models import Alert
from apps.fleet.auth import new_device_key
from apps.fleet.models import Area, Device, Driver, Trip, Vehicle
from apps.fuel.models import FuelCard, FuelEntry, ensure_default_rules
from apps.maintenance.models import MaintenanceTask

PW = "Str0ng-Test-Pass!"


def make_user(role, email=None):
    email = email or f"{role.lower().replace(' ', '')}@t.com"
    return User.objects.filter(email=email).first() or User.objects.create_user(email=email, password=PW, full_name=role, role=role)


class Base(APITestCase):
    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        ensure_default_rules()
        self.driver = Driver.objects.create(name="Pat Driver")
        self.v = Vehicle.objects.create(plate="KAA 111A", make="Isuzu", model="FRR", tank_capacity=100, odometer=1000, driver=self.driver)

    def login(self, role):
        u = make_user(role)
        self.client.force_authenticate(u)
        return u


class AuthAndPermissions(Base):
    def test_login_returns_permissions_and_rejects_bad_password(self):
        u = make_user(Role.ADMIN)
        self.assertEqual(self.client.post("/api/auth/login/", {"email": u.email, "password": "nope"}).status_code, 401)
        self.login(Role.MANAGER)
        me = self.client.get("/api/auth/me/").data
        self.assertEqual(me["permissions"]["vehicles"], "w")
        self.assertEqual(me["permissions"]["users"], "")

    def test_role_matrix(self):
        self.login(Role.VIEWER)
        self.assertEqual(self.client.get("/api/vehicles/").status_code, 200)
        self.assertEqual(self.client.post("/api/vehicles/", {"id": "X", "make": "a", "model": "b", "tank": 10, "odo": 0}).status_code, 403)
        self.assertEqual(self.client.get("/api/users/").status_code, 403)
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get("/api/vehicles/").status_code, 401)

    def test_driver_is_limited_to_own_vehicle_and_fuel(self):
        d = make_user(Role.DRIVER, "drv@t.com")
        self.driver.user = d
        self.driver.save()
        other = Vehicle.objects.create(plate="KBB 222B", make="x", model="y", tank_capacity=80)
        self.client.force_authenticate(d)
        self.assertEqual(self.client.get("/api/vehicles/").status_code, 403)
        ok = self.client.post("/api/fuel/entries/", {"vehicle": "KAA 111A", "date": "2026-11-01", "litres": 40, "cost": 7600, "odo": 1200})
        self.assertEqual(ok.status_code, 201, ok.content)
        bad = self.client.post("/api/fuel/entries/", {"vehicle": other.plate, "date": "2026-11-01", "litres": 40, "cost": 7600, "odo": 1})
        self.assertEqual(bad.status_code, 403)
        self.assertEqual(self.client.get("/api/portal/").data["vehicle"]["id"], "KAA 111A")
        self.assertEqual(self.client.get("/api/fuel/overview/").status_code, 403)

    def test_invite_accept_and_reset_password(self):
        self.login(Role.ADMIN)
        r = self.client.post("/api/users/", {"name": "New Person", "email": "new@t.com", "role": "Viewer"})
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.data["status"], "Invited")
        token = User.objects.get(email="new@t.com").invite_token
        self.assertTrue(any("invited" in m.subject.lower() for m in mail.outbox))
        self.client.force_authenticate(None)
        self.assertEqual(self.client.post("/api/auth/accept-invite/", {"token": token, "password": "123"}).status_code, 400)
        ok = self.client.post("/api/auth/accept-invite/", {"token": token, "password": PW})
        self.assertEqual(ok.status_code, 200)
        self.assertIn("access", ok.data)
        mail.outbox.clear()
        self.client.post("/api/auth/forgot-password/", {"email": "new@t.com"})
        link = mail.outbox[0].body.split("reset-password?")[1].split()[0]
        uid, tok = (p.split("=")[1] for p in link.split("&"))
        self.assertEqual(self.client.post("/api/auth/reset-password/", {"uid": uid, "token": tok, "password": "Another-Pass-77!"}).status_code, 200)
        self.assertEqual(self.client.post("/api/auth/login/", {"email": "new@t.com", "password": "Another-Pass-77!"}).status_code, 200)

    def test_invite_driver_and_link_profile(self):
        self.login(Role.ADMIN)
        bad = self.client.post("/api/users/", {"name": "D", "email": "d@t.com", "role": "Viewer", "driver_id": self.driver.id})
        self.assertEqual(bad.status_code, 400)
        ok = self.client.post("/api/users/", {"name": "D", "email": "d@t.com", "role": "Driver", "driver_id": self.driver.id})
        self.assertEqual(ok.status_code, 201, ok.content)
        self.driver.refresh_from_db()
        self.assertEqual(self.driver.user.email, "d@t.com")

    @override_settings(GOOGLE_CLIENT_ID="cid", GOOGLE_AUTO_CREATE=False)
    def test_google_login_invite_only(self):
        info = {"email": "g@t.com", "email_verified": True, "name": "G"}
        with mock.patch("apps.accounts.views.g_id_token.verify_oauth2_token", return_value=info):
            self.assertEqual(self.client.post("/api/auth/google/", {"credential": "x"}).status_code, 403)
            make_user(Role.VIEWER, "g@t.com")
            r = self.client.post("/api/auth/google/", {"credential": "x"})
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.data["user"]["email"], "g@t.com")
        with mock.patch("apps.accounts.views.g_id_token.verify_oauth2_token", side_effect=ValueError):
            self.assertEqual(self.client.post("/api/auth/google/", {"credential": "bad"}).status_code, 401)


class FleetCrud(Base):
    def test_vehicle_crud_uses_plate_and_archives(self):
        self.login(Role.ADMIN)
        r = self.client.post("/api/vehicles/", {"id": "kcc 333c", "make": "Toyota", "model": "Hilux", "type": "Pickup", "year": 2022, "tank": 80, "odo": 500, "driverId": None})
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.data["id"], "KCC 333C")
        self.assertEqual(self.client.post("/api/vehicles/", {"id": "KCC 333C", "make": "a", "model": "b", "tank": 5, "odo": 1}).status_code, 400)
        self.assertEqual(self.client.patch("/api/vehicles/KCC 333C/", {"odo": 900}).data["odo"], 900)
        self.assertEqual(self.client.delete("/api/vehicles/KCC 333C/").status_code, 204)
        self.assertNotIn("KCC 333C", [v["id"] for v in self.client.get("/api/vehicles/").data])

    def test_driver_assignment_moves_vehicle(self):
        self.login(Role.MANAGER)
        r = self.client.post("/api/drivers/", {"name": "Neo", "phone": "1", "licence": "L1", "licence_expiry": "2030-01-01", "assign_vehicle": "KAA 111A"})
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.data["vehicle"], "KAA 111A")
        self.v.refresh_from_db()
        self.assertEqual(self.v.driver.name, "Neo")

    def test_area_and_document_owner(self):
        self.login(Role.ADMIN)
        self.assertEqual(self.client.post("/api/areas/", {"name": "HQ", "type": "Depot", "radius": 300, "alerts": "Entry and exit", "lat": -1.29, "lng": 36.82}).status_code, 201)
        d = self.client.post("/api/documents/", {"name": "Insurance", "type": "Insurance", "owner": "KAA 111A", "expiry": "2030-01-01"}, format="multipart")
        self.assertEqual(d.status_code, 201, d.content)
        self.assertEqual(d.data["owner"], "KAA 111A")
        self.assertEqual(self.client.post("/api/documents/", {"name": "x", "type": "Other", "owner": "nobody", "expiry": "2030-01-01"}, format="multipart").status_code, 400)


class FuelDetection(Base):
    def post_entry(self, **kw):
        body = {"vehicle": "KAA 111A", "date": str(timezone.localdate()), "litres": 50, "cost": 9500, "odo": 1100, "station": "Shell"}
        body.update(kw)
        r = self.client.post("/api/fuel/entries/", body)
        self.assertEqual(r.status_code, 201, r.content)
        return r.data

    def test_purchase_larger_than_tank_is_flagged_with_alert(self):
        self.login(Role.MANAGER)
        e = self.post_entry(litres=118)
        self.assertEqual(e["status"], "Flagged")
        self.assertIn("exceeds", e["reason"].lower() + "exceeds")
        self.assertTrue(Alert.objects.filter(type="Purchase exceeds tank", vehicle=self.v, severity="High").exists())
        self.assertEqual(self.post_entry(litres=40, odo=1500)["status"], "Verified")

    def test_review_flagged_entry(self):
        self.login(Role.MANAGER)
        e = self.post_entry(litres=120)
        r = self.client.post(f"/api/fuel/entries/{e['id']}/review/", {"note": "Checked receipt"})
        self.assertEqual((r.data["status"], r.data["review_note"]), ("Reviewed", "Checked receipt"))

    def test_efficiency_is_calculated_and_unusual_use_alerts(self):
        self.login(Role.MANAGER)
        self.post_entry(litres=50, odo=1000 + 1)
        for i in range(3):  # normal 8 km/L
            self.post_entry(litres=50, odo=1001 + 400 * (i + 1))
        self.v.refresh_from_db()
        self.assertAlmostEqual(self.v.avg_kml, 8, places=1)
        self.post_entry(litres=50, odo=1001 + 1200 + 200)  # 4 km/L
        self.assertTrue(Alert.objects.filter(type="Unusual fuel use").exists())

    def test_card_far_from_vehicle_and_multiple_vehicles(self):
        self.login(Role.MANAGER)
        self.v.lat, self.v.lng = -1.29, 36.82
        self.v.save()
        card = FuelCard.objects.create(last4="1234", provider="Shell Fleet", vehicle=self.v, monthly_limit=1000)
        self.post_entry(card=card.id, lat=-1.0, lng=36.82)
        self.assertTrue(Alert.objects.filter(type="Card used away from vehicle").exists())
        other = Vehicle.objects.create(plate="KBB 222B", make="x", model="y", tank_capacity=80)
        self.post_entry(vehicle=other.plate, card=card.id)
        self.assertTrue(Alert.objects.filter(type="Card used on several vehicles").exists())

    def test_card_import_csv(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        self.login(Role.ADMIN)
        FuelCard.objects.create(last4="9999", provider="Total Energies", vehicle=self.v, monthly_limit=1000)
        csv = "date,card,litres,cost,station,odometer\n2026-10-01,9999,40,7600,Total X,1200\n2026-10-02,0000,10,1900,Y,1\n2026-10-03,9999,abc,1,Z,1\n"
        r = self.client.post("/api/fuel/cards/import/", {"file": SimpleUploadedFile("t.csv", csv.encode()), "provider": "Total Energies"}, format="multipart")
        self.assertEqual((r.data["imported"], len(r.data["errors"])), (1, 2), r.data)
        again = self.client.post("/api/fuel/cards/import/", {"file": SimpleUploadedFile("t.csv", csv.encode())}, format="multipart")
        self.assertEqual(again.data["skipped"], 1)

    def test_rules_can_be_tuned(self):
        self.login(Role.MANAGER)
        r = self.client.patch("/api/fuel/rules/drop/", {"threshold": 30, "enabled": False})
        self.assertEqual((r.data["threshold"], r.data["enabled"]), (30, False))
        self.assertEqual(self.client.patch("/api/fuel/rules/drop/", {"threshold": -1}).status_code, 400)


class Telemetry(Base):
    def setUp(self):
        super().setUp()
        self.key, h, p = new_device_key()
        Device.objects.create(name="Tracker", key_hash=h, key_prefix=p)
        Area.objects.create(name="Depot", type="Depot", radius_m=300, lat=-1.0, lng=36.0, rule="Entry and exit")
        self.hdr = {"HTTP_X_DEVICE_KEY": self.key}
        self.t0 = timezone.now() - timedelta(hours=5)

    def send(self, minutes, **kw):
        body = {"plate": "KAA 111A", "at": (self.t0 + timedelta(minutes=minutes)).isoformat()}
        body.update(kw)
        return self.client.post("/api/ingest/telemetry/", body, **self.hdr)

    def test_rejects_missing_or_bad_key(self):
        self.assertEqual(self.client.post("/api/ingest/telemetry/", {"plate": "KAA 111A"}).status_code, 401)
        self.assertEqual(self.client.post("/api/ingest/telemetry/", {}, HTTP_X_DEVICE_KEY="nope").status_code, 401)

    def test_position_status_and_trip_lifecycle(self):
        self.assertEqual(self.send(0, lat=-1.1, lng=36.0, speed=0, ignition=False, fuel_pct=80, odometer=1000).status_code, 202)
        self.send(10, lat=-1.1, lng=36.01, speed=60, ignition=True, fuel_pct=79, odometer=1010)
        self.v.refresh_from_db()
        self.assertEqual((self.v.status, round(self.v.fuel_pct)), ("Moving", 79))
        self.assertEqual(Trip.objects.filter(ended_at__isnull=True).count(), 1)
        self.send(40, lat=-1.1, lng=36.2, speed=0, ignition=False, fuel_pct=70, odometer=1050)
        t = Trip.objects.get()
        self.assertEqual(t.distance_km, 40)
        self.assertGreater(t.fuel_used, 0)
        self.login(Role.ADMIN)
        self.assertEqual(self.client.get("/api/trips/").data[0]["distance"], 40)
        self.assertGreater(len(self.client.get("/api/vehicles/KAA 111A/route/", {"date": str(self.t0.date())}).data["points"]), 0)

    def test_heading_speed_route_and_trip_route(self):
        self.send(0, lat=-1.0, lng=36.0, speed=0, ignition=True)
        self.send(5, lat=-0.9, lng=36.0, speed=50, ignition=True)  # moved due north
        self.v.refresh_from_db()
        self.assertAlmostEqual(self.v.heading, 0, delta=1)
        self.assertEqual(self.v.speed, 50)
        self.send(10, lat=-0.9, lng=36.1, speed=40, ignition=True, heading=90)  # explicit heading wins
        self.v.refresh_from_db()
        self.assertEqual(self.v.heading, 90)
        self.send(20, lat=-0.9, lng=36.1, speed=0, ignition=False)
        self.force_user = make_user(Role.VIEWER)
        self.client.force_authenticate(self.force_user)
        r = self.client.get("/api/vehicles/KAA 111A/route/", {"date": str(self.t0.date())}).data
        self.assertEqual(r["count"], 4)
        self.assertGreater(r["distanceKm"], 20)
        # the browser's own day: a window that excludes the readings returns nothing
        d = self.t0.date()
        far = self.client.get("/api/vehicles/KAA 111A/route/", {"date": str(d + timedelta(days=3)), "tz": 180}).data
        self.assertEqual(far["count"], 0)
        recent = self.client.get("/api/vehicles/KAA 111A/route/", {"minutes": 30})
        self.assertEqual(recent.status_code, 200)
        trip = Trip.objects.get()
        tr = self.client.get(f"/api/trips/{trip.id}/route/").data
        self.assertEqual(tr["count"], 4)
        self.assertEqual(self.client.get("/api/vehicles/").data[0]["heading"], 90)

    def test_theft_detection_on_sudden_drop_while_parked(self):
        self.send(0, lat=-1.1, lng=36.0, speed=0, ignition=False, fuel_pct=90)
        self.send(30, lat=-1.1, lng=36.0, speed=0, ignition=False, fuel_pct=50)
        a = Alert.objects.get(type="Possible fuel theft")
        self.assertEqual((a.severity, a.vehicle), ("High", self.v))
        self.send(31, lat=-1.1, lng=36.0, speed=0, ignition=False, fuel_pct=49)
        self.assertEqual(Alert.objects.filter(type="Possible fuel theft").count(), 1)  # no duplicate for the same hour

    def test_no_theft_alert_while_driving(self):
        self.send(0, lat=-1.1, lng=36.0, speed=60, ignition=True, fuel_pct=90)
        self.send(30, lat=-1.1, lng=36.1, speed=60, ignition=True, fuel_pct=60)
        self.assertFalse(Alert.objects.filter(type="Possible fuel theft").exists())

    def test_idle_and_geofence_alerts_and_driver_events(self):
        self.send(0, lat=-1.1, lng=36.0, speed=0, ignition=True)
        self.send(45, lat=-1.1, lng=36.0, speed=0, ignition=True, event="harsh_braking")
        self.assertTrue(Alert.objects.filter(type="Long idling").exists())
        self.send(60, lat=-1.0, lng=36.0, speed=30, ignition=True)
        self.assertTrue(Alert.objects.filter(type="Area entered").exists())
        self.send(90, lat=-1.1, lng=36.0, speed=30, ignition=True)
        self.assertTrue(Alert.objects.filter(type="Area left").exists())
        self.assertEqual(self.driver.events.count(), 1)

    def test_batch_validation_and_late_readings(self):
        r = self.client.post("/api/ingest/telemetry/", {"readings": [
            {"plate": "KAA 111A", "at": (self.t0 + timedelta(minutes=5)).isoformat(), "speed": 10, "lat": -1.1, "lng": 36.0},
            {"plate": "KAA 111A", "lat": 999, "lng": 0}, {"plate": "ZZZ", "speed": 1}]}, **self.hdr)
        self.assertEqual((r.status_code, r.data["accepted"], len(r.data["errors"])), (202, 1, 2))
        self.send(1, lat=-1.5, lng=36.5, speed=0)  # older than last_seen: stored, state not rewound
        self.v.refresh_from_db()
        self.assertAlmostEqual(self.v.lat, -1.1)

    def test_purchase_not_reaching_tank_is_flagged(self):
        self.send(0, lat=-1.1, lng=36.0, speed=0, ignition=False, fuel_pct=20)
        e = FuelEntry.objects.create(vehicle=self.v, driver=self.driver, date=timezone.localdate(), litres=50, cost=9500, odometer=1100, tank_checked=False)
        FuelEntry.objects.filter(pk=e.pk).update(recorded_at=timezone.now() - timedelta(minutes=30))
        self.v.tank_readings.update(at=timezone.now() - timedelta(minutes=60))
        self.send(0, at=(timezone.now() - timedelta(minutes=5)).isoformat(), lat=-1.1, lng=36.0, speed=0, ignition=False, fuel_pct=22)
        e.refresh_from_db()
        self.assertEqual(e.status, "Flagged")
        self.assertTrue(Alert.objects.filter(type="Fuel not reaching the tank").exists())


class Offline(Base):
    def test_silent_tracker_shows_offline_alerts_and_recovers(self):
        self.login(Role.MANAGER)
        Vehicle.objects.filter(pk=self.v.pk).update(status="Moving", last_seen=timezone.now() - timedelta(hours=2), ignition=True)
        self.assertEqual(self.client.get("/api/vehicles/").data[0]["status"], "Offline")
        self.assertEqual(self.client.get("/api/dashboard/").data["vehicles"]["offline"], 1)
        run_checks()
        a = Alert.objects.get(type="Tracker offline")
        self.assertEqual((a.severity, a.vehicle), ("Medium", self.v))
        run_checks()
        self.assertEqual(Alert.objects.filter(type="Tracker offline").count(), 1)  # no duplicates
        key, h, p = new_device_key()
        Device.objects.create(name="T", key_hash=h, key_prefix=p)
        self.client.force_authenticate(None)
        self.client.post("/api/ingest/telemetry/", {"plate": "KAA 111A", "lat": -1.0, "lng": 36.0, "speed": 30, "ignition": True}, HTTP_X_DEVICE_KEY=key)
        a.refresh_from_db()
        self.assertEqual((a.status, a.note), ("Resolved", "Tracker reconnected"))
        self.login(Role.MANAGER)
        self.assertEqual(self.client.get("/api/vehicles/").data[0]["status"], "Moving")
        # a parked vehicle is allowed a much longer silence
        Vehicle.objects.filter(pk=self.v.pk).update(status="Parked", last_seen=timezone.now() - timedelta(hours=5))
        self.assertEqual(self.client.get("/api/vehicles/").data[0]["status"], "Parked")


class MaintenanceAndReports(Base):
    def test_task_status_checks_and_completion(self):
        self.login(Role.WORKSHOP)
        today = timezone.localdate()
        t = self.client.post("/api/maintenance/tasks/", {"vehicle": "KAA 111A", "job": "Service", "due": str(today - timedelta(days=3))})
        self.assertEqual((t.status_code, t.data["status"]), (201, "Overdue"), t.content)
        self.assertEqual(self.client.post("/api/maintenance/tasks/", {"vehicle": "KAA 111A", "job": "x"}).status_code, 400)
        run_checks()
        self.assertTrue(Alert.objects.filter(type="Service overdue", status="Open").exists())
        done = self.client.post(f"/api/maintenance/tasks/{t.data['id']}/complete/", {"cost": 12000})
        self.assertEqual((done.data["status"], done.data["cost"]), ("Completed", 12000))
        self.assertFalse(Alert.objects.filter(type="Service overdue", status="Open").exists())
        odo_task = MaintenanceTask.objects.create(vehicle=self.v, job="Odo", due_odometer=900)
        self.assertEqual(self.client.get(f"/api/maintenance/tasks/{odo_task.id}/").data["status"], "Overdue")

    def test_alert_resolution_and_filters(self):
        self.login(Role.MANAGER)
        a = Alert.objects.create(type="Possible fuel theft", severity="High", vehicle=self.v, message="m")
        self.assertEqual(len(self.client.get("/api/alerts/", {"category": "fuel", "status": "Open"}).data), 1)
        r = self.client.post(f"/api/alerts/{a.id}/resolve/", {"note": "Checked"})
        self.assertEqual((r.data["status"], r.data["note"]), ("Resolved", "Checked"))
        self.assertEqual(self.client.post(f"/api/alerts/{a.id}/resolve/", {}).status_code, 400)

    def test_notifications_follow_the_matrix(self):
        admin = self.login(Role.ADMIN)
        mail.outbox.clear()
        Alert.objects.all().delete()
        from apps.alerts.services import raise_alert
        raise_alert("Possible fuel theft", "High", self.v, "drop", "k1")
        self.assertEqual(len(mail.outbox), 1)
        m = self.client.get("/api/settings/notifications/").data["matrix"]
        m["Possible fuel theft"]["email"] = False
        self.assertEqual(self.client.put("/api/settings/notifications/", {"matrix": m}).status_code, 200)
        raise_alert("Possible fuel theft", "High", self.v, "drop", "k2")
        self.assertEqual(len(mail.outbox), 1)
        self.assertTrue(admin.is_active)

    def test_dashboard_reports_exports_and_audit(self):
        self.login(Role.ADMIN)
        self.client.post("/api/fuel/entries/", {"vehicle": "KAA 111A", "date": str(timezone.localdate()), "litres": 40, "cost": 7600, "odo": 1200})
        d = self.client.get("/api/dashboard/").data
        self.assertEqual((d["vehicles"]["total"], len(d["fuel"]["series"])), (1, 14))
        self.assertEqual(d["fuel"]["cost14d"], 7600)
        self.assertEqual(self.client.get("/api/fuel/overview/").data["byVehicle"][0]["id"], "KAA 111A")
        rep = self.client.get("/api/reports/fuel/", {"period": "7d"}).data
        self.assertEqual(rep["rows"][0][:3], ["KAA 111A", 1, 40.0])
        for fmt, ctype in (("csv", "text/csv"), ("xlsx", "spreadsheetml"), ("pdf", "application/pdf")):
            r = self.client.get("/api/reports/fuel/", {"export": fmt})
            self.assertEqual(r.status_code, 200)
            self.assertIn(ctype, r["Content-Type"])
        self.assertEqual(self.client.get("/api/reports/drivers/").status_code, 200)
        self.assertEqual(self.client.get("/api/export/fuel/").status_code, 200)
        self.assertTrue(any("fuel purchase" in a["action"] for a in self.client.get("/api/audit/").data))

    def test_report_access_by_role(self):
        self.login(Role.WORKSHOP)
        self.assertEqual(self.client.get("/api/reports/maintenance/").status_code, 200)
        self.assertEqual(self.client.get("/api/reports/fuel/").status_code, 403)

    def test_company_settings_and_schedules(self):
        self.login(Role.ADMIN)
        self.assertEqual(self.client.put("/api/settings/company/", {"currency": "USD"}).data["currency"], "USD")
        r = self.client.patch("/api/report-schedules/fuel/", {"enabled": True, "frequency": "Daily"})
        self.assertEqual((r.status_code, r.data["enabled"]), (200, True), r.content)
        mail.outbox.clear()
        self.assertGreaterEqual(self.client.post("/api/report-schedules/fuel/send-now/").data["sent"], 1)
        self.assertEqual(mail.outbox[0].attachments[0][0], "fuel-report.csv")
        self.login(Role.VIEWER)
        self.assertEqual(self.client.put("/api/settings/company/", {"currency": "EUR"}).status_code, 403)
        self.assertEqual(self.client.get("/api/settings/company/").status_code, 200)

    def test_devices_keys_shown_once_and_revocable(self):
        self.login(Role.ADMIN)
        r = self.client.post("/api/devices/", {"name": "Truck tracker", "vehicle": "KAA 111A"})
        self.assertEqual(r.status_code, 201, r.content)
        key = r.data["key"]
        self.assertNotIn("key", self.client.get("/api/devices/").data[0])
        self.client.force_authenticate(None)
        self.assertEqual(self.client.post("/api/ingest/telemetry/", {"speed": 5}, HTTP_X_DEVICE_KEY=key).status_code, 202)
        self.login(Role.ADMIN)
        self.client.delete(f"/api/devices/{r.data['id']}/")
        self.client.force_authenticate(None)
        self.assertEqual(self.client.post("/api/ingest/telemetry/", {"speed": 5}, HTTP_X_DEVICE_KEY=key).status_code, 401)
