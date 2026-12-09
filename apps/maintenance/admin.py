from django.contrib import admin

from .models import (
    InspectionRecord,
    MaintenanceCost,
    MaintenancePlan,
    MaintenanceRecord,
    RepairRecord,
    RepairRequest,
    SparePart,
    TechnicalAlert,
    TechnicalAssessment,
)


class WorkflowReadOnlyAdmin(admin.ModelAdmin):
    readonly_fields = ()

    def get_readonly_fields(self, request, obj=None):
        return tuple(field.name for field in self.model._meta.fields)

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(MaintenancePlan)
class MaintenancePlanAdmin(WorkflowReadOnlyAdmin):
    list_display = ('vehicle', 'planned_at', 'planned_km', 'status', 'estimated_cost')
    list_filter = ('status', 'planned_at')
    search_fields = ('vehicle__plate_number', 'vehicle__code', 'content')


@admin.register(MaintenanceRecord)
class MaintenanceRecordAdmin(WorkflowReadOnlyAdmin):
    list_display = ('vehicle', 'performed_at', 'km_at_service', 'cost', 'service_unit')
    list_filter = ('performed_at',)
    search_fields = ('vehicle__plate_number', 'content', 'service_unit')


@admin.register(RepairRequest)
class RepairRequestAdmin(WorkflowReadOnlyAdmin):
    list_display = ('vehicle', 'reported_at', 'status', 'requested_by')
    list_filter = ('status', 'reported_at')
    search_fields = ('vehicle__plate_number', 'description')


@admin.register(RepairRecord)
class RepairRecordAdmin(WorkflowReadOnlyAdmin):
    list_display = ('vehicle', 'started_at', 'completed_at', 'cost')
    list_filter = ('started_at', 'completed_at')
    search_fields = ('vehicle__plate_number', 'description')


@admin.register(InspectionRecord)
class InspectionRecordAdmin(WorkflowReadOnlyAdmin):
    list_display = ('vehicle', 'inspected_at', 'expiry_date', 'result')
    list_filter = ('result', 'expiry_date')
    search_fields = ('vehicle__plate_number', 'document_number')


@admin.register(TechnicalAssessment)
class TechnicalAssessmentAdmin(WorkflowReadOnlyAdmin):
    list_display = ('vehicle', 'assessed_at', 'condition', 'is_ready', 'assessed_by')
    list_filter = ('is_ready', 'assessed_at')
    search_fields = ('vehicle__plate_number', 'condition', 'note')


@admin.register(TechnicalAlert)
class TechnicalAlertAdmin(WorkflowReadOnlyAdmin):
    list_display = ('title', 'vehicle', 'severity', 'due_at', 'is_resolved')
    list_filter = ('severity', 'is_resolved')
    search_fields = ('title', 'vehicle__plate_number', 'alert_type')


@admin.register(MaintenanceCost)
class MaintenanceCostAdmin(WorkflowReadOnlyAdmin):
    list_display = ('vehicle', 'category', 'occurred_at', 'amount', 'reference')
    list_filter = ('category', 'occurred_at')
    search_fields = ('vehicle__plate_number', 'reference', 'category')


@admin.register(SparePart)
class SparePartAdmin(admin.ModelAdmin):
    list_display = ('code', 'name', 'unit', 'unit_price')
    search_fields = ('code', 'name')
