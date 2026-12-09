from django.urls import path

from . import views

urlpatterns = [
    path('', views.dashboard, name='dashboard'),
    path(
        'dashboard/notifications/driver-suggestions/',
        views.dashboard_driver_suggestion_notifications,
        name='dashboard_driver_suggestion_notifications',
    ),
    path(
        'dashboard/gps/',
        views.dashboard_vehicle_gps,
        name='dashboard_vehicle_gps',
    ),
    path('reports/', views.reports, name='reports'),
]
