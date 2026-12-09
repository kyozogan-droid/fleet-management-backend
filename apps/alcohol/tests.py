from datetime import timedelta

from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone

from apps.accounts.models import Role
from apps.alcohol.models import AlcoholTest
from apps.alcohol.services import bac_percent, classify, to_ug
from apps.alerts.models import Alert
from apps.core.tests import Base, make_user
from apps.fleet.auth import new_device_key
from apps.fleet.models import Device, Driver, Vehicle


class Conversion(Base):
    def test_units_and_classification(self):
        self.assertAlmostEqual(to_ug(0.35, "mgl"), 35)
        self.assertAlmostEqual(bac_percent(35), 0.0735, places=4)  # Kenya's private-driver breath limit
        self.assertAlmostEqual(to_ug(0.08, "bac"), 38.1, places=1)
        self.assertAlmostEqual(to_ug(0.8, "permille"), 38.1, places=1)
        self.assertEqual([classify(0), classify(3), classify(12)], ["Pass", "Caution", "Fail"])
        with self.assertRaises(ValueError):
            to_ug(1, "nope")


class Api(Base):
    def setUp(self):
        super().setUp()
        self.driver.badge_id = "RF-1"
        self.driver.save()

    def manual(self, **kw):
        body = {"driver_id": self.driver.id, "test_type": "Random", "reading": 0, "unit": "ug100"}
        body.update(kw)
        return self.client.post("/api/alcohol/tests/", body)

    def test_manager_records_tests_and_alerts_follow(self):
        self.login(Role.MANAGER)
        r = self.manual()
        self.assertEqual((r.status_code, r.data["result"], r.data["vehicle"]), (201, "Pass", "KAA 111A"), r.content)
        self.assertFalse(Alert.objects.exists())  # a passing test raises nothing
        f = self.manual(reading=0.2, unit="mgl")  # 20 µg/100 ml
        self.assertEqual((f.data["result"], f.data["reading"], f.data["bac"]), ("Fail", 20.0, 0.042))
        a = Alert.objects.get(type="Alcohol detected")
        self.assertEqual((a.severity, a.vehicle), ("High", self.v))
        self.manual(reading=4)
        self.assertEqual(Alert.objects.filter(type="Alcohol detected", severity="Medium").count(), 1)
        self.manual(reading=None, refused=True)
        self.assertTrue(Alert.objects.filter(type="Alcohol test refused", severity="High").exists())
        self.assertEqual(self.manual(reading=None).status_code, 400)
        self.assertEqual(self.client.get("/api/alerts/", {"category": "safety"}).data.__len__(), 3)

    def test_access_is_restricted(self):
        mgr = self.login(Role.MANAGER)
        self.manual(reading=15)
        for role in (Role.VIEWER, Role.FINANCE, Role.WORKSHOP):
            self.login(role)
            self.assertEqual(self.client.get("/api/alcohol/tests/").status_code, 403, role)
            self.assertEqual(self.client.get("/api/alcohol/summary/").status_code, 403, role)
        # a driver sees only their own results, and cannot record or review
        me, other = make_user(Role.DRIVER, "me@t.com"), Driver.objects.create(name="Other")
        self.driver.user = me
        self.driver.save()
        self.client.force_authenticate(mgr)
        self.manual(driver_id=other.id, reading=1)
        self.client.force_authenticate(me)
        rows = self.client.get("/api/alcohol/tests/").data
        self.assertEqual({r["driver"] for r in rows}, {"Pat Driver"})
        self.assertEqual(self.manual().status_code, 403)
        self.assertEqual(self.client.get("/api/alcohol/summary/").status_code, 403)
        self.assertEqual(self.client.post(f"/api/alcohol/tests/{rows[0]['id']}/review/", {"note": "x"}).status_code, 403)
        self.client.force_authenticate(mgr)
        self.assertEqual(self.client.delete(f"/api/alcohol/tests/{rows[0]['id']}/").status_code, 405)  # even managers cannot delete records

    def test_review_requires_a_note_and_clears_flag(self):
        self.login(Role.MANAGER)
        t = self.manual(reading=30).data
        self.assertTrue(t["needs_review"])
        self.assertEqual(self.client.post(f"/api/alcohol/tests/{t['id']}/review/", {}).status_code, 400)
        r = self.client.post(f"/api/alcohol/tests/{t['id']}/review/", {"note": "Sent home, disciplinary hearing booked"})
        self.assertEqual((r.data["needs_review"], r.data["reviewed_by"]), (False, "Fleet Manager"))
        self.assertEqual(self.client.get("/api/alcohol/tests/", {"needs_review": "1"}).data, [])

    def test_summary(self):
        self.login(Role.ADMIN)
        self.manual()
        self.manual(reading=25)
        s = self.client.get("/api/alcohol/summary/").data
        self.assertEqual((s["total"], s["passRate"], s["fail"], s["needReview"]), (2, 50, 1, 1))
        self.assertEqual(len(s["series"]), 14)
        self.assertEqual(s["drivers"][0]["flagged"], 1)

    def test_policy_rules(self):
        self.login(Role.MANAGER)
        self.assertEqual(self.client.get("/api/alcohol/policy/").data["failUg"], 10)
        self.assertEqual(self.client.put("/api/alcohol/policy/", {"warnUg": 1, "failUg": 5}).status_code, 403)
        self.login(Role.ADMIN)
        self.assertEqual(self.client.put("/api/alcohol/policy/", {"warnUg": 9, "failUg": 5}).status_code, 400)
        self.assertEqual(self.client.put("/api/alcohol/policy/", {"warnUg": 1, "failUg": 5, "requirePretrip": True}).status_code, 200)
        self.assertEqual(self.manual(reading=6).data["result"], "Fail")  # new threshold applies immediately
        self.assertTrue(any("alcohol policy" in a["action"] for a in self.client.get("/api/audit/").data))


class DeviceIngest(Base):
    def setUp(self):
        super().setUp()
        self.driver.badge_id = "RF-1"
        self.driver.save()
        self.key, h, p = new_device_key()
        self.dev = Device.objects.create(name="Tester", key_hash=h, key_prefix=p, kind="alcohol")
        self.hdr = {"HTTP_X_DEVICE_KEY": self.key}

    def send(self, body, **kw):
        return self.client.post("/api/ingest/alcohol/", body, **{**self.hdr, **kw})

    def test_badge_identifies_driver_and_unverified_fallback(self):
        r = self.send({"plate": "KAA 111A", "badge": "RF-1", "reading": 0, "unit": "ug100", "external_id": "t1"})
        self.assertEqual((r.status_code, r.data["accepted"]), (202, 1), r.content)
        t = AlcoholTest.objects.get()
        self.assertEqual((t.identity, t.method, t.test_type, t.device), ("Badge / PIN", "Device", "Interlock start", self.dev))
        self.send({"plate": "KAA 111A", "reading": 0})
        self.assertEqual(AlcoholTest.objects.latest("id").identity, "Assigned driver (unverified)")
        bad = self.send({"plate": "KAA 111A", "badge": "NOPE", "reading": 0})
        self.assertEqual((bad.status_code, bad.data["errors"][0]["errors"]["badge"][0]), (400, "No driver has this badge."))
        self.assertEqual(self.send({"plate": "KAA 111A"}).status_code, 400)  # no reading and not refused

    def test_duplicate_uploads_are_ignored(self):
        body = {"plate": "KAA 111A", "badge": "RF-1", "reading": 15, "ignition_blocked": True, "external_id": "abc"}
        self.send(body)
        again = self.send(body)
        self.assertEqual((again.status_code, again.data["accepted"], again.data["duplicates"]), (202, 0, 1))
        self.assertEqual(AlcoholTest.objects.count(), 1)
        self.assertEqual(Alert.objects.filter(type="Alcohol detected").count(), 1)
        self.assertIn("ignition was blocked", Alert.objects.get().message)

    def test_late_sync_keeps_original_time_on_alert(self):
        old = timezone.now() - timedelta(hours=6)
        self.send({"plate": "KAA 111A", "badge": "RF-1", "reading": 20, "at": old.isoformat(), "unit": "ug100"})
        a = Alert.objects.get()
        self.assertAlmostEqual(a.created_at.timestamp(), old.timestamp(), delta=2)

    def test_batch_and_unit_validation(self):
        r = self.send({"readings": [{"plate": "KAA 111A", "reading": 0}, {"plate": "KAA 111A", "reading": 1, "unit": "pints"}]})
        self.assertEqual((r.status_code, r.data["accepted"], len(r.data["errors"])), (202, 1, 1))

    def test_device_key_kinds(self):
        self.assertEqual(self.client.post("/api/ingest/telemetry/", {"plate": "KAA 111A", "speed": 1}, **self.hdr).status_code, 403)  # alcohol-only key
        _, h, p = new_device_key()
        tracker = Device.objects.create(name="Tracker", key_hash=h, key_prefix=p, kind="telemetry")
        self.assertEqual(self.client.post("/api/ingest/alcohol/", {"plate": "KAA 111A", "reading": 0}, HTTP_X_DEVICE_KEY="x").status_code, 401)
        k2, h2, p2 = new_device_key()
        tracker.key_hash, tracker.key_prefix = h2, p2
        tracker.save()
        self.assertEqual(self.client.post("/api/ingest/alcohol/", {"plate": "KAA 111A", "reading": 0}, HTTP_X_DEVICE_KEY=k2).status_code, 403)
        self.assertEqual(self.client.post("/api/ingest/telemetry/", {"plate": "KAA 111A", "speed": 1}, HTTP_X_DEVICE_KEY=k2).status_code, 202)

    def test_pretrip_policy_raises_alert_when_trip_starts_untested(self):
        from apps.core.models import CompanySettings
        cs = CompanySettings.load()
        cs.alcohol_require_pretrip = True
        cs.save()
        _, h, p = new_device_key()
        key = new_device_key()[0]
        Device.objects.create(name="GPS", key_hash=__import__("hashlib").sha256(key.encode()).hexdigest(), key_prefix=key[:8], kind="telemetry")
        t0 = timezone.now() - timedelta(hours=1)

        def trip(minutes):
            return self.client.post("/api/ingest/telemetry/", {"plate": "KAA 111A", "at": (t0 + timedelta(minutes=minutes)).isoformat(), "lat": -1.0, "lng": 36.0, "speed": 40, "ignition": True}, HTTP_X_DEVICE_KEY=key)

        self.assertEqual(trip(0).status_code, 202)
        a = Alert.objects.get(type="Trip without alcohol test")
        self.assertEqual(a.severity, "Medium")
        # a passing test beforehand means no alert for the next trip
        Alert.objects.all().delete()
        Vehicle.objects.filter(pk=self.v.pk).update(ignition=False, last_seen=None)
        AlcoholTest.objects.create(driver=self.driver, vehicle=self.v, tested_at=t0 + timedelta(minutes=19), reading_ug=0, result="Pass")
        from apps.fleet.models import Trip
        Trip.objects.all().delete()
        trip(20)
        self.assertFalse(Alert.objects.filter(type="Trip without alcohol test").exists())
        # driving after a failed test is a high-severity alert
        Vehicle.objects.filter(pk=self.v.pk).update(ignition=False, last_seen=None)
        Trip.objects.all().delete()
        AlcoholTest.objects.create(driver=self.driver, vehicle=self.v, tested_at=t0 + timedelta(minutes=39), reading_ug=30, result="Fail")
        trip(40)
        self.assertEqual(Alert.objects.get(type="Trip without alcohol test").severity, "High")


class Misc(Base):
    def test_driver_badge_is_unique(self):
        self.login(Role.MANAGER)
        self.assertEqual(self.client.patch(f"/api/drivers/{self.driver.id}/", {"badge": "RF-9"}).data["badge"], "RF-9")
        other = self.client.post("/api/drivers/", {"name": "B", "badge": "RF-9"})
        self.assertEqual(other.status_code, 400)

    def test_notification_matrix_has_alcohol_row_even_for_old_installs(self):
        from apps.core.models import CompanySettings
        cs = CompanySettings.load()
        cs.notification_matrix = {"Possible fuel theft": {"in_app": True, "email": True, "sms": False}}
        cs.save()
        self.login(Role.ADMIN)
        self.assertIn("Alcohol detected", self.client.get("/api/settings/notifications/").data["matrix"])

    @override_settings(GOOGLE_CLIENT_ID="abc.apps.googleusercontent.com")
    def test_public_config_serves_google_client_id_without_auth(self):
        r = self.client.get("/api/auth/config/")
        self.assertEqual((r.status_code, r.data["googleClientId"]), (200, "abc.apps.googleusercontent.com"))

    def test_purge_command(self):
        old = AlcoholTest.objects.create(driver=self.driver, tested_at=timezone.now() - timedelta(days=400), reading_ug=0, result="Pass")
        new = AlcoholTest.objects.create(driver=self.driver, tested_at=timezone.now(), reading_ug=0, result="Pass")
        call_command("purge_alcohol_tests", days=365, stdout=__import__("io").StringIO())
        self.assertEqual(list(AlcoholTest.objects.values_list("id", flat=True)), [new.id])
        self.assertFalse(AlcoholTest.objects.filter(pk=old.pk).exists())
