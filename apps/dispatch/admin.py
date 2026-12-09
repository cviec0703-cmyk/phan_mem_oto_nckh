from django.contrib import admin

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


@admin.register(DispatchOrder)
class DispatchOrderAdmin(admin.ModelAdmin):
    list_display = ('code', 'unit', 'vehicle', 'requester', 'status', 'starts_at', 'ends_at')
    list_filter = ('status', 'unit')
    search_fields = ('code', 'purpose')
    readonly_fields = (
        'code',
        'unit',
        'vehicle',
        'requester',
        'purpose',
        'starts_at',
        'ends_at',
        'status',
        'reason',
        'created_at',
        'updated_at',
    )

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Driver)
class DriverAdmin(admin.ModelAdmin):
    list_display = ('code', 'full_name', 'unit', 'user', 'license_code', 'license_expiry', 'is_active')
    list_filter = ('unit', 'is_active')
    search_fields = ('code', 'full_name', 'license_code')
    autocomplete_fields = ('user',)


class ReadOnlyDispatchAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return request.user.has_perm(f'{self.opts.app_label}.view_{self.opts.model_name}')

    def has_delete_permission(self, request, obj=None):
        return False

    def get_readonly_fields(self, request, obj=None):
        return tuple(field.name for field in self.model._meta.fields)


admin.site.register(DispatchApproval, ReadOnlyDispatchAdmin)
admin.site.register(DispatchHistory, ReadOnlyDispatchAdmin)
admin.site.register(VehicleAssignment, ReadOnlyDispatchAdmin)
admin.site.register(DriverAssignment, ReadOnlyDispatchAdmin)
admin.site.register(InterUnitSupportRequest, ReadOnlyDispatchAdmin)
admin.site.register(InterUnitSupportCost, ReadOnlyDispatchAdmin)
