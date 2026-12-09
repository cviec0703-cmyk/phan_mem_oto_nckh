from django import forms
from django.contrib.auth import get_user_model

from .models import SystemAuditLog


class AuditLogFilterForm(forms.Form):
    q = forms.CharField(required=False, max_length=100, widget=forms.SearchInput())
    start = forms.DateField(
        required=False,
        input_formats=['%Y-%m-%d'],
        widget=forms.DateInput(attrs={'type': 'date'}),
    )
    end = forms.DateField(
        required=False,
        input_formats=['%Y-%m-%d'],
        widget=forms.DateInput(attrs={'type': 'date'}),
    )
    app = forms.ChoiceField(required=False, choices=[('', 'Tất cả phân hệ')] + list(SystemAuditLog.Module.choices))
    action = forms.ChoiceField(
        required=False,
        choices=[('', 'Tất cả thao tác')] + list(SystemAuditLog.Action.choices),
    )
    actor = forms.ModelChoiceField(
        required=False,
        queryset=get_user_model().objects.order_by('username'),
        empty_label='Tất cả người dùng',
    )

    def clean(self):
        cleaned_data = super().clean()
        start = cleaned_data.get('start')
        end = cleaned_data.get('end')
        if start and end and start > end:
            raise forms.ValidationError('Ngày bắt đầu phải trước hoặc bằng ngày kết thúc.')
        return cleaned_data
