from django.conf import settings
from django.db import models

from apps.accounts.models import Unit
from apps.dispatch.models import DispatchOrder, Driver
from apps.vehicles.models import Vehicle
from .storage import UsageAttachmentStorage


class VehicleTrip(models.Model):
    class Status(models.TextChoices):
        COMPLETED = 'COMPLETED', 'Hoàn thành'
        IN_PROGRESS = 'IN_PROGRESS', 'Đang thực hiện'
        OVERDUE = 'OVERDUE', 'Quá hạn'
        CANCELLED = 'CANCELLED', 'Đã hủy'

    class ReturnStatus(models.TextChoices):
        READY = 'READY', 'Sẵn sàng'
        MAINTENANCE = 'MAINTENANCE', 'Cần bảo dưỡng/sửa chữa'
        PAUSED = 'PAUSED', 'Tạm dừng'

    code = models.CharField(max_length=20, unique=True)
    dispatch_order = models.OneToOneField(
        DispatchOrder,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='trip',
    )
    vehicle = models.ForeignKey(Vehicle, on_delete=models.PROTECT, related_name='trips')
    driver = models.ForeignKey(Driver, null=True, blank=True, on_delete=models.PROTECT, related_name='trips')
    unit = models.ForeignKey(Unit, on_delete=models.PROTECT, related_name='trips')
    purpose = models.CharField(max_length=300)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    distance_km = models.PositiveIntegerField(default=0)
    km_before = models.PositiveIntegerField(null=True, blank=True)
    km_after = models.PositiveIntegerField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.IN_PROGRESS)
    route_note = models.TextField(blank=True)
    return_condition = models.TextField(blank=True)
    return_status = models.CharField(
        max_length=20,
        choices=ReturnStatus.choices,
        default=ReturnStatus.READY,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-starts_at']
        indexes = [models.Index(fields=['status', 'starts_at']), models.Index(fields=['vehicle', 'starts_at'])]

    def __str__(self):
        return self.code


class TripLog(models.Model):
    trip = models.ForeignKey(VehicleTrip, on_delete=models.CASCADE, related_name='logs')
    action = models.CharField(max_length=200)
    detail = models.TextField(blank=True)
    performed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT)
    recorded_at = models.DateTimeField(auto_now_add=True)


class VehicleMileage(models.Model):
    trip = models.ForeignKey(VehicleTrip, on_delete=models.CASCADE, related_name='mileage_records')
    km_value = models.PositiveIntegerField()
    is_start = models.BooleanField(default=False)
    recorded_at = models.DateTimeField(auto_now_add=True)


class UsageAttachment(models.Model):
    class ReviewStatus(models.TextChoices):
        PENDING = 'PENDING', 'Chờ duyệt'
        APPROVED = 'APPROVED', 'Đã duyệt'
        REJECTED = 'REJECTED', 'Từ chối'

    trip = models.ForeignKey(VehicleTrip, on_delete=models.CASCADE, related_name='attachments')
    title = models.CharField(max_length=200)
    file = models.FileField(storage=UsageAttachmentStorage(), upload_to='%Y/%m/')
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='usage_attachments',
    )
    # Cấp 1: quản lý/điều phối duyệt chứng từ
    review_status = models.CharField(max_length=20, choices=ReviewStatus.choices, default=ReviewStatus.PENDING)
    review_note = models.TextField(blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='reviewed_usage_attachments',
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    # Cấp 2: tài chính xác nhận/quyết toán
    finance_review_status = models.CharField(max_length=20, choices=ReviewStatus.choices, default=ReviewStatus.PENDING)
    finance_review_note = models.TextField(blank=True)
    finance_reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='finance_reviewed_usage_attachments',
    )
    finance_reviewed_at = models.DateTimeField(null=True, blank=True)
    fuel_allocation = models.ForeignKey(
        'finance.FuelAllocation',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='evidence_attachments',
    )
    created_at = models.DateTimeField(auto_now_add=True)


class UsageAlert(models.Model):
    trip = models.ForeignKey(VehicleTrip, null=True, blank=True, on_delete=models.SET_NULL, related_name='alerts')
    vehicle = models.ForeignKey(Vehicle, null=True, blank=True, on_delete=models.SET_NULL, related_name='usage_alerts')
    title = models.CharField(max_length=300)
    severity = models.CharField(max_length=20, default='INFO')
    is_resolved = models.BooleanField(default=False)
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='resolved_usage_alerts',
    )
    resolved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                condition=models.Q(is_resolved=False, trip__isnull=False),
                fields=('trip', 'title'),
                name='usage_open_trip_alert_uniq',
            )
        ]


class VehicleConditionPhoto(models.Model):
    trip = models.ForeignKey(
        VehicleTrip,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name='condition_photos',
    )
    image = models.ImageField(storage=UsageAttachmentStorage(), upload_to='vehicle_conditions/%Y/%m/')
    note = models.CharField(max_length=300, blank=True)
    taken_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-taken_at']
        verbose_name = 'Ảnh tình trạng xe nhận'
        verbose_name_plural = 'Ảnh tình trạng xe nhận'

    def __str__(self):
        return f'Ảnh tình trạng xe - {self.trip.code if self.trip else "chưa có chuyến"}'


class DriverSuggestion(models.Model):
    class Category(models.TextChoices):
        DISPATCH = 'DISPATCH', 'Lịch điều động'
        VEHICLE = 'VEHICLE', 'Phương tiện'
        MAINTENANCE = 'MAINTENANCE', 'Bảo dưỡng, sửa chữa'
        OTHER = 'OTHER', 'Khác'

    class Status(models.TextChoices):
        PENDING = 'PENDING', 'Chờ xem xét'
        IN_REVIEW = 'IN_REVIEW', 'Đang xử lý'
        RESOLVED = 'RESOLVED', 'Đã duyệt'
        DECLINED = 'DECLINED', 'Không duyệt'

    driver = models.ForeignKey(Driver, on_delete=models.PROTECT, related_name='suggestions')
    dispatch_order = models.ForeignKey(
        DispatchOrder,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='driver_suggestions',
    )
    category = models.CharField(max_length=20, choices=Category.choices, default=Category.OTHER)
    title = models.CharField(max_length=160)
    description = models.TextField(max_length=1500)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    admin_response = models.TextField(blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='reviewed_driver_suggestions',
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at', '-pk']
        verbose_name = 'đề xuất của lái xe'
        verbose_name_plural = 'đề xuất của lái xe'

    def __str__(self):
        return f'{self.driver.code}: {self.title}'


class DriverGpsPosition(models.Model):
    driver = models.OneToOneField(
        Driver,
        on_delete=models.CASCADE,
        related_name='gps_position',
    )
    vehicle = models.ForeignKey(
        Vehicle,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='driver_gps_positions',
    )
    trip = models.ForeignKey(
        VehicleTrip,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='driver_gps_positions',
    )
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    accuracy_m = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    session_id = models.UUIDField(null=True, blank=True)
    is_sharing = models.BooleanField(default=False)
    recorded_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=['is_sharing', 'recorded_at'])]
        verbose_name = 'vị trí GPS mới nhất của tài xế'
        verbose_name_plural = 'vị trí GPS mới nhất của tài xế'

    def __str__(self):
        return f'{self.driver.code} - vị trí GPS'



class DriverNotification(models.Model):
    class Level(models.TextChoices):
        INFO = 'INFO', 'Thông tin'
        SUCCESS = 'SUCCESS', 'Thành công'
        WARNING = 'WARNING', 'Cảnh báo'

    driver = models.ForeignKey(Driver, on_delete=models.CASCADE, related_name='notifications')
    dispatch_order = models.ForeignKey(
        DispatchOrder,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name='driver_notifications',
    )
    title = models.CharField(max_length=200)
    message = models.TextField(blank=True)
    level = models.CharField(max_length=20, choices=Level.choices, default=Level.INFO)
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-pk']
        indexes = [models.Index(fields=['driver', 'is_read', '-created_at'])]

    def __str__(self):
        return f'{self.driver.code}: {self.title}'

