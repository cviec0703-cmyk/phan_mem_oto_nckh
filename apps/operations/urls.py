from django.urls import path

from . import views

urlpatterns = [
    path('', views.usage_list, name='usage_list'),
    path('export/', views.usage_export, name='usage_export'),
    path('gps-monitor/', views.gps_monitor, name='gps_monitor'),
    path('gps-monitor/data/', views.gps_monitor_data, name='gps_monitor_data'),
    path('attachments/review/', views.attachment_review_queue, name='attachment_review_queue'),
    path('<int:trip_id>/', views.usage_detail, name='usage_detail'),
    path(
        '<int:trip_id>/attachments/<int:attachment_id>/download/',
        views.usage_attachment_download,
        name='usage_attachment_download',
    ),
]
