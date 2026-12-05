"""Root URL configuration for dvs_server."""
from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

api_v1_patterns = [
    path('health/', include('apps.core.urls')),
    path('auth/', include('apps.accounts.urls')),
    path('academics/', include('apps.academics.urls')),
    path('valuation/', include('apps.valuation.urls')),
    path('reports/', include('apps.reports.urls')),
]

urlpatterns = [
    path('admin/', admin.site.urls),
    path('api/v1/', include(api_v1_patterns)),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
