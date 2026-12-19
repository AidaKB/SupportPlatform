from django.conf import settings
from django.urls import include, path

urlpatterns = [path("api/", include("accounts.team_urls")), path("api/auth/", include("accounts.urls"))]

if settings.DEBUG:
    from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView

    urlpatterns += [
        path("api/schema/", SpectacularAPIView.as_view(), name="schema"),
        path("api/docs/", SpectacularSwaggerView.as_view(url_name="schema"), name="swagger"),
    ]
