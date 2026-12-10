import csv
from decimal import Decimal
from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Count, DecimalField, F, OuterRef, Q, Subquery, Sum
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.db.models.functions import TruncDate, TruncMonth
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from apps.accounts.models import SystemConfiguration, Unit, UserProfile
from apps.dispatch.models import DispatchOrder, Driver
from apps.finance.models import FuelAllocation, VehicleExpense
from apps.maintenance.models import (
    InspectionRecord,
    MaintenanceCost,
    MaintenancePlan,
    MaintenanceRecord,
    RepairRecord,
    TechnicalAlert,
    TechnicalAssessment,
)
from apps.operations.models import DriverGpsPosition, DriverSuggestion, UsageAlert, VehicleTrip
from apps.vehicles.models import Vehicle

from .forms import ReportFilterForm


def _can_review_driver_suggestions(user):
    return (
        user.is_authenticated
        and (
            user.is_superuser
            or user.has_perm('auth.change_user')
            or user.has_perm('dispatch.change_dispatchorder')
        )
    )


def _pending_driver_suggestions_for(user):
    suggestions = DriverSuggestion.objects.none()
    if not _can_review_driver_suggestions(user):
        return suggestions

    suggestions = DriverSuggestion.objects.filter(
        status__in=(
            DriverSuggestion.Status.PENDING,
            DriverSuggestion.Status.IN_REVIEW,
        ),
    ).select_related('driver', 'driver__unit').order_by('-created_at', '-pk')
    if not (
        user.is_superuser
        or user.has_perm('auth.change_user')
        or user.has_perm('dispatch.change_dispatchorder')
    ):
        unit_id = UserProfile.objects.filter(user=user).values_list('unit_id', flat=True).first()
        suggestions = suggestions.filter(driver__unit_id=unit_id) if unit_id else suggestions.none()
    return suggestions


@login_required(login_url='/admin/login/')
def dashboard(request):
    if (
        request.user.is_authenticated
        and not request.user.is_staff
        and Driver.objects.filter(user=request.user, is_active=True).exists()
    ):
        return redirect(settings.DRIVER_PORTAL_URL)

    now = timezone.localtime()
    today = timezone.localdate()
    is_administrator = (
        request.user.is_authenticated
        and (request.user.is_superuser or request.user.has_perm('auth.change_user'))
    )
    unit_id = None
    has_unit_scope = False
    if request.user.is_authenticated and not is_administrator:
        has_unit_scope = True
        unit_id = UserProfile.objects.filter(user=request.user).values_list('unit_id', flat=True).first()

    vehicles = Vehicle.objects.select_related('unit')
    if has_unit_scope:
        vehicles = vehicles.filter(unit_id=unit_id) if unit_id else vehicles.none()

    orders = DispatchOrder.objects.select_related('unit', 'vehicle').filter(
        status__in=[
            DispatchOrder.Status.PENDING,
            DispatchOrder.Status.APPROVED,
            DispatchOrder.Status.IN_USE,
        ],
    )
    pending_orders = DispatchOrder.objects.filter(status=DispatchOrder.Status.PENDING)
    pending_driver_suggestions = _pending_driver_suggestions_for(request.user)
    trips = VehicleTrip.objects.all()
    if has_unit_scope:
        orders = orders.filter(unit_id=unit_id) if unit_id else orders.none()
        pending_orders = pending_orders.filter(unit_id=unit_id) if unit_id else pending_orders.none()
        trips = trips.filter(unit_id=unit_id) if unit_id else trips.none()

    system_configuration = SystemConfiguration.objects.filter(pk=1).first()
    inspection_days = system_configuration.inspection_alert_days if system_configuration else 30
    maintenance_days = system_configuration.maintenance_alert_days if system_configuration else 30
    inspection_deadline = today + timedelta(days=inspection_days)
    maintenance_deadline = today + timedelta(days=maintenance_days)
    latest_inspection = InspectionRecord.objects.filter(
        vehicle_id=OuterRef('vehicle_id'),
    ).order_by('-inspected_at', '-pk')
    inspections_due = InspectionRecord.objects.filter(
        vehicle__in=vehicles.values('pk'),
    ).annotate(
        latest_record_id=Subquery(latest_inspection.values('pk')[:1]),
    ).filter(
        pk=F('latest_record_id'),
        expiry_date__lte=inspection_deadline,
    ).select_related('vehicle')

    technical_alerts = TechnicalAlert.objects.filter(
        is_resolved=False,
        vehicle__in=vehicles.values('pk'),
    ).select_related('vehicle').order_by('-created_at')
    usage_alerts = UsageAlert.objects.filter(
        is_resolved=False,
    ).filter(
        Q(vehicle__in=vehicles.values('pk'))
        | Q(trip__in=trips.values('pk')),
    ).select_related('vehicle', 'trip__vehicle').order_by('-created_at')
    maintenance_due = MaintenancePlan.objects.filter(
        vehicle__in=vehicles.values('pk'),
        status__in=['PENDING', 'PLANNED', 'OVERDUE'],
        planned_at__lte=maintenance_deadline,
    ).select_related('vehicle').order_by('planned_at')
    latest_assessment = TechnicalAssessment.objects.filter(
        vehicle_id=OuterRef('vehicle_id'),
    ).order_by('-assessed_at', '-pk')
    assessments_due = TechnicalAssessment.objects.filter(
        vehicle__in=vehicles.values('pk'),
    ).annotate(
        latest_record_id=Subquery(latest_assessment.values('pk')[:1]),
    ).filter(
        pk=F('latest_record_id'),
        is_ready=False,
    ).select_related('vehicle').order_by('-assessed_at')
    overdue_trips = trips.filter(status=VehicleTrip.Status.OVERDUE).select_related('vehicle').order_by('-starts_at')

    needs_attention_ids = set(technical_alerts.values_list('vehicle_id', flat=True))
    needs_attention_ids.update(inspections_due.values_list('vehicle_id', flat=True))
    needs_attention_ids.update(maintenance_due.values_list('vehicle_id', flat=True))
    needs_attention_ids.update(assessments_due.values_list('vehicle_id', flat=True))
    needs_attention_ids.update(overdue_trips.values_list('vehicle_id', flat=True))
    needs_attention_ids.update(usage_alerts.exclude(vehicle_id__isnull=True).values_list('vehicle_id', flat=True))
    needs_attention_ids.update(
        usage_alerts.exclude(trip__vehicle_id__isnull=True)
        .values_list('trip__vehicle_id', flat=True)
    )

    vehicle_types = list(
        vehicles.values('vehicle_type')
        .annotate(count=Count('id'))
        .order_by('vehicle_type')
    )
    palette = ['#3185ef', '#20b469', '#f59e42', '#7c83f4', '#e05b75', '#22a6a1']
    type_total = sum(item['count'] for item in vehicle_types)
    chart_segments = []
    current_percent = 0.0
    for index, item in enumerate(vehicle_types):
        item['color'] = palette[index % len(palette)]
        if type_total:
            item['percentage'] = round(item['count'] * 100 / type_total, 1)
            item['start_percentage'] = round(current_percent, 2)
            next_percent = current_percent + item['count'] * 100 / type_total
            item['end_percentage'] = round(next_percent, 2)
            chart_segments.append(f"{item['color']} {current_percent:.2f}% {next_percent:.2f}%")
            current_percent = next_percent
    vehicle_type_gradient = (
        f"conic-gradient({', '.join(chart_segments)})"
        if chart_segments else 'conic-gradient(#e7edf5 0 100%)'
    )

    current_days = [today - timedelta(days=offset) for offset in range(6, -1, -1)]
    previous_start = current_days[0] - timedelta(days=7)
    usage_counts = {
        row['day']: row['total']
        for row in trips.filter(
            starts_at__date__gte=previous_start,
            starts_at__date__lte=today,
        ).exclude(
            status=VehicleTrip.Status.CANCELLED,
        ).annotate(
            day=TruncDate('starts_at', tzinfo=timezone.get_current_timezone()),
        ).values('day').annotate(total=Count('id'))
    }
    current_usage = [usage_counts.get(day, 0) for day in current_days]
    previous_usage = [usage_counts.get(previous_start + timedelta(days=index), 0) for index in range(7)]
    chart_max = max(current_usage + previous_usage, default=0)
    chart_scale = chart_max or 1
    chart_x = [round(index * 700 / 6) for index in range(7)]

    def chart_y(value):
        return 168 - round(value * 140 / chart_scale)

    def chart_path(values):
        return 'M' + ' L'.join(
            f'{x} {chart_y(value)}' for x, value in zip(chart_x, values)
        )

    current_path = chart_path(current_usage)
    previous_path = chart_path(previous_usage)
    current_area_path = f'{current_path} L700 168 L0 168 Z'
    current_dots = [
        {'x': x, 'y': chart_y(value)}
        for x, value in zip(chart_x, current_usage)
    ]
    chart_day_labels = [
        {
            'label': ['T2', 'T3', 'T4', 'T5', 'T6', 'T7', 'CN'][day.weekday()],
            'value': current_usage[index],
        }
        for index, day in enumerate(current_days)
    ]
    weekday_names = ['Thứ Hai', 'Thứ Ba', 'Thứ Tư', 'Thứ Năm', 'Thứ Sáu', 'Thứ Bảy', 'Chủ Nhật']
    scheduled_orders = list(orders.filter(starts_at__gte=now).order_by('starts_at')[:3])
    schedule_title = 'Lịch công tác sắp tới'
    if not scheduled_orders:
        scheduled_orders = list(orders.filter(starts_at__lt=now).order_by('-starts_at')[:3])
        schedule_title = 'Lịch công tác gần đây'
    schedule_orders = []
    for order in scheduled_orders:
        order_time = timezone.localtime(order.starts_at)
        schedule_orders.append({
            'order': order,
            'day': order_time.strftime('%d'),
            'weekday': weekday_names[order_time.weekday()],
            'time': order_time.strftime('%H:%M'),
        })

    dashboard_alerts = []
    for inspection in inspections_due.order_by('expiry_date')[:10]:
        expired = inspection.expiry_date < today
        dashboard_alerts.append({
            'title': f"Xe {inspection.vehicle.plate_number} "
                     f"{'đã quá hạn đăng kiểm' if expired else 'sắp đến hạn đăng kiểm'}",
            'detail': f"Hạn đăng kiểm: {inspection.expiry_date.strftime('%d/%m/%Y')}",
            'class': 'warning' if expired else 'orange',
            'icon': '!',
            'sort_date': inspection.expiry_date,
            'url': '/maintenance/',
        })
    for order in pending_orders.select_related('unit', 'vehicle').order_by('-created_at')[:10]:
        dashboard_alerts.append({
            'title': f'Đề nghị điều động {order.code} đang chờ duyệt',
            'detail': f'{order.unit.name} · {order.purpose[:65]}',
            'class': 'blue-alert',
            'icon': '▤',
            'sort_date': timezone.localtime(order.created_at).date(),
            'url': '/dispatch/',
        })
    for suggestion in pending_driver_suggestions[:10]:
        dashboard_alerts.append({
            'title': f'Đề xuất từ lái xe {suggestion.driver.full_name}: {suggestion.title}',
            'detail': (
                f'{suggestion.get_category_display()} · '
                f'{timezone.localtime(suggestion.created_at).strftime("%d/%m/%Y %H:%M")}'
            ),
            'class': 'blue-alert',
            'icon': '✎',
            'sort_date': timezone.localtime(suggestion.created_at).date(),
            'suggestion_id': suggestion.pk,
            'url': f'{reverse("dispatch_list")}#driver-suggestions',
        })
    for alert in technical_alerts[:10]:
        dashboard_alerts.append({
            'title': alert.title,
            'detail': f"{alert.vehicle.plate_number} · {alert.severity}",
            'class': 'warning' if alert.severity.upper() in ['HIGH', 'CRITICAL', 'DANGER'] else 'orange',
            'icon': '⚙',
            'sort_date': alert.created_at.date(),
            'url': '/maintenance/',
        })
    for alert in usage_alerts[:10]:
        vehicle = alert.vehicle or (alert.trip.vehicle if alert.trip_id else None)
        dashboard_alerts.append({
            'title': alert.title,
            'detail': f"{vehicle.plate_number if vehicle else 'Cảnh báo sử dụng'} · {alert.created_at.strftime('%d/%m/%Y %H:%M')}",
            'class': 'orange' if alert.severity.upper() in ['HIGH', 'WARNING', 'CRITICAL'] else 'blue-alert',
            'icon': 'i',
            'sort_date': alert.created_at.date(),
            'url': '/operations/',
        })
    for plan in maintenance_due[:10]:
        dashboard_alerts.append({
            'title': f"Xe {plan.vehicle.plate_number} đến lịch bảo dưỡng",
            'detail': f"Dự kiến: {plan.planned_at.strftime('%d/%m/%Y')} · {plan.content[:65]}",
            'class': 'orange',
            'icon': '⚒',
            'sort_date': plan.planned_at,
            'url': '/maintenance/',
        })
    for assessment in assessments_due[:10]:
        dashboard_alerts.append({
            'title': f"Xe {assessment.vehicle.plate_number} chưa đạt đánh giá kỹ thuật",
            'detail': f"{assessment.condition} · {assessment.assessed_at.strftime('%d/%m/%Y')}",
            'class': 'warning',
            'icon': '!',
            'sort_date': assessment.assessed_at,
            'url': '/maintenance/',
        })
    for trip in overdue_trips[:10]:
        dashboard_alerts.append({
            'title': f"Chuyến {trip.code} đang quá hạn",
            'detail': f"{trip.vehicle.plate_number} · Kết thúc dự kiến {timezone.localtime(trip.ends_at).strftime('%d/%m/%Y %H:%M')}",
            'class': 'warning',
            'icon': '!',
            'sort_date': timezone.localtime(trip.ends_at).date(),
            'url': '/operations/',
        })
    dashboard_alerts.sort(key=lambda item: item['sort_date'], reverse=True)

    unit_statuses = list(
        vehicles.values('unit__name', 'unit__code')
        .annotate(
            total=Count('id'),
            ready=Count('id', filter=Q(status=Vehicle.Status.READY)),
            in_use=Count('id', filter=Q(status=Vehicle.Status.IN_USE)),
            maintenance=Count('id', filter=Q(status=Vehicle.Status.MAINTENANCE)),
        )
        .order_by('unit__code')[:8]
    )
    for unit in unit_statuses:
        unit['ready_percent'] = round(unit['ready'] * 100 / unit['total']) if unit['total'] else 0

    profile = UserProfile.objects.filter(user=request.user).first() if request.user.is_authenticated else None
    display_name = (
        profile.full_name if profile and profile.full_name
        else request.user.get_full_name() if request.user.is_authenticated and request.user.get_full_name()
        else request.user.username if request.user.is_authenticated
        else 'cán bộ'
    )
    position = profile.position if profile and profile.position else 'Cán bộ quản lý'
    weekday = weekday_names[now.weekday()]
    pending_driver_suggestion_count = pending_driver_suggestions.count()
    alert_count = (
        inspections_due.count()
        + technical_alerts.count()
        + usage_alerts.count()
        + maintenance_due.count()
        + assessments_due.count()
        + overdue_trips.count()
        + pending_orders.count()
        + pending_driver_suggestion_count
    )

    context = {
        'today_label': f'{weekday}, {now.strftime("%d/%m/%Y %H:%M:%S")}',
        'display_name': display_name,
        'position': position,
        'alert_count': alert_count,
        'pending_driver_suggestion_count': pending_driver_suggestion_count,
        'can_review_driver_suggestions': _can_review_driver_suggestions(request.user),
        'total_vehicles': vehicles.count(),
        'ready_vehicles': vehicles.filter(status=Vehicle.Status.READY).count(),
        'in_use_vehicles': vehicles.filter(status=Vehicle.Status.IN_USE).count(),
        'maintenance_vehicles': vehicles.filter(status=Vehicle.Status.MAINTENANCE).count(),
        'attention_vehicles': len(needs_attention_ids),
        'schedule_orders': schedule_orders,
        'schedule_title': schedule_title,
        'notification_alerts': dashboard_alerts,
        'dashboard_alerts': dashboard_alerts[:3],
        'vehicle_type_counts': vehicle_types,
        'vehicle_type_gradient': vehicle_type_gradient,
        'unit_statuses': unit_statuses[:5],
        'chart_current_path': current_path,
        'chart_previous_path': previous_path,
        'chart_area_path': current_area_path,
        'chart_dots': current_dots,
        'chart_day_labels': chart_day_labels,
        'usage_current_values': current_usage,
        'usage_previous_values': previous_usage,
        'chart_max': chart_max,
        'chart_mid_high': round(chart_max * 2 / 3),
        'chart_mid_low': round(chart_max / 3),
    }
    return render(request, 'dashboard.html', context)


@require_GET
@never_cache
def dashboard_driver_suggestion_notifications(request):
    if not request.user.is_authenticated:
        return JsonResponse({'detail': 'Vui lòng đăng nhập.'}, status=401)
    if not _can_review_driver_suggestions(request.user):
        return JsonResponse({'detail': 'Permission denied.'}, status=403)

    suggestions = _pending_driver_suggestions_for(request.user)
    items = [
        {
            'id': suggestion.pk,
            'kind': 'suggestion',
            'title': f'Đề xuất từ lái xe {suggestion.driver.full_name}: {suggestion.title}',
            'detail': (
                f'{suggestion.get_category_display()} · '
                f'{timezone.localtime(suggestion.created_at).strftime("%d/%m/%Y %H:%M")}'
            ),
            'url': f'{reverse("dispatch_list")}#driver-suggestions',
        }
        for suggestion in suggestions[:10]
    ]

    # Actionable admin notifications (medium priority: notification center)
    try:
        from apps.operations.models import UsageAttachment
        pending_attachments = UsageAttachment.objects.filter(review_status='PENDING').count()
        if pending_attachments:
            items.insert(0, {
                'id': 'pending-attachments',
                'kind': 'admin',
                'title': f'Chứng từ chờ duyệt: {pending_attachments}',
                'detail': 'Có chứng từ tài xế nộp cần quản lý/tài chính duyệt.',
                'url': '/operations/attachments/review/?status=PENDING',
            })
    except Exception:
        pass

    try:
        handover_pending = DispatchOrder.objects.filter(status=DispatchOrder.Status.REVIEW).count()
        if handover_pending:
            items.insert(0, {
                'id': 'handover-pending',
                'kind': 'admin',
                'title': f'Chuyến chờ xác nhận bàn giao: {handover_pending}',
                'detail': 'Đơn điều động đã có tài xế hoàn thành, cần admin xác nhận bàn giao.',
                'url': f'{reverse("dispatch_list")}?status=REVIEW',
            })
    except Exception:
        pass

    try:
        due_alerts = TechnicalAlert.objects.filter(is_resolved=False).count()
        if due_alerts:
            items.append({
                'id': 'technical-alerts',
                'kind': 'admin',
                'title': f'Cảnh báo kỹ thuật chưa xử lý: {due_alerts}',
                'detail': 'Kiểm tra đăng kiểm/bảo dưỡng/sự cố cần xử lý.',
                'url': '/maintenance/?tab=alerts',
            })
    except Exception:
        pass

    total = suggestions.count() + len([i for i in items if i.get('kind') == 'admin'])
    return JsonResponse({'count': total, 'items': items})


@require_GET
@never_cache
def dashboard_vehicle_gps(request):
    if not request.user.is_authenticated:
        return JsonResponse({'detail': 'Vui lòng đăng nhập để xem vị trí GPS.'}, status=401)

    is_administrator = request.user.is_superuser or request.user.has_perm('auth.change_user')
    unit_id = None
    if not is_administrator:
        unit_id = UserProfile.objects.filter(user=request.user).values_list('unit_id', flat=True).first()
        if not unit_id:
            return JsonResponse({'detail': 'Permission denied.'}, status=403)

    now = timezone.now()
    stale_before = now - timedelta(minutes=5)
    expired_positions = DriverGpsPosition.objects.filter(
        is_sharing=True,
        recorded_at__lt=stale_before,
    )
    if unit_id:
        expired_positions = expired_positions.filter(
            Q(driver__unit_id=unit_id)
            | Q(vehicle__unit_id=unit_id)
            | Q(trip__unit_id=unit_id)
        )
    expired_positions.update(
        is_sharing=False,
        vehicle=None,
        trip=None,
        latitude=None,
        longitude=None,
        accuracy_m=None,
        recorded_at=None,
        updated_at=now,
    )

    positions = DriverGpsPosition.objects.filter(
        is_sharing=True,
        recorded_at__gte=stale_before,
        driver__is_active=True,
        vehicle__isnull=False,
        trip__isnull=False,
    ).select_related('driver__unit', 'vehicle', 'trip').order_by('-recorded_at', 'driver__full_name')
    if unit_id:
        positions = positions.filter(
            Q(driver__unit_id=unit_id)
            | Q(vehicle__unit_id=unit_id)
            | Q(trip__unit_id=unit_id)
        )

    items = []
    for position in positions:
        age_seconds = max(0, int((now - position.recorded_at).total_seconds()))
        items.append({
            'driver': position.driver.full_name,
            'driver_code': position.driver.code,
            'unit': position.driver.unit.name,
            'vehicle': position.vehicle.plate_number,
            'trip': position.trip.code,
            'latitude': float(position.latitude),
            'longitude': float(position.longitude),
            'accuracy_m': float(position.accuracy_m) if position.accuracy_m is not None else None,
            'recorded_at': timezone.localtime(position.recorded_at).isoformat(),
            'age_seconds': age_seconds,
            'status': 'online' if age_seconds <= 45 else 'stale',
        })

    return JsonResponse({'positions': items, 'server_time': timezone.localtime(now).isoformat()})


def _csv_value(value):
    text = '' if value is None else str(value)
    if text.lstrip(' \t\r\n').startswith(('=', '+', '-', '@')):
        return "'" + text
    return text


def _csv_response(filename, headers):
    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    response.write('\ufeff')
    writer = csv.writer(response)
    writer.writerow(headers)
    return response, writer


def _xlsx_response(filename, headers, rows):
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = 'Bao cao'
    ws.append(headers)
    for row in rows:
        ws.append(list(row))
    response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    wb.save(response)
    return response


def _export_rows(request, base_name, headers, rows):
    fmt = (request.GET.get('export_format') or 'csv').lower()
    if fmt == 'xlsx':
        return _xlsx_response(base_name + '.xlsx', headers, rows)
    response, writer = _csv_response(base_name + '.csv', headers)
    for row in rows:
        writer.writerow(row)
    return response


def _local_datetime(value):
    return timezone.localtime(value).strftime('%d/%m/%Y %H:%M') if value else ''


def _sum_for_unit(groups, unit_id, field):
    return groups.get(unit_id, {}).get(field) or Decimal('0')


def _count_for_unit(groups, unit_id, field):
    return groups.get(unit_id, {}).get(field, 0)


@login_required(login_url='/admin/login/')
def reports(request):
    today = timezone.localdate()
    is_administrator = request.user.is_superuser or request.user.has_perm('auth.change_user')
    user_unit_id = None
    if not is_administrator:
        user_unit_id = UserProfile.objects.filter(user=request.user).values_list('unit_id', flat=True).first()

    unit_choices = Unit.objects.filter(is_active=True).order_by('code')
    report_units = Unit.objects.order_by('code')
    if not is_administrator:
        unit_choices = unit_choices.filter(pk=user_unit_id) if user_unit_id else unit_choices.none()
        report_units = report_units.filter(pk=user_unit_id) if user_unit_id else report_units.none()

    filters = request.GET.copy()
    filters.setdefault('start', today.replace(day=1).isoformat())
    filters.setdefault('end', today.isoformat())
    filter_form = ReportFilterForm(filters, units=unit_choices)
    valid = filter_form.is_valid()
    start = filter_form.cleaned_data.get('start', today.replace(day=1))
    end = filter_form.cleaned_data.get('end', today)
    selected_unit = filter_form.cleaned_data['unit'] if valid else None
    scoped_unit_id = selected_unit.pk if selected_unit else user_unit_id

    vehicles = Vehicle.objects.all()
    trips = VehicleTrip.objects.filter(starts_at__date__gte=start, starts_at__date__lte=end)
    orders = DispatchOrder.objects.filter(starts_at__date__gte=start, starts_at__date__lte=end)
    allocations = FuelAllocation.objects.filter(issued_at__gte=start, issued_at__lte=end)
    expenses = VehicleExpense.objects.filter(
        occurred_at__gte=start,
        occurred_at__lte=end,
    ).exclude(status=VehicleExpense.Status.REJECTED)
    maintenance_records = MaintenanceRecord.objects.filter(performed_at__gte=start, performed_at__lte=end)
    repair_records = RepairRecord.objects.filter(started_at__gte=start, started_at__lte=end)
    technical_costs = MaintenanceCost.objects.filter(occurred_at__gte=start, occurred_at__lte=end)

    if not valid:
        vehicles = vehicles.none()
        trips = trips.none()
        orders = orders.none()
        allocations = allocations.none()
        expenses = expenses.none()
        maintenance_records = maintenance_records.none()
        repair_records = repair_records.none()
        technical_costs = technical_costs.none()
    elif scoped_unit_id:
        vehicles = vehicles.filter(unit_id=scoped_unit_id)
        trips = trips.filter(unit_id=scoped_unit_id)
        orders = orders.filter(unit_id=scoped_unit_id)
        allocations = allocations.filter(unit_id=scoped_unit_id)
        expenses = expenses.filter(vehicle__unit_id=scoped_unit_id)
        maintenance_records = maintenance_records.filter(vehicle__unit_id=scoped_unit_id)
        repair_records = repair_records.filter(vehicle__unit_id=scoped_unit_id)
        technical_costs = technical_costs.filter(vehicle__unit_id=scoped_unit_id)
    elif not is_administrator:
        vehicles = vehicles.none()
        trips = trips.none()
        orders = orders.none()
        allocations = allocations.none()
        expenses = expenses.none()
        maintenance_records = maintenance_records.none()
        repair_records = repair_records.none()
        technical_costs = technical_costs.none()

    if selected_unit:
        report_units = report_units.filter(pk=selected_unit.pk)

    export_type = request.GET.get('export')
    export_format = (request.GET.get('export_format') or 'csv').lower()

    if valid and export_type == 'summary_pdf':
        # simple PDF summary
        try:
            from weasyprint import HTML
            html = f'''<html><head><meta charset="utf-8"><style>
            body{{font-family:DejaVu Sans, Arial, sans-serif;font-size:12px;}}
            h1{{font-size:20px;color:#163b63}} table{{width:100%;border-collapse:collapse;margin-top:10px}}
            th,td{{border:1px solid #ccc;padding:6px;text-align:left}} th{{background:#f2f6fa}}
            </style></head><body>
            <h1>Báo cáo tổng hợp quản lý phương tiện</h1>
            <p>Thời gian: {start.strftime('%d/%m/%Y')} - {end.strftime('%d/%m/%Y')}</p>
            <table>
              <tr><th>Chỉ tiêu</th><th>Giá trị</th></tr>
              <tr><td>Tổng phương tiện</td><td>{vehicles.count()}</td></tr>
              <tr><td>Tổng chuyến</td><td>{trips.count()}</td></tr>
              <tr><td>Chuyến hoàn thành</td><td>{trips.filter(status='COMPLETED').count()}</td></tr>
              <tr><td>Tổng km</td><td>{sum((t.distance_km or 0) for t in trips)}</td></tr>
              <tr><td>Tổng lít nhiên liệu</td><td>{sum((a.liters for a in allocations), 0)}</td></tr>
              <tr><td>Số bản ghi sửa chữa</td><td>{repair_records.count()}</td></tr>
              <tr><td>Số bản ghi bảo dưỡng</td><td>{maintenance_records.count()}</td></tr>
            </table>
            <p style="margin-top:20px;color:#666;">Xuất từ Phần mềm Quản lý Phương tiện Ô tô - NCKH.</p>
            </body></html>'''
            pdf = HTML(string=html).write_pdf()
            resp = HttpResponse(pdf, content_type='application/pdf')
            resp['Content-Disposition'] = 'attachment; filename="bao-cao-tong-hop.pdf"'
            return resp
        except Exception as e:
            messages.error(request, f'Không xuất được PDF: {e}')


    if valid and export_type == 'fuel':
        rows = []
        for a in allocations.select_related('unit','vehicle','trip').order_by('-issued_at','-pk'):
            rows.append([
                _csv_value(a.code), _csv_value(a.unit.name), _csv_value(a.vehicle.plate_number),
                _csv_value(a.trip.code if a.trip_id else ''), a.issued_at.strftime('%d/%m/%Y'),
                a.km, a.liters, a.unit_price, a.liters * a.unit_price, _csv_value(a.document_number),
            ])
        return _export_rows(request, 'bao-cao-nhien-lieu', ['Mã cấp phát','Đơn vị','Biển số','Chuyến','Ngày','Km','Lít','Đơn giá','Thành tiền','Chứng từ'], rows)

    if valid and export_type == 'repairs':
        rows = []
        for r in repair_records.select_related('vehicle','vehicle__unit','request').order_by('-started_at','-pk'):
            rows.append([
                _csv_value(r.vehicle.plate_number), _csv_value(r.vehicle.unit.name),
                r.started_at.strftime('%d/%m/%Y') if r.started_at else '',
                r.completed_at.strftime('%d/%m/%Y') if r.completed_at else '',
                _csv_value(r.description), r.cost,
                _csv_value(r.request.get_status_display() if r.request_id else ''),
            ])
        return _export_rows(request, 'bao-cao-sua-chua', ['Biển số','Đơn vị','Ngày bắt đầu','Ngày hoàn tất','Nội dung','Chi phí','Trạng thái yêu cầu'], rows)

    if valid and export_type == 'maintenance':
        rows = []
        for m in maintenance_records.select_related('vehicle','vehicle__unit').order_by('-performed_at','-pk'):
            rows.append([
                _csv_value(m.vehicle.plate_number), _csv_value(m.vehicle.unit.name),
                m.performed_at.strftime('%d/%m/%Y') if m.performed_at else '',
                m.km_at_service, _csv_value(m.content), _csv_value(m.service_unit), m.cost,
            ])
        return _export_rows(request, 'bao-cao-bao-duong', ['Biển số','Đơn vị','Ngày thực hiện','Km','Nội dung','Đơn vị thực hiện','Chi phí'], rows)

    if valid and export_type == 'driver_performance':
        # aggregate per driver
        from apps.dispatch.models import Driver
        drivers = Driver.objects.filter(is_active=True)
        if scoped_unit_id:
            drivers = drivers.filter(unit_id=scoped_unit_id)
        rows = []
        for d in drivers.select_related('unit'):
            d_trips = trips.filter(driver=d)
            total = d_trips.count()
            completed = d_trips.filter(status='COMPLETED').count()
            km = sum((t.distance_km or 0) for t in d_trips)
            fuel = sum((a.liters for a in allocations.filter(trip__driver=d)), 0)
            rows.append([
                _csv_value(d.code), _csv_value(d.full_name), _csv_value(d.unit.name if d.unit_id else ''),
                total, completed, km, fuel,
            ])
        return _export_rows(request, 'bao-cao-hieu-suat-tai-xe', ['Mã lái xe','Họ tên','Đơn vị','Số chuyến','Hoàn thành','Tổng km','Tổng lít nhiên liệu'], rows)

    if valid and export_type == 'vehicles':
        headers = ['Đơn vị', 'Mã phương tiện', 'Biển số', 'Loại xe', 'Trạng thái', 'Năm sản xuất', 'Số km hiện tại']
        rows = []
        for vehicle in vehicles.select_related('unit').order_by('unit__code', 'code'):
            rows.append([
                _csv_value(vehicle.unit.name),
                _csv_value(vehicle.code),
                _csv_value(vehicle.plate_number),
                _csv_value(vehicle.vehicle_type),
                vehicle.get_status_display(),
                vehicle.manufacture_year or '',
                vehicle.current_km,
            ])
        return _export_rows(request, 'bao-cao-doi-xe', headers, rows)
    if valid and export_type == 'trips':
        headers = ['Mã chuyến', 'Đơn vị', 'Biển số', 'Lái xe', 'Mục đích', 'Bắt đầu', 'Kết thúc', 'Quãng đường (km)', 'Trạng thái chuyến', 'Tình trạng bàn giao']
        rows = []
        for trip in trips.select_related('unit', 'vehicle', 'driver').order_by('starts_at', 'pk'):
            rows.append([
                _csv_value(trip.code),
                _csv_value(trip.unit.name),
                _csv_value(trip.vehicle.plate_number),
                _csv_value(trip.driver.full_name if trip.driver_id else ''),
                _csv_value(trip.purpose),
                _local_datetime(trip.starts_at),
                _local_datetime(trip.ends_at),
                trip.distance_km,
                trip.get_status_display(),
                trip.get_return_status_display(),
            ])
        return _export_rows(request, 'bao-cao-chuyen-di', headers, rows)
    if valid and export_type == 'orders':
        headers = ['Mã đề nghị', 'Đơn vị', 'Phương tiện', 'Người đề nghị', 'Mục đích', 'Bắt đầu', 'Kết thúc', 'Trạng thái']
        rows = []
        for order in orders.select_related('unit', 'vehicle', 'requester').order_by('starts_at', 'pk'):
            rows.append([
                _csv_value(order.code),
                _csv_value(order.unit.name),
                _csv_value(order.vehicle.plate_number if order.vehicle_id else ''),
                _csv_value(order.requester.get_full_name() or order.requester.username),
                _csv_value(order.purpose),
                _local_datetime(order.starts_at),
                _local_datetime(order.ends_at),
                order.get_status_display(),
            ])
        return _export_rows(request, 'bao-cao-dieu-dong', headers, rows)
    if valid and export_type == 'costs':
        response, writer = _csv_response(
            'bao-cao-chi-phi.csv',
            ['Ngày', 'Đơn vị', 'Biển số', 'Nhóm chi phí', 'Nội dung', 'Lít',
             'Số tiền (VNĐ)', 'Trạng thái', 'Chứng từ / tham chiếu'],
        )
        for allocation in allocations.select_related('unit', 'vehicle').order_by('issued_at', 'pk'):
            writer.writerow([
                allocation.issued_at.isoformat(),
                _csv_value(allocation.unit.name),
                _csv_value(allocation.vehicle.plate_number),
                'Nhiên liệu',
                _csv_value(f'Cấp phát {allocation.code}'),
                allocation.liters,
                allocation.amount,
                'Đã cấp phát',
                _csv_value(allocation.document_number),
            ])
        for expense in expenses.select_related('vehicle', 'vehicle__unit').order_by('occurred_at', 'pk'):
            writer.writerow([
                expense.occurred_at.isoformat(),
                _csv_value(expense.vehicle.unit.name),
                _csv_value(expense.vehicle.plate_number),
                'Chi phí phương tiện',
                _csv_value(expense.expense_type),
                '',
                expense.amount,
                expense.get_status_display(),
                _csv_value(expense.reference),
            ])
        for record in maintenance_records.select_related('vehicle', 'vehicle__unit').order_by('performed_at', 'pk'):
            writer.writerow([
                record.performed_at.isoformat(),
                _csv_value(record.vehicle.unit.name),
                _csv_value(record.vehicle.plate_number),
                'Bảo dưỡng',
                _csv_value(record.content),
                '',
                record.cost,
                'Đã ghi nhận',
                _csv_value(record.plan_id),
            ])
        for record in repair_records.select_related('vehicle', 'vehicle__unit').order_by('started_at', 'pk'):
            writer.writerow([
                record.started_at.isoformat(),
                _csv_value(record.vehicle.unit.name),
                _csv_value(record.vehicle.plate_number),
                'Sửa chữa',
                _csv_value(record.description),
                '',
                record.cost,
                'Đã ghi nhận',
                _csv_value(record.request_id),
            ])
        for cost in technical_costs.select_related('vehicle', 'vehicle__unit').order_by('occurred_at', 'pk'):
            writer.writerow([
                cost.occurred_at.isoformat(),
                _csv_value(cost.vehicle.unit.name),
                _csv_value(cost.vehicle.plate_number),
                'Chi phí kỹ thuật ghi sổ riêng',
                _csv_value(cost.category),
                '',
                cost.amount,
                'Đã ghi nhận',
                _csv_value(cost.reference),
            ])
        return response

    fuel_amount_expression = F('liters') * F('unit_price')
    fuel_amount_field = DecimalField(max_digits=22, decimal_places=2)

    vehicle_groups = {
        row['unit_id']: row
        for row in vehicles.values('unit_id').annotate(
            total=Count('id'),
            ready=Count('id', filter=Q(status=Vehicle.Status.READY)),
            assigned=Count('id', filter=Q(status=Vehicle.Status.ASSIGNED)),
            in_use=Count('id', filter=Q(status=Vehicle.Status.IN_USE)),
            maintenance=Count('id', filter=Q(status=Vehicle.Status.MAINTENANCE)),
            paused=Count('id', filter=Q(status=Vehicle.Status.PAUSED)),
            retired=Count('id', filter=Q(status=Vehicle.Status.RETIRED)),
        )
    }
    trip_groups = {
        row['unit_id']: row
        for row in trips.values('unit_id').annotate(
            total=Count('id'),
            completed=Count('id', filter=Q(status=VehicleTrip.Status.COMPLETED)),
            in_progress=Count('id', filter=Q(status=VehicleTrip.Status.IN_PROGRESS)),
            overdue=Count('id', filter=Q(status=VehicleTrip.Status.OVERDUE)),
            cancelled=Count('id', filter=Q(status=VehicleTrip.Status.CANCELLED)),
            distance_km=Sum('distance_km'),
        )
    }
    order_groups = {
        row['unit_id']: row
        for row in orders.values('unit_id').annotate(
            total=Count('id'),
            draft=Count('id', filter=Q(status=DispatchOrder.Status.DRAFT)),
            pending=Count('id', filter=Q(status=DispatchOrder.Status.PENDING)),
            revision=Count('id', filter=Q(status=DispatchOrder.Status.REVISION)),
            rejected=Count('id', filter=Q(status=DispatchOrder.Status.REJECTED)),
            approved=Count('id', filter=Q(status=DispatchOrder.Status.APPROVED)),
            in_use=Count('id', filter=Q(status=DispatchOrder.Status.IN_USE)),
            review=Count('id', filter=Q(status=DispatchOrder.Status.REVIEW)),
            completed=Count('id', filter=Q(status=DispatchOrder.Status.COMPLETED)),
            cancelled=Count('id', filter=Q(status=DispatchOrder.Status.CANCELLED)),
        )
    }
    fuel_groups = {
        row['unit_id']: row
        for row in allocations.values('unit_id').annotate(
            total_liters=Sum('liters'),
            fuel_cost=Sum(fuel_amount_expression, output_field=fuel_amount_field),
        )
    }

    def grouped_vehicle_amounts(queryset, amount_field):
        return {
            row['unit_id']: row
            for row in queryset.values(unit_id=F('vehicle__unit_id')).annotate(
                amount=Sum(amount_field),
                total=Count('id'),
            )
        }

    expense_groups = grouped_vehicle_amounts(expenses, 'amount')
    maintenance_groups = grouped_vehicle_amounts(maintenance_records, 'cost')
    repair_groups = grouped_vehicle_amounts(repair_records, 'cost')
    technical_groups = grouped_vehicle_amounts(technical_costs, 'amount')

    unit_rows = []
    for unit in report_units:
        unit_rows.append({
            'unit': unit,
            'vehicles': _count_for_unit(vehicle_groups, unit.pk, 'total'),
            'ready': _count_for_unit(vehicle_groups, unit.pk, 'ready'),
            'assigned': _count_for_unit(vehicle_groups, unit.pk, 'assigned'),
            'in_use': _count_for_unit(vehicle_groups, unit.pk, 'in_use'),
            'maintenance': _count_for_unit(vehicle_groups, unit.pk, 'maintenance'),
            'paused': _count_for_unit(vehicle_groups, unit.pk, 'paused'),
            'retired': _count_for_unit(vehicle_groups, unit.pk, 'retired'),
            'trips': _count_for_unit(trip_groups, unit.pk, 'total'),
            'completed_trips': _count_for_unit(trip_groups, unit.pk, 'completed'),
            'in_progress_trips': _count_for_unit(trip_groups, unit.pk, 'in_progress'),
            'cancelled_trips': _count_for_unit(trip_groups, unit.pk, 'cancelled'),
            'overdue_trips': _count_for_unit(trip_groups, unit.pk, 'overdue'),
            'distance_km': _sum_for_unit(trip_groups, unit.pk, 'distance_km'),
            'draft_orders': _count_for_unit(order_groups, unit.pk, 'draft'),
            'pending_orders': _count_for_unit(order_groups, unit.pk, 'pending'),
            'revision_orders': _count_for_unit(order_groups, unit.pk, 'revision'),
            'approved_orders': _count_for_unit(order_groups, unit.pk, 'approved'),
            'in_use_orders': _count_for_unit(order_groups, unit.pk, 'in_use'),
            'review_orders': _count_for_unit(order_groups, unit.pk, 'review'),
            'completed_orders': _count_for_unit(order_groups, unit.pk, 'completed'),
            'rejected_orders': _count_for_unit(order_groups, unit.pk, 'rejected'),
            'cancelled_orders': _count_for_unit(order_groups, unit.pk, 'cancelled'),
            'fuel_liters': _sum_for_unit(fuel_groups, unit.pk, 'total_liters'),
            'fuel_amount': _sum_for_unit(fuel_groups, unit.pk, 'fuel_cost'),
            'other_expenses': _sum_for_unit(expense_groups, unit.pk, 'amount'),
            'maintenance_cost': _sum_for_unit(maintenance_groups, unit.pk, 'amount'),
            'repair_cost': _sum_for_unit(repair_groups, unit.pk, 'amount'),
            'technical_cost': _sum_for_unit(technical_groups, unit.pk, 'amount'),
        })

    if request.GET.get('export') == 'csv' and valid:
        response = HttpResponse(content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = 'attachment; filename="bao-cao-phuong-tien.csv"'
        response.write('\ufeff')
        writer = csv.writer(response)
        writer.writerow([
            'Đơn vị', 'Tổng phương tiện', 'Sẵn sàng', 'Đã phân công',
            'Đang sử dụng', 'Đang bảo dưỡng', 'Tạm dừng', 'Đã thanh lý',
            'Tổng chuyến', 'Hoàn thành', 'Đang thực hiện', 'Quá hạn', 'Đã hủy',
            'Quãng đường (km)', 'Đề nghị nháp', 'Đề nghị chờ duyệt', 'Yêu cầu bổ sung',
            'Đã duyệt', 'Đang thực hiện', 'Chờ bàn giao', 'Điều động hoàn thành',
            'Bị từ chối', 'Đã hủy', 'Nhiên liệu (lít)', 'Chi phí nhiên liệu',
            'Chi phí khác', 'Chi phí bảo dưỡng', 'Chi phí sửa chữa',
            'Chi phí kỹ thuật ghi sổ',
        ])
        for row in unit_rows:
            writer.writerow([_csv_value(row[key]) for key in (
                'unit', 'vehicles', 'ready', 'assigned', 'in_use', 'maintenance',
                'paused', 'retired', 'trips', 'completed_trips', 'in_progress_trips',
                'overdue_trips', 'cancelled_trips', 'distance_km', 'draft_orders', 'pending_orders',
                'revision_orders', 'approved_orders', 'in_use_orders', 'review_orders',
                'completed_orders', 'rejected_orders', 'cancelled_orders', 'fuel_liters',
                'fuel_amount', 'other_expenses', 'maintenance_cost', 'repair_cost',
                'technical_cost',
            )])
        return response

    vehicle_counts = vehicles.aggregate(
        total=Count('id'),
        ready=Count('id', filter=Q(status=Vehicle.Status.READY)),
        assigned=Count('id', filter=Q(status=Vehicle.Status.ASSIGNED)),
        in_use=Count('id', filter=Q(status=Vehicle.Status.IN_USE)),
        maintenance=Count('id', filter=Q(status=Vehicle.Status.MAINTENANCE)),
        paused=Count('id', filter=Q(status=Vehicle.Status.PAUSED)),
        retired=Count('id', filter=Q(status=Vehicle.Status.RETIRED)),
    )
    trip_counts = trips.aggregate(
        total=Count('id'),
        completed=Count('id', filter=Q(status=VehicleTrip.Status.COMPLETED)),
        in_progress=Count('id', filter=Q(status=VehicleTrip.Status.IN_PROGRESS)),
        overdue=Count('id', filter=Q(status=VehicleTrip.Status.OVERDUE)),
        cancelled=Count('id', filter=Q(status=VehicleTrip.Status.CANCELLED)),
        distance_km=Sum('distance_km'),
    )
    order_counts = orders.aggregate(
        total=Count('id'),
        pending=Count('id', filter=Q(status=DispatchOrder.Status.PENDING)),
        approved=Count('id', filter=Q(status=DispatchOrder.Status.APPROVED)),
        completed=Count('id', filter=Q(status=DispatchOrder.Status.COMPLETED)),
        draft=Count('id', filter=Q(status=DispatchOrder.Status.DRAFT)),
        revision=Count('id', filter=Q(status=DispatchOrder.Status.REVISION)),
        rejected=Count('id', filter=Q(status=DispatchOrder.Status.REJECTED)),
        in_use=Count('id', filter=Q(status=DispatchOrder.Status.IN_USE)),
        review=Count('id', filter=Q(status=DispatchOrder.Status.REVIEW)),
        cancelled=Count('id', filter=Q(status=DispatchOrder.Status.CANCELLED)),
    )
    fuel_totals = allocations.aggregate(
        total_liters=Sum('liters'),
        fuel_cost=Sum(fuel_amount_expression, output_field=fuel_amount_field),
    )
    monthly_trips = list(
        trips.exclude(status=VehicleTrip.Status.CANCELLED)
        .annotate(month=TruncMonth('starts_at'))
        .values('month')
        .annotate(total=Count('id'))
        .order_by('month')
    )
    max_monthly_trips = max((row['total'] for row in monthly_trips), default=0)
    for row in monthly_trips:
        row['label'] = row['month'].strftime('%b %Y')
        row['width'] = round(row['total'] * 100 / max_monthly_trips) if max_monthly_trips else 0

    # Low-priority: simple anomaly detection (fuel over quota / data anomalies)
    anomalies = []
    try:
        from apps.finance.models import FuelStandard
        stds = {s.vehicle_type: float(s.liters_per_100km) for s in FuelStandard.objects.all()}
        for a in allocations.select_related('vehicle','unit','trip')[:500]:
            trip = a.trip
            if trip and trip.distance_km:
                std = stds.get(a.vehicle.vehicle_type)
                actual = (float(a.liters) / float(trip.distance_km)) * 100
                if std and actual > std:
                    anomalies.append({
                        'type': 'Vượt định mức nhiên liệu',
                        'object': a.code,
                        'detail': f'{a.vehicle.plate_number} - thực tế {actual:.2f} L/100km > định mức {std:.2f} L/100km (chuyến {trip.code})',
                        'severity': 'warning',
                    })
    except Exception:
        pass
    try:
        for t in trips.select_related('vehicle','driver')[:500]:
            if t.km_after is not None and t.km_before is not None and t.km_after < t.km_before:
                anomalies.append({
                    'type': 'Bất thường số km',
                    'object': t.code,
                    'detail': f'{t.vehicle.plate_number} - km sau ({t.km_after}) nhỏ hơn km trước ({t.km_before})',
                    'severity': 'danger',
                })
    except Exception:
        pass
    anomalies = anomalies[:30]

    context = {
        'filters_form': filter_form,
        'anomalies': anomalies,
        'filters': {'start': start, 'end': end, 'unit': selected_unit.pk if selected_unit else ''},
        'selected_unit': selected_unit,
        'unit_rows': unit_rows,
        'vehicle_counts': vehicle_counts,
        'trip_counts': trip_counts,
        'order_counts': order_counts,
        'fuel_liters': fuel_totals['total_liters'] or Decimal('0'),
        'fuel_amount': fuel_totals['fuel_cost'] or Decimal('0'),
        'other_expense_amount': expenses.aggregate(total=Sum('amount'))['total'] or Decimal('0'),
        'maintenance_amount': maintenance_records.aggregate(total=Sum('cost'))['total'] or Decimal('0'),
        'repair_amount': repair_records.aggregate(total=Sum('cost'))['total'] or Decimal('0'),
        'technical_amount': technical_costs.aggregate(total=Sum('amount'))['total'] or Decimal('0'),
        'maintenance_count': maintenance_records.count(),
        'repair_count': repair_records.count(),
        'technical_cost_count': technical_costs.count(),
        'report_unit_count': report_units.count(),
        'vehicle_type_counts': vehicles.values('vehicle_type').annotate(total=Count('id')).order_by('-total', 'vehicle_type'),
        'monthly_trips': monthly_trips,
        'start': start,
        'end': end,
    }
    return render(request, 'reporting/reports.html', context)
