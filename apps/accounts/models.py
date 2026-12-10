from django.conf import settings
from django.db import models
from django.core.validators import MaxValueValidator, MinValueValidator


class Unit(models.Model):
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=200)
    parent = models.ForeignKey('self', null=True, blank=True, on_delete=models.PROTECT, related_name='children')
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['code']

    def __str__(self):
        return f'{self.code} - {self.name}'


class UserProfile(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='profile')
    unit = models.ForeignKey(Unit, null=True, blank=True, on_delete=models.PROTECT)
    full_name = models.CharField(max_length=200)
    is_active = models.BooleanField(default=True)
    employee_code = models.CharField(max_length=30, blank=True)
    position = models.CharField(max_length=150, blank=True)
    phone = models.CharField(max_length=20, blank=True)

    def __str__(self):
        return self.full_name


class SystemConfiguration(models.Model):
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    system_name = models.CharField(max_length=120, default='Hệ thống quản lý phương tiện ô tô')
    organization_name = models.CharField(max_length=160, default='Công an tỉnh')
    support_email = models.EmailField(blank=True)
    maintenance_alert_days = models.PositiveSmallIntegerField(
        default=30,
        validators=[MinValueValidator(1), MaxValueValidator(365)],
    )
    inspection_alert_days = models.PositiveSmallIntegerField(
        default=30,
        validators=[MinValueValidator(1), MaxValueValidator(365)],
    )
    fuel_deviation_percent = models.PositiveSmallIntegerField(
        default=10,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
    )
    dispatch_approval_levels = models.PositiveSmallIntegerField(
        default=1,
        validators=[MinValueValidator(1), MaxValueValidator(3)],
        help_text='Số cấp duyệt điều động (1-3).',
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='+',
    )
    updated_at = models.DateTimeField(auto_now=True)

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    def __str__(self):
        return self.system_name


class SystemAuditLog(models.Model):
    class Action(models.TextChoices):
        CREATE = 'CREATE', 'Tạo mới'
        UPDATE = 'UPDATE', 'Cập nhật'
        DELETE = 'DELETE', 'Xóa'

    class Module(models.TextChoices):
        ACCOUNTS = 'accounts', 'Tài khoản và hệ thống'
        VEHICLES = 'vehicles', 'Hồ sơ phương tiện'
        DISPATCH = 'dispatch', 'Phân bổ, điều phối'
        OPERATIONS = 'operations', 'Sử dụng phương tiện'
        MAINTENANCE = 'maintenance', 'Kỹ thuật'
        FINANCE = 'finance', 'Nhiên liệu, chi phí'

    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='system_audit_logs',
    )
    action = models.CharField(max_length=10, choices=Action.choices)
    app_label = models.CharField(max_length=50, choices=Module.choices)
    model_name = models.CharField(max_length=100)
    object_pk = models.CharField(max_length=100)
    object_repr = models.CharField(max_length=300)
    description = models.CharField(max_length=500)
    changes = models.TextField(blank=True, default='')
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-pk']
        indexes = [
            models.Index(fields=['created_at', 'action']),
            models.Index(fields=['app_label', 'model_name']),
            models.Index(fields=['actor', 'created_at']),
        ]

    def __str__(self):
        return f'{self.get_action_display()} - {self.object_repr}'
