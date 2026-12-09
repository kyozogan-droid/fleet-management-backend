from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.alcohol.models import AlcoholTest


class Command(BaseCommand):
    help = "Delete alcohol test records (and their photos) older than a retention period. Alcohol results are sensitive personal data: keep them only as long as your policy requires."

    def add_arguments(self, p):
        p.add_argument("--days", type=int, required=True, help="Delete tests older than this many days")

    def handle(self, *a, **o):
        old = AlcoholTest.objects.filter(tested_at__lt=timezone.now() - timedelta(days=o["days"]))
        n = old.count()
        for t in old.exclude(photo=""):
            t.photo.delete(save=False)
        old.delete()
        self.stdout.write(f"Deleted {n} alcohol test(s) older than {o['days']} days.")
