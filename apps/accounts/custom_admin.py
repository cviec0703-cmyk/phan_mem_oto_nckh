"""
Custom Admin Site with statistics modules for dashboard.
Cải thiện trang index admin với các card thống kê và shortcuts nhanh.
"""
from django.contrib.admin import AdminSite
from django.utils.translation import gettext_lazy as _
from django.urls import path
from django.shortcuts import render
from django.template.context import RequestContext
from django.http import HttpResponse
from django.db.models import Count, Sum, Q
from django.utils import timezone
from datetime import timedelta


class TransportationAdminSite(AdminSite):
    """
    Custom admin site for transportation management system.
    Hiển thị dashboard thống kê trên trang index thay vì danh sách models thuần túy.
    """
    site_header = _('Hệ thống quản lý phương tiện')
    site_title = _('Dashboard quản lý phương tiện')
    index_title = _('Chào mừng bạn đến với dashboard quản lý')
    # Thêm tùy chỉnh:index-template để hiển thị statistics modules

    def get_urls(self):
        """Thêm URL cho dashboard index tùy chỉnh."""
        urls = super().get_urls()
        custom_urls = [
            path('dashboard/', self.admin_view(self.dashboard_view), name='dashboard'),
        ]
        return custom_urls + urls

    def dashboard_view(self, request):
        """Trang dashboard chính với các module thống kê."""
        # Thống kê các model quan trọng
        from apps.operations.models import VehicleTrip, UsageAlert, UsageAttachment, DriverSuggestion
        from apps.dispatch.models import DispatchOrder, Driver, VehicleAssignment
        from apps.vehicles.models import Vehicle
        from apps.accounts.models import Unit

        # Tổng quan chiffres
        total_trips = VehicleTrip.objects.count()
        trips_in_progress = VehicleTrip.objects.filter(status=VehicleTrip.Status.IN_PROGRESS).count()
        trips_completed = VehicleTrip.objects.filter(status=VehicleTrip.Status.COMPLETED).count()
        trips_overdue = VehicleTrip.objects.filter(status=VehicleTrip.Status.OVERDUE).count()

        total_vehicles = Vehicle.objects.count()
        active_vehicles = Vehicle.objects.filter(status=VehicleTrip.Status.IN_PROGRESS | VehicleTrip.Status.OVERDUE).distinct().count() if False else 0
        # Sử dụng Count thay vì count rỗng
        from django.db.models import Count as dbCount
        active_vehicles = Vehicle.objects.filter(
            trips__status=VehicleTrip.Status.IN_PROGRESS
        ).distinct().count()

        total_drivers = Driver.objects.count()
        active_drivers = Driver.objects.filter(is_active=True).count()

        total_units = Unit.objects.count()
        active_units = Unit.objects.filter(is_active=True).count()

        # Thống kê gần đây
        recent_trips = VehicleTrip.objects.select_related('vehicle', 'driver', 'unit').order_by('-starts_at')[:5]
        recent_alerts = UsageAlert.objects.select_related('vehicle', 'trip').filter(is_resolved=False).order_by('-created_at')[:5]

        # Tính tổng chi phí/passengers nếu có
        from apps.finance.models import VehicleExpense, FuelSettlement
        total_expenses = VehicleExpense.objects.aggregate(total=Sum('amount'))['total'] or 0
        total_fuel_settlements = FuelSettlement.objects.aggregate(total=Sum('deviation_liters'))['total'] or 0

        context = {
            **self.each_context(request),
            'total_trips': total_trips,
            'trips_in_progress': trips_in_progress,
            'trips_completed': trips_completed,
            'trips_overdue': trips_overdue,
            'total_vehicles': total_vehicles,
            'active_vehicles': active_vehicles,
            'total_drivers': total_drivers,
            'active_drivers': active_drivers,
            'total_units': total_units,
            'active_units': active_units,
            'recent_trips': recent_trips,
            'recent_alerts': recent_alerts,
            'total_expenses': total_expenses,
            'total_fuel_deviation': total_fuel_settlements,
            'site_title': self.site_title,
            'site_header': self.site_header,
        }
        return render(request, 'admin/dashboard.html', context)

    def index(self, request, extra_context=None):
        """Override index to add custom context."""
        extra_context = extra_context or {}
        # Thêm tiêu đề và thông tin vào index page
        extra_context['site_header'] = self.site_header
        extra_context['site_title'] = self.site_title
        extra_context['index_title'] = self.index_title
        # Có thể thêm thêm các stats vào đây nếu muốn
        return super().index(request, extra_context)


# Tạo instance admin site tùy chỉnh
transportation_admin_site = TransportationAdminSite(name='transportation_admin')


# Hàm helper để lấy stats nhanh - có thể dùng trong templates
def get_admin_statistics():
    """Lấy statistics cho admin dashboard."""
    from apps.operations.models import VehicleTrip, UsageAlert
    from apps.dispatch.models import Driver
    from apps.vehicles.models import Vehicle
    from apps.accounts.models import Unit

    stats = {
        'total_trips': VehicleTrip.objects.count(),
        'trips_in_progress': VehicleTrip.objects.filter(
            status=VehicleTrip.Status.IN_PROGRESS
        ).count(),
        'trips_completed': VehicleTrip.objects.filter(
            status=VehicleTrip.Status.COMPLETED
        ).count(),
        'trips_overdue': VehicleTrip.objects.filter(
            status=VehicleTrip.Status.OVERDUE
        ).count(),
        'total_vehicles': Vehicle.objects.count(),
        'total_drivers': Driver.objects.count(),
        'total_units': Unit.objects.count(),
    }
    return stats