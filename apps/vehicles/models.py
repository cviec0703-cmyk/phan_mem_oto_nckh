from django.conf import settings
from django.db import models
from django.db.models.functions import Lower

from apps.accounts.models import Unit
from .storage import VehicleDocumentStorage


class Vehicle(models.Model):
    class Status(models.TextChoices):
        READY = 'READY', 'Sẵn sàng'
        ASSIGNED = 'ASSIGNED', 'Đã phân công'
        IN_USE = 'IN_USE', 'Đang thực hiện'
        MAINTENANCE = 'MAINTENANCE', 'Đang bảo dưỡng/sửa chữa'
        PAUSED = 'PAUSED', 'Tạm dừng'
        RETIRED = 'RETIRED', 'Đã thanh lý'

    code = models.CharField(max_length=20, unique=True)
    plate_number = models.CharField(max_length=20)
    vehicle_type = models.CharField(max_length=100)
    brand = models.CharField(max_length=100, blank=True)
    manufacture_year = models.PositiveSmallIntegerField(null=True, blank=True)
    chassis_number = models.CharField(max_length=100, blank=True)
    engine_number = models.CharField(max_length=100, blank=True)
    origin = models.CharField(max_length=200, blank=True)
    insurance_policy_number = models.CharField(max_length=100, blank=True)
    insurance_expiry = models.DateField(null=True, blank=True)
    unit = models.ForeignKey(Unit, on_delete=models.PROTECT, related_name='vehicles')
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.READY)
    current_km = models.PositiveIntegerField(default=0)
    accepted_at = models.DateField(null=True, blank=True)
    note = models.TextField(blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name='+')
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['code']
        indexes = [models.Index(fields=['unit', 'status']), models.Index(fields=['plate_number'])]
        constraints = [
            models.UniqueConstraint(Lower('plate_number'), name='vehicle_plate_ci_uniq'),
        ]

    def __str__(self):
        return f'{self.code} - {self.plate_number}'


class VehicleDocument(models.Model):
    class DocumentType(models.TextChoices):
        REGISTRATION = 'REGISTRATION', 'Đăng ký xe'
        INSPECTION = 'INSPECTION', 'Đăng kiểm'
        INSURANCE = 'INSURANCE', 'Bảo hiểm'
        HANDOVER = 'HANDOVER', 'Biên bản bàn giao'
        OTHER = 'OTHER', 'Khác'

    vehicle = models.ForeignKey(Vehicle, on_delete=models.CASCADE, related_name='documents')
    title = models.CharField(max_length=200)
    document_type = models.CharField(max_length=20, choices=DocumentType.choices, default=DocumentType.OTHER)
    file = models.FileField(storage=VehicleDocumentStorage(), upload_to='%Y/%m/')
    expiry_date = models.DateField(null=True, blank=True)
    note = models.CharField(max_length=300, blank=True)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='vehicle_documents',
    )
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-uploaded_at', '-pk']

    def __str__(self):
        return f'{self.title} - {self.vehicle.plate_number}'


class VehicleHistory(models.Model):
    class Action(models.TextChoices):
        CREATED = 'CREATED', 'Tạo hồ sơ'
        UPDATED = 'UPDATED', 'Cập nhật hồ sơ'
        DOCUMENT_ADDED = 'DOCUMENT_ADDED', 'Thêm tài liệu'
        DOCUMENT_REMOVED = 'DOCUMENT_REMOVED', 'Xóa tài liệu'
        INSPECTION_ADDED = 'INSPECTION_ADDED', 'Ghi nhận đăng kiểm'

    vehicle = models.ForeignKey(Vehicle, on_delete=models.CASCADE, related_name='history')
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='vehicle_history',
    )
    action = models.CharField(max_length=30, choices=Action.choices)
    changes = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-pk']

    def __str__(self):
        return f'{self.get_action_display()} - {self.vehicle.plate_number}'
