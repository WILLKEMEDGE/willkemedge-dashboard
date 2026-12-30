"""Support URL routes."""
from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import ProblemReportViewSet

router = DefaultRouter()
router.register("problem-reports", ProblemReportViewSet, basename="problem-report")

app_name = "support"

urlpatterns = [path("", include(router.urls))]
