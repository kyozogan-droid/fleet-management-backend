from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path
from rest_framework.routers import DefaultRouter
from rest_framework_simplejwt.views import TokenRefreshView

from apps.accounts import views as acc
from apps.alcohol import views as alcohol
from apps.alerts.views import AlertViewSet
from apps.core import views as core
from apps.fleet import views as fleet
from apps.fuel import views as fuel
from apps.maintenance.views import TaskViewSet

router = DefaultRouter()
router.register("users", acc.UserViewSet, basename="user")
router.register("vehicles", fleet.VehicleViewSet, basename="vehicle")
router.register("drivers", fleet.DriverViewSet, basename="driver")
router.register("trips", fleet.TripViewSet, basename="trip")
router.register("areas", fleet.AreaViewSet, basename="area")
router.register("documents", fleet.DocumentViewSet, basename="document")
router.register("devices", fleet.DeviceViewSet, basename="device")
router.register("daily-checks", fleet.DailyCheckViewSet, basename="dailycheck")
router.register("fuel/entries", fuel.FuelEntryViewSet, basename="fuelentry")
router.register("fuel/cards", fuel.FuelCardViewSet, basename="fuelcard")
router.register("fuel/rules", fuel.RuleViewSet, basename="fuelrule")
router.register("maintenance/tasks", TaskViewSet, basename="task")
router.register("alerts", AlertViewSet, basename="alert")
router.register("alcohol/tests", alcohol.AlcoholTestViewSet, basename="alcoholtest")
router.register("report-schedules", core.ReportScheduleViewSet, basename="reportschedule")

api = [
    path("auth/login/", acc.LoginView.as_view()),
    path("auth/config/", acc.PublicConfigView.as_view()),
    path("auth/google/", acc.GoogleLoginView.as_view()),
    path("auth/refresh/", TokenRefreshView.as_view()),
    path("auth/me/", acc.MeView.as_view()),
    path("auth/change-password/", acc.ChangePasswordView.as_view()),
    path("auth/forgot-password/", acc.ForgotPasswordView.as_view()),
    path("auth/reset-password/", acc.ResetPasswordView.as_view()),
    path("auth/accept-invite/", acc.AcceptInviteView.as_view()),
    path("dashboard/", core.DashboardView.as_view()),
    path("fuel/overview/", core.FuelOverviewView.as_view()),
    path("settings/company/", core.CompanyView.as_view()),
    path("settings/notifications/", core.NotificationView.as_view()),
    path("audit/", core.AuditView.as_view()),
    path("reports/<str:kind>/", core.ReportView.as_view()),
    path("report-schedules/<str:report_type>/send-now/", core.ReportScheduleViewSet.as_view({"post": "send_now"})),
    path("export/<str:kind>/", core.ExportView.as_view()),
    path("system/run-checks/", core.RunChecksView.as_view()),
    path("portal/", fleet.PortalView.as_view()),
    path("ingest/telemetry/", fleet.TelemetryIngestView.as_view()),
    path("ingest/alcohol/", alcohol.AlcoholIngestView.as_view()),
    path("alcohol/summary/", alcohol.SummaryView.as_view()),
    path("alcohol/policy/", alcohol.PolicyView.as_view()),
    path("", include(router.urls)),
]

urlpatterns = [path("admin/", admin.site.urls), path("api/", include(api))]
if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
