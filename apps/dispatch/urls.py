from django.urls import path

from . import views
from . import support_views

urlpatterns = [
    path('', views.dispatch_list, name='dispatch_list'),
    path('support/', support_views.inter_unit_support_list, name='inter_unit_support_list'),
    path('support/create/', support_views.inter_unit_support_create, name='inter_unit_support_create'),
    path('support/<int:support_id>/', support_views.inter_unit_support_detail, name='inter_unit_support_detail'),
    path('create/', views.dispatch_create, name='dispatch_create'),
    path('schedule/', views.dispatch_schedule, name='dispatch_schedule'),
    path('export.csv', views.dispatch_export, name='dispatch_export'),
    path('<int:order_id>/edit/', views.dispatch_edit, name='dispatch_edit'),
    path('<int:order_id>/print/', views.dispatch_print, name='dispatch_print'),
    path('<int:order_id>/', views.dispatch_detail, name='dispatch_detail'),
]
