"""
URL configuration for vehicle_management project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

from django.http import HttpResponse


def health(request):
    return HttpResponse('ok', content_type='text/plain')


urlpatterns = [
    path('admin/', admin.site.urls),
    path('health/', health, name='health'),
    path('', include('apps.reporting.urls')),
    path('vehicles/', include('apps.vehicles.urls')),
    path('dispatch/', include('apps.dispatch.urls')),
    path('operations/', include('apps.operations.urls')),
    path('maintenance/', include('apps.maintenance.urls')),
    path('finance/', include('apps.finance.urls')),
    path('accounts/users/', include('apps.accounts.urls')),
    # Driver portal URLs
    path('driver/', include('apps.operations.driver_urls')),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
