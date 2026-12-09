from django.contrib import admin

from .models import FuelAllocation, FuelSettlement, FuelStandard, VehicleExpense


@admin.register(FuelStandard)
class FuelStandardAdmin(admin.ModelAdmin):
    list_display = ('vehicle_type', 'liters_per_100km', 'effective_from', 'effective_to')
    list_filter = ('vehicle_type',)


@admin.register(FuelAllocation)
class FuelAllocationAdmin(admin.ModelAdmin):
    list_display = ('code', 'vehicle', 'trip', 'unit', 'issued_at', 'km', 'liters')
    list_filter = ('unit', 'issued_at')


@admin.register(FuelSettlement)
class FuelSettlementAdmin(admin.ModelAdmin):
    list_display = ('allocation', 'standard_liters', 'actual_liters', 'deviation_liters', 'status', 'settled_at', 'settled_by')
    list_filter = ('status', 'settled_at')
    readonly_fields = ('allocation', 'standard_liters', 'actual_liters', 'deviation_liters', 'status', 'settled_at', 'settled_by')


@admin.register(VehicleExpense)
class VehicleExpenseAdmin(admin.ModelAdmin):
    list_display = ('occurred_at', 'vehicle', 'expense_type', 'amount', 'status', 'created_by', 'reviewed_by')
    list_filter = ('status', 'occurred_at', 'expense_type')
    search_fields = ('vehicle__plate_number', 'vehicle__code', 'expense_type', 'reference')
