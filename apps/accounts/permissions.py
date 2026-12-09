"""Role-based access. Each role maps resources to a level:
   "" no access, "r" read, "c" read and create, "w" full access."""
from rest_framework.permissions import SAFE_METHODS, BasePermission

RESOURCES = ["dashboard", "vehicles", "drivers", "trips", "areas", "fuel", "cards", "rules", "maintenance", "documents",
             "alerts", "reports", "checks", "users", "settings", "audit", "devices", "portal", "alcohol"]


def _all(level):
    return {r: level for r in RESOURCES}


ACCESS = {
    "Administrator": _all("w"),
    "Fleet Manager": {**_all("w"), "users": "", "devices": "", "settings": "r", "audit": "r", "portal": ""},  # managers manage alcohol tests
    "Workshop": {"dashboard": "r", "vehicles": "r", "drivers": "r", "trips": "r", "areas": "r", "maintenance": "w",
                 "documents": "r", "alerts": "r", "reports": "r", "checks": "r"},
    "Finance": {"dashboard": "r", "vehicles": "r", "drivers": "r", "trips": "r", "areas": "r", "fuel": "r", "cards": "r",
                "rules": "r", "maintenance": "r", "documents": "r", "alerts": "r", "reports": "r", "checks": "r"},
    "Driver": {"fuel": "c", "checks": "c", "portal": "w", "alcohol": "r"},  # drivers see only their own alcohol tests
    "Viewer": {r: "r" for r in RESOURCES if r not in ("users", "devices", "audit", "settings", "portal", "alcohol")},
}

# Reports each role may open (roles not listed may open all)
REPORT_ACCESS = {"Workshop": {"maintenance"}, "Finance": {"fuel", "maintenance"}, "Driver": set()}


def level_for(user, resource):
    if not user or not user.is_authenticated:
        return ""
    if user.is_superuser:
        return "w"
    return ACCESS.get(user.role, {}).get(resource, "")


def permissions_for(user):
    return {r: level_for(user, r) for r in RESOURCES}


class RolePermission(BasePermission):
    message = "Your role does not allow this action."

    def has_permission(self, request, view):
        resource = getattr(view, "resource", None)
        if resource is None:
            return True
        level = level_for(request.user, resource)
        if request.method in SAFE_METHODS:
            return level in ("r", "c", "w")
        if request.method == "POST":
            return level in ("c", "w")
        return level == "w"
