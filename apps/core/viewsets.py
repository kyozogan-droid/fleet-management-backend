from rest_framework import viewsets

from .audit import log


class AuditedViewSet(viewsets.ModelViewSet):
    """ModelViewSet that records create, update and delete actions in the activity log."""
    noun = "record"

    def label(self, obj):
        return str(obj)

    def perform_create(self, serializer):
        obj = serializer.save(**self.save_kwargs(serializer))
        log(self.request, f"Created {self.noun} {self.label(obj)}")

    def perform_update(self, serializer):
        obj = serializer.save()
        log(self.request, f"Updated {self.noun} {self.label(obj)}")

    def perform_destroy(self, instance):
        label = self.label(instance)
        instance.delete()
        log(self.request, f"Deleted {self.noun} {label}")

    def save_kwargs(self, serializer):
        return {}
