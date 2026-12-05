from django.contrib import admin

from .models import AuditLog, CompanySettings, ReportSchedule

for m in (AuditLog, CompanySettings, ReportSchedule):
    admin.site.register(m)
