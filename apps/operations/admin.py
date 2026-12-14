from django.contrib import admin

from .models import (
    DriverSuggestion,
    TripLog,
    UsageAlert,
    UsageAttachment,
    VehicleMileage,
    VehicleTrip,
)


class TripLogInline(admin.TabularInline):
    model = TripLog
    extra = 0
    readonly_fields = ('action', 'detail', 'performed_by', 'recorded_at')
    can_delete = False


class VehicleMileageInline(admin.TabularInline):
    model = VehicleMileage
    extra = 0
    readonly_fields = ('km_value', 'is_start', 'recorded_at')
    can_delete = False


@admin.register(VehicleTrip)
class VehicleTripAdmin(admin.ModelAdmin):
    list_display = ('code', 'vehicle', 'driver', 'unit', 'starts_at', 'status', 'distance_km')
    list_filter = ('status', 'unit')
    search_fields = ('code', 'vehicle__plate_number', 'driver__full_name', 'purpose')
    readonly_fields = tuple(field.name for field in VehicleTrip._meta.fields)
    inlines = (TripLogInline, VehicleMileageInline)

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    actions = ['chuyen_xe_chay', 'dang_ky_draft', 'xac_nhat_hoan_thanh', 'xac_nhat_qua_han', 'xac_nhat_tam_dung']

    def chuyen_xe_chay(self, request, queryset):
        """Hành động: Đánh dấu chuyến đang chay."""
        updated = queryset.update(status=VehicleTrip.Status.IN_PROGRESS)
        self.message_user(request, f'{updated} chuyến đã được đánh dấu là ĐANG THỰC HIỆN.')
    chuyen_xe_chay.short_description = 'Đang chay'

    def dang_ky_draft(self, request, queryset):
        """Hành động: Lưu làm draft."""
        self.message_user(request, f'{queryset.count()} chuyến được lưu làm draft.')
    dang_ky_draft.short_description = 'Làm draft'


@admin.register(UsageAlert)
class UsageAlertAdmin(admin.ModelAdmin):
    list_display = ('title', 'severity', 'vehicle', 'trip', 'is_resolved', 'created_at')
    list_filter = ('severity', 'is_resolved')
    search_fields = ('title', 'vehicle__plate_number', 'trip__code')
    readonly_fields = tuple(field.name for field in UsageAlert._meta.fields)

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(UsageAttachment)
class UsageAttachmentAdmin(admin.ModelAdmin):
    list_display = ('title', 'trip', 'uploaded_by', 'created_at')
    search_fields = ('title', 'trip__code')
    readonly_fields = ('trip', 'title', 'file_name', 'uploaded_by', 'created_at')

    @admin.display(description='Tệp')
    def file_name(self, obj):
        return obj.file.name

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(DriverSuggestion)
class DriverSuggestionAdmin(admin.ModelAdmin):
    list_display = ('id', 'driver', 'category', 'title', 'status', 'created_at', 'reviewed_at')
    list_filter = ('status', 'category', 'created_at')
    search_fields = ('driver__code', 'driver__full_name', 'title', 'description')
    readonly_fields = (
        'driver',
        'category',
        'title',
        'description',
        'status',
        'admin_response',
        'reviewed_by',
        'reviewed_at',
        'created_at',
        'updated_at',
    )
    list_select_related = ('driver', 'reviewed_by')

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
