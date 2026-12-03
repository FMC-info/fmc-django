"""URL of the log API: `logs/` and `logs/<id>/`, to include under the project's management prefix.

path("api/manage/system/", include("fmc_django.system.log.urls"))
"""

from rest_framework.routers import SimpleRouter

from .api import LogViewSet

router = SimpleRouter()
router.register("logs", LogViewSet, basename="fmc-log")

urlpatterns = router.urls
