from pathlib import Path

from django import forms

from .models import UsageAttachment, VehicleTrip


class TripRouteForm(forms.ModelForm):
    class Meta:
        model = VehicleTrip
        fields = ('route_note',)
        widgets = {'route_note': forms.Textarea(attrs={'rows': 3})}


class TripLogForm(forms.Form):
    detail = forms.CharField(
        label='Nội dung nhật ký',
        max_length=2000,
        widget=forms.Textarea(attrs={'rows': 3}),
    )


class UsageAttachmentForm(forms.ModelForm):
    MAX_FILE_SIZE = 10 * 1024 * 1024
    ALLOWED_EXTENSIONS = {'.pdf', '.jpg', '.jpeg', '.png', '.doc', '.docx', '.xls', '.xlsx'}

    class Meta:
        model = UsageAttachment
        fields = ('title', 'file')

    def clean_file(self):
        uploaded_file = self.cleaned_data['file']
        if Path(uploaded_file.name).suffix.lower() not in self.ALLOWED_EXTENSIONS:
            raise forms.ValidationError('Chỉ chấp nhận PDF, ảnh, Word hoặc Excel.')
        if uploaded_file.size > self.MAX_FILE_SIZE:
            raise forms.ValidationError('Tệp tải lên không được vượt quá 10 MB.')
        return uploaded_file
