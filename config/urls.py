from django.conf import settings
from django.contrib import admin
from django.contrib.auth.decorators import login_required
from django.urls import include, path
from django.views.static import serve


@login_required
def protected_media(request, path):
    # Car photos are staff-only. Served here in every environment because
    # prod has DEBUG off and nothing else in the stack serves /media/.
    return serve(request, path, document_root=settings.MEDIA_ROOT)


urlpatterns = [
    path("admin/", admin.site.urls),
    path("accounts/", include("django.contrib.auth.urls")),
    path("reports/", include("analytics.urls")),
    path(settings.MEDIA_URL.strip("/") + "/<path:path>", protected_media),
    path("", include("dealership.urls")),
]
