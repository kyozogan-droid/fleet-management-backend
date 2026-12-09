from django.conf import settings
from django.db import models
from django.db.models import Q

from apps.core.validators import validate_upload
from apps.fleet.models import Device, Driver, Vehicle


class AlcoholTest(models.Model):
    """One breath test (or a refusal). Records are append-only through the API: they can be reviewed but not edited or deleted."""
    RESULTS = [("Pass", "Pass"), ("Caution", "Caution"), ("Fail", "Fail"), ("Refused", "Refused")]
    TYPES = [(t, t) for t in ("Pre-trip", "Random", "Post-incident", "Interlock start", "Retest")]
    driver = models.ForeignKey(Driver, on_delete=models.CASCADE, related_name="alcohol_tests")
    vehicle = models.ForeignKey(Vehicle, null=True, blank=True, on_delete=models.SET_NULL, related_name="alcohol_tests")
    device = models.ForeignKey(Device, null=True, blank=True, on_delete=models.SET_NULL, related_name="alcohol_tests")
    tested_at = models.DateTimeField(db_index=True)
    reading_ug = models.FloatField(null=True, blank=True, help_text="Micrograms of alcohol per 100 ml of breath")
    raw_value = models.FloatField(null=True, blank=True)
    raw_unit = models.CharField(max_length=10, blank=True)
    result = models.CharField(max_length=10, choices=RESULTS)
    test_type = models.CharField(max_length=20, choices=TYPES, default="Pre-trip")
    method = models.CharField(max_length=30, default="Device")
    identity = models.CharField(max_length=40, blank=True, help_text="How the person tested was identified")
    ignition_blocked = models.BooleanField(default=False)
    photo = models.FileField(upload_to="alcohol/%Y/%m/", null=True, blank=True, validators=[validate_upload])
    lat = models.FloatField(null=True, blank=True)
    lng = models.FloatField(null=True, blank=True)
    external_id = models.CharField(max_length=80, blank=True, help_text="Device's own id for the test, used to ignore duplicate uploads")
    notes = models.CharField(max_length=300, blank=True)
    review_note = models.CharField(max_length=300, blank=True)
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    reviewed_at = models.DateTimeField(null=True, blank=True)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-tested_at", "-id"]
        constraints = [models.UniqueConstraint(fields=["device", "external_id"], condition=~Q(external_id=""), name="uniq_alcohol_device_external")]
