from pathlib import Path

from django import forms
from django.utils import timezone

from apps.vehicles.models import Vehicle

from .models import DriverSuggestion


class MultipleFileField(forms.FileField):
    """FileField that accepts the list returned by a ``multiple`` file input."""

    def to_python(self, data):
        if isinstance(data, (list, tuple)):
            return [super().to_python(item) for item in data if item]
        return super().to_python(data)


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


class DriverReceiptForm(forms.Form):
    MAX_SIZE = 5 * 1024 * 1024
    ALLOWED = {
        '.jpg': lambda h: h.startswith(b'\xff\xd8\xff'),
        '.jpeg': lambda h: h.startswith(b'\xff\xd8\xff'),
        '.png': lambda h: h.startswith(b'\x89PNG\r\n\x1a\n'),
        '.pdf': lambda h: h.startswith(b'%PDF'),
    }

    receipt_type = forms.ChoiceField(
        choices=[
            ('FUEL_RECEIPT', 'Chứng từ chi phí nhiên liệu'),
            ('TOLL_RECEIPT', 'Chứng từ phí đường/đỗ xe'),
            ('HANDOVER_RECORD', 'Biên bản bàn giao xe'),
            ('OTHER', 'Chứng từ khác'),
        ],
        initial='FUEL_RECEIPT',
        label='Loại chứng từ',
    )
    title = forms.CharField(
        max_length=200,
        label='Tên chứng từ / ghi chú',
        widget=forms.TextInput(attrs={'maxlength': 200, 'placeholder': 'VD: Hóa đơn xăng 09/12/2026'}),
    )
    file = forms.FileField(
        label='Tệp chứng từ (JPG/PNG/PDF, tối đa 5MB)',
        widget=forms.FileInput(attrs={'accept': '.jpg,.jpeg,.png,.pdf,application/pdf,image/jpeg,image/png'}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault('class', 'driver-control')

    def clean_title(self):
        title = self.cleaned_data['title'].strip()
        if not title:
            raise forms.ValidationError('Hãy nhập tên chứng từ.')
        return title

    def clean_file(self):
        uploaded_file = self.cleaned_data.get('file')
        if not uploaded_file:
            raise forms.ValidationError('Hãy chọn tệp chứng từ.')
        if uploaded_file.size > self.MAX_SIZE:
            raise forms.ValidationError('Tệp chứng từ không được vượt quá 5 MB.')
        ext = Path(uploaded_file.name).suffix.lower()
        checker = self.ALLOWED.get(ext)
        if not checker:
            raise forms.ValidationError('Chỉ chấp nhận JPG, JPEG, PNG hoặc PDF.')
        header = uploaded_file.read(8)
        uploaded_file.seek(0)
        if not checker(header):
            raise forms.ValidationError('Nội dung tệp không khớp định dạng đã chọn.')
        return uploaded_file


class DriverAssessmentForm(forms.Form):
    CONDITION_CHOICES = [
        ('BINH_THUONG', 'Bình thường - đủ điều kiện sử dụng'),
        ('CAN_KIEM_TRA', 'Cần kiểm tra thêm'),
        ('CAN_BAO_DUONG', 'Cần bảo dưỡng/sửa chữa'),
    ]

    condition = forms.ChoiceField(choices=CONDITION_CHOICES, label='Đánh giá tình trạng xe')
    note = forms.CharField(
        max_length=1000,
        required=False,
        label='Ghi chú (không bắt buộc)',
        widget=forms.Textarea(attrs={'rows': 3, 'maxlength': 1000, 'placeholder': 'Mô tả tiếng động bất thường, đèn/lốp/phanh, v.v.'}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault('class', 'driver-control')

    def clean_note(self):
        return (self.cleaned_data.get('note') or '').strip()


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


class DriverTripStartForm(forms.Form):
    MAX_EVIDENCE_SIZE = 5 * 1024 * 1024
    IMAGE_SIGNATURES = {
        '.jpg': lambda header: header.startswith(b'\xff\xd8\xff'),
        '.jpeg': lambda header: header.startswith(b'\xff\xd8\xff'),
        '.png': lambda header: header.startswith(b'\x89PNG\r\n\x1a\n'),
    }

    km_before = forms.IntegerField(
        min_value=0,
        label='Số km hiện tại khi nhận xe',
        widget=forms.NumberInput(attrs={'inputmode': 'numeric'}),
    )
    condition_notes = forms.CharField(
        max_length=1200,
        required=False,
        label='Ghi chú tình trạng xe khi nhận',
        widget=forms.Textarea(attrs={
            'rows': 3,
            'placeholder': 'Ví dụ: Đèn phanh hơi mờ, lốp trước hơi réduire áp suất, nước mát đủ.',
        }),
    )
    condition_images = MultipleFileField(
        required=False,
        label='Ảnh tình trạng xe nhận (không bắt buộc)',
        widget=forms.FileInput(attrs={'accept': '.jpg,.jpeg,.png,image/jpeg,image/png'}),
    )

    def __init__(self, *args, minimum_km=0, **kwargs):
        super().__init__(*args, **kwargs)
        self.minimum_km = minimum_km
        for field in self.fields.values():
            field.widget.attrs.setdefault('class', 'driver-control')
        self.fields['condition_images'].widget.attrs['multiple'] = True
        self.fields['condition_images'].widget.allow_multiple_selected = True

    def clean_km_before(self):
        km = self.cleaned_data['km_before']
        if km < self.minimum_km:
            raise forms.ValidationError(
                f'Số km không được nhỏ hơn {self.minimum_km} km đang lưu trong hồ sơ xe.'
            )
        return km

    def clean_condition_images(self):
        uploaded = self.cleaned_data.get('condition_images')
        if not uploaded:
            return uploaded
        if isinstance(uploaded, list):
            files = uploaded
        else:
            files = [uploaded]
        for uploaded_file in files:
            if uploaded_file.size > self.MAX_EVIDENCE_SIZE:
                raise forms.ValidationError('Mỗi ảnh không được vượt quá 5 MB.')
            extension = Path(uploaded_file.name).suffix.lower()
            signature_check = self.IMAGE_SIGNATURES.get(extension)
            if not signature_check:
                raise forms.ValidationError('Chỉ chấp nhận ảnh JPG, JPEG hoặc PNG.')
            header = uploaded_file.read(8)
            uploaded_file.seek(0)
            if not signature_check(header):
                raise forms.ValidationError(
                    f'Tệp {uploaded_file.name} không phải ảnh JPG, JPEG hoặc PNG hợp lệ.'
                )
        return uploaded
