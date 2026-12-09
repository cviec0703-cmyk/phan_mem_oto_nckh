from django import forms
from django.utils import timezone

from apps.vehicles.models import Vehicle

from .models import (
    InspectionRecord,
    MaintenanceCost,
    MaintenancePlan,
    MaintenanceRecord,
    RepairRequest,
    SparePart,
    TechnicalAlert,
    TechnicalAssessment,
)


class StyledFormMixin:
    def style_fields(self):
        for field in self.fields.values():
            field.widget.attrs.setdefault('class', 'form-control')


class MaintenancePlanForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = MaintenancePlan
        fields = ('vehicle', 'planned_at', 'planned_km', 'content', 'service_unit', 'estimated_cost')
        widgets = {
            'planned_at': forms.DateInput(attrs={'type': 'date'}),
            'content': forms.Textarea(attrs={'rows': 3}),
        }

    def __init__(self, *args, vehicles, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['vehicle'].queryset = vehicles
        self.fields['estimated_cost'].min_value = 0
        self.style_fields()

    def clean_planned_km(self):
        planned_km = self.cleaned_data.get('planned_km')
        vehicle = self.cleaned_data.get('vehicle')
        if (
            planned_km is not None
            and vehicle
            and planned_km < vehicle.current_km
            and (not self.instance.pk or planned_km != self.instance.planned_km)
        ):
            raise forms.ValidationError('Số km dự kiến không được thấp hơn số km hiện tại.')
        return planned_km

    def clean_vehicle(self):
        vehicle = self.cleaned_data['vehicle']
        if vehicle.status == Vehicle.Status.RETIRED:
            raise forms.ValidationError('Không thể lập kế hoạch bảo dưỡng cho phương tiện đã thanh lý.')
        return vehicle

    def clean_planned_at(self):
        planned_at = self.cleaned_data['planned_at']
        if planned_at < timezone.localdate() and (
            not self.instance.pk or planned_at != self.instance.planned_at
        ):
            raise forms.ValidationError('Ngày dự kiến không thể ở quá khứ.')
        return planned_at

    def clean_estimated_cost(self):
        cost = self.cleaned_data['estimated_cost']
        if cost < 0:
            raise forms.ValidationError('Chi phí dự kiến không được âm.')
        return cost


class MaintenanceCompletionForm(StyledFormMixin, forms.Form):
    performed_at = forms.DateField(
        label='Ngày hoàn thành',
        initial=timezone.localdate,
        widget=forms.DateInput(attrs={'type': 'date'}),
    )
    km_at_service = forms.IntegerField(min_value=0, label='Số km khi bảo dưỡng')
    content = forms.CharField(label='Nội dung thực hiện', widget=forms.Textarea(attrs={'rows': 3}))
    service_unit = forms.CharField(label='Đơn vị thực hiện', max_length=200, required=False)
    cost = forms.DecimalField(label='Chi phí (VNĐ)', min_value=0, max_digits=14, decimal_places=2)

    def __init__(self, *args, vehicle, **kwargs):
        super().__init__(*args, **kwargs)
        self.vehicle = vehicle
        self.style_fields()

    def clean_performed_at(self):
        performed_at = self.cleaned_data['performed_at']
        if performed_at > timezone.localdate():
            raise forms.ValidationError('Ngày hoàn thành bảo dưỡng không thể ở tương lai.')
        return performed_at

    def clean(self):
        cleaned_data = super().clean()
        km_at_service = cleaned_data.get('km_at_service')
        performed_at = cleaned_data.get('performed_at')
        if (
            km_at_service is not None
            and performed_at == timezone.localdate()
            and km_at_service < self.vehicle.current_km
        ):
            self.add_error('km_at_service', 'Số km ghi nhận không được thấp hơn số km hiện tại của phương tiện.')
        if (
            performed_at == timezone.localdate()
            and self.vehicle.status == Vehicle.Status.IN_USE
        ):
            self.add_error('performed_at', 'Không thể ghi nhận bảo dưỡng khi phương tiện đang thực hiện chuyến đi.')
        return cleaned_data


class MaintenanceRecordCreateForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = MaintenanceRecord
        fields = ('vehicle', 'performed_at', 'km_at_service', 'content', 'service_unit', 'cost')
        widgets = {'performed_at': forms.DateInput(attrs={'type': 'date'})}

    def __init__(self, *args, vehicles, **kwargs):
        super().__init__(*args, **kwargs)
        self.vehicles = vehicles
        self.fields['vehicle'].queryset = vehicles
        self.fields['cost'].min_value = 0
        self.style_fields()

    def clean_cost(self):
        cost = self.cleaned_data['cost']
        if cost < 0:
            raise forms.ValidationError('Chi phí không được âm.')
        return cost

    def clean_performed_at(self):
        performed_at = self.cleaned_data['performed_at']
        if performed_at > timezone.localdate():
            raise forms.ValidationError('Ngày bảo dưỡng không thể ở tương lai.')
        return performed_at

    def clean(self):
        cleaned_data = super().clean()
        vehicle = cleaned_data.get('vehicle')
        performed_at = cleaned_data.get('performed_at')
        km_at_service = cleaned_data.get('km_at_service')
        if (
            vehicle
            and performed_at == timezone.localdate()
            and km_at_service is not None
            and km_at_service < vehicle.current_km
        ):
            self.add_error('km_at_service', 'Số km ghi nhận không được thấp hơn số km hiện tại của phương tiện.')
        if (
            vehicle
            and performed_at == timezone.localdate()
            and vehicle.status == Vehicle.Status.IN_USE
        ):
            self.add_error('performed_at', 'Không thể ghi nhận bảo dưỡng khi phương tiện đang thực hiện chuyến đi.')
        return cleaned_data


class RepairRequestForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = RepairRequest
        fields = ('vehicle', 'description')
        widgets = {'description': forms.Textarea(attrs={'rows': 4})}

    def __init__(self, *args, vehicles, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['vehicle'].queryset = vehicles
        self.style_fields()

    def clean_vehicle(self):
        vehicle = self.cleaned_data['vehicle']
        if vehicle.status == Vehicle.Status.RETIRED:
            raise forms.ValidationError('Không thể tạo yêu cầu sửa chữa cho phương tiện đã thanh lý.')
        return vehicle


class RepairCompletionForm(StyledFormMixin, forms.Form):
    completed_at = forms.DateField(
        label='Ngày hoàn thành sửa chữa',
        initial=timezone.localdate,
        widget=forms.DateInput(attrs={'type': 'date'}),
    )
    description = forms.CharField(label='Nội dung sửa chữa', widget=forms.Textarea(attrs={'rows': 3}))
    cost = forms.DecimalField(label='Chi phí (VNĐ)', min_value=0, max_digits=14, decimal_places=2)

    def __init__(self, *args, started_at, **kwargs):
        super().__init__(*args, **kwargs)
        self.started_at = started_at
        self.style_fields()

    def clean_completed_at(self):
        completed_at = self.cleaned_data['completed_at']
        if completed_at > timezone.localdate():
            raise forms.ValidationError('Ngày hoàn thành sửa chữa không thể ở tương lai.')
        if completed_at < self.started_at:
            raise forms.ValidationError('Ngày hoàn thành không được trước ngày bắt đầu sửa chữa.')
        return completed_at


class InspectionRecordForm(StyledFormMixin, forms.ModelForm):
    result = forms.ChoiceField(choices=(('Đạt', 'Đạt'), ('Không đạt', 'Không đạt')))

    class Meta:
        model = InspectionRecord
        fields = ('vehicle', 'inspected_at', 'expiry_date', 'result', 'document_number')
        widgets = {
            'inspected_at': forms.DateInput(attrs={'type': 'date'}),
            'expiry_date': forms.DateInput(attrs={'type': 'date'}),
        }

    def __init__(self, *args, vehicles, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['vehicle'].queryset = vehicles
        self.style_fields()

    def clean(self):
        cleaned_data = super().clean()
        inspected_at = cleaned_data.get('inspected_at')
        expiry_date = cleaned_data.get('expiry_date')
        if inspected_at and inspected_at > timezone.localdate():
            self.add_error('inspected_at', 'Ngày đăng kiểm không thể ở tương lai.')
        if inspected_at and expiry_date and expiry_date < inspected_at:
            self.add_error('expiry_date', 'Hạn đăng kiểm không thể trước ngày đăng kiểm.')
        return cleaned_data


class TechnicalAssessmentForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = TechnicalAssessment
        fields = ('vehicle', 'condition', 'is_ready', 'note')
        widgets = {'note': forms.Textarea(attrs={'rows': 3})}
        labels = {
            'vehicle': 'Phương tiện',
            'condition': 'Tình trạng',
            'is_ready': 'Đủ điều kiện',
            'note': 'Ghi chú',
        }

    def __init__(self, *args, vehicles, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['vehicle'].queryset = vehicles
        self.style_fields()


class TechnicalAlertForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = TechnicalAlert
        fields = ('vehicle', 'alert_type', 'title', 'severity', 'due_at')
        widgets = {'due_at': forms.DateInput(attrs={'type': 'date'})}

    def __init__(self, *args, vehicles, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['vehicle'].queryset = vehicles
        self.style_fields()


class AlertResolutionForm(StyledFormMixin, forms.Form):
    resolution_note = forms.CharField(
        label='Ghi chú xử lý',
        widget=forms.Textarea(attrs={'rows': 3}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.style_fields()

    def clean_resolution_note(self):
        note = self.cleaned_data['resolution_note'].strip()
        if not note:
            raise forms.ValidationError('Vui lòng ghi nội dung xử lý cảnh báo.')
        return note


class MaintenanceCostForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = MaintenanceCost
        fields = ('vehicle', 'category', 'amount', 'occurred_at', 'reference')
        widgets = {'occurred_at': forms.DateInput(attrs={'type': 'date'})}

    def __init__(self, *args, vehicles, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['vehicle'].queryset = vehicles
        self.fields['amount'].min_value = 0
        self.style_fields()

    def clean_amount(self):
        amount = self.cleaned_data['amount']
        if amount < 0:
            raise forms.ValidationError('Chi phí không được âm.')
        return amount


class SparePartForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = SparePart
        fields = ('code', 'name', 'unit', 'unit_price')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['unit_price'].min_value = 0
        self.style_fields()

    def clean_code(self):
        return self.cleaned_data['code'].strip().upper()

    def clean_unit_price(self):
        unit_price = self.cleaned_data['unit_price']
        if unit_price < 0:
            raise forms.ValidationError('Đơn giá không được âm.')
        return unit_price
