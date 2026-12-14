from django.contrib import admin
from django.urls import reverse
from django.utils.html import format_html
from django.db.models import Count, Sum, Q
from django.utils import timezone
from datetime import timedelta

from .models import FuelAllocation, FuelSettlement, VehicleExpense


# ============ FuelAllocation Admin ============
@admin.register(FuelAllocation)
class FuelAllocationAdmin(admin.ModelAdmin):
    list_display = (
        'code',
        'vehicle',
        'trip',
        'unit',
        'issued_at',
        'km',
        'liters',
        'unit_price',
        'document_number',
        'created_at',
    )
    list_filter = ('issued_at', 'unit')
    raw_id_fields = ('vehicle', 'trip', 'unit')
    prepopulated_fields = {'code': ('code',)}
    search_fields = ('code', 'vehicle__plate_number', 'trip__code', 'document_number')
    date_hierarchy = 'issued_at'
    autocomplete_fields = ('vehicle', 'trip', 'unit')

    # Custom actions
    actions = ['xac_nhat_nhan', 'xac_nhat_tra', 'xuat_bao_cao']

    def xuat_bao_cao(self, request, queryset):
        """Hành động: Xuất báo cáo cho phiếu FuelAllocation."""
        self.message_user(request, f'Báo cáo cho {queryset.count()} phiếu FuelAllocation đã được tạo.')
    xuat_bao_cao.short_description = 'Xuất báo cáo'

    def xac_nhat_nhan(self, request, queryset):
        updated = queryset.update(status='NHAN')
        self.message_user(request, f'{updated} phiếu đã được đánh dấu là ĐÃ NHẬN.')
    xac_nhat_nhan.short_description = 'Đã nhận'

    def xac_nhat_tra(self, request, queryset):
        updated = queryset.update(status='TRA')
        self.message_user(request, f'{updated} phiếu đã được đánh dấu là ĐÃ TRẢ.')
    xac_nhat_tra.short_description = 'Đã trả'

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('vehicle', 'unit')


# ============ FuelSettlement Admin ============
@admin.register(FuelSettlement)
class FuelSettlementAdmin(admin.ModelAdmin):
    list_display = (
        'allocation',
        'standard_liters',
        'actual_liters',
        'deviation_liters',
        'status',
        'settled_at',
    )
    list_filter = ('status', 'settled_at', 'allocation__vehicle__vehicle_type')
    raw_id_fields = ('allocation',)
    search_fields = ('allocation__code', 'allocation__vehicle__plate_number')
    date_hierarchy = 'settled_at'
    autocomplete_fields = ('allocation',)

    # Custom actions
    actions = ['xac_nhat_da_xu_ly', 'xac_nhat_chua_xu_ly']

    def xac_nhat_da_xu_ly(self, request, queryset):
        updated = queryset.update(status='DA_XU_LY')
        self.message_user(request, f'{updated} bản ghi đã được đánh dấu là ĐÃ XỬ LÝ.')
    xac_nhat_da_xu_ly.short_description = 'Đã xử lý'

    def xac_nhat_chua_xu_ly(self, request, queryset):
        updated = queryset.update(status='CHUA_XU_LY')
        self.message_user(request, f'{updated} bản ghi đã được đánh dấu là CHƯA XỬ LÝ.')
    xac_nhat_chua_xu_ly.short_description = 'Chưa xử lý'

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('allocation__vehicle')


# ============ VehicleExpense Admin ============
@admin.register(VehicleExpense)
class VehicleExpenseAdmin(admin.ModelAdmin):
    list_display = (
        'occurred_at',
        'vehicle',
        'expense_type',
        'amount',
        'status',
        'created_by',
        'reviewed_by',
    )
    list_filter = ('status', 'occurred_at', 'expense_type', 'vehicle__vehicle_type')
    raw_id_fields = ('vehicle', 'created_by', 'reviewed_by', 'settled_by')
    search_fields = ('vehicle__plate_number', 'expense_type', 'reference')
    date_hierarchy = 'occurred_at'
    autocomplete_fields = ('vehicle',)

    # Custom actions
    actions = ['xac_nhat_duyet', 'xac_nhat_tu_choi']

    def xac_nhat_duyet(self, request, queryset):
        updated = queryset.update(status='DUYET')
        self.message_user(request, f'{updated} chi phí đã được duyệt.')
    xac_nhat_duyet.short_description = 'Duyệt'

    def xac_nhat_tu_choi(self, request, queryset):
        updated = queryset.update(status='TU_CHOI')
        self.message_user(request, f'{updated} chi phí đã được từ chối.')
    xac_nhat_tu_choi.short_description = 'Từ chối'

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('vehicle')