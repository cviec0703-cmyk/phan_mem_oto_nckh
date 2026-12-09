from pathlib import Path

from django import forms
from django.utils import timezone

from .models import DriverSuggestion


class DriverFuelEntryForm(forms.Form):
    issued_at = forms.DateField(
        initial=timezone.localdate,
        label='Ngày đổ nhiên liệu',
        widget=forms.DateInput(attrs={'type': 'date'}),
    )
    km = forms.IntegerField(min_value=0, label='Số km hiện tại')
    liters = forms.DecimalField(
        min_value=0.01,
        max_digits=10,
        decimal_places=2,
        label='Số lít',
        widget=forms.NumberInput(attrs={'step': '0.01'}),
    )
    unit_price = forms.DecimalField(
        min_value=0,
        max_digits=12,
        decimal_places=2,
        initial=25000,
        label='Đơn giá mỗi lít (VNĐ)',
        widget=forms.NumberInput(attrs={'step': '0.01'}),
    )
    document_number = forms.CharField(
        max_length=100,
        required=False,
        label='Số hóa đơn / chứng từ',
    )

    def __init__(self, *args, minimum_km=0, **kwargs):
        super().__init__(*args, **kwargs)
        self.minimum_km = minimum_km
        for field in self.fields.values():
            field.widget.attrs.setdefault('class', 'driver-control')

    def clean_issued_at(self):
        issued_at = self.cleaned_data['issued_at']
        if issued_at > timezone.localdate():
            raise forms.ValidationError('Ngày đổ nhiên liệu không thể ở tương lai.')
        return issued_at

    def clean_km(self):
        km = self.cleaned_data['km']
        if km < self.minimum_km:
            raise forms.ValidationError(
                f'Số km không được nhỏ hơn số km gần nhất ({self.minimum_km}).'
            )
        return km

    def clean_document_number(self):
        return self.cleaned_data['document_number'].strip()


class DriverIssueForm(forms.Form):
    MAX_EVIDENCE_SIZE = 5 * 1024 * 1024
    IMAGE_SIGNATURES = {
        '.jpg': lambda header: header.startswith(b'\xff\xd8\xff'),
        '.jpeg': lambda header: header.startswith(b'\xff\xd8\xff'),
        '.png': lambda header: header.startswith(b'\x89PNG\r\n\x1a\n'),
    }

    description = forms.CharField(
        max_length=1200,
        label='Mô tả sự cố / tình trạng cần xử lý',
        widget=forms.Textarea(attrs={'rows': 4, 'maxlength': 1200}),
    )
    evidence = forms.FileField(
        required=False,
        label='Ảnh sự cố (không bắt buộc)',
        widget=forms.ClearableFileInput(attrs={'accept': '.jpg,.jpeg,.png'}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault('class', 'driver-control')

    def clean_description(self):
        description = self.cleaned_data['description'].strip()
        if not description:
            raise forms.ValidationError('Hãy mô tả tình trạng của phương tiện.')
        return description

    def clean_evidence(self):
        uploaded_file = self.cleaned_data.get('evidence')
        if not uploaded_file:
            return uploaded_file
        if uploaded_file.size > self.MAX_EVIDENCE_SIZE:
            raise forms.ValidationError('Ảnh sự cố không được vượt quá 5 MB.')

        extension = Path(uploaded_file.name).suffix.lower()
        signature_check = self.IMAGE_SIGNATURES.get(extension)
        if not signature_check:
            raise forms.ValidationError('Chỉ chấp nhận ảnh JPG, JPEG hoặc PNG.')
        header = uploaded_file.read(8)
        uploaded_file.seek(0)
        if not signature_check(header):
            raise forms.ValidationError('Tệp tải lên không phải ảnh JPG, JPEG hoặc PNG hợp lệ.')
        return uploaded_file


class DriverSuggestionForm(forms.Form):
    category = forms.ChoiceField(
        choices=DriverSuggestion.Category.choices,
        initial=DriverSuggestion.Category.OTHER,
        label='Nhóm đề xuất',
    )
    title = forms.CharField(
        max_length=160,
        label='Tiêu đề',
        widget=forms.TextInput(attrs={'maxlength': 160}),
    )
    description = forms.CharField(
        max_length=1500,
        label='Nội dung đề xuất',
        widget=forms.Textarea(attrs={'rows': 4, 'maxlength': 1500}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault('class', 'driver-control')

    def clean_title(self):
        title = self.cleaned_data['title'].strip()
        if not title:
            raise forms.ValidationError('Hãy nhập tiêu đề đề xuất.')
        return title

    def clean_description(self):
        description = self.cleaned_data['description'].strip()
        if not description:
            raise forms.ValidationError('Hãy nhập nội dung đề xuất.')
        return description


class DriverAssignmentReportForm(forms.Form):
    reason = forms.CharField(
        max_length=1500,
        label='Phản hồi cho quản trị viên',
        error_messages={'required': 'Hãy nhập lý do cần quản lý xem xét.'},
        widget=forms.Textarea(attrs={
            'rows': 3,
            'maxlength': 1500,
            'placeholder': 'Ví dụ: Tôi đang bận hoặc lịch công tác bị trùng, vui lòng xem xét điều chỉnh.',
        }),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault('class', 'driver-control')

    def clean_reason(self):
        reason = self.cleaned_data['reason'].strip()
        if not reason:
            raise forms.ValidationError('Hãy nhập lý do cần quản lý xem xét.')
        return reason
