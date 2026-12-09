from datetime import date

from django import forms
from django.db.models import Q
from django.utils import timezone

from apps.operations.models import VehicleTrip
from apps.vehicles.models import Vehicle

from .models import FuelAllocation, FuelStandard, VehicleExpense


class FuelStandardForm(forms.ModelForm):
    class Meta:
        model = FuelStandard
        fields = ['vehicle_type', 'liters_per_100km', 'effective_from', 'effective_to', 'basis']
        labels = {
            'vehicle_type': 'Loại phương tiện',
            'liters_per_100km': 'Định mức (lít/100 km)',
            'effective_from': 'Hiệu lực từ ngày',
            'effective_to': 'Hiệu lực đến ngày',
            'basis': 'Căn cứ',
        }
        widgets = {
            'effective_from': forms.DateInput(attrs={'type': 'date'}),
            'effective_to': forms.DateInput(attrs={'type': 'date'}),
            'basis': forms.Textarea(attrs={'rows': 3}),
        }

    def clean_vehicle_type(self):
        return self.cleaned_data['vehicle_type'].strip()

    def clean(self):
        cleaned_data = super().clean()
        vehicle_type = cleaned_data.get('vehicle_type')
        effective_from = cleaned_data.get('effective_from')
        effective_to = cleaned_data.get('effective_to')
        if effective_from and effective_to and effective_to < effective_from:
            self.add_error('effective_to', 'Ngày kết thúc phải bằng hoặc sau ngày bắt đầu.')
        if vehicle_type and effective_from:
            overlap = FuelStandard.objects.filter(
                vehicle_type__iexact=vehicle_type,
                effective_from__lte=effective_to or date.max,
            ).filter(
                Q(effective_to__isnull=True) | Q(effective_to__gte=effective_from),
            )
            if self.instance.pk:
                overlap = overlap.exclude(pk=self.instance.pk)
            if overlap.exists():
                self.add_error('vehicle_type', 'Thời hạn định mức bị trùng với một định mức cùng loại xe.')
        return cleaned_data


class FuelAllocationForm(forms.ModelForm):
    class Meta:
        model = FuelAllocation
        fields = [
            'code', 'vehicle', 'trip', 'issued_at', 'km', 'liters',
            'unit_price', 'document_number',
        ]
        labels = {
            'code': 'Mã cấp phát',
            'vehicle': 'Phương tiện',
            'trip': 'Chuyến công tác (không bắt buộc)',
            'issued_at': 'Ngày cấp phát',
            'km': 'Số km',
            'liters': 'Số lít',
            'unit_price': 'Đơn giá mỗi lít (VNĐ)',
            'document_number': 'Số chứng từ',
        }
        widgets = {
            'issued_at': forms.DateInput(attrs={'type': 'date'}),
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        vehicles = Vehicle.objects.select_related('unit').all()
        trips = VehicleTrip.objects.select_related('vehicle', 'unit').all()
        if user and not _is_finance_manager(user):
            unit_id = getattr(getattr(user, 'profile', None), 'unit_id', None)
            vehicles = vehicles.filter(unit_id=unit_id) if unit_id else vehicles.none()
            trips = trips.filter(unit_id=unit_id) if unit_id else trips.none()
        self.fields['vehicle'].queryset = vehicles
        self.fields['trip'].queryset = trips
        self.fields['trip'].required = False

    def clean_code(self):
        return self.cleaned_data['code'].strip().upper()

    def clean(self):
        cleaned_data = super().clean()
        issued_at = cleaned_data.get('issued_at')
        if issued_at and issued_at > timezone.localdate():
            self.add_error('issued_at', 'Ngày cấp phát không thể ở tương lai.')
        return cleaned_data

    def save(self, commit=True):
        allocation = super().save(commit=False)
        allocation.unit = allocation.vehicle.unit
        if self.user and not allocation.pk:
            allocation.created_by = self.user
        if commit:
            allocation.save()
            self.save_m2m()
        return allocation


class VehicleExpenseForm(forms.ModelForm):
    class Meta:
        model = VehicleExpense
        fields = ['vehicle', 'expense_type', 'occurred_at', 'amount', 'reference']
        labels = {
            'vehicle': 'Phương tiện',
            'expense_type': 'Loại chi phí',
            'occurred_at': 'Ngày phát sinh',
            'amount': 'Số tiền (VNĐ)',
            'reference': 'Chứng từ / tham chiếu',
        }
        widgets = {
            'occurred_at': forms.DateInput(attrs={'type': 'date'}),
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        vehicles = Vehicle.objects.select_related('unit').all()
        if user and not _is_finance_manager(user):
            unit_id = getattr(getattr(user, 'profile', None), 'unit_id', None)
            vehicles = vehicles.filter(unit_id=unit_id) if unit_id else vehicles.none()
        self.fields['vehicle'].queryset = vehicles

    def clean_expense_type(self):
        return self.cleaned_data['expense_type'].strip()

    def clean(self):
        cleaned_data = super().clean()
        occurred_at = cleaned_data.get('occurred_at')
        if occurred_at and occurred_at > timezone.localdate():
            self.add_error('occurred_at', 'Ngày phát sinh không thể ở tương lai.')
        return cleaned_data

    def save(self, commit=True):
        expense = super().save(commit=False)
        if self.user and not expense.pk:
            expense.created_by = self.user
        if commit:
            expense.save()
            self.save_m2m()
        return expense


def _is_finance_manager(user):
    return bool(
        user.is_superuser
        or user.has_perm('auth.change_user')
        or user.has_perm('finance.change_fuelallocation')
    )
