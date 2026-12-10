from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import user_passes_test
from django.contrib.auth.models import Group
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Q
from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from .audit_forms import AuditLogFilterForm
from .forms import (
    SystemConfigurationForm,
    UserAdministrationForm,
    UserBulkActionForm,
    UserListFilterForm,
)
from .models import SystemAuditLog, SystemConfiguration, Unit, UserProfile
from .signals import record_system_configuration_change


ADMIN_PERMISSION_FILTER = (
    Q(user_permissions__content_type__app_label='auth', user_permissions__codename='change_user')
    | Q(
        groups__permissions__content_type__app_label='auth',
        groups__permissions__codename='change_user',
    )
)


def is_administrator(user):
    return user.is_authenticated and (user.is_superuser or user.has_perm('auth.change_user'))


def _admin_accounts():
    return get_user_model().objects.filter(
        Q(is_superuser=True) | ADMIN_PERMISSION_FILTER
    ).distinct()


def _lock_active_admin_accounts():
    return list(
        get_user_model().objects.filter(
            is_active=True,
            pk__in=_admin_accounts().values('pk'),
        ).order_by('pk').select_for_update().values_list('pk', flat=True)
    )


def _has_admin_access(user, roles=None):
    if user.is_superuser:
        return True
    if user.user_permissions.filter(
        content_type__app_label='auth',
        codename='change_user',
    ).exists():
        return True
    roles = roles if roles is not None else user.groups.all()
    return roles.filter(
        permissions__content_type__app_label='auth',
        permissions__codename='change_user',
    ).exists()


def _audit_user_action(request, user, action, description):
    SystemAuditLog.objects.create(
        actor=request.user,
        action=action,
        app_label=SystemAuditLog.Module.ACCOUNTS,
        model_name='User',
        object_pk=str(user.pk),
        object_repr=user.username[:300],
        description=description[:500],
        ip_address=request.META.get('REMOTE_ADDR') or None,
    )


def _user_form_context(form, edit_user=None):
    return {
        'form': form,
        'edit_user': edit_user,
        'profile': form.profile if edit_user else None,
    }


@user_passes_test(is_administrator, login_url='/admin/login/')
def user_list(request):
    filter_form = UserListFilterForm(request.GET)
    filters_valid = filter_form.is_valid()
    users = get_user_model().objects.select_related('profile', 'profile__unit').prefetch_related('groups')
    if filters_valid:
        filters = filter_form.cleaned_data
        if filters['q']:
            search = filters['q'].strip()
            users = users.filter(
                Q(username__icontains=search)
                | Q(first_name__icontains=search)
                | Q(last_name__icontains=search)
                | Q(email__icontains=search)
                | Q(profile__full_name__icontains=search)
                | Q(profile__employee_code__icontains=search)
            )
        if filters['unit']:
            users = users.filter(profile__unit=filters['unit'])
        if filters['role']:
            users = users.filter(groups=filters['role'])
        if filters['status']:
            users = users.filter(is_active=(filters['status'] == 'active'))
    else:
        users = users.none()
    users = users.distinct().order_by('username')
    paginator = Paginator(users, 10)
    page = paginator.get_page(request.GET.get('page'))

    selected = None
    selected_id = request.GET.get('selected')
    if selected_id:
        try:
            selected_pk = int(selected_id)
        except (TypeError, ValueError):
            messages.error(request, 'Tài khoản được chọn không hợp lệ.')
        else:
            selected = get_object_or_404(
                get_user_model().objects.select_related('profile', 'profile__unit').prefetch_related('groups'),
                pk=selected_pk,
            )

    context = {
        'users': page,
        'page_obj': page,
        'selected': selected,
        'filter_form': filter_form,
        'units': Unit.objects.all(),
        'roles': Group.objects.order_by('name'),
        'filters': filter_form.cleaned_data if filters_valid else {},
        'admin_user_ids': set(
            _admin_accounts().filter(pk__in=page.object_list.values_list('pk', flat=True))
            .values_list('pk', flat=True)
        ),
        'total_users': get_user_model().objects.count(),
        'active_users': get_user_model().objects.filter(is_active=True).count(),
        'inactive_users': get_user_model().objects.filter(is_active=False).count(),
        'admin_users': _admin_accounts().count(),
    }
    return render(request, 'accounts/user_list.html', context)


@user_passes_test(is_administrator, login_url='/admin/login/')
@transaction.atomic
def user_create(request):
    form = UserAdministrationForm(request.POST if request.method == 'POST' else None)
    if request.method == 'POST' and form.is_valid():
        user = form.save()
        role_names = ', '.join(user.groups.values_list('name', flat=True)) or 'Chưa phân vai trò'
        unit_name = user.profile.unit.name if user.profile.unit_id else 'Chưa phân đơn vị'
        _audit_user_action(
            request,
            user,
            SystemAuditLog.Action.CREATE,
            f'Tạo tài khoản; đơn vị: {unit_name}; vai trò: {role_names}.',
        )
        messages.success(request, 'Tài khoản đã được tạo.')
        return redirect(f"{reverse('user_list')}?selected={user.pk}")
    return render(request, 'accounts/user_form.html', _user_form_context(form))


@user_passes_test(is_administrator, login_url='/admin/login/')
@transaction.atomic
def user_edit(request, user_id):
    if request.method == 'POST':
        _lock_active_admin_accounts()
        user_queryset = get_user_model().objects.select_for_update()
    else:
        user_queryset = get_user_model().objects.all()
    user = get_object_or_404(user_queryset, pk=user_id)
    profile = UserProfile.objects.filter(user=user).select_related('unit').first()
    form = UserAdministrationForm(
        request.POST if request.method == 'POST' else None,
        instance=user,
        profile=profile,
    )
    if request.method == 'POST' and form.is_valid():
        selected_roles = form.cleaned_data['roles']
        new_is_active = form.cleaned_data['is_active']
        is_current_admin = user.is_active and _has_admin_access(user)
        will_remain_admin = new_is_active and _has_admin_access(user, selected_roles)
        if request.user.pk == user.pk and not new_is_active:
            form.add_error('is_active', 'Bạn không thể tự khóa tài khoản đang đăng nhập.')
        elif is_current_admin and not will_remain_admin and not _admin_accounts().filter(is_active=True).exclude(pk=user.pk).exists():
            form.add_error(None, 'Không thể vô hiệu hóa hoặc gỡ quyền của quản trị viên cuối cùng.')

        if form.errors:
            return render(
                request,
                'accounts/user_form.html',
                _user_form_context(form, edit_user=user),
            )

        old_roles = set(user.groups.values_list('name', flat=True))
        old_is_active = user.is_active
        old_unit_id = profile.unit_id if profile else None
        password_changed = bool(form.cleaned_data['password'])
        user = form.save()
        changes = []
        if old_is_active != user.is_active:
            changes.append('trạng thái: ' + ('Hoạt động' if user.is_active else 'Tạm khóa'))
        if old_unit_id != user.profile.unit_id:
            changes.append('đơn vị: ' + (user.profile.unit.name if user.profile.unit_id else 'Chưa phân đơn vị'))
        new_roles = set(user.groups.values_list('name', flat=True))
        if old_roles != new_roles:
            changes.append('vai trò: ' + (', '.join(sorted(new_roles)) or 'Chưa phân vai trò'))
        if password_changed:
            changes.append('đã đổi mật khẩu')
        if changes:
            _audit_user_action(
                request,
                user,
                SystemAuditLog.Action.UPDATE,
                'Cập nhật tài khoản; ' + '; '.join(changes) + '.',
            )
        messages.success(request, 'Thông tin tài khoản đã được cập nhật.')
        return redirect(f"{reverse('user_list')}?selected={user.pk}")
    return render(request, 'accounts/user_form.html', _user_form_context(form, edit_user=user))


@user_passes_test(is_administrator, login_url='/admin/login/')
@transaction.atomic
def user_bulk_action(request):
    if request.method != 'POST':
        return redirect('user_list')

    form = UserBulkActionForm(request.POST)
    if not form.is_valid():
        messages.error(request, 'Không thể thực hiện thao tác: ' + '; '.join(
            error for errors in form.errors.values() for error in errors
        ))
        return redirect('user_list')

    action = form.cleaned_data['action']
    active_admin_ids = set(_lock_active_admin_accounts())
    targets = list(form.cleaned_data['user_ids'].select_for_update().order_by('pk'))
    deactivate = action == 'deactivate'
    if deactivate and any(user.pk == request.user.pk for user in targets):
        messages.error(request, 'Bạn không thể tự khóa tài khoản đang đăng nhập.')
        return redirect('user_list')

    if deactivate:
        target_ids = {user.pk for user in targets}
        if active_admin_ids and active_admin_ids.issubset(target_ids):
            messages.error(request, 'Không thể khóa toàn bộ quản trị viên đang hoạt động.')
            return redirect('user_list')

    new_status = not deactivate
    changed = 0
    for user in targets:
        if user.is_active == new_status:
            continue
        user.is_active = new_status
        user.save(update_fields=['is_active'])
        profile = UserProfile.objects.filter(user=user).first()
        if profile and profile.is_active != new_status:
            profile.is_active = new_status
            profile.save(update_fields=['is_active'])
        _audit_user_action(
            request,
            user,
            SystemAuditLog.Action.UPDATE,
            'Tài khoản được ' + ('kích hoạt.' if new_status else 'tạm khóa.'),
        )
        changed += 1

    if changed:
        messages.success(request, f'Đã cập nhật trạng thái {changed} tài khoản.')
    else:
        messages.info(request, 'Các tài khoản đã ở trạng thái được chọn.')
    return redirect('user_list')


@user_passes_test(is_administrator, login_url='/admin/login/')
@transaction.atomic
def system_settings(request):
    if request.method == 'POST':
        configuration = SystemConfiguration.objects.select_for_update().filter(pk=1).first()
        if configuration is None:
            configuration = SystemConfiguration()
        form = SystemConfigurationForm(request.POST, instance=configuration)
        if form.is_valid():
            if not form.has_changed():
                messages.info(request, 'Không có thay đổi mới để lưu.')
                return redirect('system_settings')
            created = configuration._state.adding
            changes = []
            for field_name in form.changed_data:
                old_value = getattr(configuration, field_name)
                new_value = form.cleaned_data[field_name]
                old_display = str(old_value) if old_value not in ('', None) else '—'
                new_display = str(new_value) if new_value not in ('', None) else '—'
                changes.append(
                    f'{form.fields[field_name].label}: {old_display} → {new_display}'
                )
            saved_configuration = form.save(commit=False)
            saved_configuration.updated_by = request.user
            saved_configuration.save()
            record_system_configuration_change(
                saved_configuration,
                request.user,
                request.META.get('REMOTE_ADDR'),
                changes,
                created=created,
            )
            messages.success(request, 'Cài đặt hệ thống đã được lưu.')
            return redirect('system_settings')
    else:
        configuration = SystemConfiguration.objects.filter(pk=1).first() or SystemConfiguration()
        form = SystemConfigurationForm(instance=configuration)
    return render(request, 'accounts/system_settings.html', {
        'form': form,
        'configuration': configuration,
    })


@user_passes_test(is_administrator, login_url='/admin/login/')
def system_audit_log(request):
    form = AuditLogFilterForm(request.GET or None)
    logs = SystemAuditLog.objects.select_related('actor').all()
    if form.is_valid():
        filters = form.cleaned_data
        if filters['q']:
            query = filters['q']
            logs = logs.filter(
                Q(object_repr__icontains=query)
                | Q(description__icontains=query)
                | Q(model_name__icontains=query)
                | Q(object_pk__icontains=query)
                | Q(ip_address__icontains=query)
                | Q(actor__username__icontains=query)
                | Q(actor__first_name__icontains=query)
                | Q(actor__last_name__icontains=query)
                | Q(actor__email__icontains=query)
                | Q(actor__profile__full_name__icontains=query)
            )
        if filters['start']:
            logs = logs.filter(created_at__date__gte=filters['start'])
        if filters['end']:
            logs = logs.filter(created_at__date__lte=filters['end'])
        if filters['app']:
            logs = logs.filter(app_label=filters['app'])
        if filters['action']:
            logs = logs.filter(action=filters['action'])
        if filters['actor']:
            logs = logs.filter(actor=filters['actor'])
    else:
        logs = logs.none()

    if request.GET.get('export') == 'csv' and form.is_valid():
        import csv
        from django.http import HttpResponse
        response = HttpResponse(content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = 'attachment; filename="nhat-ky-he-thong.csv"'
        response.write('\ufeff')
        writer = csv.writer(response)
        writer.writerow(['Thời gian','Người thực hiện','Hành động','Phân hệ','Đối tượng','Mã đối tượng','IP','Mô tả','Chi tiết thay đổi'])
        for log in logs[:5000]:
            actor = log.actor.get_full_name() or log.actor.username if log.actor_id else ''
            writer.writerow([
                timezone.localtime(log.created_at).strftime('%d/%m/%Y %H:%M:%S') if log.created_at else '',
                actor, log.get_action_display(), log.app_label, log.object_repr, log.object_pk, log.ip_address, log.description, log.changes,
            ])
        return response

    paginator = Paginator(logs, 20)
    page = paginator.get_page(request.GET.get('page'))
    today = timezone.localdate()
    metrics = SystemAuditLog.objects.aggregate(
        total=Count('pk'),
        today=Count('pk', filter=Q(created_at__date=today)),
        created=Count('pk', filter=Q(action=SystemAuditLog.Action.CREATE)),
        updated=Count('pk', filter=Q(action=SystemAuditLog.Action.UPDATE)),
        deleted=Count('pk', filter=Q(action=SystemAuditLog.Action.DELETE)),
    )
    context = {
        'form': form,
        'logs': page,
        'page_obj': page,
        'total_logs': metrics['total'],
        'today_logs': metrics['today'],
        'create_logs': metrics['created'],
        'update_logs': metrics['updated'],
        'delete_logs': metrics['deleted'],
        'action_choices': SystemAuditLog.Action.choices,
    }
    return render(request, 'accounts/system_audit_log.html', context)
