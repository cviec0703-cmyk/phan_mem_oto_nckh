from django.urls import path

from . import views

urlpatterns = [
    path('', views.maintenance_list, name='maintenance_list'),
    path('export/', views.maintenance_export, name='maintenance_export'),
    path('plans/new/', views.maintenance_plan_create, name='maintenance_plan_create'),
    path('plans/<int:plan_id>/edit/', views.maintenance_plan_edit, name='maintenance_plan_edit'),
    path('plans/<int:plan_id>/action/', views.maintenance_plan_action, name='maintenance_plan_action'),
    path('plans/<int:plan_id>/complete/', views.maintenance_plan_complete, name='maintenance_plan_complete'),
    path('records/new/', views.maintenance_record_create, name='maintenance_record_create'),
    path('repairs/new/', views.repair_request_create, name='repair_request_create'),
    path('repairs/<int:repair_id>/evidence/', views.repair_request_evidence_download, name='repair_request_evidence_download'),
    path('repairs/<int:repair_id>/action/', views.repair_request_action, name='repair_request_action'),
    path('repairs/<int:repair_id>/complete/', views.repair_request_complete, name='repair_request_complete'),
    path('inspections/new/', views.inspection_create, name='inspection_create'),
    path('assessments/new/', views.assessment_create, name='assessment_create'),
    path('alerts/new/', views.technical_alert_create, name='technical_alert_create'),
    path('alerts/<int:alert_id>/resolve/', views.technical_alert_resolve, name='technical_alert_resolve'),
    path('costs/new/', views.maintenance_cost_create, name='maintenance_cost_create'),
    path('parts/new/', views.spare_part_create, name='spare_part_create'),
    path('parts/<int:part_id>/edit/', views.spare_part_edit, name='spare_part_edit'),
]
