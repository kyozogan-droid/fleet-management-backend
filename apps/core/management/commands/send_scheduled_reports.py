from django.core.management.base import BaseCommand

from apps.core.reports import due_schedules, send_scheduled_report


class Command(BaseCommand):
    help = "Email scheduled reports that are due. Run daily from cron."

    def handle(self, *args, **opts):
        sent = sum(bool(send_scheduled_report(s)) for s in due_schedules())
        self.stdout.write(f"Sent {sent} report(s).")
