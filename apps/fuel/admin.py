from django.contrib import admin

from .models import DetectionRule, FuelCard, FuelEntry, TankReading

for m in (DetectionRule, FuelCard, FuelEntry, TankReading):
    admin.site.register(m)
