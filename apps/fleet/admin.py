from django.contrib import admin

from .models import Area, DailyCheck, Device, Document, Driver, DriverEvent, PositionLog, Trip, Vehicle

for m in (Area, DailyCheck, Device, Document, Driver, DriverEvent, PositionLog, Trip, Vehicle):
    admin.site.register(m)
