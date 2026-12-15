from .models import (
    DispatchApproval,
    DispatchHistory,
    DispatchOrder,
    Driver,
    DriverAssignment,
    InterUnitSupportCost,
    InterUnitSupportRequest,
    VehicleAssignment,
)

from django.contrib import admin
from django.urls import reverse
from django.utils.html import format_html
from django.db.models import Count, Sum, Q
from django.utils import timezone
from datetime import timedelta


class ReadOnlyDispatchAdmin(admin.ModelAdmin):
    """Admin read-only cho models chỉ xem."""
    def has_add_permission(self, request):
        return False
    def has_change_permission(self, request, obj=None):
        return request.user.has_perm(f'{self.opts.app_label}.view_{self.opts.model_name}')
    def has_delete_permission(self, request, obj=None):
        return False
    def get_readonly_fields(self, request, obj=None):
        return tuple(field.name for field in self.model._meta.fields)


# Register read-only models
admin.site.register(DispatchApproval, ReadOnlyDispatchAdmin)
admin.site.register(DispatchHistory, ReadOnlyDispatchAdmin)
admin.site.register(VehicleAssignment, ReadOnlyDispatchAdmin)
admin.site.register(DriverAssignment, ReadOnlyDispatchAdmin)
admin.site.register(InterUnitSupportRequest, ReadOnlyDispatchAdmin)
admin.site.register(InterUnitSupportCost, ReadOnlyDispatchAdmin)


@admin.register(Driver)
class DriverAdmin(admin.ModelAdmin):
    list_display = ('code', 'full_name', 'unit', 'license_code', 'license_expiry', 'is_active')
    list_filter = ('unit', 'is_active')
    search_fields = ('code', 'full_name', 'license_code')


# ============ DispatchOrder Admin ============
@admin.register(DispatchOrder)
class DispatchOrderAdmin(admin.ModelAdmin):
    """Admin cho đơn phân công."""
    list_display = ('code', 'unit', 'vehicle', 'requester', 'status', 'starts_at', 'ends_at')
    list_filter = ('status', 'unit', 'starts_at')
    raw_id_fields = ('unit', 'vehicle', 'requester')
    search_fields = ('code', 'purpose', 'vehicle__plate_number', 'requester__full_name')
    date_hierarchy = 'starts_at'
    readonly_fields = ('code',)

    actions = ['chuyen_status_moi']

    def chuyen_status_moi(self, request, queryset):
        queryset.update(status=DispatchOrder.Status.IN_USE)
    chuyen_status_moi.short_description = 'Chuyển sang trạng thái IN_USE'
