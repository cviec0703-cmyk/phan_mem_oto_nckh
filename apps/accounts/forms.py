from django import forms
from django.contrib.auth import get_user_model, password_validation
from django.contrib.auth.forms import UsernameField
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.db.models import Q

from .models import SystemConfiguration, Unit, UserProfile


class UserAdministrationForm(forms.Form):
    username = UsernameField(
        max_length=150,
        label='Tên đăng nhập',
        widget=forms.TextInput(attrs={'class': 'form-control', 'autocomplete': 'username'}),
    )
    full_name = forms.CharField(
        max_length=200,
        required=False,
        label='Họ và tên',
        widget=forms.TextInput(attrs={'class': 'form-control', 'autocomplete': 'name'}),
    )
    email = forms.EmailField(
        required=False,
        label='Email',
        widget=forms.EmailInput(attrs={'class': 'form-control', 'autocomplete': 'email'}),
    )
    password = forms.CharField(
        required=False,
        label='Mật khẩu',
        widget=forms.PasswordInput(attrs={'class': 'form-control', 'autocomplete': 'new-password'}),
    )
    employee_code = forms.CharField(
        max_length=30,
        required=False,
        label='Mã cán bộ',
        widget=forms.TextInput(attrs={'class': 'form-control'}),
    )
    position = forms.CharField(
        max_length=150,
        required=False,
        label='Chức vụ',
        widget=forms.TextInput(attrs={'class': 'form-control'}),
    )
    phone = forms.CharField(
        max_length=20,
        required=False,
        label='Số điện thoại',
        widget=forms.TextInput(attrs={'class': 'form-control', 'autocomplete': 'tel'}),
    )
    unit = forms.ModelChoiceField(
        queryset=Unit.objects.none(),
        required=False,
        empty_label='Chưa phân đơn vị',
        label='Đơn vị quản lý',
        widget=forms.Select(attrs={'class': 'form-control'}),
    )
    roles = forms.ModelMultipleChoiceField(
        queryset=Group.objects.none(),
        required=False,
        label='Vai trò hệ thống',
        widget=forms.CheckboxSelectMultiple,
    )
    is_active = forms.BooleanField(required=False, label='Cho phép tài khoản hoạt động')

    def __init__(self, *args, instance=None, profile=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance = instance
        self.profile = profile
        self.fields['unit'].queryset = Unit.objects.filter(
            Q(is_active=True) | Q(pk=getattr(profile, 'unit_id', None))
        ).distinct()
        self.fields['roles'].queryset = Group.objects.order_by('name')
        self.fields['username'].disabled = bool(instance)
        self.fields['password'].required = instance is None

        if instance:
            profile = profile or getattr(instance, 'profile', None)
            self.initial.setdefault('username', instance.username)
            self.initial.setdefault('full_name', (profile.full_name if profile else '') or instance.get_full_name())
            self.initial.setdefault('email', instance.email)
            self.initial.setdefault('employee_code', profile.employee_code if profile else '')
            self.initial.setdefault('position', profile.position if profile else '')
            self.initial.setdefault('phone', profile.phone if profile else '')
            self.initial.setdefault('unit', profile.unit_id if profile else None)
            self.initial.setdefault('roles', instance.groups.all())
            self.initial.setdefault('is_active', instance.is_active)
        else:
            self.initial.setdefault('is_active', True)

    def clean_username(self):
        username = self.cleaned_data['username'].strip()
        users = get_user_model()._default_manager.filter(username__iexact=username)
        if self.instance:
            users = users.exclude(pk=self.instance.pk)
        if users.exists():
            raise ValidationError('Tên đăng nhập đã tồn tại.')
        return username

    def clean_password(self):
        password = self.cleaned_data.get('password')
        if password:
            candidate = self.instance or get_user_model()()
            candidate.username = self.cleaned_data.get('username', '')
            candidate.first_name = self.cleaned_data.get('full_name', '')
            candidate.email = self.cleaned_data.get('email', '')
            password_validation.validate_password(password, user=candidate)
        return password

    def save(self):
        user = self.instance or get_user_model()()
        user.username = self.cleaned_data['username']
        user.first_name = self.cleaned_data['full_name']
        user.last_name = ''
        user.email = self.cleaned_data['email']
        user.is_active = self.cleaned_data['is_active']
        if self.cleaned_data['password']:
            user.set_password(self.cleaned_data['password'])
        user.save()

        profile = self.profile
        if profile is None:
            profile = UserProfile(user=user)
        profile.full_name = self.cleaned_data['full_name'] or user.username
        profile.employee_code = self.cleaned_data['employee_code']
        profile.position = self.cleaned_data['position']
        profile.phone = self.cleaned_data['phone']
        profile.unit = self.cleaned_data['unit']
        profile.is_active = user.is_active
        profile.save()
        user.groups.set(self.cleaned_data['roles'])
        return user


class UserListFilterForm(forms.Form):
    q = forms.CharField(required=False, max_length=100)
    unit = forms.ModelChoiceField(required=False, queryset=Unit.objects.all(), empty_label='Tất cả đơn vị')
    role = forms.ModelChoiceField(required=False, queryset=Group.objects.all(), empty_label='Tất cả vai trò')
    status = forms.ChoiceField(
        required=False,
        choices=(('', 'Tất cả trạng thái'), ('active', 'Đang hoạt động'), ('inactive', 'Tạm khóa')),
    )


class UserBulkActionForm(forms.Form):
    action = forms.ChoiceField(
        choices=(('', 'Chọn thao tác'), ('activate', 'Kích hoạt'), ('deactivate', 'Tạm khóa')),
        required=True,
    )
    user_ids = forms.ModelMultipleChoiceField(
        queryset=get_user_model().objects.all(),
        required=True,
        error_messages={'required': 'Hãy chọn ít nhất một tài khoản.'},
    )


class SystemConfigurationForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance and self.instance.pk:
            self.fields['dispatch_approval_levels'].initial = getattr(self.instance, 'dispatch_approval_levels', 1) or 1
        if self.is_bound and 'dispatch_approval_levels' not in self.data:
            data = self.data.copy()
            data['dispatch_approval_levels'] = str(getattr(self.instance, 'dispatch_approval_levels', 1) or 1)
            self.data = data

    def clean_dispatch_approval_levels(self):
        value = self.cleaned_data.get('dispatch_approval_levels')
        if value in (None, ''):
            return getattr(self.instance, 'dispatch_approval_levels', 1) or 1
        return value
    maintenance_alert_days = forms.IntegerField(
        min_value=1,
        max_value=365,
        label='Nhắc bảo dưỡng trước hạn',
        widget=forms.NumberInput(attrs={'class': 'form-control', 'min': 1, 'max': 365}),
    )
    inspection_alert_days = forms.IntegerField(
        min_value=1,
        max_value=365,
        label='Nhắc đăng kiểm trước hạn',
        widget=forms.NumberInput(attrs={'class': 'form-control', 'min': 1, 'max': 365}),
    )
    fuel_deviation_percent = forms.IntegerField(
        min_value=0,
        max_value=100,
        label='Ngưỡng cảnh báo vượt định mức',
        widget=forms.NumberInput(attrs={'class': 'form-control', 'min': 0, 'max': 100}),
    )
    dispatch_approval_levels = forms.IntegerField(
        min_value=1,
        max_value=3,
        required=False,
        initial=1,
        label='Số cấp duyệt điều động',
        widget=forms.NumberInput(attrs={'class': 'form-control', 'min': 1, 'max': 3}),
    )

    class Meta:
        model = SystemConfiguration
        fields = (
            'system_name',
            'organization_name',
            'support_email',
            'maintenance_alert_days',
            'inspection_alert_days',
            'fuel_deviation_percent',
            'dispatch_approval_levels',
        )
        labels = {
            'system_name': 'Tên hệ thống',
            'organization_name': 'Tên cơ quan/đơn vị',
            'support_email': 'Email hỗ trợ',
            'maintenance_alert_days': 'Nhắc bảo dưỡng trước hạn',
            'inspection_alert_days': 'Nhắc đăng kiểm trước hạn',
            'fuel_deviation_percent': 'Ngưỡng cảnh báo vượt định mức',
            'dispatch_approval_levels': 'Số cấp duyệt điều động',
        }
        widgets = {
            'system_name': forms.TextInput(attrs={'class': 'form-control'}),
            'organization_name': forms.TextInput(attrs={'class': 'form-control'}),
            'support_email': forms.EmailInput(attrs={'class': 'form-control'}),
        }
