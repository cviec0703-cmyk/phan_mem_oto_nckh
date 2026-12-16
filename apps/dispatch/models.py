from django.conf import settings
from django.db import models

from apps.accounts.models import Unit
from apps.vehicles.models import Vehicle


class DispatchOrder(models.Model):
    class Status(models.TextChoices):
        DRAFT = 'DRAFT', 'Nháp'
        PENDING = 'PENDING', 'Chờ duyệt'
        REVISION = 'REVISION', 'Yêu cầu bổ sung'
        REJECTED = 'REJECTED', 'Từ chối'
        APPROVED = 'APPROVED', 'Đã duyệt'
        IN_USE = 'IN_USE', 'Đang thực hiện'
        REVIEW = 'REVIEW', 'Chờ xác nhận bàn giao'
        COMPLETED = 'COMPLETED', 'Hoàn thành'
        CANCELLED = 'CANCELLED', 'Đã hủy'

    code = models.CharField(max_length=20, unique=True)
    unit = models.ForeignKey(Unit, on_delete=models.PROTECT, related_name='dispatch_orders')
    vehicle = models.ForeignKey(Vehicle, null=True, blank=True, on_delete=models.PROTECT, related_name='dispatch_orders')
    requester = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='dispatch_requests')
    purpose = models.CharField(max_length=300)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.DRAFT)
    reason = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['status', 'starts_at'])]

    def __str__(self):
        return self.code


class Driver(models.Model):
    code = models.CharField(max_length=20, unique=True)
    full_name = models.CharField(max_length=200)
    unit = models.ForeignKey(Unit, on_delete=models.PROTECT, related_name='drivers')
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='driver_record',
        help_text='Liên kết tài khoản đăng nhập dùng cho ứng dụng lái xe.',
    )
    license_code = models.CharField(max_length=50, blank=True)
    license_expiry = models.DateField(null=True, blank=True)
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return f'{self.code} - {self.full_name}'


class DispatchApproval(models.Model):
    class Result(models.TextChoices):
        APPROVED = 'APPROVED', 'Đã duyệt'
        REJECTED = 'REJECTED', 'Từ chối'
        REVISION = 'REVISION', 'Yêu cầu bổ sung'

    order = models.ForeignKey(DispatchOrder, on_delete=models.CASCADE, related_name='approvals')
    approver = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    result = models.CharField(max_length=20, choices=Result.choices)
    level = models.PositiveSmallIntegerField(default=1)
    reason = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['level', 'created_at']


class VehicleAssignment(models.Model):
    order = models.OneToOneField(DispatchOrder, on_delete=models.CASCADE, related_name='assignment')
    vehicle = models.ForeignKey(Vehicle, on_delete=models.PROTECT, related_name='assignments')
    assigned_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT)
    assigned_at = models.DateTimeField(auto_now_add=True)


class DriverAssignment(models.Model):
    class Status(models.TextChoices):
        WAITING = 'WAITING', 'Chờ tài xế xác nhận'
        ACCEPTED = 'ACCEPTED', 'Đã nhận từ tài xế'
        DECLINED = 'DECLINED', 'Tài xế từ chối'
        COMPLETED = 'COMPLETED', 'Đã hoàn thành'

    assignment = models.ForeignKey(VehicleAssignment, on_delete=models.CASCADE, related_name='drivers')
    driver = models.ForeignKey(Driver, on_delete=models.PROTECT, related_name='assignments')
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.WAITING)
    responded_at = models.DateTimeField(null=True, blank=True)
    response_note = models.CharField(max_length=500, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['assignment', 'driver'], name='dispatch_driver_assignment_uniq'),
        ]


class DispatchHistory(models.Model):
    order = models.ForeignKey(DispatchOrder, on_delete=models.CASCADE, related_name='history')
    action = models.CharField(max_length=200)
    performed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT)
    detail = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-pk']


class InterUnitSupportRequest(models.Model):
    class Direction(models.TextChoices):
        REQUEST = 'REQUEST', 'Xin hỗ trợ'
        OFFER = 'OFFER', 'Chủ động đề nghị hỗ trợ'

    class Priority(models.TextChoices):
        NORMAL = 'NORMAL', 'Bình thường'
        URGENT = 'URGENT', 'Khẩn cấp'
        CRITICAL = 'CRITICAL', 'Rất khẩn cấp'

    class Status(models.TextChoices):
        PENDING = 'PENDING', 'Chờ đơn vị hỗ trợ phản hồi'
        OFFERED = 'OFFERED', 'Chờ đơn vị nhận hỗ trợ xác nhận'
        ACCEPTED = 'ACCEPTED', 'Đã xác nhận nhu cầu, chờ cấp phương tiện'
        DECLINED = 'DECLINED', 'Đơn vị hỗ trợ từ chối'
        ASSIGNED = 'ASSIGNED', 'Đã tiếp nhận và phân công'
        IN_PROGRESS = 'IN_PROGRESS', 'Đang hỗ trợ'
        WAITING_CONFIRMATION = 'WAITING_CONFIRMATION', 'Chờ xác nhận chi phí'
        WAITING_RECEIVER = 'WAITING_RECEIVER', 'Chờ đơn vị yêu cầu xác nhận'
        CONFIRMED = 'CONFIRMED', 'Đã xác nhận chi phí'
        PAID = 'PAID', 'Đã hoàn trả'
        CANCELLED = 'CANCELLED', 'Đã hủy'
        COMPLETED = 'COMPLETED', 'Đã hoàn thành hỗ trợ'

    code = models.CharField(max_length=24, unique=True, blank=True)
    requesting_unit = models.ForeignKey(
        Unit,
        on_delete=models.PROTECT,
        related_name='support_requests_made',
    )
    supporting_unit = models.ForeignKey(
        Unit,
        on_delete=models.PROTECT,
        related_name='support_requests_received',
    )
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='inter_unit_support_requests',
    )
    direction = models.CharField(max_length=10, choices=Direction.choices, default=Direction.REQUEST)
    incident_reference = models.CharField(max_length=100, blank=True)
    priority = models.CharField(max_length=10, choices=Priority.choices, default=Priority.NORMAL)
    requested_vehicle_count = models.PositiveSmallIntegerField(default=1)
    reimbursement_required = models.BooleanField(default=True)
    purpose = models.CharField(max_length=300)
    destination = models.CharField(max_length=200)
    requested_vehicle_type = models.CharField(max_length=100, blank=True)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    reason = models.TextField(blank=True)
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.PENDING)
    response_note = models.TextField(blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='reviewed_support_requests',
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    dispatch_order = models.OneToOneField(
        DispatchOrder,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='inter_unit_support',
    )
    confirmed_fuel_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    confirmed_other_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    confirmed_total = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    provider_confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='provider_confirmed_support_costs',
    )
    provider_confirmed_at = models.DateTimeField(null=True, blank=True)
    receiver_confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='receiver_confirmed_support_costs',
    )
    receiver_confirmed_at = models.DateTimeField(null=True, blank=True)
    paid_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    paid_on = models.DateField(null=True, blank=True)
    payment_reference = models.CharField(max_length=200, blank=True)
    paid_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='recorded_support_repayments',
    )
    paid_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at', '-pk']
        indexes = [models.Index(fields=['status', 'starts_at'])]

    def __str__(self):
        return f'{self.code} - {self.purpose}'

    def save(self, *args, **kwargs):
        if self.pk:
            if not self.code:
                self.code = f'SP-{self.starts_at:%Y}-{self.pk:06d}'
            super().save(*args, **kwargs)
            return
        super().save(*args, **kwargs)
        if not self.code:
            self.code = f'SP-{self.starts_at:%Y}-{self.pk:06d}'
            type(self).objects.filter(pk=self.pk).update(code=self.code)


class InterUnitSupportEvent(models.Model):
    support_request = models.ForeignKey(
        InterUnitSupportRequest,
        on_delete=models.CASCADE,
        related_name='events',
    )
    action = models.CharField(max_length=200)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='inter_unit_support_events',
    )
    note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at', 'pk']


class InterUnitSupportCost(models.Model):
    class Category(models.TextChoices):
        TOLL = 'TOLL', 'Phí cầu đường'
        PARKING = 'PARKING', 'Phí gửi xe'
        REPAIR = 'REPAIR', 'Sửa chữa phát sinh'
        OTHER = 'OTHER', 'Chi phí khác'

    support_request = models.ForeignKey(
        InterUnitSupportRequest,
        on_delete=models.CASCADE,
        related_name='other_costs',
    )
    category = models.CharField(max_length=20, choices=Category.choices)
    occurred_on = models.DateField()
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    description = models.CharField(max_length=300)
    document_reference = models.CharField(max_length=200, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='recorded_support_costs',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['occurred_on', 'pk']

    def __str__(self):
        return f'{self.get_category_display()} - {self.amount}'

