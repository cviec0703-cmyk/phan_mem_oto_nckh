from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.core.validators import MinValueValidator

from apps.accounts.models import Unit
from apps.operations.models import VehicleTrip
from apps.vehicles.models import Vehicle


class FuelStandard(models.Model):
    vehicle_type = models.CharField(max_length=100)
    liters_per_100km = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        validators=[MinValueValidator(0.01)],
    )
    effective_from = models.DateField()
    effective_to = models.DateField(null=True, blank=True)
    basis = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-effective_from', 'vehicle_type']

    def __str__(self):
        return f'{self.vehicle_type}: {self.liters_per_100km} L/100km'


class FuelAllocation(models.Model):
    code = models.CharField(max_length=30, unique=True)
    vehicle = models.ForeignKey(Vehicle, on_delete=models.PROTECT, related_name='fuel_allocations')
    trip = models.ForeignKey(VehicleTrip, null=True, blank=True, on_delete=models.PROTECT, related_name='fuel_allocations')
    unit = models.ForeignKey(Unit, on_delete=models.PROTECT, related_name='fuel_allocations')
    issued_at = models.DateField()
    km = models.PositiveIntegerField(default=0)
    liters = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(0.01)],
    )
    unit_price = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=25000,
        validators=[MinValueValidator(0)],
    )
    document_number = models.CharField(max_length=100, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-issued_at', '-pk']
        indexes = [models.Index(fields=['unit', 'issued_at']), models.Index(fields=['vehicle', 'issued_at'])]

    @property
    def amount(self):
        return self.liters * self.unit_price

    def __str__(self):
        return self.code

    def clean(self):
        errors = {}
        if self.vehicle_id and self.unit_id and self.vehicle.unit_id != self.unit_id:
            errors['unit'] = 'Đơn vị cấp phát phải trùng với đơn vị quản lý phương tiện.'
        if self.vehicle_id and self.trip_id and self.trip.vehicle_id != self.vehicle_id:
            errors['trip'] = 'Chuyến xe phải thuộc đúng phương tiện được cấp phát.'
        if errors:
            raise ValidationError(errors)


class VehicleExpense(models.Model):
    class Status(models.TextChoices):
        RECORDED = 'RECORDED', 'Đã ghi nhận'
        APPROVED = 'APPROVED', 'Đã duyệt'
        REJECTED = 'REJECTED', 'Từ chối'
        SETTLED = 'SETTLED', 'Đã quyết toán'

    vehicle = models.ForeignKey(Vehicle, on_delete=models.PROTECT, related_name='expenses')
    expense_type = models.CharField(max_length=100)
    occurred_at = models.DateField()
    amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(0)],
    )
    reference = models.CharField(max_length=200, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.RECORDED)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='vehicle_expenses_created',
    )
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='vehicle_expenses_reviewed',
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_note = models.TextField(blank=True)
    settled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='vehicle_expenses_settled',
    )
    settled_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-occurred_at', '-pk']


class FuelSettlement(models.Model):
    class Status(models.TextChoices):
        NORMAL = 'NORMAL', 'Trong định mức'
        OVER = 'OVER', 'Vượt định mức'

    allocation = models.OneToOneField(FuelAllocation, on_delete=models.CASCADE, related_name='settlement')
    standard_liters = models.DecimalField(max_digits=10, decimal_places=2)
    actual_liters = models.DecimalField(max_digits=10, decimal_places=2)
    deviation_liters = models.DecimalField(max_digits=10, decimal_places=2)
    status = models.CharField(max_length=20, choices=Status.choices)
    settled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='fuel_settlements',
    )
    settled_at = models.DateField(auto_now=True)

    class Meta:
        ordering = ['-settled_at', '-pk']
