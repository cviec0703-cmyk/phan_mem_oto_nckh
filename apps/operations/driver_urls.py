from django.conf import settings
from django.contrib.auth.views import LoginView, LogoutView
from django.urls import path

from . import driver_views


urlpatterns = [
    path('gps/', driver_views.driver_gps_update, name='driver_gps_update'),
    path(
        'dispatch/<int:order_id>/',
        driver_views.driver_dispatch_action,
        name='dispatch_detail',
    ),
    path('login/', LoginView.as_view(
        template_name='driver/login.html',
        next_page='driver_portal',
        extra_context={'ADMIN_PORTAL_URL': settings.ADMIN_PORTAL_URL},
    ), name='driver_login'),
    path('logout/', LogoutView.as_view(next_page='driver_login'), name='driver_logout'),
    path('offline/', driver_views.driver_offline, name='driver_offline'),
    path('service-worker.js', driver_views.driver_service_worker, name='driver_service_worker'),
    path('', driver_views.driver_portal, name='driver_portal'),
]
