from django.conf import settings
from django.contrib.auth.views import LoginView, LogoutView
from django.urls import path

from . import driver_views
from . import driver_api_views
from .driver_trip_detail import driver_attachment_download, driver_trip_detail


urlpatterns = [
    path('gps/', driver_views.driver_gps_update, name='driver_gps_update'),
    path('notifications/feed/', driver_views.driver_notifications_feed, name='driver_notifications_feed'),
    path('notifications/read/', driver_views.driver_notifications_read, name='driver_notifications_read'),

    # JSON API for native/mobile clients
    path('api/csrf/', driver_api_views.api_csrf, name='driver_api_csrf'),
    path('api/login/', driver_api_views.api_login, name='driver_api_login'),
    path('api/logout/', driver_api_views.api_logout, name='driver_api_logout'),
    path('api/me/', driver_api_views.api_me, name='driver_api_me'),
    path('api/dashboard/', driver_api_views.api_dashboard, name='driver_api_dashboard'),
    path('api/assignments/<int:order_id>/action/', driver_api_views.api_assignment_action, name='driver_api_assignment_action'),
    path('api/assignments/<int:order_id>/start/', driver_api_views.api_start_trip, name='driver_api_start_trip'),
    path('api/trips/<int:trip_id>/fuel/', driver_api_views.api_trip_fuel, name='driver_api_trip_fuel'),
    path('api/trips/<int:trip_id>/issue/', driver_api_views.api_trip_issue, name='driver_api_trip_issue'),
    path('api/trips/<int:trip_id>/finish/', driver_api_views.api_trip_finish, name='driver_api_trip_finish'),
    path('api/trips/<int:trip_id>/receipt/', driver_api_views.api_trip_receipt, name='driver_api_trip_receipt'),
    path('api/trips/<int:trip_id>/assessment/', driver_api_views.api_trip_assessment, name='driver_api_trip_assessment'),
    path('api/suggestions/', driver_api_views.api_suggestion, name='driver_api_suggestion'),
    path('api/suggestions-list/', driver_api_views.api_suggestion_list, name='driver_api_suggestion_list'),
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
    path('history/', driver_views.driver_history, name='driver_history'),
    path('trips/<int:trip_id>/', driver_trip_detail, name='driver_trip_detail'),
    path('attachments/<int:attachment_id>/download/', driver_attachment_download, name='driver_attachment_download'),
    path('offline/', driver_views.driver_offline, name='driver_offline'),
    path('service-worker.js', driver_views.driver_service_worker, name='driver_service_worker'),
    path('', driver_views.driver_portal, name='driver_portal'),
]
