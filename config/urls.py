from django.conf import settings
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_required
from django.urls import include, path
from django.views.static import serve

from dealership.access import ThrottledLoginForm


@login_required
def protected_media(request, path):
    # Car photos are staff-only. Served here in every environment because
    # prod has DEBUG off and nothing else in the stack serves /media/.
    return serve(request, path, document_root=settings.MEDIA_ROOT)


urlpatterns = [
    path("admin/", admin.site.urls),
    # Login, logout and password change only. The password reset pages are not offered: the
    # site has no email set up, so they could never work.
    path(
        "accounts/login/",
        auth_views.LoginView.as_view(authentication_form=ThrottledLoginForm),
        name="login",
    ),
    path("accounts/logout/", auth_views.LogoutView.as_view(), name="logout"),
    path(
        "accounts/password_change/",
        auth_views.PasswordChangeView.as_view(),
        name="password_change",
    ),
    path(
        "accounts/password_change/done/",
        auth_views.PasswordChangeDoneView.as_view(),
        name="password_change_done",
    ),
    path("reports/", include("analytics.urls")),
    path(settings.MEDIA_URL.strip("/") + "/<path:path>", protected_media),
    path("", include("dealership.urls")),
]
