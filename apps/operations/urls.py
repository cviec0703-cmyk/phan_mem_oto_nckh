from django.urls import path

from . import views

urlpatterns = [
    path('', views.usage_list, name='usage_list'),
    path('export/', views.usage_export, name='usage_export'),
    path('<int:trip_id>/', views.usage_detail, name='usage_detail'),
    path(
        '<int:trip_id>/attachments/<int:attachment_id>/download/',
        views.usage_attachment_download,
        name='usage_attachment_download',
    ),
]
