from pathlib import Path

from django import forms
from django.db.models.functions import Lower

from apps.accounts.models import Unit
from apps.maintenance.models import InspectionRecord

from .models import Vehicle, VehicleDocument


class VehicleForm(forms.ModelForm):
    class Meta:
        model = Vehicle
        fields = (
            'code',
            'plate_number',
            'vehicle_type',
            'brand',
            'manufacture_year',
            'chassis_number',
            'engine_number',
            'origin',
            'accepted_at',
            'insurance_policy_number',
            'insurance_expiry',
            'unit',
            'status',
            'current_km',
            'note',
        )
        widgets = {
            'accepted_at': forms.DateInput(attrs={'type': 'date'}),
            'insurance_expiry': forms.DateInput(attrs={'type': 'date'}),
            'note': forms.Textarea(attrs={'rows': 3}),
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        if user and not _is_administrator(user):
            profile = getattr(user, 'profile', None)
            unit = getattr(profile, 'unit', None)
            self.fields['unit'].queryset = Unit.objects.filter(pk=unit.pk) if unit else Unit.objects.none()
            if unit:
                self.initial['unit'] = unit.pk
        else:
            self.fields['unit'].queryset = Unit.objects.filter(is_active=True)
            if self.instance and self.instance.pk:
                self.fields['unit'].queryset |= Unit.objects.filter(pk=self.instance.unit_id)

        for field in self.fields.values():
            field.widget.attrs.setdefault('class', 'form-control')

    def clean_plate_number(self):
        plate = self.cleaned_data['plate_number'].strip().upper()
        duplicate = Vehicle.objects.annotate(normalized_plate=Lower('plate_number')).filter(
            normalized_plate=plate.lower()
        )
        if self.instance.pk:
            duplicate = duplicate.exclude(pk=self.instance.pk)
        if duplicate.exists():
            raise forms.ValidationError('Biển số này đã được sử dụng cho phương tiện khác.')
        return plate

    def clean_manufacture_year(self):
        year = self.cleaned_data.get('manufacture_year')
        if year and year > 2100:
            raise forms.ValidationError('Năm sản xuất không hợp lệ.')
        return year

    def clean(self):
        cleaned_data = super().clean()
        if self.instance.pk and not _is_administrator(getattr(self, 'user', None)):
            profile = getattr(getattr(self, 'user', None), 'profile', None)
            if profile and profile.unit_id != self.instance.unit_id:
                raise forms.ValidationError('Bạn không có quyền cập nhật hồ sơ ngoài đơn vị của mình.')
        return cleaned_data


def _is_administrator(user):
    return bool(
        user
        and user.is_authenticated
        and (user.is_superuser or user.has_perm('auth.change_user'))
    )


class VehicleDocumentForm(forms.ModelForm):
    MAX_FILE_SIZE = 10 * 1024 * 1024
    ALLOWED_EXTENSIONS = {'.pdf', '.jpg', '.jpeg', '.png', '.doc', '.docx', '.xls', '.xlsx'}

    class Meta:
        model = VehicleDocument
        fields = ('title', 'document_type', 'file', 'expiry_date', 'note')
        widgets = {'expiry_date': forms.DateInput(attrs={'type': 'date'})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault('class', 'form-control')

    def clean_file(self):
        uploaded_file = self.cleaned_data['file']
        extension = Path(uploaded_file.name).suffix.lower()
        if extension not in self.ALLOWED_EXTENSIONS:
            raise forms.ValidationError('Chỉ chấp nhận PDF, ảnh, Word hoặc Excel.')
        if uploaded_file.size > self.MAX_FILE_SIZE:
            raise forms.ValidationError('Tệp tải lên không được vượt quá 10 MB.')
        return uploaded_file


class InspectionRecordForm(forms.ModelForm):
    class Meta:
        model = InspectionRecord
        fields = ('inspected_at', 'expiry_date', 'result', 'document_number')
        widgets = {
            'inspected_at': forms.DateInput(attrs={'type': 'date'}),
            'expiry_date': forms.DateInput(attrs={'type': 'date'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault('class', 'form-control')

    def clean(self):
        cleaned_data = super().clean()
        inspected_at = cleaned_data.get('inspected_at')
        expiry_date = cleaned_data.get('expiry_date')
        if inspected_at and expiry_date and expiry_date < inspected_at:
            self.add_error('expiry_date', 'Hạn kiểm định không thể trước ngày kiểm định.')
        return cleaned_data
