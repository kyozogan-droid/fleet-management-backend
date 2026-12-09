from datetime import timedelta

from django.utils import timezone

# A vehicle with the engine on is expected to report every few minutes; a parked one may only send an occasional heartbeat.
ACTIVE_SILENCE = timedelta(minutes=30)
PARKED_SILENCE = timedelta(hours=12)


def display_status(vehicle, now=None):
    """Moving, Idle or Parked, or Offline when the tracker has gone quiet for too long."""
    if vehicle.last_seen is None:
        return vehicle.status
    limit = ACTIVE_SILENCE if vehicle.status in ("Moving", "Idle") else PARKED_SILENCE
    return "Offline" if (now or timezone.now()) - vehicle.last_seen > limit else vehicle.status
