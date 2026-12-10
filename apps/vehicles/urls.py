from django.urls import path

from . import views

urlpatterns = [
    path('', views.vehicle_list, name='vehicle_list'),
    path('expiry-reminders/', views.vehicle_expiry_reminders, name='vehicle_expiry_reminders'),
    path('chat/', views.vehicle_chat, name='vehicle_chat'),
    path('add/', views.vehicle_create, name='vehicle_create'),
    path('import/', views.vehicle_import, name='vehicle_import'),
    path('import/template.xlsx', views.vehicle_import_template, name='vehicle_import_template'),
    path('export.xlsx', views.vehicle_export, name='vehicle_export'),
    path('<int:vehicle_id>/', views.vehicle_detail, name='vehicle_detail'),
    path('<int:vehicle_id>/qr/', views.vehicle_qr, name='vehicle_qr'),
    path('<int:vehicle_id>/delete/', views.vehicle_delete, name='vehicle_delete'),
    path('<int:vehicle_id>/edit/', views.vehicle_edit, name='vehicle_edit'),
    path(
        '<int:vehicle_id>/documents/<int:document_id>/download/',
        views.vehicle_document_download,
        name='vehicle_document_download',
    ),
]
