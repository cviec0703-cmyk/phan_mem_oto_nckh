import csv
from datetime import timedelta
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Exists, F, OuterRef, Q, Subquery
from django.http import FileResponse, Http404, HttpResponse, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_POST

from apps.accounts.models import SystemConfiguration, Unit
from apps.vehicles.models import Vehicle

from .forms import (
    AlertResolutionForm,
    InspectionRecordForm,
    MaintenanceCompletionForm,
    MaintenanceCostForm,
    MaintenancePlanForm,
    MaintenanceRecordCreateForm,
    RepairCompletionForm,
    RepairRequestForm,
    SparePartForm,
    TechnicalAlertForm,
    TechnicalAssessmentForm,
)
from .models import (
    InspectionRecord,
    MaintenanceCost,
    MaintenancePlan,
    MaintenanceRecord,
    RepairRecord,
    RepairRequest,
    SparePart,
    TechnicalAlert,
    TechnicalAssessment,
    inspection_result_is_passed,
)
from .services import record_inspection_readiness


TAB_NAMES = {
    'vehicles': 'Tình trạng phương tiện',
    'plans': 'Lịch bảo dưỡng',
    'repairs': 'Sửa chữa',
    'inspections': 'Đăng kiểm',
    'alerts': 'Cảnh báo kỹ thuật',
    'history': 'Lịch sử bảo dưỡng',
    'assessments': 'Đánh giá kỹ thuật',
    'costs': 'Chi phí kỹ thuật',
    'parts': 'Danh mục phụ tùng',
}
MANAGED_PLAN_STATUSES = (
    MaintenancePlan.Status.PENDING,
    MaintenancePlan.Status.IN_PROGRESS,
    MaintenancePlan.Status.OVERDUE,
)
OPEN_REPAIR_STATUSES = (
    RepairRequest.Status.PENDING,
    RepairRequest.Status.IN_PROGRESS,
    RepairRequest.Status.STARTED,
)


def _is_technical_manager(user):
    return bool(
        user.is_authenticated
        and (
            user.is_superuser
            or user.has_perm('auth.change_user')
            or user.has_perm('maintenance.change_maintenanceplan')
        )
    )


def _user_unit(user):
    profile = getattr(user, 'profile', None)
    return getattr(profile, 'unit', None)


def _vehicles_for_user(user):
    vehicles = Vehicle.objects.select_related('unit')
    if _is_technical_manager(user):
        return vehicles
    unit = _user_unit(user)
    return vehicles.filter(unit=unit) if unit else vehicles.none()


def _visible_units(user):
    if _is_technical_manager(user):
        return Unit.objects.filter(is_active=True)
    unit = _user_unit(user)
    return Unit.objects.filter(pk=unit.pk) if unit else Unit.objects.none()


def _configuration():
    return SystemConfiguration.objects.filter(pk=1).first()


def _create_due_alert(vehicle, alert_type, title, due_at, severity, source_key):
    TechnicalAlert.objects.get_or_create(
        source_key=source_key,
        defaults={
            'vehicle': vehicle,
            'alert_type': alert_type,
            'title': title,
            'due_at': due_at,
            'severity': severity,
        },
    )


def _resolve_alerts(alerts, actor, note):
    resolved_at = timezone.now()
    for alert in alerts:
        alert.is_resolved = True
        alert.resolution_note = note
        alert.resolved_by = actor
        alert.resolved_at = resolved_at
        alert.save(update_fields=['is_resolved', 'resolution_note', 'resolved_by', 'resolved_at'])


def _resolve_plan_alerts(plan, actor, note):
    _resolve_alerts(
        TechnicalAlert.objects.filter(
            vehicle=plan.vehicle,
            source_key__startswith=f'maintenance-plan:{plan.pk}:',
            is_resolved=False,
        ),
        actor,
        note,
    )


def _refresh_due_alerts(vehicles, configuration):
    today = timezone.localdate()
    maintenance_days = configuration.maintenance_alert_days if configuration else 30
    inspection_days = configuration.inspection_alert_days if configuration else 30
    inspection_window_end = today + timedelta(days=inspection_days)
    vehicle_ids = vehicles.values('pk')

    with transaction.atomic():
        overdue_plans = MaintenancePlan.objects.filter(
            vehicle_id__in=vehicle_ids,
            status=MaintenancePlan.Status.PENDING,
            planned_at__lt=today,
        )
        for plan in overdue_plans:
            plan.status = MaintenancePlan.Status.OVERDUE
            plan.save(update_fields=['status'])

        due_plans = MaintenancePlan.objects.filter(
            vehicle_id__in=vehicle_ids,
            status__in=(MaintenancePlan.Status.PENDING, MaintenancePlan.Status.OVERDUE),
            planned_at__lte=today + timedelta(days=maintenance_days),
        ).select_related('vehicle')
        for plan in due_plans.iterator():
            is_overdue = plan.planned_at < today or plan.status == MaintenancePlan.Status.OVERDUE
            title = (
                f'Kế hoạch bảo dưỡng {plan.pk} của xe {plan.vehicle.plate_number} đã quá hạn'
                if is_overdue
                else f'Xe {plan.vehicle.plate_number} sắp đến lịch bảo dưỡng'
            )
            _create_due_alert(
                plan.vehicle,
                'MAINTENANCE_OVERDUE' if is_overdue else 'MAINTENANCE_DUE',
                title,
                plan.planned_at,
                'OVERDUE' if is_overdue else 'WARNING',
                f'maintenance-plan:{plan.pk}:{plan.planned_at.isoformat()}',
            )

        latest_inspection = InspectionRecord.objects.filter(
            vehicle_id=OuterRef('vehicle_id'),
        ).order_by('-inspected_at', '-pk')
        inspections = InspectionRecord.objects.filter(
            vehicle_id__in=vehicle_ids,
        ).annotate(
            latest_record_id=Subquery(latest_inspection.values('pk')[:1]),
        ).filter(
            pk=F('latest_record_id'),
        ).select_related('vehicle')
        for inspection in inspections.iterator():
            failed = not inspection_result_is_passed(inspection.result)
            is_overdue = inspection.expiry_date < today
            if not failed and inspection.expiry_date > inspection_window_end:
                continue
            if failed:
                alert_type = 'INSPECTION_FAILED'
                title = f'Xe {inspection.vehicle.plate_number} có kết quả đăng kiểm không đạt'
                severity = 'HIGH'
            elif is_overdue:
                alert_type = 'INSPECTION_OVERDUE'
                title = f'Xe {inspection.vehicle.plate_number} đã quá hạn đăng kiểm'
                severity = 'OVERDUE'
            else:
                alert_type = 'INSPECTION_DUE'
                title = f'Xe {inspection.vehicle.plate_number} sắp đến hạn đăng kiểm'
                severity = 'WARNING'
            _create_due_alert(
                inspection.vehicle,
                alert_type,
                title,
                inspection.expiry_date,
                severity,
                f'inspection-record:{inspection.pk}',
            )


def _items_for_tab(request, tab):
    vehicles = _vehicles_for_user(request.user)
    vehicle_ids = vehicles.values('pk')
    if tab == 'vehicles':
        items = vehicles.prefetch_related(
            'inspection_records',
            'maintenance_plans',
            'maintenance_records',
            'repair_requests',
            'technical_assessments',
        )
        date_field = None
        status_values = Vehicle.Status.values
        search_fields = ('plate_number', 'code', 'vehicle_type', 'unit__name')
    elif tab == 'plans':
        items = MaintenancePlan.objects.filter(vehicle_id__in=vehicle_ids).select_related('vehicle', 'vehicle__unit', 'created_by')
        date_field = 'planned_at'
        status_values = MaintenancePlan.Status.values
        search_fields = ('content', 'service_unit', 'vehicle__plate_number', 'vehicle__code', 'vehicle__unit__name')
    elif tab == 'repairs':
        items = RepairRequest.objects.filter(vehicle_id__in=vehicle_ids).select_related('vehicle', 'vehicle__unit', 'requested_by', 'assigned_to')
        date_field = 'reported_at__date'
        status_values = RepairRequest.Status.values
        search_fields = ('description', 'vehicle__plate_number', 'vehicle__code', 'vehicle__unit__name')
    elif tab == 'inspections':
        items = InspectionRecord.objects.filter(vehicle_id__in=vehicle_ids).select_related('vehicle', 'vehicle__unit')
        date_field = 'inspected_at'
        status_values = ()
        search_fields = ('result', 'document_number', 'vehicle__plate_number', 'vehicle__code')
    elif tab == 'alerts':
        items = TechnicalAlert.objects.filter(vehicle_id__in=vehicle_ids).select_related('vehicle', 'vehicle__unit', 'resolved_by')
        date_field = 'created_at__date'
        status_values = ('OPEN', 'RESOLVED')
        search_fields = ('title', 'alert_type', 'vehicle__plate_number', 'vehicle__code')
    elif tab == 'history':
        items = MaintenanceRecord.objects.filter(vehicle_id__in=vehicle_ids).select_related('vehicle', 'vehicle__unit', 'plan', 'performed_by')
        date_field = 'performed_at'
        status_values = ()
        search_fields = ('content', 'service_unit', 'vehicle__plate_number', 'vehicle__code')
    elif tab == 'assessments':
        items = TechnicalAssessment.objects.filter(vehicle_id__in=vehicle_ids).select_related('vehicle', 'vehicle__unit', 'assessed_by')
        date_field = 'assessed_at'
        status_values = ('READY', 'NOT_READY')
        search_fields = ('condition', 'note', 'vehicle__plate_number', 'vehicle__code')
    elif tab == 'costs':
        items = MaintenanceCost.objects.filter(vehicle_id__in=vehicle_ids).select_related('vehicle', 'vehicle__unit')
        date_field = 'occurred_at'
        status_values = ()
        search_fields = ('category', 'reference', 'vehicle__plate_number', 'vehicle__code')
    else:
        items = SparePart.objects.all()
        date_field = None
        status_values = ()
        search_fields = ('code', 'name', 'unit')

    start_text = request.GET.get('start', '').strip()
    end_text = request.GET.get('end', '').strip()
    start = parse_date(start_text)
    end = parse_date(end_text)
    if date_field and start:
        items = items.filter(**{f'{date_field}__gte': start})
    elif start_text and date_field:
        messages.error(request, 'Ngày bắt đầu không hợp lệ.')
    if date_field and end:
        items = items.filter(**{f'{date_field}__lte': end})
    elif end_text and date_field:
        messages.error(request, 'Ngày kết thúc không hợp lệ.')
    if start and end and start > end:
        messages.error(request, 'Ngày bắt đầu không được sau ngày kết thúc.')
        items = items.none()

    unit_id = request.GET.get('unit', '').strip()
    if unit_id.isdigit() and _is_technical_manager(request.user):
        if tab == 'vehicles':
            items = items.filter(unit_id=int(unit_id))
        elif tab != 'parts':
            items = items.filter(vehicle__unit_id=int(unit_id))

    status = request.GET.get('status', '').strip()
    if tab == 'alerts' and status in status_values:
        items = items.filter(is_resolved=(status == 'RESOLVED'))
    elif tab == 'assessments' and status in status_values:
        items = items.filter(is_ready=(status == 'READY'))
    elif status in status_values:
        items = items.filter(status=status)

    search = request.GET.get('q', '').strip()
    if search:
        search_query = Q()
        for field in search_fields:
            search_query |= Q(**{f'{field}__icontains': search})
        items = items.filter(search_query)

    return items, {
        'start': start_text,
        'end': end_text,
        'unit': unit_id,
        'status': status,
        'q': search,
    }, status_values


@login_required(login_url='/admin/login/')
def maintenance_list(request):
    configuration = _configuration()
    vehicles = _vehicles_for_user(request.user)
    _refresh_due_alerts(vehicles, configuration)

    tab = request.GET.get('tab', 'vehicles')
    if tab not in TAB_NAMES:
        tab = 'plans'
    items, filters, status_values = _items_for_tab(request, tab)
    if tab == 'vehicles':
        status_choices = Vehicle.Status.choices
    elif tab == 'plans':
        status_choices = MaintenancePlan.Status.choices
    elif tab == 'repairs':
        status_choices = RepairRequest.Status.choices
    elif tab == 'alerts':
        status_choices = (('OPEN', 'Chưa xử lý'), ('RESOLVED', 'Đã xử lý'))
    elif tab == 'assessments':
        status_choices = (('READY', 'Đủ điều kiện'), ('NOT_READY', 'Chưa đủ điều kiện'))
    else:
        status_choices = ()
    paginator = Paginator(items, 10)
    page = paginator.get_page(request.GET.get('page'))

    selected = None
    selected_id = request.GET.get('selected', '').strip()
    if selected_id.isdigit():
        selected = get_object_or_404(vehicles, pk=int(selected_id))

    today = timezone.localdate()
    latest_assessment = TechnicalAssessment.objects.filter(
        vehicle_id=OuterRef('pk'),
    ).order_by('-assessed_at', '-pk')
    latest_inspection = InspectionRecord.objects.filter(
        vehicle_id=OuterRef('pk'),
    ).order_by('-inspected_at', '-pk')
    active_repair = RepairRequest.objects.filter(
        vehicle_id=OuterRef('pk'),
        status__in=OPEN_REPAIR_STATUSES,
    )
    eligible_vehicles = vehicles.annotate(
        latest_ready=Subquery(latest_assessment.values('is_ready')[:1]),
        latest_inspection_expiry=Subquery(latest_inspection.values('expiry_date')[:1]),
        latest_inspection_result=Subquery(latest_inspection.values('result')[:1]),
        has_open_repair=Exists(active_repair),
    ).filter(
        status__in=(Vehicle.Status.READY, Vehicle.Status.ASSIGNED),
        has_open_repair=False,
    ).filter(
        Q(latest_ready__isnull=True) | Q(latest_ready=True),
    ).filter(
        Q(latest_inspection_expiry__isnull=True) | Q(latest_inspection_expiry__gte=today),
    ).filter(
        Q(latest_inspection_result__isnull=True)
        | Q(latest_inspection_result__in=(
            'Đạt', 'Đạt yêu cầu', 'Đạt tiêu chuẩn', 'PASS', 'PASSED',
            'đạt', 'đạt yêu cầu', 'đạt tiêu chuẩn', 'pass', 'passed',
        )),
    )
    under_maintenance_ids = set(
        MaintenancePlan.objects.filter(
            vehicle_id__in=vehicles.values('pk'),
            status=MaintenancePlan.Status.IN_PROGRESS,
        ).values_list('vehicle_id', flat=True)
    )
    under_maintenance_ids.update(
        RepairRequest.objects.filter(
            vehicle_id__in=vehicles.values('pk'),
            status__in=OPEN_REPAIR_STATUSES,
        ).values_list('vehicle_id', flat=True)
    )
    under_maintenance_ids.update(vehicles.filter(status=Vehicle.Status.MAINTENANCE).values_list('pk', flat=True))
    overdue_vehicle_ids = set(
        TechnicalAlert.objects.filter(
            vehicle_id__in=vehicles.values('pk'),
            is_resolved=False,
            severity='OVERDUE',
        ).values_list('vehicle_id', flat=True)
    )
    context = {
        'items': page,
        'page_obj': page,
        'tab': tab,
        'tab_names': TAB_NAMES,
        'filters': filters,
        'status_values': status_values,
        'status_choices': status_choices,
        'units': _visible_units(request.user),
        'can_manage': _is_technical_manager(request.user),
        'total_vehicles': vehicles.count(),
        'ready_vehicles': eligible_vehicles.count(),
        'maintenance_count': len(under_maintenance_ids),
        'overdue_count': len(overdue_vehicle_ids),
        'maintenance_warning_count': TechnicalAlert.objects.filter(
            vehicle_id__in=vehicles.values('pk'),
            is_resolved=False,
            alert_type='MAINTENANCE_DUE',
        ).count(),
        'inspection_warning_count': TechnicalAlert.objects.filter(
            vehicle_id__in=vehicles.values('pk'),
            is_resolved=False,
            alert_type='INSPECTION_DUE',
        ).count(),
        'maintenance_alert_days': configuration.maintenance_alert_days if configuration else 30,
        'inspection_alert_days': configuration.inspection_alert_days if configuration else 30,
        'query_string': request.GET.copy(),
    }
    context['query_string'].pop('page', None)
    context['query_string'] = context['query_string'].urlencode()
    if selected:
        context.update({
            'selected': selected,
            'selected_plans': selected.maintenance_plans.order_by('-planned_at')[:5],
            'selected_records': selected.maintenance_records.select_related('performed_by')[:5],
            'selected_inspections': selected.inspection_records.all()[:5],
            'selected_assessments': selected.technical_assessments.select_related('assessed_by')[:5],
            'selected_repairs': selected.repair_requests.select_related('requested_by')[:5],
            'selected_alerts': selected.technical_alerts.all()[:5],
        })
    if tab == 'vehicles':
        vehicle_rows = []
        for vehicle in page.object_list:
            inspections = list(vehicle.inspection_records.all())
            plans = list(vehicle.maintenance_plans.all())
            records = list(vehicle.maintenance_records.all())
            assessments = list(vehicle.technical_assessments.all())
            open_repairs = any(repair.status in OPEN_REPAIR_STATUSES for repair in vehicle.repair_requests.all())
            upcoming_plan = next(
                (plan for plan in plans if plan.status in MANAGED_PLAN_STATUSES),
                None,
            )
            vehicle_rows.append({
                'vehicle': vehicle,
                'inspection': inspections[0] if inspections else None,
                'plan': upcoming_plan,
                'record': records[0] if records else None,
                'assessment': assessments[0] if assessments else None,
                'has_open_repair': open_repairs,
            })
        context['vehicle_rows'] = vehicle_rows
    return render(request, 'maintenance/maintenance_list.html', context)


def _manager_forbidden(request):
    if _is_technical_manager(request.user):
        return None
    return HttpResponseForbidden('Bạn không có quyền quản lý nghiệp vụ kỹ thuật.')


def _redirect_tab(tab):
    return redirect(f'/maintenance/?tab={tab}')


@login_required(login_url='/admin/login/')
def maintenance_plan_create(request):
    forbidden = _manager_forbidden(request)
    if forbidden:
        return forbidden
    form = MaintenancePlanForm(request.POST or None, vehicles=_vehicles_for_user(request.user))
    if request.method == 'POST' and form.is_valid():
        plan = form.save(commit=False)
        plan.created_by = request.user
        plan.save()
        messages.success(request, 'Đã tạo lịch bảo dưỡng.')
        return _redirect_tab('plans')
    return render(request, 'maintenance/form.html', {
        'form': form,
        'heading': 'Tạo lịch bảo dưỡng',
        'submit_label': 'Lưu lịch bảo dưỡng',
    })


@login_required(login_url='/admin/login/')
def maintenance_plan_edit(request, plan_id):
    forbidden = _manager_forbidden(request)
    if forbidden:
        return forbidden
    plan = get_object_or_404(
        MaintenancePlan.objects.select_related('vehicle').filter(vehicle__in=_vehicles_for_user(request.user)),
        pk=plan_id,
    )
    if plan.status not in (MaintenancePlan.Status.PENDING, MaintenancePlan.Status.OVERDUE):
        messages.error(request, 'Chỉ lịch đang chờ hoặc quá hạn mới được chỉnh sửa.')
        return _redirect_tab('plans')
    form = MaintenancePlanForm(
        request.POST or None,
        instance=plan,
        vehicles=_vehicles_for_user(request.user),
    )
    if request.method == 'POST' and form.is_valid():
        old_date = plan.planned_at
        old_vehicle_id = plan.vehicle_id
        updated_plan = form.save()
        if old_date != updated_plan.planned_at or old_vehicle_id != updated_plan.vehicle_id:
            _resolve_alerts(
                TechnicalAlert.objects.filter(
                    source_key=f'maintenance-plan:{plan.pk}:{old_date.isoformat()}',
                    is_resolved=False,
                ),
                request.user,
                'Lịch bảo dưỡng đã được thay đổi.',
            )
        messages.success(request, 'Đã cập nhật lịch bảo dưỡng.')
        return _redirect_tab('plans')
    return render(request, 'maintenance/form.html', {
        'form': form,
        'heading': f'Cập nhật lịch bảo dưỡng #{plan.pk}',
        'submit_label': 'Lưu thay đổi',
    })


@login_required(login_url='/admin/login/')
@require_POST
def maintenance_plan_action(request, plan_id):
    forbidden = _manager_forbidden(request)
    if forbidden:
        return forbidden
    plan = get_object_or_404(
        MaintenancePlan.objects.select_related('vehicle').filter(vehicle__in=_vehicles_for_user(request.user)),
        pk=plan_id,
    )
    action = request.POST.get('action')
    with transaction.atomic():
        vehicle = Vehicle.objects.select_for_update().get(pk=plan.vehicle_id)
        if action == 'start' and plan.status in (MaintenancePlan.Status.PENDING, MaintenancePlan.Status.OVERDUE):
            if vehicle.status in (Vehicle.Status.IN_USE, Vehicle.Status.RETIRED):
                messages.error(request, 'Không thể bắt đầu bảo dưỡng khi phương tiện đang sử dụng hoặc đã thanh lý.')
                return _redirect_tab('plans')
            plan.status = MaintenancePlan.Status.IN_PROGRESS
            plan.save(update_fields=['status'])
            _resolve_plan_alerts(plan, request.user, 'Công việc bảo dưỡng đã bắt đầu.')
            vehicle.status = Vehicle.Status.MAINTENANCE
            vehicle.save(update_fields=['status', 'updated_at'])
            messages.success(request, 'Đã bắt đầu công việc bảo dưỡng.')
        elif action == 'cancel' and plan.status in (MaintenancePlan.Status.PENDING, MaintenancePlan.Status.OVERDUE):
            plan.status = MaintenancePlan.Status.CANCELLED
            plan.save(update_fields=['status'])
            _resolve_plan_alerts(plan, request.user, 'Lịch bảo dưỡng đã bị hủy.')
            messages.success(request, 'Đã hủy lịch bảo dưỡng.')
        else:
            messages.error(request, 'Trạng thái hiện tại không cho phép thao tác này.')
    return _redirect_tab('plans')


@login_required(login_url='/admin/login/')
def maintenance_plan_complete(request, plan_id):
    forbidden = _manager_forbidden(request)
    if forbidden:
        return forbidden
    plan = get_object_or_404(
        MaintenancePlan.objects.select_related('vehicle').filter(vehicle__in=_vehicles_for_user(request.user)),
        pk=plan_id,
    )
    if plan.status not in (MaintenancePlan.Status.IN_PROGRESS, MaintenancePlan.Status.OVERDUE):
        messages.error(request, 'Chỉ công việc đang thực hiện hoặc quá hạn mới được ghi nhận hoàn thành.')
        return _redirect_tab('plans')
    if plan.vehicle.status == Vehicle.Status.IN_USE:
        messages.error(request, 'Không thể xác nhận hoàn thành bảo dưỡng khi phương tiện đang thực hiện chuyến đi.')
        return _redirect_tab('plans')
    if plan.records.exists():
        messages.error(request, 'Lịch bảo dưỡng này đã có biên bản hoàn thành.')
        return _redirect_tab('plans')
    form = MaintenanceCompletionForm(request.POST or None, vehicle=plan.vehicle)
    if request.method == 'POST' and form.is_valid():
        with transaction.atomic():
            plan = MaintenancePlan.objects.select_for_update().get(pk=plan.pk)
            if plan.status not in (MaintenancePlan.Status.IN_PROGRESS, MaintenancePlan.Status.OVERDUE) or plan.records.exists():
                messages.error(request, 'Lịch bảo dưỡng đã được cập nhật bởi thao tác khác.')
                return _redirect_tab('plans')
            data = form.cleaned_data
            record = MaintenanceRecord.objects.create(
                plan=plan,
                vehicle=plan.vehicle,
                performed_at=data['performed_at'],
                km_at_service=data['km_at_service'],
                content=data['content'],
                service_unit=data['service_unit'],
                cost=data['cost'],
                performed_by=request.user,
            )
            plan.status = MaintenancePlan.Status.COMPLETED
            plan.save(update_fields=['status'])
            _resolve_plan_alerts(plan, request.user, 'Công việc bảo dưỡng đã hoàn thành.')
            if data['cost'] > Decimal('0'):
                MaintenanceCost.objects.create(
                    vehicle=plan.vehicle,
                    category='Bảo dưỡng',
                    amount=data['cost'],
                    occurred_at=data['performed_at'],
                    reference=f'Biên bản bảo dưỡng #{record.pk}',
                )
            if plan.vehicle.current_km < data['km_at_service']:
                plan.vehicle.current_km = data['km_at_service']
                plan.vehicle.save(update_fields=['current_km', 'updated_at'])
        messages.success(request, 'Đã lưu biên bản và hoàn thành lịch bảo dưỡng. Hãy đánh giá kỹ thuật trước khi đưa xe hoạt động lại.')
        return _redirect_tab('history')
    return render(request, 'maintenance/form.html', {
        'form': form,
        'heading': f'Hoàn thành lịch bảo dưỡng xe {plan.vehicle.plate_number}',
        'submit_label': 'Lưu biên bản bảo dưỡng',
    })


@login_required(login_url='/admin/login/')
def maintenance_record_create(request):
    forbidden = _manager_forbidden(request)
    if forbidden:
        return forbidden
    form = MaintenanceRecordCreateForm(
        request.POST or None,
        vehicles=_vehicles_for_user(request.user),
    )
    if request.method == 'POST' and form.is_valid():
        with transaction.atomic():
            record = form.save(commit=False)
            record.performed_by = request.user
            record.save()
            if record.cost > Decimal('0'):
                MaintenanceCost.objects.create(
                    vehicle=record.vehicle,
                    category='Bảo dưỡng',
                    amount=record.cost,
                    occurred_at=record.performed_at,
                    reference=f'Biên bản bảo dưỡng #{record.pk}',
                )
            if record.vehicle.current_km < record.km_at_service:
                record.vehicle.current_km = record.km_at_service
                record.vehicle.save(update_fields=['current_km', 'updated_at'])
        messages.success(request, 'Đã ghi nhận lịch sử bảo dưỡng.')
        return _redirect_tab('history')
    return render(request, 'maintenance/form.html', {
        'form': form,
        'heading': 'Ghi nhận bảo dưỡng đã thực hiện',
        'submit_label': 'Lưu biên bản',
    })


@login_required(login_url='/admin/login/')
def repair_request_create(request):
    vehicles = _vehicles_for_user(request.user)
    initial = {}
    initial_vehicle_id = request.GET.get('vehicle', '')
    if request.method == 'GET' and initial_vehicle_id.isdigit() and vehicles.filter(pk=int(initial_vehicle_id)).exists():
        initial['vehicle'] = int(initial_vehicle_id)
    form = RepairRequestForm(
        request.POST or None,
        vehicles=vehicles,
        initial=initial,
    )
    if request.method == 'POST' and form.is_valid():
        with transaction.atomic():
            repair = form.save(commit=False)
            repair.requested_by = request.user
            repair.save()
            vehicle = Vehicle.objects.select_for_update().get(pk=repair.vehicle_id)
            if vehicle.status in (Vehicle.Status.READY, Vehicle.Status.ASSIGNED):
                vehicle.status = Vehicle.Status.MAINTENANCE
                vehicle.save(update_fields=['status', 'updated_at'])
        messages.success(request, 'Đã gửi yêu cầu sửa chữa; phương tiện được giữ ở trạng thái bảo dưỡng.')
        return _redirect_tab('repairs')
    return render(request, 'maintenance/form.html', {
        'form': form,
        'heading': 'Báo hỏng / yêu cầu sửa chữa',
        'submit_label': 'Gửi yêu cầu',
    })


@login_required(login_url='/admin/login/')
def repair_request_evidence_download(request, repair_id):
    repair = get_object_or_404(
        RepairRequest.objects.filter(vehicle__in=_vehicles_for_user(request.user)),
        pk=repair_id,
    )
    if not repair.evidence:
        raise Http404('Không có ảnh đính kèm cho yêu cầu sửa chữa này.')
    return FileResponse(
        repair.evidence.open('rb'),
        as_attachment=True,
        filename=repair.evidence.name.rsplit('/', 1)[-1],
        content_type='application/octet-stream',
    )


@login_required(login_url='/admin/login/')
@require_POST
def repair_request_action(request, repair_id):
    repair = get_object_or_404(
        RepairRequest.objects.select_related('vehicle').filter(vehicle__in=_vehicles_for_user(request.user)),
        pk=repair_id,
    )
    action = request.POST.get('action')
    if action == 'cancel':
        if repair.status != RepairRequest.Status.PENDING:
            messages.error(request, 'Chỉ yêu cầu đang chờ mới được hủy.')
            return _redirect_tab('repairs')
        if not (
            _is_technical_manager(request.user)
            or repair.requested_by_id == request.user.pk
        ):
            return HttpResponseForbidden('Bạn không có quyền hủy yêu cầu này.')
        repair.status = RepairRequest.Status.CANCELLED
        repair.save(update_fields=['status'])
        messages.success(request, 'Đã hủy yêu cầu sửa chữa.')
        return _redirect_tab('repairs')

    forbidden = _manager_forbidden(request)
    if forbidden:
        return forbidden

    if action == 'receive':
        if repair.status != RepairRequest.Status.PENDING:
            messages.error(request, 'Chỉ yêu cầu đang chờ mới được tiếp nhận.')
            return _redirect_tab('repairs')
        repair.received_at = timezone.now()
        if not repair.assigned_to_id:
            repair.assigned_to = request.user
        repair.save(update_fields=['received_at', 'assigned_to'])
        messages.success(request, 'Đã tiếp nhận yêu cầu sửa chữa.')
        return _redirect_tab('repairs')

    if action != 'start' or repair.status != RepairRequest.Status.PENDING:
        messages.error(request, 'Trạng thái hiện tại không cho phép bắt đầu sửa chữa.')
        return _redirect_tab('repairs')
    with transaction.atomic():
        vehicle = Vehicle.objects.select_for_update().get(pk=repair.vehicle_id)
        if vehicle.status in (Vehicle.Status.IN_USE, Vehicle.Status.RETIRED):
            messages.error(request, 'Không thể bắt đầu sửa chữa khi phương tiện đang sử dụng hoặc đã thanh lý.')
            return _redirect_tab('repairs')
        RepairRecord.objects.create(
            request=repair,
            vehicle=vehicle,
            started_at=timezone.localdate(),
            description=repair.description,
            performed_by=request.user,
        )
        repair.status = RepairRequest.Status.IN_PROGRESS
        if not repair.received_at:
            repair.received_at = timezone.now()
        if not repair.assigned_to_id:
            repair.assigned_to = request.user
        repair.save(update_fields=['status', 'received_at', 'assigned_to'])
        vehicle.status = Vehicle.Status.MAINTENANCE
        vehicle.save(update_fields=['status', 'updated_at'])
    messages.success(request, 'Đã bắt đầu sửa chữa / xử lý sự cố.')
    return _redirect_tab('repairs')


@login_required(login_url='/admin/login/')
def repair_request_complete(request, repair_id):
    forbidden = _manager_forbidden(request)
    if forbidden:
        return forbidden
    repair = get_object_or_404(
        RepairRequest.objects.select_related('vehicle').filter(vehicle__in=_vehicles_for_user(request.user)),
        pk=repair_id,
    )
    repair_record = repair.records.filter(completed_at__isnull=True).order_by('-started_at', '-pk').first()
    if repair.status != RepairRequest.Status.IN_PROGRESS or repair_record is None:
        messages.error(request, 'Không tìm thấy hồ sơ sửa chữa đang thực hiện.')
        return _redirect_tab('repairs')
    form = RepairCompletionForm(
        request.POST or None,
        started_at=repair_record.started_at,
    )
    if request.method == 'POST' and form.is_valid():
        data = form.cleaned_data
        resolution_note = (data.get('resolution_note') or '').strip()
        with transaction.atomic():
            repair_record = RepairRecord.objects.select_for_update().get(pk=repair_record.pk)
            if repair_record.completed_at is not None:
                messages.error(request, 'Hồ sơ sửa chữa đã được hoàn tất.')
                return _redirect_tab('repairs')
            repair_record.completed_at = data['completed_at']
            repair_record.description = data['description']
            repair_record.cost = data['cost']
            repair_record.performed_by = request.user
            repair_record.save(update_fields=['completed_at', 'description', 'cost', 'performed_by'])
            repair.status = RepairRequest.Status.COMPLETED
            repair.completed_at = timezone.now()
            repair.resolution_note = resolution_note or data['description']
            repair.save(update_fields=['status', 'completed_at', 'resolution_note'])
            if data['cost'] > Decimal('0'):
                MaintenanceCost.objects.create(
                    vehicle=repair.vehicle,
                    category='Sửa chữa',
                    amount=data['cost'],
                    occurred_at=data['completed_at'],
                    reference=f'Biên bản sửa chữa #{repair_record.pk}',
                )
            vehicle = Vehicle.objects.select_for_update().get(pk=repair.vehicle_id)
            has_open_repair = RepairRequest.objects.filter(
                vehicle_id=vehicle.pk,
                status__in=OPEN_REPAIR_STATUSES,
            ).exclude(pk=repair.pk).exists()
            has_open_plan = MaintenancePlan.objects.filter(
                vehicle_id=vehicle.pk,
                status__in=MANAGED_PLAN_STATUSES,
            ).exists()
            latest_failed_assessment = TechnicalAssessment.objects.filter(
                vehicle_id=vehicle.pk,
                is_ready=False,
            ).order_by('-assessed_at', '-pk').first()
            latest_ready_assessment = TechnicalAssessment.objects.filter(
                vehicle_id=vehicle.pk,
                is_ready=True,
            ).order_by('-assessed_at', '-pk').first()
            blocked_by_assessment = bool(
                latest_failed_assessment
                and (not latest_ready_assessment or latest_failed_assessment.pk > latest_ready_assessment.pk)
            )
            if vehicle.status != Vehicle.Status.RETIRED and not has_open_repair and not has_open_plan and not blocked_by_assessment:
                vehicle.status = Vehicle.Status.READY
                vehicle.save(update_fields=['status', 'updated_at'])
                # resolve related active technical alerts for this vehicle's repair issue
                TechnicalAlert.objects.filter(
                    vehicle_id=vehicle.pk,
                    is_resolved=False,
                    alert_type__in=['REPAIR_REQUEST', 'USAGE_INCIDENT'],
                ).update(
                    is_resolved=True,
                    resolved_at=timezone.now(),
                    resolved_by=request.user,
                    resolution_note='Đã nghiệm thu sửa chữa và đưa xe về sẵn sàng.',
                )
        messages.success(request, 'Đã nghiệm thu/hoàn thành sửa chữa. Trạng thái xe được cập nhật tự động khi không còn hạng mục đang mở.')
        return _redirect_tab('history')
    return render(request, 'maintenance/form.html', {
        'form': form,
        'heading': f'Hoàn thành sửa chữa xe {repair.vehicle.plate_number}',
        'submit_label': 'Lưu biên bản sửa chữa',
    })


@login_required(login_url='/admin/login/')
def inspection_create(request):
    forbidden = _manager_forbidden(request)
    if forbidden:
        return forbidden
    form = InspectionRecordForm(request.POST or None, vehicles=_vehicles_for_user(request.user))
    if request.method == 'POST' and form.is_valid():
        with transaction.atomic():
            inspection = form.save()
            record_inspection_readiness(inspection, request.user)
        messages.success(request, f'Đã ghi nhận đăng kiểm cho xe {inspection.vehicle.plate_number}.')
        return _redirect_tab('inspections')
    return render(request, 'maintenance/form.html', {
        'form': form,
        'heading': 'Ghi nhận đăng kiểm',
        'submit_label': 'Lưu kết quả đăng kiểm',
    })


@login_required(login_url='/admin/login/')
def assessment_create(request):
    forbidden = _manager_forbidden(request)
    if forbidden:
        return forbidden
    form = TechnicalAssessmentForm(request.POST or None, vehicles=_vehicles_for_user(request.user))
    if request.method == 'POST' and form.is_valid():
        with transaction.atomic():
            assessment = form.save(commit=False)
            assessment.assessed_by = request.user
            assessment.save()
            vehicle = Vehicle.objects.select_for_update().get(pk=assessment.vehicle_id)
            if vehicle.status != Vehicle.Status.IN_USE:
                if not assessment.is_ready:
                    vehicle.status = Vehicle.Status.MAINTENANCE
                elif vehicle.status == Vehicle.Status.MAINTENANCE:
                    has_open_repair = RepairRequest.objects.filter(
                        vehicle=vehicle,
                        status__in=OPEN_REPAIR_STATUSES,
                    ).exists()
                    has_active_plan = MaintenancePlan.objects.filter(
                        vehicle=vehicle,
                        status__in=(MaintenancePlan.Status.IN_PROGRESS, MaintenancePlan.Status.OVERDUE),
                    ).exists()
                    latest_inspection = vehicle.inspection_records.order_by('-inspected_at', '-pk').first()
                    inspection_valid = (
                        not latest_inspection
                        or (
                            latest_inspection.expiry_date >= timezone.localdate()
                            and inspection_result_is_passed(latest_inspection.result)
                        )
                    )
                    if not has_open_repair and not has_active_plan and inspection_valid:
                        vehicle.status = Vehicle.Status.READY
                vehicle.save(update_fields=['status', 'updated_at'])
        messages.success(request, 'Đã lưu đánh giá kỹ thuật.')
        return _redirect_tab('assessments')
    return render(request, 'maintenance/form.html', {
        'form': form,
        'heading': 'Đánh giá tình trạng kỹ thuật',
        'submit_label': 'Lưu đánh giá',
    })


@login_required(login_url='/admin/login/')
def technical_alert_create(request):
    forbidden = _manager_forbidden(request)
    if forbidden:
        return forbidden
    form = TechnicalAlertForm(request.POST or None, vehicles=_vehicles_for_user(request.user))
    if request.method == 'POST' and form.is_valid():
        alert = form.save()
        messages.success(request, 'Đã tạo cảnh báo kỹ thuật.')
        return _redirect_tab('alerts')
    return render(request, 'maintenance/form.html', {
        'form': form,
        'heading': 'Tạo cảnh báo kỹ thuật',
        'submit_label': 'Tạo cảnh báo',
    })


@login_required(login_url='/admin/login/')
@require_POST
def technical_alert_resolve(request, alert_id):
    forbidden = _manager_forbidden(request)
    if forbidden:
        return forbidden
    alert = get_object_or_404(
        TechnicalAlert.objects.filter(vehicle__in=_vehicles_for_user(request.user)),
        pk=alert_id,
    )
    if alert.is_resolved:
        messages.info(request, 'Cảnh báo đã được xử lý trước đó.')
        return _redirect_tab('alerts')
    form = AlertResolutionForm(request.POST)
    if not form.is_valid():
        messages.error(request, form.errors.as_text())
        return _redirect_tab('alerts')
    alert.is_resolved = True
    alert.resolution_note = form.cleaned_data['resolution_note']
    alert.resolved_by = request.user
    alert.resolved_at = timezone.now()
    alert.save(update_fields=['is_resolved', 'resolution_note', 'resolved_by', 'resolved_at'])
    messages.success(request, 'Đã ghi nhận xử lý cảnh báo.')
    return _redirect_tab('alerts')


@login_required(login_url='/admin/login/')
def maintenance_cost_create(request):
    forbidden = _manager_forbidden(request)
    if forbidden:
        return forbidden
    form = MaintenanceCostForm(request.POST or None, vehicles=_vehicles_for_user(request.user))
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Đã ghi nhận chi phí kỹ thuật.')
        return _redirect_tab('costs')
    return render(request, 'maintenance/form.html', {
        'form': form,
        'heading': 'Ghi nhận chi phí kỹ thuật',
        'submit_label': 'Lưu chi phí',
    })


@login_required(login_url='/admin/login/')
def spare_part_create(request):
    forbidden = _manager_forbidden(request)
    if forbidden:
        return forbidden
    form = SparePartForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        try:
            form.save()
        except IntegrityError:
            form.add_error('code', 'Mã phụ tùng đã tồn tại.')
        else:
            messages.success(request, 'Đã thêm phụ tùng vào danh mục.')
            return _redirect_tab('parts')
    return render(request, 'maintenance/form.html', {
        'form': form,
        'heading': 'Thêm phụ tùng',
        'submit_label': 'Lưu phụ tùng',
    })


@login_required(login_url='/admin/login/')
def spare_part_edit(request, part_id):
    forbidden = _manager_forbidden(request)
    if forbidden:
        return forbidden
    part = get_object_or_404(SparePart, pk=part_id)
    form = SparePartForm(request.POST or None, instance=part)
    if request.method == 'POST' and form.is_valid():
        try:
            form.save()
        except IntegrityError:
            form.add_error('code', 'Mã phụ tùng đã tồn tại.')
        else:
            messages.success(request, 'Đã cập nhật thông tin phụ tùng.')
            return _redirect_tab('parts')
    return render(request, 'maintenance/form.html', {
        'form': form,
        'heading': f'Cập nhật phụ tùng {part.code}',
        'submit_label': 'Lưu thay đổi',
    })


@login_required(login_url='/admin/login/')
def maintenance_export(request):
    tab = request.GET.get('tab', 'plans')
    if tab not in TAB_NAMES:
        tab = 'plans'
    items, _filters, _status_values = _items_for_tab(request, tab)
    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="maintenance-{tab}.csv"'
    response.write('\ufeff')
    writer = csv.writer(response)
    if tab == 'vehicles':
        writer.writerow(['Mã xe', 'Biển số', 'Loại xe', 'Đơn vị', 'Trạng thái', 'Số km hiện tại'])
        rows = items.select_related('unit').prefetch_related(None)
        def row_values(item):
            return (item.code, item.plate_number, item.vehicle_type, item.unit.name, item.get_status_display(), item.current_km)
    elif tab == 'plans':
        writer.writerow(['Mã lịch', 'Biển số', 'Đơn vị', 'Ngày dự kiến', 'Km dự kiến', 'Nội dung', 'Đơn vị thực hiện', 'Chi phí dự kiến', 'Trạng thái'])
        rows = items.select_related('vehicle', 'vehicle__unit')
        def row_values(item):
            return (
                item.pk, item.vehicle.plate_number, item.vehicle.unit.name, item.planned_at,
                item.planned_km, item.content, item.service_unit, item.estimated_cost, item.get_status_display(),
            )
    elif tab == 'repairs':
        writer.writerow(['Mã yêu cầu', 'Biển số', 'Đơn vị', 'Thời gian báo', 'Nội dung', 'Trạng thái', 'Người báo'])
        rows = items.select_related('vehicle', 'vehicle__unit', 'requested_by')
        def row_values(item):
            return (
                item.pk, item.vehicle.plate_number, item.vehicle.unit.name, item.reported_at,
                item.description, item.get_status_display(), item.requested_by.get_username() if item.requested_by_id else '',
            )
    elif tab == 'inspections':
        writer.writerow(['Biển số', 'Đơn vị', 'Ngày đăng kiểm', 'Hạn đăng kiểm', 'Kết quả', 'Số chứng từ'])
        rows = items.select_related('vehicle', 'vehicle__unit')
        def row_values(item):
            return (item.vehicle.plate_number, item.vehicle.unit.name, item.inspected_at, item.expiry_date, item.result, item.document_number)
    elif tab == 'alerts':
        writer.writerow(['Biển số', 'Đơn vị', 'Loại', 'Tiêu đề', 'Mức độ', 'Hạn xử lý', 'Trạng thái', 'Ghi chú xử lý'])
        rows = items.select_related('vehicle', 'vehicle__unit')
        def row_values(item):
            return (
                item.vehicle.plate_number, item.vehicle.unit.name, item.alert_type, item.title,
                item.severity, item.due_at, 'Đã xử lý' if item.is_resolved else 'Chưa xử lý', item.resolution_note,
            )
    elif tab == 'history':
        writer.writerow(['Biển số', 'Đơn vị', 'Ngày thực hiện', 'Số km', 'Nội dung', 'Đơn vị thực hiện', 'Chi phí'])
        rows = items.select_related('vehicle', 'vehicle__unit')
        def row_values(item):
            return (item.vehicle.plate_number, item.vehicle.unit.name, item.performed_at, item.km_at_service, item.content, item.service_unit, item.cost)
    elif tab == 'assessments':
        writer.writerow(['Biển số', 'Đơn vị', 'Ngày đánh giá', 'Tình trạng', 'Đủ điều kiện', 'Ghi chú'])
        rows = items.select_related('vehicle', 'vehicle__unit')
        def row_values(item):
            return (item.vehicle.plate_number, item.vehicle.unit.name, item.assessed_at, item.condition, 'Có' if item.is_ready else 'Không', item.note)
    elif tab == 'costs':
        writer.writerow(['Biển số', 'Đơn vị', 'Danh mục', 'Ngày phát sinh', 'Số tiền', 'Tham chiếu'])
        rows = items.select_related('vehicle', 'vehicle__unit')
        def row_values(item):
            return (item.vehicle.plate_number, item.vehicle.unit.name, item.category, item.occurred_at, item.amount, item.reference)
    else:
        writer.writerow(['Mã phụ tùng', 'Tên phụ tùng', 'Đơn vị tính', 'Đơn giá'])
        rows = items
        def row_values(item):
            return (item.code, item.name, item.unit, item.unit_price)

    for item in rows.iterator():
        writer.writerow(_safe_csv_value(value) for value in row_values(item))
    return response


def _safe_csv_value(value):
    text = '' if value is None else str(value)
    if text.startswith(('=', '+', '-', '@', '\t', '\r')):
        return "'" + text
    return text
