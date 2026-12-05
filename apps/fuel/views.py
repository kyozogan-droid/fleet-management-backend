import csv
import io
from datetime import datetime

from django.db.models import Q, Sum
from django.utils import timezone
from rest_framework import mixins, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response

from apps.core.audit import log as audit
from apps.core.viewsets import AuditedViewSet
from apps.fleet.views import driver_profile

from .detection import evaluate_fuel_entry
from .models import DetectionRule, FuelCard, FuelEntry, ensure_default_rules
from .serializers import FuelCardSerializer, FuelEntrySerializer, RuleSerializer


def is_driver(user):
    return user.role == "Driver" and not user.is_superuser


def create_entry(**fields):
    entry = FuelEntry.objects.create(**fields)
    return evaluate_fuel_entry(entry)


class FuelEntryViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, mixins.CreateModelMixin, mixins.DestroyModelMixin, viewsets.GenericViewSet):
    resource = "fuel"
    serializer_class = FuelEntrySerializer
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def get_queryset(self):
        qs = FuelEntry.objects.select_related("vehicle", "driver", "card")
        user = self.request.user
        if is_driver(user):
            qs = qs.filter(driver=driver_profile(user))
        p = self.request.query_params
        for key, field in (("vehicle", "vehicle__plate"), ("source", "source"), ("status", "status")):
            if p.get(key):
                qs = qs.filter(**{field: p[key]})
        if p.get("from"):
            qs = qs.filter(date__gte=p["from"])
        if p.get("to"):
            qs = qs.filter(date__lte=p["to"])
        if p.get("q"):
            qs = qs.filter(Q(station__icontains=p["q"]) | Q(vehicle__plate__icontains=p["q"]) | Q(driver__name__icontains=p["q"]))
        return qs if self.action != "list" else qs[: int(p.get("limit", 1000))]

    def perform_create(self, serializer):
        user, v = self.request.user, serializer.validated_data["vehicle"]
        driver, extra = v.driver, {}
        if is_driver(user):
            driver = driver_profile(user)
            if not driver or v.driver_id != driver.id:
                raise PermissionDenied("You can only record fuel for your own vehicle.")
            extra["source"] = "Manual"
        entry = serializer.save(driver=driver, created_by=user, **extra)
        evaluate_fuel_entry(entry)
        audit(self.request, f"Recorded fuel purchase for {v.plate} ({entry.litres:g} L)")
        serializer.instance = entry

    def perform_destroy(self, instance):
        audit(self.request, f"Deleted fuel purchase for {instance.vehicle.plate} ({instance.litres:g} L)")
        instance.delete()

    @action(detail=True, methods=["post"])
    def review(self, request, pk=None):
        entry = self.get_object()
        entry.status, entry.review_note = "Reviewed", str(request.data.get("note", ""))[:300]
        entry.save(update_fields=["status", "review_note"])
        audit(request, f"Reviewed flagged fuel purchase for {entry.vehicle.plate}")
        return Response(self.get_serializer(entry).data)


class FuelCardViewSet(AuditedViewSet):
    resource, noun = "cards", "fuel card"
    serializer_class = FuelCardSerializer
    parser_classes = [JSONParser, MultiPartParser, FormParser]

    def get_queryset(self):
        month = timezone.localdate().replace(day=1)
        return FuelCard.objects.select_related("vehicle").annotate(spent=Sum("entries__cost", filter=Q(entries__date__gte=month)))

    def label(self, obj):
        return f"{obj.provider} ••••{obj.last4}"

    @action(detail=False, methods=["post"], url_path="import")
    def import_transactions(self, request):
        """CSV columns: date (YYYY-MM-DD), card (last 4 digits), litres, cost; optional: station, odometer, lat, lng."""
        f, provider = request.FILES.get("file"), request.data.get("provider", "")
        if not f:
            raise ValidationError({"file": "Choose a CSV file to import."})
        try:
            rows = list(csv.DictReader(io.StringIO(f.read().decode("utf-8-sig"))))
        except (UnicodeDecodeError, csv.Error):
            raise ValidationError({"file": "The file could not be read. Upload a UTF-8 CSV file."})
        imported, skipped, errors = 0, 0, []
        for n, row in enumerate(rows, start=2):
            row = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}
            try:
                card_qs = FuelCard.objects.filter(last4=row["card"][-4:])
                if provider and provider != "Other (CSV)":
                    card_qs = card_qs.filter(provider=provider)
                card = card_qs.first()
                if not card or not card.vehicle:
                    raise ValueError("Card not found or not assigned to a vehicle")
                date = datetime.strptime(row["date"], "%Y-%m-%d").date()
                litres, cost = float(row["litres"]), float(row["cost"])
                if litres <= 0 or cost < 0:
                    raise ValueError("Litres must be above zero")
                if FuelEntry.objects.filter(card=card, date=date, litres=litres, cost=cost, station=row.get("station", "")).exists():
                    skipped += 1
                    continue
                create_entry(vehicle=card.vehicle, driver=card.vehicle.driver, card=card, date=date, litres=litres, cost=cost,
                             station=row.get("station", ""), odometer=int(float(row.get("odometer") or 0)), source="Fuel card",
                             lat=float(row["lat"]) if row.get("lat") else None, lng=float(row["lng"]) if row.get("lng") else None,
                             created_by=request.user)
                imported += 1
            except (KeyError, ValueError) as e:
                errors.append({"row": n, "message": f"Missing column {e}" if isinstance(e, KeyError) else str(e)})
        audit(request, f"Imported {imported} fuel card transactions")
        return Response({"imported": imported, "skipped": skipped, "errors": errors[:50]})


class RuleViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, mixins.UpdateModelMixin, viewsets.GenericViewSet):
    resource = "rules"
    serializer_class = RuleSerializer
    lookup_field = "key"

    def get_queryset(self):
        ensure_default_rules()
        return DetectionRule.objects.all()

    def perform_update(self, serializer):
        rule = serializer.save()
        audit(self.request, f"Changed detection rule “{rule.name}” (threshold {rule.threshold:g}, {'on' if rule.enabled else 'off'})")
