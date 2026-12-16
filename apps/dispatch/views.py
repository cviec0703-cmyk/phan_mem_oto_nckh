import csv

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import F, Q
from django.http import HttpResponse, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date

from apps.accounts.models import Unit
from apps.finance.models import FuelAllocation
from apps.maintenance.models import (
    InspectionRecord,
    MaintenancePlan,
    RepairRequest,
    TechnicalAssessment,
    inspection_result_is_passed,
)
from apps.operations.models import (
    DriverNotification,
    DriverSuggestion,
    TripLog,
    UsageAlert,
    VehicleMileage,
    VehicleTrip,
)
from apps.vehicles.models import Vehicle

from .forms import (
    DispatchApprovalForm,
    DispatchAssignmentForm,
    DispatchFinishForm,
    DispatchRequestForm,
    DispatchStartForm,
    DriverSuggestionReviewForm,
)
from .models import (
    DispatchApproval,
    DispatchHistory,
    DispatchOrder,
    Driver,
    DriverAssignment,
    InterUnitSupportEvent,
    InterUnitSupportRequest,
    VehicleAssignment,
)


RESERVED_STATUSES = (DispatchOrder.Status.PENDING, DispatchOrder.Status.APPROVED)
ACTIVE_STATUSES = (
    DispatchOrder.Status.IN_USE,
    DispatchOrder.Status.REVIEW,
)
def _is_dispatch_manager(user):
    return bool(
        user.is_authenticated
        and (
            user.is_superuser
            or user.has_perm('auth.change_user')
            or user.has_perm('dispatch.change_dispatchorder')
        )
    )


def _user_unit(user):
    profile = getattr(user, 'profile', None)
    return getattr(profile, 'unit', None)


def _visible_units(user):
    if _is_dispatch_manager(user):
        return Unit.objects.filter(is_active=True)
    unit = _user_unit(user)
    return Unit.objects.filter(pk=unit.pk) if unit else Unit.objects.none()


def _orders_for_user(user):
    orders = DispatchOrder.objects.select_related(
        'unit',
        'vehicle',
        'requester',
        'requester__profile',
    )
    if _is_dispatch_manager(user):
        return orders
    driver = Driver.objects.filter(user=user, is_active=True).first()
    if driver:
        return orders.filter(assignment__drivers__driver=driver).distinct()
    unit = _user_unit(user)
    return orders.filter(unit=unit) if unit else orders.none()


def _filtered_orders(request):
    orders = _orders_for_user(request.user)
    start = parse_date(request.GET.get('start', ''))
    end = parse_date(request.GET.get('end', ''))
    status = request.GET.get('status', '').strip()
    unit_id = request.GET.get('unit', '').strip()
    search = request.GET.get('q', '').strip()

    if start:
        orders = orders.filter(starts_at__date__gte=start)
    if end:
        orders = orders.filter(starts_at__date__lte=end)
    if status in {value for value, _label in DispatchOrder.Status.choices}:
        orders = orders.filter(status=status)
    if unit_id.isdigit():
        orders = orders.filter(unit_id=int(unit_id))
    if search:
        orders = orders.filter(
            Q(code__icontains=search)
            | Q(purpose__icontains=search)
            | Q(reason__icontains=search)
            | Q(vehicle__plate_number__icontains=search)
            | Q(vehicle__code__icontains=search)
            | Q(assignment__vehicle__plate_number__icontains=search)
            | Q(assignment__drivers__driver__full_name__icontains=search)
        ).distinct()
    filters = {
        'start': request.GET.get('start', ''),
        'end': request.GET.get('end', ''),
        'status': status,
        'unit': unit_id,
        'q': search,
    }
    return orders, filters


def _history(order, actor, action, detail=''):
    DispatchHistory.objects.create(
        order=order,
        action=action,
        performed_by=actor,
        detail=detail,
    )


def _notify_order_drivers(order, title, message='', level='INFO', exclude_user=None):
    drivers = Driver.objects.filter(assignments__assignment__order=order).distinct()
    if exclude_user is not None:
        drivers = drivers.exclude(user=exclude_user)
    notifications = [
        DriverNotification(
            driver=driver,
            dispatch_order=order,
            title=title,
            message=message,
            level=level,
        )
        for driver in drivers
    ]
    if notifications:
        DriverNotification.objects.bulk_create(notifications)


def _assigned_drivers(order):
    return Driver.objects.filter(assignments__assignment__order=order).distinct().order_by('full_name')


def _has_schedule_conflict(order_model, vehicle, starts_at, ends_at, ignore_order=None):
    orders = order_model.objects.filter(
        Q(vehicle=vehicle) | Q(assignment__vehicle=vehicle),
    )
    if ignore_order:
        orders = orders.exclude(pk=ignore_order.pk)
    return orders.filter(
        Q(
            status__in=RESERVED_STATUSES,
            starts_at__lt=ends_at,
            ends_at__gt=starts_at,
        )
        | Q(status__in=ACTIVE_STATUSES)
    ).exists()


def _driver_has_schedule_conflict(driver, starts_at, ends_at, ignore_order=None):
    orders = DispatchOrder.objects.filter(
        assignment__drivers__driver=driver,
    )
    if ignore_order:
        orders = orders.exclude(pk=ignore_order.pk)
    return orders.filter(
        Q(
            status__in=RESERVED_STATUSES,
            starts_at__lt=ends_at,
            ends_at__gt=starts_at,
        )
        | Q(status__in=ACTIVE_STATUSES)
    ).exists()


def _vehicle_eligibility_error(vehicle, starts_at, ends_at, order=None):
    if ends_at <= starts_at:
        return 'Lịch kết thúc phải sau thời điểm bắt đầu.'
    if vehicle.status not in (Vehicle.Status.READY, Vehicle.Status.ASSIGNED):
        return 'Phương tiện hiện không ở trạng thái sẵn sàng điều động.'

    latest_assessment = TechnicalAssessment.objects.filter(vehicle=vehicle).order_by(
        '-assessed_at', '-pk'
    ).first()
    if latest_assessment and not latest_assessment.is_ready:
        return 'Đánh giá kỹ thuật gần nhất xác định phương tiện chưa đủ điều kiện hoạt động.'

    if RepairRequest.objects.filter(
        vehicle=vehicle,
        status__in=('PENDING', 'IN_PROGRESS', 'STARTED'),
    ).exists():
        return 'Phương tiện đang có yêu cầu sửa chữa chưa hoàn tất.'

    if MaintenancePlan.objects.filter(vehicle=vehicle).filter(
        Q(status__in=(MaintenancePlan.Status.IN_PROGRESS, MaintenancePlan.Status.OVERDUE))
        | Q(status=MaintenancePlan.Status.PENDING, planned_at__lt=timezone.localdate()),
    ).exists():
        return 'Phương tiện đang bảo dưỡng hoặc có lịch bảo dưỡng quá hạn.'

    latest_inspection = InspectionRecord.objects.filter(vehicle=vehicle).order_by(
        '-inspected_at', '-pk'
    ).first()
    if latest_inspection:
        if not inspection_result_is_passed(latest_inspection.result):
            return 'Kết quả đăng kiểm gần nhất không đạt; phương tiện chưa đủ điều kiện điều động.'
        if latest_inspection.expiry_date < ends_at.date():
            return 'Đăng kiểm của phương tiện hết hạn trước khi kết thúc lịch điều động.'

    if _has_schedule_conflict(DispatchOrder, vehicle, starts_at, ends_at, order):
        return 'Phương tiện đã có lịch điều động trùng thời gian hoặc đang được sử dụng.'
    return ''


def _driver_eligibility_error(driver, starts_at, ends_at, order=None):
    if not driver.is_active:
        return f'Lái xe {driver.full_name} đã ngừng hoạt động.'
    if not driver.license_code or not driver.license_expiry:
        return f'Lái xe {driver.full_name} chưa có thông tin giấy phép hợp lệ.'
    if driver.license_expiry < ends_at.date():
        return (
            f'GPLX của {driver.full_name} hết hạn ngày '
            f'{driver.license_expiry:%d/%m/%Y}, trước ngày kết thúc nhiệm vụ '
            f'{ends_at:%d/%m/%Y}. Hãy cập nhật hạn GPLX hoặc điều chỉnh '
            'thời gian kết thúc nhiệm vụ.'
        )
    if _driver_has_schedule_conflict(driver, starts_at, ends_at, order):
        return f'Lái xe {driver.full_name} đã có lịch điều động trùng thời gian hoặc đang thực hiện chuyến khác.'
    return ''


def _validate_assignment(vehicle, drivers, starts_at, ends_at, order=None):
    if not vehicle:
        if drivers:
            return 'Không thể phân công lái xe khi chưa có phương tiện.'
        return ''
    error = _vehicle_eligibility_error(vehicle, starts_at, ends_at, order)
    if error:
        return error
    if not drivers:
        return 'Cần phân công ít nhất một lái xe cho phương tiện.'
    for driver in drivers:
        error = _driver_eligibility_error(driver, starts_at, ends_at, order)
        if error:
            return error
    return ''


def _lock_drivers(drivers):
    driver_ids = [driver.pk for driver in drivers]
    if driver_ids:
        # SQLite ignores select_for_update; this no-op write serializes schedule checks there.
        Driver.objects.filter(pk__in=driver_ids).update(is_active=F('is_active'))
    return list(
        Driver.objects.select_for_update().filter(pk__in=driver_ids).order_by('pk')
    )


def _lock_vehicle(vehicle_id):
    Vehicle.objects.filter(pk=vehicle_id).update(updated_at=F('updated_at'))
    return Vehicle.objects.select_for_update().get(pk=vehicle_id)


def _save_assignment(order, vehicle, drivers, actor):
    if not vehicle:
        VehicleAssignment.objects.filter(order=order).delete()
        order.vehicle = None
        order.save(update_fields=['vehicle', 'updated_at'])
        return
    assignment, _created = VehicleAssignment.objects.get_or_create(
        order=order,
        defaults={'vehicle': vehicle, 'assigned_by': actor},
    )
    vehicle_changed = assignment.vehicle_id != vehicle.pk
    assignment.vehicle = vehicle
    assignment.assigned_by = actor
    assignment.save(update_fields=['vehicle', 'assigned_by'])
    if vehicle_changed:
        assignment.drivers.all().delete()
    else:
        assignment.drivers.exclude(driver__in=drivers).delete()
    for driver in drivers:
        driver_assignment, created = DriverAssignment.objects.get_or_create(
            assignment=assignment,
            driver=driver,
        )
        if not created and driver_assignment.status == DriverAssignment.Status.DECLINED:
            driver_assignment.status = DriverAssignment.Status.WAITING
            driver_assignment.responded_at = None
            driver_assignment.response_note = ''
            driver_assignment.save(update_fields=['status', 'responded_at', 'response_note'])
    if order.vehicle_id != vehicle.pk:
        order.vehicle = vehicle
        order.save(update_fields=['vehicle', 'updated_at'])


def _detail_context(order, active_tab='general', bound_forms=None):
    trip = VehicleTrip.objects.filter(dispatch_order=order).select_related(
        'vehicle', 'driver', 'unit'
    ).first()
    forms = bound_forms or {}
    conflicts = []
    if order.vehicle_id and order.starts_at and order.ends_at:
        conflicts = list(
            DispatchOrder.objects.filter(
                vehicle_id=order.vehicle_id,
                starts_at__lt=order.ends_at,
                ends_at__gt=order.starts_at,
            ).exclude(pk=order.pk).exclude(
                status__in=[DispatchOrder.Status.CANCELLED, DispatchOrder.Status.REJECTED]
            ).select_related('unit', 'requester').order_by('starts_at')[:10]
        )
    return {
        'order': order,
        'active_tab': active_tab,
        'drivers': _assigned_drivers(order),
        'approvals': order.approvals.select_related('approver'),
        'history': order.history.select_related('performed_by'),
        'trip': trip,
        'approval_form': forms.get('approval', DispatchApprovalForm()),
        'assignment_form': forms.get(
            'assignment',
            DispatchAssignmentForm(user=order.requester, unit=order.unit),
        ),
        'finish_form': forms.get('finish', DispatchFinishForm()),
        'schedule_conflicts': conflicts,
        'can_manage': False,
    }


def _render_detail(request, order, active_tab='general', bound_forms=None, status=200):
    from apps.accounts.models import SystemConfiguration
    context = _detail_context(order, active_tab, bound_forms)
    context['can_manage'] = _is_dispatch_manager(request.user)
    context['can_request'] = order.requester_id == request.user.pk
    context['is_manager'] = _is_dispatch_manager(request.user)
    context['can_approve'] = (
        order.status == DispatchOrder.Status.PENDING
        and context['is_manager']
        and order.requester_id != request.user.pk
    )
    config = SystemConfiguration.objects.filter(pk=1).first()
    context['dispatch_approval_levels'] = max(1, int(getattr(config, 'dispatch_approval_levels', 1) or 1))
    context['approved_levels_count'] = order.approvals.filter(result=DispatchApproval.Result.APPROVED).count()
    context['units'] = _visible_units(request.user)
    if not bound_forms or 'assignment' not in bound_forms:
        context['assignment_form'] = DispatchAssignmentForm(user=request.user, unit=order.unit)
    return render(request, 'dispatch/dispatch_detail.html', context, status=status)


def _can_manage_request(user, order):
    return _is_dispatch_manager(user) or order.requester_id == user.pk


def _is_assigned_driver(user, order):
    return Driver.objects.filter(
        user=user,
        is_active=True,
        assignments__assignment__order=order,
    ).exists()


def _dispatch_action_redirect(request, order, tab='assignment'):
    if request.POST.get('from_driver_app') == '1' and _is_assigned_driver(request.user, order):
        return redirect(settings.DRIVER_PORTAL_URL)
    return redirect(f'{request.path}?tab={tab}')


def _trip_code(order, started_at):
    return f'CV-{timezone.localtime(started_at).year}-{order.pk:06d}'


def _safe_csv_value(value):
    if isinstance(value, str) and value.startswith(('=', '+', '-', '@', '\t', '\r')):
        return "'" + value
    return value


@login_required(login_url='/admin/login/')
def dispatch_list(request):
    bound_suggestion_form = None
    bound_suggestion_id = None
    if request.method == 'POST':
        if request.POST.get('action') != 'review_driver_suggestion':
            return HttpResponse(status=400)
        if not _is_dispatch_manager(request.user):
            return HttpResponseForbidden()

        bound_suggestion_form = DriverSuggestionReviewForm(request.POST)
        suggestion_id = request.POST.get('suggestion_id')
        try:
            bound_suggestion_id = int(suggestion_id)
        except (TypeError, ValueError):
            bound_suggestion_id = None

        if bound_suggestion_form.is_valid():
            with transaction.atomic():
                suggestion = get_object_or_404(
                    DriverSuggestion.objects.select_for_update().filter(
                        status__in=(
                            DriverSuggestion.Status.PENDING,
                            DriverSuggestion.Status.IN_REVIEW,
                        ),
                    ),
                    pk=suggestion_id,
                )
                decision = bound_suggestion_form.cleaned_data['decision']
                suggestion.status = (
                    DriverSuggestion.Status.RESOLVED
                    if decision == 'approve'
                    else DriverSuggestion.Status.DECLINED
                )
                suggestion.admin_response = (
                    bound_suggestion_form.cleaned_data['response']
                    or (
                        'Đề xuất đã được duyệt.'
                        if decision == 'approve'
                        else ''
                    )
                )
                suggestion.reviewed_by = request.user
                suggestion.reviewed_at = timezone.now()
                suggestion.save(update_fields=(
                    'status',
                    'admin_response',
                    'reviewed_by',
                    'reviewed_at',
                    'updated_at',
                ))
                DriverNotification.objects.create(
                    driver=suggestion.driver,
                    dispatch_order=suggestion.dispatch_order,
                    title=(
                        f'Đề xuất "{suggestion.title}" đã được duyệt'
                        if decision == 'approve'
                        else f'Đề xuất "{suggestion.title}" không được duyệt'
                    ),
                    message=suggestion.admin_response or '',
                    level='SUCCESS' if decision == 'approve' else 'WARNING',
                )
            messages.success(
                request,
                'Đề xuất đã được duyệt.'
                if decision == 'approve'
                else 'Đề xuất đã được từ chối.',
            )
            return redirect(f'{reverse("dispatch_list")}#driver-suggestions')

    orders, filters = _filtered_orders(request)
    scoped_orders = _orders_for_user(request.user)
    paginator = Paginator(orders, 10)
    page = paginator.get_page(request.GET.get('page'))
    assignments_by_order = {}
    for driver_assignment in DriverAssignment.objects.filter(
        assignment__order__in=page.object_list,
    ).select_related('driver', 'assignment').order_by('driver__full_name'):
        assignments_by_order.setdefault(driver_assignment.assignment.order_id, []).append(
            driver_assignment
        )
    dispatch_rows = [
        {
            'order': order,
            'driver_assignments': assignments_by_order.get(order.pk, []),
            'index': page.start_index() + offset,
        }
        for offset, order in enumerate(page.object_list)
    ]
    retained = request.GET.copy()
    retained.pop('page', None)
    can_review_driver_suggestions = _is_dispatch_manager(request.user)
    driver_suggestions = []
    if can_review_driver_suggestions:
        driver_suggestions = list(
            DriverSuggestion.objects.filter(
                status__in=(
                    DriverSuggestion.Status.PENDING,
                    DriverSuggestion.Status.IN_REVIEW,
                ),
            ).select_related(
                'driver',
                'driver__unit',
                'dispatch_order',
            ).order_by('-created_at', '-pk')
        )
    suggestion_rows = [
        {
            'suggestion': suggestion,
            'form': (
                bound_suggestion_form
                if suggestion.pk == bound_suggestion_id and bound_suggestion_form
                else DriverSuggestionReviewForm()
            ),
        }
        for suggestion in driver_suggestions
    ]
    context = {
        'orders': page,
        'dispatch_rows': dispatch_rows,
        'page_obj': page,
        'units': _visible_units(request.user),
        'status_choices': DispatchOrder.Status.choices,
        'filters': filters,
        'filter_query': retained.urlencode(),
        'total_orders': scoped_orders.count(),
        'approved_count': scoped_orders.filter(status=DispatchOrder.Status.APPROVED).count(),
        'pending_count': scoped_orders.filter(status=DispatchOrder.Status.PENDING).count(),
        'completed_count': scoped_orders.filter(status=DispatchOrder.Status.COMPLETED).count(),
        'can_review_driver_suggestions': can_review_driver_suggestions,
        'driver_suggestion_rows': suggestion_rows,
    }
    return render(
        request,
        'dispatch/dispatch_list.html',
        context,
        status=400 if bound_suggestion_form and bound_suggestion_form.errors else 200,
    )


@login_required(login_url='/admin/login/')
@transaction.atomic
def dispatch_create(request):
    form = DispatchRequestForm(request.POST or None, user=request.user)
    if request.method == 'POST' and form.is_valid():
        order = form.save(commit=False)
        vehicle = form.cleaned_data['vehicle']
        drivers = list(form.cleaned_data['drivers'])
        error = _validate_assignment(
            vehicle,
            drivers,
            order.starts_at,
            order.ends_at,
        )
        if error:
            form.add_error('vehicle', error)
        else:
            try:
                with transaction.atomic():
                    if vehicle:
                        vehicle = _lock_vehicle(vehicle.pk)
                        drivers = _lock_drivers(drivers)
                        error = _validate_assignment(
                            vehicle,
                            drivers,
                            order.starts_at,
                            order.ends_at,
                        )
                        if error:
                            form.add_error('vehicle', error)
                    if not form.errors:
                        order.requester = request.user
                        order.status = DispatchOrder.Status.PENDING
                        order.save()
                        if vehicle:
                            _save_assignment(order, vehicle, drivers, request.user)
                        _history(
                            order,
                            request.user,
                            'Tạo và trình đề nghị',
                            f'Phương tiện: {vehicle.plate_number}' if vehicle else 'Chưa phân công phương tiện.',
                        )
            except IntegrityError:
                form.add_error('code', 'Mã đề nghị đã được sử dụng.')
            else:
                if not form.errors:
                    messages.success(request, 'Đề nghị đã được tạo và chuyển trình duyệt.')
                    return redirect('dispatch_detail', order_id=order.pk)
    return render(request, 'dispatch/dispatch_create.html', {
        'form': form,
        'heading': 'Tạo đề nghị điều động phương tiện',
        'can_manage_drivers': _is_dispatch_manager(request.user),
    })


@login_required(login_url='/admin/login/')
@transaction.atomic
def dispatch_edit(request, order_id):
    order = get_object_or_404(_orders_for_user(request.user).select_for_update(), pk=order_id)
    if not _can_manage_request(request.user, order):
        return HttpResponse(status=403)
    if order.status not in (DispatchOrder.Status.DRAFT, DispatchOrder.Status.REVISION):
        messages.error(request, 'Chỉ đề nghị nháp hoặc yêu cầu bổ sung mới được chỉnh sửa.')
        return redirect('dispatch_detail', order_id=order.pk)
    form = DispatchRequestForm(request.POST or None, instance=order, user=request.user)
    if request.method == 'GET':
        form.initial['drivers'] = list(_assigned_drivers(order).values_list('pk', flat=True))
    if request.method == 'POST' and form.is_valid():
        updated_order = form.save(commit=False)
        vehicle = form.cleaned_data['vehicle']
        drivers = list(form.cleaned_data['drivers'])
        error = _validate_assignment(vehicle, drivers, updated_order.starts_at, updated_order.ends_at, order)
        if error:
            form.add_error('vehicle', error)
        else:
            try:
                with transaction.atomic():
                    if vehicle:
                        vehicle = _lock_vehicle(vehicle.pk)
                        drivers = _lock_drivers(drivers)
                        error = _validate_assignment(vehicle, drivers, updated_order.starts_at, updated_order.ends_at, order)
                        if error:
                            form.add_error('vehicle', error)
                    elif drivers:
                        drivers = _lock_drivers(drivers)
                        error = _validate_assignment(None, drivers, updated_order.starts_at, updated_order.ends_at, order)
                        if error:
                            form.add_error('vehicle', error)
                    if not form.errors:
                        previous_status = order.status
                        updated_order.status = DispatchOrder.Status.PENDING
                        updated_order.save()
                        _save_assignment(updated_order, vehicle, drivers, request.user)
                        _history(
                            updated_order,
                            request.user,
                            'Cập nhật và trình lại đề nghị' if previous_status == DispatchOrder.Status.REVISION else 'Cập nhật đề nghị',
                        )
            except IntegrityError:
                form.add_error('code', 'Mã đề nghị đã được sử dụng.')
            else:
                if not form.errors:
                    messages.success(request, 'Đề nghị đã được cập nhật.')
                    return redirect('dispatch_detail', order_id=order.pk)
    return render(request, 'dispatch/dispatch_create.html', {
        'form': form,
        'heading': f'Chỉnh sửa đề nghị {order.code}',
        'order': order,
        'can_manage_drivers': _is_dispatch_manager(request.user),
    })


@login_required(login_url='/admin/login/')
@transaction.atomic
def dispatch_detail(request, order_id):
    order = get_object_or_404(_orders_for_user(request.user), pk=order_id)
    if request.method == 'GET':
        tab = request.GET.get('tab', 'general')
        if tab not in {'general', 'assignment', 'approvals', 'history'}:
            tab = 'general'
        return _render_detail(request, order, tab)
    order = DispatchOrder.objects.select_for_update().select_related(
        'unit', 'vehicle', 'requester', 'requester__profile'
    ).get(pk=order.pk)

    action = request.POST.get('action')
    tab = 'general'
    bound_forms = {}
    if action == 'approve':
        tab = 'approvals'
        if not _is_dispatch_manager(request.user):
            return HttpResponse(status=403)
        if order.requester_id == request.user.pk:
            return HttpResponse(status=403)
        if order.status != DispatchOrder.Status.PENDING:
            messages.error(request, 'Đề nghị không còn ở trạng thái chờ duyệt.')
            return redirect(f'{request.path}?tab=approvals')
        form = DispatchApprovalForm(request.POST)
        if not form.is_valid():
            messages.error(request, form.errors.as_text())
            return _render_detail(request, order, tab, {'approval': form}, status=400)
        assignment_drivers = list(_assigned_drivers(order))
        if not order.vehicle:
            messages.error(request, 'Cần phân công phương tiện trước khi phê duyệt.')
            return redirect(f'{request.path}?tab=assignment')
        error = _validate_assignment(
            order.vehicle,
            assignment_drivers,
            order.starts_at,
            order.ends_at,
            order,
        )
        if error:
            messages.error(request, error)
            return redirect(f'{request.path}?tab=assignment')
        result = form.cleaned_data['result']
        from apps.accounts.models import SystemConfiguration
        config = SystemConfiguration.objects.filter(pk=1).first()
        required_levels = max(1, int(getattr(config, 'dispatch_approval_levels', 1) or 1))
        approved_so_far = order.approvals.filter(result=DispatchApproval.Result.APPROVED).count()
        this_level = order.approvals.count() + 1

        if result == DispatchApproval.Result.APPROVED:
            if approved_so_far + 1 < required_levels:
                next_status = DispatchOrder.Status.PENDING
                approval_note = f'Đã duyệt cấp {approved_so_far + 1}/{required_levels}; chờ duyệt cấp tiếp theo.'
            else:
                next_status = DispatchOrder.Status.APPROVED
                approval_note = 'Đề nghị đã được duyệt đủ cấp.'
        elif result == DispatchApproval.Result.REJECTED:
            next_status = DispatchOrder.Status.REJECTED
            approval_note = 'Đề nghị bị từ chối.'
        else:
            next_status = DispatchOrder.Status.REVISION
            approval_note = 'Yêu cầu bổ sung.'

        with transaction.atomic():
            try:
                locked_vehicle = _lock_vehicle(order.vehicle_id)
            except Vehicle.DoesNotExist:
                messages.error(request, 'Phương tiện không còn tồn tại.')
                return redirect(f'{request.path}?tab=assignment')
            error = _validate_assignment(
                locked_vehicle,
                _lock_drivers(assignment_drivers),
                order.starts_at,
                order.ends_at,
                order,
            )
            if error:
                messages.error(request, error)
                return redirect(f'{request.path}?tab=assignment')
            DispatchApproval.objects.create(
                order=order,
                approver=request.user,
                result=result,
                level=this_level,
                reason=form.cleaned_data['reason'],
            )
            order.status = next_status
            order.save(update_fields=['status', 'updated_at'])
            action_label = dict(DispatchApproval.Result.choices)[result]
            detail = (form.cleaned_data['reason'] or '').strip()
            detail = (detail + ' | ' + approval_note).strip(' |')
            _history(
                order,
                request.user,
                f'{action_label} (cấp {this_level}/{required_levels})' if result == DispatchApproval.Result.APPROVED else action_label,
                detail,
            )
            try:
                from apps.accounts.signals import record_sensitive_action
                from apps.accounts.models import SystemAuditLog
                from apps.accounts.audit_context import get_audit_request_context
                actor, ip = get_audit_request_context()
                record_sensitive_action(
                    actor=actor or request.user,
                    action=SystemAuditLog.Action.UPDATE,
                    app_label='dispatch',
                    model_name='dispatchorder',
                    object_pk=order.pk,
                    object_repr=str(order),
                    description=f'Phê duyệt điều động {order.code}: {action_label} cấp {this_level}/{required_levels}',
                    changes=f'status={order.status}; result={result}; level={this_level}/{required_levels}; reason={form.cleaned_data.get("reason","")}',
                    ip_address=ip,
                )
            except Exception:
                pass
            if result == DispatchApproval.Result.APPROVED and next_status == DispatchOrder.Status.APPROVED:
                _notify_order_drivers(
                    order,
                    title=f'Đề nghị {order.code} đã được duyệt',
                    message='Nhiệm vụ của bạn đã được quản lý duyệt đủ cấp. Vui lòng xác nhận nhận nhiệm vụ nếu chưa xác nhận.',
                    level='SUCCESS',
                    exclude_user=request.user,
                )
            elif result == DispatchApproval.Result.APPROVED and next_status == DispatchOrder.Status.PENDING:
                messages.info(request, approval_note)
            elif result == DispatchApproval.Result.REJECTED:
                _notify_order_drivers(
                    order,
                    title=f'Đề nghị {order.code} bị từ chối',
                    message=form.cleaned_data['reason'] or 'Đề nghị điều động đã bị từ chối.',
                    level='WARNING',
                    exclude_user=request.user,
                )
            else:
                _notify_order_drivers(
                    order,
                    title=f'Đề nghị {order.code} cần bổ sung',
                    message=form.cleaned_data['reason'] or 'Đề nghị cần bổ sung thông tin.',
                    level='WARNING',
                    exclude_user=request.user,
                )
        messages.success(request, 'Kết quả phê duyệt đã được ghi nhận.')
        return redirect(f'{request.path}?tab=approvals')

    if action == 'assign':
        tab = 'assignment'
        if not _can_manage_request(request.user, order):
            return HttpResponse(status=403)
        if order.status not in (
            DispatchOrder.Status.DRAFT,
            DispatchOrder.Status.PENDING,
            DispatchOrder.Status.REVISION,
            DispatchOrder.Status.APPROVED,
        ):
            messages.error(request, 'Không thể thay đổi phân công sau khi chuyến đi đã bắt đầu.')
            return redirect(f'{request.path}?tab=assignment')
        form = DispatchAssignmentForm(
            request.POST,
            user=request.user,
            unit=order.unit,
        )
        if not form.is_valid():
            messages.error(request, form.errors.as_text())
            return _render_detail(request, order, tab, {'assignment': form}, status=400)
        vehicle = form.cleaned_data['vehicle']
        drivers = list(form.cleaned_data['drivers'])
        error = _validate_assignment(vehicle, drivers, order.starts_at, order.ends_at, order)
        if error:
            messages.error(request, error)
            return redirect(f'{request.path}?tab=assignment')
        try:
            with transaction.atomic():
                vehicle = _lock_vehicle(vehicle.pk)
                drivers = _lock_drivers(drivers)
                error = _validate_assignment(vehicle, drivers, order.starts_at, order.ends_at, order)
                if error:
                    messages.error(request, error)
                    return redirect(f'{request.path}?tab=assignment')
                _save_assignment(order, vehicle, drivers, request.user)
                _history(
                    order,
                    request.user,
                    'Phân công phương tiện và lái xe',
                    f'{vehicle.plate_number}; ' + ', '.join(driver.full_name for driver in drivers),
                )
                _notify_order_drivers(
                    order,
                    title=f'Bạn được phân công chuyến {order.code}',
                    message=f'Phương tiện {vehicle.plate_number}. Vui lòng kiểm tra và xác nhận nhiệm vụ.',
                    level='INFO',
                    exclude_user=request.user,
                )
        except IntegrityError:
            messages.error(request, 'Không thể lưu phân công do dữ liệu vừa thay đổi. Hãy thử lại.')
            return redirect(f'{request.path}?tab=assignment')
        messages.success(request, 'Đã lưu phân công phương tiện và lái xe.')
        return redirect(f'{request.path}?tab=assignment')

    if action == 'start':
        assigned_driver = _is_assigned_driver(request.user, order)
        if not _can_manage_request(request.user, order) and not assigned_driver:
            return HttpResponse(status=403)
        requested_km = None
        if request.POST.get('from_driver_app') == '1':
            if not assigned_driver:
                return HttpResponse(status=403)
            form = DispatchStartForm(request.POST)
            if not form.is_valid():
                messages.error(request, form.errors.as_text())
                return _dispatch_action_redirect(request, order)
            requested_km = form.cleaned_data['km_before']
        if order.status != DispatchOrder.Status.APPROVED:
            messages.error(request, 'Chỉ đề nghị đã duyệt mới được bắt đầu.')
            return _dispatch_action_redirect(request, order)
        assignment_drivers = list(_assigned_drivers(order))
        driver_assignments = list(
            DriverAssignment.objects.select_for_update()
            .filter(assignment__order=order)
            .select_related('driver')
            .order_by('driver__full_name')
        )
        accepted_assignments = [
            item for item in driver_assignments
            if item.status == DriverAssignment.Status.ACCEPTED
        ]
        if not order.vehicle or not assignment_drivers:
            messages.error(request, 'Cần phân công phương tiện và ít nhất một lái xe trước khi bắt đầu.')
            return _dispatch_action_redirect(request, order)
        if not accepted_assignments:
            messages.error(request, 'Tài xế cần xác nhận nhận nhiệm vụ trước khi bắt đầu chuyến.')
            return _dispatch_action_redirect(request, order)
        selected_assignment = accepted_assignments[0]
        if request.POST.get('from_driver_app') == '1':
            selected_assignment = next(
                (
                    item for item in accepted_assignments
                    if item.driver.user_id == request.user.pk
                ),
                None,
            )
            if selected_assignment is None:
                messages.error(request, 'Bạn cần xác nhận nhận nhiệm vụ trước khi bắt đầu chuyến.')
                return _dispatch_action_redirect(request, order)
        assignment_drivers = [item.driver for item in accepted_assignments]
        started_at = timezone.now()
        if order.starts_at > started_at:
            messages.error(request, 'Chưa đến thời gian bắt đầu theo lịch điều động.')
            return _dispatch_action_redirect(request, order)
        try:
            with transaction.atomic():
                vehicle = _lock_vehicle(order.vehicle_id)
                assignment_drivers = _lock_drivers(assignment_drivers)
                km_before = vehicle.current_km if requested_km is None else requested_km
                if km_before < vehicle.current_km:
                    messages.error(request, 'Số km khi nhận xe không được thấp hơn số km hiện tại trên hồ sơ.')
                    return _dispatch_action_redirect(request, order)
                error = _vehicle_eligibility_error(vehicle, started_at, order.ends_at, order)
                if error:
                    messages.error(request, error)
                    return _dispatch_action_redirect(request, order)
                error = next((
                    driver_error
                    for driver in assignment_drivers
                    if (driver_error := _driver_eligibility_error(
                        driver, started_at, order.ends_at, order
                    ))
                ), '')
                if error:
                    messages.error(request, error)
                    return _dispatch_action_redirect(request, order)
                driver = selected_assignment.driver
                trip, created = VehicleTrip.objects.get_or_create(
                    dispatch_order=order,
                    defaults={
                        'code': _trip_code(order, started_at),
                        'vehicle': vehicle,
                        'driver': driver,
                        'unit': order.unit,
                        'purpose': order.purpose,
                        'starts_at': started_at,
                        'ends_at': order.ends_at,
                        'km_before': km_before,
                        'status': VehicleTrip.Status.IN_PROGRESS,
                        'route_note': order.reason,
                    },
                )
                if not created:
                    messages.error(request, 'Chuyến sử dụng đã được tạo trước đó.')
                    return _dispatch_action_redirect(request, order)
                vehicle.status = Vehicle.Status.IN_USE
                vehicle.current_km = km_before
                vehicle.save(update_fields=['status', 'current_km', 'updated_at'])
                order.status = DispatchOrder.Status.IN_USE
                order.save(update_fields=['status', 'updated_at'])
                support_request = InterUnitSupportRequest.objects.filter(
                    dispatch_order=order,
                ).first()
                if support_request:
                    support_request.status = InterUnitSupportRequest.Status.IN_PROGRESS
                    support_request.save(update_fields=['status', 'updated_at'])
                    InterUnitSupportEvent.objects.create(
                        support_request=support_request,
                        action='Chuyến hỗ trợ bắt đầu',
                        actor=request.user,
                        note=f'Mã chuyến: {trip.code}; số km đầu: {km_before}.',
                    )
                VehicleMileage.objects.create(
                    trip=trip,
                    km_value=km_before,
                    is_start=True,
                )
                TripLog.objects.create(
                    trip=trip,
                    action='Bắt đầu sử dụng phương tiện',
                    detail=f'Số km đầu: {km_before}.',
                    performed_by=request.user,
                )
                _history(order, request.user, 'Bắt đầu điều động', f'Mã chuyến: {trip.code}')
        except IntegrityError:
            messages.error(request, 'Không thể bắt đầu chuyến do phương tiện hoặc lịch vừa thay đổi.')
            return _dispatch_action_redirect(request, order)
        messages.success(request, 'Đã bắt đầu chuyến đi và tạo hồ sơ sử dụng liên kết.')
        return _dispatch_action_redirect(request, order)

    if action == 'finish':
        assigned_driver = _is_assigned_driver(request.user, order)
        from_driver_app = request.POST.get('from_driver_app') == '1'
        if not _can_manage_request(request.user, order) and not assigned_driver:
            return HttpResponse(status=403)
        if from_driver_app and not assigned_driver:
            return HttpResponse(status=403)
        if order.status != DispatchOrder.Status.IN_USE:
            messages.error(request, 'Chuyến đi không ở trạng thái đang thực hiện.')
            return _dispatch_action_redirect(request, order)
        trip = VehicleTrip.objects.filter(dispatch_order=order).first()
        if not trip:
            messages.error(request, 'Không tìm thấy hồ sơ sử dụng liên kết; chưa thể xác nhận kết thúc.')
            return _dispatch_action_redirect(request, order)
        if from_driver_app and trip.driver and trip.driver.user_id != request.user.pk:
            return HttpResponse(status=403)
        form = DispatchFinishForm(request.POST)
        if not form.is_valid():
            messages.error(request, form.errors.as_text())
            if request.POST.get('from_driver_app') == '1':
                return _dispatch_action_redirect(request, order)
            return _render_detail(request, order, 'assignment', {'finish': form}, status=400)
        latest_fuel_km = FuelAllocation.objects.filter(
            trip=trip,
        ).order_by('-km', '-pk').values_list('km', flat=True).first()
        minimum_km = max(
            trip.km_before or 0,
            order.vehicle.current_km if order.vehicle else 0,
            latest_fuel_km or 0,
        )
        if form.cleaned_data['km_after'] < minimum_km:
            messages.error(
                request,
                'Số km kết thúc không thể thấp hơn số km khi nhận xe hoặc lần tiếp nhiên liệu gần nhất.',
            )
            return _dispatch_action_redirect(request, order)
        ended_at = timezone.now()
        with transaction.atomic():
            trip.km_after = form.cleaned_data['km_after']
            trip.distance_km = form.cleaned_data['km_after'] - (trip.km_before or 0)
            trip.return_condition = form.cleaned_data['return_condition']
            trip.return_status = form.cleaned_data['return_status']
            trip.ends_at = ended_at
            trip.status = VehicleTrip.Status.COMPLETED
            trip.save(update_fields=[
                'km_after',
                'distance_km',
                'return_condition',
                'return_status',
                'ends_at',
                'status',
                'updated_at',
            ])
            overdue_alerts = UsageAlert.objects.filter(
                trip=trip,
                title=f'Chuyến đi {trip.code} đã quá hạn',
                is_resolved=False,
            )
            for alert in overdue_alerts:
                alert.is_resolved = True
                alert.resolved_by = request.user
                alert.resolved_at = ended_at
                alert.save(update_fields=['is_resolved', 'resolved_by', 'resolved_at'])
            vehicle = order.vehicle
            vehicle.current_km = form.cleaned_data['km_after']
            # Vehicle status is applied when admin confirms handover (separate flow).
            vehicle.save(update_fields=['current_km', 'status', 'updated_at'])
            VehicleMileage.objects.create(
                trip=trip,
                km_value=form.cleaned_data['km_after'],
                is_start=False,
            )
            TripLog.objects.create(
                trip=trip,
                action=(
                    'Tài xế gửi cập nhật hoàn thành, chờ xác nhận bàn giao'
                    if from_driver_app
                    else 'Kết thúc hành trình, chờ bàn giao'
                ),
                detail=form.cleaned_data['return_condition'],
                performed_by=request.user,
            )
            order.status = DispatchOrder.Status.REVIEW
            order.save(update_fields=['status', 'updated_at'])
            support_request = InterUnitSupportRequest.objects.filter(
                dispatch_order=order,
            ).first()
            if support_request:
                if support_request.reimbursement_required:
                    support_request.status = InterUnitSupportRequest.Status.WAITING_CONFIRMATION
                    support_request.save(update_fields=['status', 'updated_at'])
                InterUnitSupportEvent.objects.create(
                    support_request=support_request,
                    action='Tài xế kết thúc chuyến, chờ xác nhận bàn giao',
                    actor=request.user,
                    note=f'Số km cuối: {form.cleaned_data["km_after"]}.',
                )
            _history(
                order,
                request.user,
                (
                    'Tài xế cập nhật hoàn thành, chờ xác nhận bàn giao'
                    if from_driver_app
                    else 'Kết thúc chuyến, chờ xác nhận bàn giao'
                ),
                f"Số km cuối: {form.cleaned_data['km_after']}; trạng thái xe đề xuất: {form.cleaned_data['return_status']}.",
            )
        messages.success(
            request,
            'Đã ghi nhận hoàn thành chuyến. Chờ quản trị viên xác nhận bàn giao phương tiện.'
            if from_driver_app
            else 'Đã ghi nhận kết thúc chuyến; chờ xác nhận bàn giao phương tiện.',
        )
        return _dispatch_action_redirect(request, order)

    if action == 'handover':
        if not _can_manage_request(request.user, order):
            return HttpResponse(status=403)
        if order.status != DispatchOrder.Status.REVIEW:
            messages.error(request, 'Chuyến đi chưa ở trạng thái chờ xác nhận bàn giao.')
            return redirect(request.path)
        trip = VehicleTrip.objects.filter(dispatch_order=order).first()
        if not trip or trip.km_after is None:
            messages.error(request, 'Thiếu dữ liệu kết thúc chuyến; chưa thể hoàn tất bàn giao.')
            return redirect(f'{request.path}?tab=assignment')
        confirmer_name = (request.POST.get('confirmer_name') or '').strip() or (request.user.get_full_name() or request.user.username)
        handover_note = (request.POST.get('handover_note') or '').strip()
        with transaction.atomic():
            vehicle = _lock_vehicle(order.vehicle_id)
            vehicle.status = trip.return_status
            vehicle.current_km = trip.km_after
            vehicle.save(update_fields=['status', 'current_km', 'updated_at'])
            order.status = DispatchOrder.Status.COMPLETED
            order.save(update_fields=['status', 'updated_at'])
            DriverAssignment.objects.filter(
                assignment__order=order,
            ).exclude(status=DriverAssignment.Status.DECLINED).update(
                status=DriverAssignment.Status.COMPLETED,
            )
            TripLog.objects.create(
                trip=trip,
                action='Xác nhận bàn giao phương tiện',
                detail=(
                    f'Xe chuyển sang trạng thái {vehicle.get_status_display()}. '
                    f'Người xác nhận: {confirmer_name}.'
                    + (f' Ghi chú: {handover_note}' if handover_note else '')
                ),
                performed_by=request.user,
            )
            _history(
                order,
                request.user,
                'Xác nhận bàn giao phương tiện',
                f'Tình trạng: {trip.return_condition}; trạng thái xe: {vehicle.get_status_display()}; người xác nhận: {confirmer_name}.'
                + (f' Ghi chú: {handover_note}' if handover_note else ''),
            )
            try:
                from apps.accounts.signals import record_sensitive_action
                from apps.accounts.audit_context import get_audit_request_context
                actor, ip = get_audit_request_context()
                record_sensitive_action(
                    actor=actor or request.user,
                    action=SystemAuditLog.Action.UPDATE,
                    app_label='dispatch',
                    model_name='dispatchorder',
                    object_pk=order.pk,
                    object_repr=str(order),
                    description=f'Xác nhận bàn giao {order.code}',
                    changes=f'status={order.status}; vehicle_status={vehicle.status}; km_after={trip.km_after}; confirmer={confirmer_name}; note={handover_note}',
                    ip_address=ip,
                )
            except Exception:
                pass
            support_request = InterUnitSupportRequest.objects.filter(
                dispatch_order=order,
            ).first()
            if support_request:
                support_request.status = (
                    InterUnitSupportRequest.Status.WAITING_CONFIRMATION
                    if support_request.reimbursement_required
                    else InterUnitSupportRequest.Status.COMPLETED
                )
                support_request.save(update_fields=['status', 'updated_at'])
                InterUnitSupportEvent.objects.create(
                    support_request=support_request,
                    action=(
                        'Hoàn thành chuyến hỗ trợ, chờ đối chiếu chi phí'
                        if support_request.reimbursement_required
                        else 'Hoàn thành hỗ trợ liên đơn vị'
                    ),
                    actor=request.user,
                    note=f'Đã xác nhận bàn giao xe {vehicle.plate_number}; số km cuối: {trip.km_after}.',
                )
            _notify_order_drivers(
                order,
                title=f'Bàn giao chuyến {order.code} đã được xác nhận',
                message=f'Quản trị viên đã xác nhận bàn giao. Trạng thái xe: {vehicle.get_status_display()}.',
                level='SUCCESS',
                exclude_user=request.user,
            )
        messages.success(request, 'Đã xác nhận bàn giao và hoàn tất điều động.')
        return redirect(f'{request.path}?tab=history')

    if action == 'return_handover':
        if not _can_manage_request(request.user, order):
            return HttpResponse(status=403)
        if order.status != DispatchOrder.Status.REVIEW:
            messages.error(request, 'Chỉ đơn đang chờ bàn giao mới có thể yêu cầu bổ sung.')
            return redirect(request.path)
        reason = (request.POST.get('reason') or '').strip()
        if not reason:
            messages.error(request, 'Vui lòng nhập lý do yêu cầu bổ sung bàn giao.')
            return redirect(f'{request.path}?tab=assignment')
        trip = VehicleTrip.objects.filter(dispatch_order=order).first()
        with transaction.atomic():
            order.status = DispatchOrder.Status.IN_USE
            order.save(update_fields=['status', 'updated_at'])
            if trip:
                trip.status = VehicleTrip.Status.IN_PROGRESS
                trip.ends_at = order.ends_at
                trip.save(update_fields=['status', 'ends_at', 'updated_at'])
                TripLog.objects.create(
                    trip=trip,
                    action='Admin yêu cầu bổ sung bàn giao',
                    detail=f'Lý do: {reason}',
                    performed_by=request.user,
                )
            _history(order, request.user, 'Yêu cầu bổ sung bàn giao', reason)
            try:
                from apps.accounts.signals import record_sensitive_action
                from apps.accounts.audit_context import get_audit_request_context
                actor, ip = get_audit_request_context()
                record_sensitive_action(
                    actor=actor or request.user,
                    action=SystemAuditLog.Action.UPDATE,
                    app_label='dispatch',
                    model_name='dispatchorder',
                    object_pk=order.pk,
                    object_repr=str(order),
                    description=f'Yêu cầu bổ sung bàn giao {order.code}',
                    changes=f'status={order.status}; reason={reason}',
                    ip_address=ip,
                )
            except Exception:
                pass
            _notify_order_drivers(
                order,
                title=f'Đơn {order.code} cần bổ sung bàn giao',
                message=reason,
                level='WARNING',
                exclude_user=request.user,
            )
        messages.success(request, 'Đã trả đơn về cho tài xế bổ sung thông tin bàn giao.')
        return redirect(f'{request.path}?tab=assignment')

    if action == 'cancel':
        if not _can_manage_request(request.user, order):
            return HttpResponse(status=403)
        if order.status not in (
            DispatchOrder.Status.DRAFT,
            DispatchOrder.Status.PENDING,
            DispatchOrder.Status.REVISION,
            DispatchOrder.Status.APPROVED,
        ):
            messages.error(request, 'Không thể hủy đề nghị sau khi chuyến đi đã bắt đầu hoặc đã kết thúc.')
            return redirect(request.path)
        reason = request.POST.get('reason', '').strip()
        if not reason:
            messages.error(request, 'Vui lòng ghi lý do hủy đề nghị.')
            return redirect(request.path)
        with transaction.atomic():
            order.status = DispatchOrder.Status.CANCELLED
            order.save(update_fields=['status', 'updated_at'])
            support_request = InterUnitSupportRequest.objects.filter(
                dispatch_order=order,
            ).first()
            if support_request:
                support_request.status = InterUnitSupportRequest.Status.CANCELLED
                support_request.save(update_fields=['status', 'updated_at'])
            _history(order, request.user, 'Hủy đề nghị', reason)
        messages.success(request, 'Đề nghị đã được hủy.')
        return redirect('dispatch_list')

    return HttpResponse('Thao tác không hợp lệ.', status=400)


@login_required(login_url='/admin/login/')
def dispatch_schedule(request):
    orders = _orders_for_user(request.user).filter(
        status__in=RESERVED_STATUSES + ACTIVE_STATUSES,
    ).order_by('starts_at')
    start = parse_date(request.GET.get('start', ''))
    if start:
        orders = orders.filter(starts_at__date__gte=start)
    return render(request, 'dispatch/dispatch_schedule.html', {
        'orders': orders,
        'units': _visible_units(request.user),
    })


@login_required(login_url='/admin/login/')
def dispatch_export(request):
    orders, _filters = _filtered_orders(request)
    response = HttpResponse(content_type='text/csv; charset=utf-8-sig')
    response['Content-Disposition'] = 'attachment; filename="dispatch_orders.csv"'
    writer = csv.writer(response)
    writer.writerow([
        'Mã đề nghị',
        'Đơn vị',
        'Mục đích',
        'Phương tiện',
        'Lái xe',
        'Bắt đầu',
        'Kết thúc',
        'Trạng thái',
        'Người đề nghị',
    ])
    for order in orders.iterator():
        writer.writerow([_safe_csv_value(value) for value in [
            order.code,
            order.unit.name,
            order.purpose,
            order.vehicle.plate_number if order.vehicle_id else '',
            ', '.join(_assigned_drivers(order).values_list('full_name', flat=True)),
            timezone.localtime(order.starts_at).strftime('%Y-%m-%d %H:%M'),
            timezone.localtime(order.ends_at).strftime('%Y-%m-%d %H:%M'),
            order.get_status_display(),
            order.requester.get_full_name() or order.requester.username,
        ]])
    return response


@login_required(login_url='/admin/login/')
def dispatch_print(request, order_id):
    order = get_object_or_404(_orders_for_user(request.user), pk=order_id)
    return render(request, 'dispatch/dispatch_print.html', {
        'order': order,
        'drivers': _assigned_drivers(order),
        'approvals': order.approvals.select_related('approver'),
        'trip': VehicleTrip.objects.filter(dispatch_order=order).first(),
        'today': timezone.localdate(),
    })
