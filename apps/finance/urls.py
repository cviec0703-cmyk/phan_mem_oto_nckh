from django.urls import path

from . import views

urlpatterns = [
    path('', views.finance_list, name='finance_list'),
    path('export/', views.finance_export, name='finance_export'),
    path('standards/add/', views.fuel_standard_form, name='fuel_standard_create'),
    path('standards/<int:pk>/edit/', views.fuel_standard_form, name='fuel_standard_update'),
    path('allocations/add/', views.fuel_allocation_form, name='fuel_allocation_create'),
    path('allocations/<int:pk>/edit/', views.fuel_allocation_form, name='fuel_allocation_update'),
    path('allocations/<int:pk>/delete/', views.fuel_allocation_delete, name='fuel_allocation_delete'),
    path('allocations/<int:pk>/settle/', views.fuel_settle, name='fuel_settle'),
    path('expenses/add/', views.vehicle_expense_form, name='vehicle_expense_create'),
    path('expenses/<int:pk>/edit/', views.vehicle_expense_form, name='vehicle_expense_update'),
    path('expenses/<int:pk>/delete/', views.vehicle_expense_delete, name='vehicle_expense_delete'),
    path('expenses/<int:pk>/<str:action>/', views.vehicle_expense_transition, name='vehicle_expense_transition'),
]
