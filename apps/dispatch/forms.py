import re
from django import forms
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import Unit
from apps.vehicles.models import Vehicle

from .models import (
    DispatchApproval,
    DispatchOrder,
    Driver,
    InterUnitSupportCost,
    InterUnitSupportRequest,
)


def _is_dispatch_manager(user):
    return bool(
        user
        and user.is_authenticated
        and (
            user.is_superuser
            or user.has_perm('auth.change_user')
            or user.has_perm('dispatch.change_dispatchorder')
        )
    )


def _profile_unit(user):
    profile = getattr(user, 'profile', None)
    return getattr(profile, 'unit', None)


class DriverMultipleChoiceField(forms.ModelMultipleChoiceField):
    def label_from_instance(self, obj):
        if not obj.license_code:
            return f'{obj} — thiếu mã GPLX'
        if not obj.license_expiry:
            return f'{obj} — thiếu hạn GPLX'
        if obj.license_expiry < timezone.localdate():
            return f'{obj} — GPLX đã hết hạn'
        return f'{obj} — GPLX hết hạn ngày {obj.license_expiry:%d/%m/%Y}'


class DispatchRequestForm(forms.ModelForm):
    drivers = DriverMultipleChoiceField(
        queryset=Driver.objects.none(),
        required=False,
        widget=forms.CheckboxSelectMultiple,
        label='Lái xe',
        help_text=(
            'Hồ sơ thiếu mã hoặc hạn GPLX vẫn hiển thị để bạn nhận biết, '
            'nhưng cần cập nhật đủ thông tin trước khi phân công. Hạn GPLX phải bằng hoặc sau ngày kết thúc nhiệm vụ.'
        ),
    )
    # Mã điều động được tự sinh nếu người dùng không nhập; bắt buộc đúng định dạng LD-YYYY-NNNN.
    code = forms.CharField(max_length=20, required=False, label='Mã điều động')

    class Meta:
        model = DispatchOrder
        fields = ('code', 'unit', 'purpose', 'starts_at', 'ends_at', 'reason', 'vehicle')
        widgets = {
            'starts_at': forms.DateTimeInput(attrs={'type': 'datetime-local'}, format='%Y-%m-%dT%H:%M'),
            'ends_at': forms.DateTimeInput(attrs={'type': 'datetime-local'}, format='%Y-%m-%dT%H:%M'),
            'reason': forms.Textarea(attrs={'rows': 3}),
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.fields['code'].label = 'Mã điều động'
        self.fields['unit'].label = 'Đơn vị'
        self.fields['purpose'].label = 'Mục đích sử dụng'
        self.fields['starts_at'].label = 'Thời gian bắt đầu'
        self.fields['ends_at'].label = 'Thời gian kết thúc'
        self.fields['reason'].label = 'Nội dung chi tiết'
        self.fields['vehicle'].label = 'Phương tiện'
        self.fields['drivers'].label = 'Lái xe'
        manager = _is_dispatch_manager(user)
        own_unit = _profile_unit(user)
        if manager:
            self.fields['unit'].queryset = Unit.objects.filter(is_active=True)
            vehicles = Vehicle.objects.filter(status__in=[Vehicle.Status.READY, Vehicle.Status.ASSIGNED])
            drivers = Driver.objects.filter(is_active=True)
        else:
            self.fields['unit'].queryset = Unit.objects.filter(pk=own_unit.pk) if own_unit else Unit.objects.none()
            if own_unit:
                self.initial.setdefault('unit', own_unit.pk)
                vehicles = Vehicle.objects.filter(
                    unit=own_unit,
                    status__in=[Vehicle.Status.READY, Vehicle.Status.ASSIGNED],
                )
                drivers = Driver.objects.filter(unit=own_unit, is_active=True)
            else:
                vehicles = Vehicle.objects.none()
                drivers = Driver.objects.none()

        selected_unit_id = None
        if self.is_bound:
            selected_unit_id = self.data.get(self.add_prefix('unit'))
        elif self.instance.pk:
            selected_unit_id = self.instance.unit_id
        if selected_unit_id and manager:
            vehicles = vehicles.filter(unit_id=selected_unit_id)
            drivers = drivers.filter(unit_id=selected_unit_id)

        if self.instance.pk and self.instance.vehicle_id:
            vehicles = (vehicles | Vehicle.objects.filter(pk=self.instance.vehicle_id)).distinct()
        self.fields['vehicle'].queryset = vehicles.select_related('unit')
        self.fields['drivers'].queryset = drivers.filter(is_active=True).order_by('full_name')
        if self.instance.pk:
            self.initial['drivers'] = self.instance.assignment.drivers.values_list('driver_id', flat=True) if hasattr(self.instance, 'assignment') else []

        for field in self.fields.values():
            field.widget.attrs.setdefault('class', 'form-control')
        for field_name in ('starts_at', 'ends_at'):
            self.fields[field_name].input_formats = [
                '%Y-%m-%dT%H:%M',
                '%Y-%m-%dT%H:%M:%S',
                '%Y-%m-%d %H:%M',
            ]

    def clean_code(self):
        code = (self.cleaned_data.get('code') or '').strip().upper()
        if not code:
            # Tự sinh mã theo quy tắc LD-YYYY-NNNN (trong transaction để tránh trùng).
            year = timezone.localdate().year
            prefix = f'LD-{year}-'
            with transaction.atomic():
                last = (
                    DispatchOrder.objects.filter(code__startswith=prefix)
                    .order_by('-code')
                    .values_list('code', flat=True)
                    .first()
                )
                if last:
                    try:
                        seq = int(last.split('-')[-1]) + 1
                    except (ValueError, IndexError):
                        seq = 1
                else:
                    seq = 1
                code = f'{prefix}{seq:04d}'
        else:
            if not re.fullmatch(r'LD-\d{4}-\d{4}', code):
                raise forms.ValidationError(
                    'Mã điều động phải đúng định dạng LD-YYYY-NNNN (ví dụ: LD-2026-0001).'
                )
            if DispatchOrder.objects.filter(code=code).exclude(
                pk=self.instance.pk if self.instance.pk else None
            ).exists():
                raise forms.ValidationError(f'Mã điều động {code} đã được sử dụng.')
        return code

    def clean(self):
        cleaned_data = super().clean()
        starts_at = cleaned_data.get('starts_at')
        ends_at = cleaned_data.get('ends_at')
        vehicle = cleaned_data.get('vehicle')
        drivers = cleaned_data.get('drivers')
        if starts_at and ends_at:
            if ends_at <= starts_at:
                self.add_error('ends_at', 'Thời gian kết thúc phải sau thời gian bắt đầu.')
            if starts_at < timezone.now():
                self.add_error('starts_at', 'Thời gian bắt đầu không thể ở quá khứ.')
            if drivers:
                for driver in drivers:
                    if not driver.license_code:
                        self.add_error('drivers', f'Lái xe {driver.full_name} chưa có mã GPLX.')
                    elif not driver.license_expiry:
                        self.add_error('drivers', f'Lái xe {driver.full_name} chưa có hạn GPLX.')
                    elif driver.license_expiry < ends_at.date():
                        self.add_error(
                            'drivers',
                            f'GPLX của {driver.full_name} hết hạn ngày '
                            f'{driver.license_expiry:%d/%m/%Y}, trước ngày kết thúc nhiệm vụ '
                            f'{ends_at:%d/%m/%Y}. Hãy cập nhật hạn GPLX hoặc điều chỉnh '
                            'thời gian kết thúc nhiệm vụ.',
                        )
        if drivers and not vehicle:
            self.add_error('vehicle', 'Cần chọn phương tiện trước khi phân công lái xe.')
        return cleaned_data


class DispatchApprovalForm(forms.Form):
    result = forms.ChoiceField(choices=DispatchApproval.Result.choices, label='Kết quả')
    reason = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={'rows': 3}),
        label='Ý kiến phê duyệt',
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault('class', 'form-control')

    def clean(self):
        cleaned_data = super().clean()
        result = cleaned_data.get('result')
        reason = cleaned_data.get('reason', '').strip()
        if result in {DispatchApproval.Result.REJECTED, DispatchApproval.Result.REVISION} and not reason:
            self.add_error('reason', 'Cần ghi rõ lý do từ chối hoặc yêu cầu bổ sung.')
        cleaned_data['reason'] = reason
        return cleaned_data


class DriverSuggestionReviewForm(forms.Form):
    decision = forms.ChoiceField(
        choices=(
            ('', 'Chọn quyết định'),
            ('approve', 'Duyệt'),
            ('decline', 'Không duyệt'),
        ),
        label='Quyết định',
    )
    response = forms.CharField(
        required=False,
        max_length=1500,
        widget=forms.Textarea(attrs={'rows': 2}),
        label='Phản hồi cho lái xe',
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault('class', 'form-control')

    def clean_response(self):
        return self.cleaned_data['response'].strip()

    def clean(self):
        cleaned_data = super().clean()
        if cleaned_data.get('decision') == 'decline' and not cleaned_data.get('response'):
            self.add_error('response', 'Cần nêu lý do khi không duyệt đề xuất.')
        return cleaned_data


class DispatchAssignmentForm(forms.Form):
    vehicle = forms.ModelChoiceField(queryset=Vehicle.objects.none(), label='Phương tiện')
    drivers = DriverMultipleChoiceField(
        queryset=Driver.objects.none(),
        label='Lái xe',
        widget=forms.CheckboxSelectMultiple,
        help_text='Hồ sơ phải có GPLX còn hạn đến hết thời gian điều động.',
    )

    def __init__(self, *args, user=None, unit=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['vehicle'].label = 'Phương tiện'
        self.fields['drivers'].label = 'Lái xe'
        vehicles = Vehicle.objects.filter(status__in=[Vehicle.Status.READY, Vehicle.Status.ASSIGNED])
        drivers = Driver.objects.filter(is_active=True)
        if not _is_dispatch_manager(user):
            user_unit = _profile_unit(user)
            vehicles = vehicles.filter(unit=user_unit) if user_unit else vehicles.none()
            drivers = drivers.filter(unit=user_unit) if user_unit else drivers.none()
        elif unit:
            vehicles = vehicles.filter(unit=unit)
            drivers = drivers.filter(unit=unit)
        self.fields['vehicle'].queryset = vehicles.select_related('unit')
        self.fields['drivers'].queryset = drivers.order_by('full_name')
        for field in self.fields.values():
            field.widget.attrs.setdefault('class', 'form-control')


class DispatchFinishForm(forms.Form):
    km_after = forms.IntegerField(min_value=0, label='Số km khi kết thúc')
    return_condition = forms.CharField(
        widget=forms.Textarea(attrs={'rows': 3}),
        label='Tình trạng khi bàn giao',
    )
    return_status = forms.ChoiceField(
        choices=(
            ('READY', 'Sẵn sàng'),
            ('MAINTENANCE', 'Cần bảo dưỡng/sửa chữa'),
            ('PAUSED', 'Tạm dừng'),
        ),
        label='Trạng thái phương tiện sau chuyến',
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault('class', 'form-control')


class DispatchStartForm(forms.Form):
    km_before = forms.IntegerField(min_value=0, label='Số km khi nhận xe')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['km_before'].widget.attrs.update({'class': 'form-control', 'inputmode': 'numeric'})


class InterUnitSupportRequestForm(forms.Form):
    direction = forms.ChoiceField(
        choices=InterUnitSupportRequest.Direction.choices,
        initial=InterUnitSupportRequest.Direction.REQUEST,
        label='Loại đề nghị',
    )
    requesting_unit = forms.ModelChoiceField(
        queryset=Unit.objects.none(),
        label='Đơn vị nhận hỗ trợ',
    )
    supporting_unit = forms.ModelChoiceField(
        queryset=Unit.objects.none(),
        label='Đơn vị cấp phương tiện',
    )
    incident_reference = forms.CharField(
        max_length=100,
        required=False,
        label='Mã vụ việc / kế hoạch',
        help_text='Có thể để trống nếu chưa có mã hồ sơ.',
    )
    priority = forms.ChoiceField(
        choices=InterUnitSupportRequest.Priority.choices,
        initial=InterUnitSupportRequest.Priority.NORMAL,
        label='Mức độ ưu tiên',
    )
    purpose = forms.CharField(max_length=300, label='Nhiệm vụ cần hỗ trợ')
    destination = forms.CharField(max_length=200, label='Địa điểm hỗ trợ')
    requested_vehicle_type = forms.CharField(
        max_length=100,
        required=False,
        label='Loại phương tiện mong muốn',
    )
    requested_vehicle_count = forms.IntegerField(
        min_value=1,
        max_value=50,
        initial=1,
        label='Số phương tiện cần',
    )
    starts_at = forms.DateTimeField(
        input_formats=['%Y-%m-%dT%H:%M', '%Y-%m-%dT%H:%M:%S', '%Y-%m-%d %H:%M'],
        widget=forms.DateTimeInput(attrs={'type': 'datetime-local'}),
        label='Thời gian bắt đầu',
    )
    ends_at = forms.DateTimeField(
        input_formats=['%Y-%m-%dT%H:%M', '%Y-%m-%dT%H:%M:%S', '%Y-%m-%d %H:%M'],
        widget=forms.DateTimeInput(attrs={'type': 'datetime-local'}),
        label='Thời gian kết thúc dự kiến',
    )
    reimbursement_required = forms.BooleanField(
        required=False,
        initial=True,
        label='Có đề nghị đối chiếu/hoàn trả chi phí thực tế',
    )
    reason = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={'rows': 3}),
        label='Thông tin, lý do chi tiết',
    )

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        manager = _is_dispatch_manager(user)
        own_unit = _profile_unit(user)
        units = Unit.objects.filter(is_active=True)
        direction = (
            self.data.get(self.add_prefix('direction'))
            if self.is_bound
            else self.initial.get('direction', InterUnitSupportRequest.Direction.REQUEST)
        )
        is_offer = direction == InterUnitSupportRequest.Direction.OFFER
        if is_offer:
            self.fields['requesting_unit'].label = 'Tỉnh/đơn vị nhận hỗ trợ'
            self.fields['supporting_unit'].label = 'Tỉnh/đơn vị chủ động hỗ trợ'
            self.fields['supporting_unit'].help_text = 'Đơn vị hiện có phương tiện và chủ động đề nghị hỗ trợ.'
        else:
            self.fields['requesting_unit'].label = 'Tỉnh/đơn vị xin hỗ trợ'
            self.fields['supporting_unit'].label = 'Tỉnh/đơn vị được đề nghị cấp phương tiện'
            self.fields['supporting_unit'].help_text = 'Đơn vị được đề nghị sẽ xác nhận và phân công nguồn lực.'

        if manager:
            self.fields['requesting_unit'].queryset = units
            self.fields['supporting_unit'].queryset = units
        elif own_unit:
            own_queryset = units.filter(pk=own_unit.pk)
            other_units = units.exclude(pk=own_unit.pk)
            if is_offer:
                self.fields['requesting_unit'].queryset = other_units
                self.fields['supporting_unit'].queryset = own_queryset
                self.initial.setdefault('supporting_unit', own_unit.pk)
            else:
                self.fields['requesting_unit'].queryset = own_queryset
                self.fields['supporting_unit'].queryset = other_units
                self.initial.setdefault('requesting_unit', own_unit.pk)

        if manager and self.is_bound:
            source_name = 'supporting_unit' if is_offer else 'requesting_unit'
            source_id = self.data.get(self.add_prefix(source_name))
            if source_id and str(source_id).isdigit():
                target_name = 'requesting_unit' if is_offer else 'supporting_unit'
                self.fields[target_name].queryset = units.exclude(pk=source_id)
        for field in self.fields.values():
            field.widget.attrs.setdefault('class', 'form-control')

    def clean(self):
        cleaned_data = super().clean()
        requesting_unit = cleaned_data.get('requesting_unit')
        supporting_unit = cleaned_data.get('supporting_unit')
        starts_at = cleaned_data.get('starts_at')
        ends_at = cleaned_data.get('ends_at')
        if requesting_unit and supporting_unit and requesting_unit.pk == supporting_unit.pk:
            self.add_error('supporting_unit', 'Đơn vị cấp phương tiện phải khác đơn vị nhận hỗ trợ.')
        if starts_at and ends_at:
            if starts_at <= timezone.now():
                self.add_error('starts_at', 'Thời gian bắt đầu phải ở tương lai.')
            if ends_at <= starts_at:
                self.add_error('ends_at', 'Thời gian kết thúc phải sau thời gian bắt đầu.')
        return cleaned_data


class InterUnitSupportCostForm(forms.ModelForm):
    class Meta:
        model = InterUnitSupportCost
        fields = ('category', 'occurred_on', 'amount', 'description', 'document_reference')
        widgets = {
            'occurred_on': forms.DateInput(attrs={'type': 'date'}),
            'description': forms.TextInput(attrs={'maxlength': 300}),
        }
        labels = {
            'category': 'Loại chi phí',
            'occurred_on': 'Ngày phát sinh',
            'amount': 'Số tiền (VNĐ)',
            'description': 'Diễn giải',
            'document_reference': 'Mã hóa đơn/chứng từ',
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['amount'].min_value = 0.01
        self.fields['document_reference'].required = True
        for field in self.fields.values():
            field.widget.attrs.setdefault('class', 'form-control')


class InterUnitSupportPaymentForm(forms.Form):
    paid_on = forms.DateField(
        widget=forms.DateInput(attrs={'type': 'date'}),
        label='Ngày hoàn trả',
    )
    payment_reference = forms.CharField(
        max_length=200,
        required=False,
        label='Mã giao dịch/chứng từ hoàn trả',
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['paid_on'].initial = timezone.localdate
        for field in self.fields.values():
            field.widget.attrs.setdefault('class', 'form-control')

    def clean_paid_on(self):
        paid_on = self.cleaned_data['paid_on']
        if paid_on > timezone.localdate():
            raise forms.ValidationError('Ngày hoàn trả không thể ở tương lai.')
        return paid_on

    def clean_payment_reference(self):
        return self.cleaned_data['payment_reference'].strip()

