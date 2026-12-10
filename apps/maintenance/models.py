from django.conf import settings
from django.db import models
from django.db.models import Q

from apps.accounts.models import Unit
from apps.vehicles.models import Vehicle
from .storage import RepairRequestEvidenceStorage


def inspection_result_is_passed(result):
    normalized = ' '.join((result or '').strip().casefold().split())
    return normalized in {
        'đạt',
        'đạt yêu cầu',
        'đạt tiêu chuẩn',
        'pass',
        'passed',
    }


class MaintenancePlan(models.Model):
    class Status(models.TextChoices):
        PENDING = 'PENDING', 'Chờ thực hiện'
        IN_PROGRESS = 'IN_PROGRESS', 'Đang thực hiện'
        COMPLETED = 'COMPLETED', 'Đã hoàn thành'
        OVERDUE = 'OVERDUE', 'Quá hạn'
        CANCELLED = 'CANCELLED', 'Đã hủy'

    vehicle = models.ForeignKey(Vehicle, on_delete=models.CASCADE, related_name='maintenance_plans')
    planned_at = models.DateField()
    planned_km = models.PositiveIntegerField(null=True, blank=True)
    content = models.TextField()
    service_unit = models.CharField(max_length=200, blank=True)
    estimated_cost = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['planned_at', 'pk']
        indexes = [models.Index(fields=['status', 'planned_at'])]


class MaintenanceRecord(models.Model):
    plan = models.ForeignKey(MaintenancePlan, null=True, blank=True, on_delete=models.SET_NULL, related_name='records')
    vehicle = models.ForeignKey(Vehicle, on_delete=models.CASCADE, related_name='maintenance_records')
    performed_at = models.DateField()
    km_at_service = models.PositiveIntegerField(default=0)
    content = models.TextField()
    service_unit = models.CharField(max_length=200, blank=True)
    cost = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    performed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-performed_at', '-pk']


class RepairRequest(models.Model):
    class Status(models.TextChoices):
        PENDING = 'PENDING', 'Chờ xử lý'
        IN_PROGRESS = 'IN_PROGRESS', 'Đang sửa chữa'
        STARTED = 'STARTED', 'Đang sửa chữa'
        COMPLETED = 'COMPLETED', 'Đã hoàn thành'
        CANCELLED = 'CANCELLED', 'Đã hủy'

    vehicle = models.ForeignKey(Vehicle, on_delete=models.CASCADE, related_name='repair_requests')
    reported_at = models.DateTimeField(auto_now_add=True)
    description = models.TextField()
    evidence = models.FileField(
        storage=RepairRequestEvidenceStorage(),
        upload_to='%Y/%m/',
        blank=True,
    )
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT)
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='assigned_repair_requests',
    )
    received_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    resolution_note = models.TextField(blank=True)

    class Meta:
        ordering = ['-reported_at', '-pk']


class RepairRecord(models.Model):
    request = models.ForeignKey(RepairRequest, null=True, blank=True, on_delete=models.SET_NULL, related_name='records')
    vehicle = models.ForeignKey(Vehicle, on_delete=models.CASCADE, related_name='repair_records')
    started_at = models.DateField()
    completed_at = models.DateField(null=True, blank=True)
    description = models.TextField()
    cost = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    performed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT)

    class Meta:
        ordering = ['-started_at', '-pk']


class InspectionRecord(models.Model):
    vehicle = models.ForeignKey(Vehicle, on_delete=models.CASCADE, related_name='inspection_records')
    inspected_at = models.DateField()
    expiry_date = models.DateField()
    result = models.CharField(max_length=100)
    document_number = models.CharField(max_length=100, blank=True)

    class Meta:
        ordering = ['-inspected_at', '-pk']


class TechnicalAssessment(models.Model):
    vehicle = models.ForeignKey(Vehicle, on_delete=models.CASCADE, related_name='technical_assessments')
    assessed_at = models.DateField(auto_now_add=True)
    condition = models.CharField(max_length=100)
    is_ready = models.BooleanField(default=True)
    note = models.TextField(blank=True)
    assessed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT)

    class Meta:
        ordering = ['-assessed_at', '-pk']


class SparePart(models.Model):
    code = models.CharField(max_length=30, unique=True)
    name = models.CharField(max_length=200)
    unit = models.CharField(max_length=20, default='Cai')
    unit_price = models.DecimalField(max_digits=14, decimal_places=2, default=0)

    class Meta:
        ordering = ['name', 'code']


class MaintenanceCost(models.Model):
    vehicle = models.ForeignKey(Vehicle, on_delete=models.CASCADE, related_name='technical_costs')
    category = models.CharField(max_length=100)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    occurred_at = models.DateField()
    reference = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ['-occurred_at', '-pk']


class TechnicalAlert(models.Model):
    class Severity(models.TextChoices):
        INFO = 'INFO', 'Thông tin'
        WARNING = 'WARNING', 'Cảnh báo'
        HIGH = 'HIGH', 'Cao'
        CRITICAL = 'CRITICAL', 'Nghiêm trọng'
        OVERDUE = 'OVERDUE', 'Quá hạn'

    vehicle = models.ForeignKey(Vehicle, on_delete=models.CASCADE, related_name='technical_alerts')
    alert_type = models.CharField(max_length=100)
    title = models.CharField(max_length=300)
    severity = models.CharField(max_length=20, choices=Severity.choices, default=Severity.INFO)
    due_at = models.DateField(null=True, blank=True)
    is_resolved = models.BooleanField(default=False)
    source_key = models.CharField(max_length=100, blank=True)
    resolution_note = models.TextField(blank=True)
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='resolved_technical_alerts',
    )
    resolved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['is_resolved', '-created_at', '-pk']
        constraints = [
            models.UniqueConstraint(
                fields=['source_key'],
                condition=~Q(source_key=''),
                name='maintenance_alert_source_key_uniq',
            ),
        ]
