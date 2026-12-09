from django.urls import path

from . import views

urlpatterns = [
    path('', views.user_list, name='user_list'),
    path('create/', views.user_create, name='user_create'),
    path('bulk-action/', views.user_bulk_action, name='user_bulk_action'),
    path('settings/', views.system_settings, name='system_settings'),
    path('audit-log/', views.system_audit_log, name='system_audit_log'),
    path('<int:user_id>/edit/', views.user_edit, name='user_edit'),
]
