from django.core.management.base import BaseCommand

from apps.alerts.checks import run_checks


class Command(BaseCommand):
    help = "Check service due dates, document and licence expiry, and verify fuel purchases against tank readings."

    def handle(self, *args, **opts):
        self.stdout.write(f"Checks complete: {run_checks()}")
