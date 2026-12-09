from django import forms

from apps.accounts.models import Unit


class ReportFilterForm(forms.Form):
    start = forms.DateField(
        label='Từ ngày',
        input_formats=['%Y-%m-%d'],
        widget=forms.DateInput(attrs={'type': 'date', 'class': 'report-control'}),
    )
    end = forms.DateField(
        label='Đến ngày',
        input_formats=['%Y-%m-%d'],
        widget=forms.DateInput(attrs={'type': 'date', 'class': 'report-control'}),
    )
    unit = forms.ModelChoiceField(
        label='Đơn vị',
        queryset=Unit.objects.none(),
        required=False,
        empty_label='Tất cả đơn vị',
        widget=forms.Select(attrs={'class': 'report-control'}),
    )

    def __init__(self, *args, units, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['unit'].queryset = units

    def clean(self):
        cleaned_data = super().clean()
        start = cleaned_data.get('start')
        end = cleaned_data.get('end')
        if start and end and start > end:
            self.add_error('end', 'Ngày kết thúc phải bằng hoặc sau ngày bắt đầu.')
        return cleaned_data
