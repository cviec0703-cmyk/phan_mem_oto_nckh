import csv

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Q
from django.http import FileResponse, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_date

from apps.accounts.models import SystemAuditLog, Unit
from apps.accounts.signals import record_model_change
from apps.vehicles.models import Vehicle

from .forms import TripLogForm, TripRouteForm, UsageAttachmentForm
from .models import TripLog, UsageAlert, VehicleTrip


def _is_usage_manager(user):
    return bool(
        user.is_authenticated
        and (
            user.is_superuser
            or user.has_perm('auth.change_user')
            or user.has_perm('operations.change_vehicletrip')
        )
    )


def _user_unit(user):
    profile = getattr(user, 'profile', None)
    return getattr(profile, 'unit', None)


def _visible_units(user):
    if _is_usage_manager(user):
        return Unit.objects.filter(is_active=True)
    unit = _user_unit(user)
    return Unit.objects.filter(pk=unit.pk) if unit else Unit.objects.none()


def _trips_for_user(user):
    trips = VehicleTrip.objects.select_related('vehicle', 'driver', 'unit', 'dispatch_order')
    if _is_usage_manager(user):
        return trips
    unit = _user_unit(user)
    return trips.filter(unit=unit) if unit else trips.none()


def _mark_overdue_trips(trips):
    now = timezone.now()
    with transaction.atomic():
        overdue_trips = list(
            trips.filter(
                status=VehicleTrip.Status.IN_PROGRESS,
                ends_at__lt=now,
            ).select_for_update()
        )
        for trip in overdue_trips:
            updated = VehicleTrip.objects.filter(
                pk=trip.pk,
                status=VehicleTrip.Status.IN_PROGRESS,
            ).update(status=VehicleTrip.Status.OVERDUE, updated_at=now)
            if not updated:
                continue
            trip.status = VehicleTrip.Status.OVERDUE
            trip.updated_at = now
            record_model_change(trip, SystemAuditLog.Action.UPDATE)
            alert_title = f'Chuyến đi {trip.code} đã quá hạn'
            _alert, created = UsageAlert.objects.get_or_create(
                trip=trip,
                title=alert_title,
                is_resolved=False,
                defaults={
                    'vehicle': trip.vehicle,
                    'severity': 'WARNING',
                },
            )
            if created:
                TripLog.objects.create(
                    trip=trip,
                    action='Tự động xác định chuyến quá hạn',
                    detail=f'Thời gian dự kiến kết thúc: {timezone.localtime(trip.ends_at):%d/%m/%Y %H:%M}.',
                )


def _filtered_trips(request):
    trips = _trips_for_user(request.user)
    start_text = request.GET.get('start', '').strip()
    end_text = request.GET.get('end', '').strip()
    start = parse_date(start_text)
    end = parse_date(end_text)
    unit_id = request.GET.get('unit', '').strip()
    status = request.GET.get('status', '').strip()
    search = request.GET.get('q', '').strip()

    if start:
        trips = trips.filter(starts_at__date__gte=start)
    elif start_text:
        messages.error(request, 'Ngày bắt đầu không hợp lệ.')
    if end:
        trips = trips.filter(starts_at__date__lte=end)
    elif end_text:
        messages.error(request, 'Ngày kết thúc không hợp lệ.')
    if start and end and start > end:
        messages.error(request, 'Ngày bắt đầu không được sau ngày kết thúc.')
        trips = trips.none()
    if unit_id.isdigit() and _is_usage_manager(request.user):
        trips = trips.filter(unit_id=int(unit_id))
    if status in VehicleTrip.Status.values:
        trips = trips.filter(status=status)
    if search:
        trips = trips.filter(
            Q(code__icontains=search)
            | Q(purpose__icontains=search)
            | Q(vehicle__plate_number__icontains=search)
            | Q(vehicle__code__icontains=search)
            | Q(driver__full_name__icontains=search)
            | Q(unit__name__icontains=search)
        )

    filters = {
        'start': start_text,
        'end': end_text,
        'unit': unit_id,
        'status': status,
        'q': search,
    }
    return trips, filters


def _detail_context(request, trip, tab, forms=None, status=200):
    trip_alerts = UsageAlert.objects.filter(
        Q(trip=trip) | Q(vehicle=trip.vehicle),
    ).select_related('resolved_by').order_by('is_resolved', '-created_at')
    context = {
        'trip': trip,
        'tab': tab,
        'logs': trip.logs.select_related('performed_by').order_by('-recorded_at', '-pk'),
        'mileage_records': trip.mileage_records.order_by('-recorded_at', '-pk'),
        'attachments': trip.attachments.select_related('uploaded_by'),
        'alerts': trip_alerts,
        'can_manage': _is_usage_manager(request.user),
        'route_form': (forms or {}).get('route', TripRouteForm(instance=trip)),
        'log_form': (forms or {}).get('log', TripLogForm()),
        'attachment_form': (forms or {}).get('attachment', UsageAttachmentForm()),
    }
    return render(request, 'operations/usage_detail.html', context, status=status)


@login_required(login_url='/admin/login/')
def usage_list(request):
    _mark_overdue_trips(_trips_for_user(request.user))
    trips, filters = _filtered_trips(request)
    if request.GET.get('selected', '').isdigit():
        selected = get_object_or_404(_trips_for_user(request.user), pk=int(request.GET['selected']))
        return redirect('usage_detail', trip_id=selected.pk)

    paginator = Paginator(trips, 10)
    page = paginator.get_page(request.GET.get('page'))
    trip_ids = trips.values('pk')
    vehicles = Vehicle.objects.filter(pk__in=trips.values('vehicle_id')).distinct()
    active_alerts = UsageAlert.objects.filter(is_resolved=False).filter(
        Q(trip__in=trip_ids) | Q(vehicle__in=vehicles)
    ).select_related('trip__vehicle', 'vehicle').distinct().order_by('-created_at')[:8]
    unit_usage = list(
        trips.values('unit__name')
        .annotate(trip_count=Count('pk'))
        .order_by('-trip_count')[:6]
    )
    max_unit_trips = max((row['trip_count'] for row in unit_usage), default=0)
    for row in unit_usage:
        row['name'] = row.pop('unit__name')
        row['bar_height'] = max(8, round(row['trip_count'] * 100 / max_unit_trips)) if max_unit_trips else 8
    context = {
        'trips': page,
        'page_obj': page,
        'units': _visible_units(request.user),
        'filters': filters,
        'statuses': VehicleTrip.Status.choices,
        'total_trips': trips.count(),
        'completed_count': trips.filter(status=VehicleTrip.Status.COMPLETED).count(),
        'in_progress_count': trips.filter(status=VehicleTrip.Status.IN_PROGRESS).count(),
        'overdue_count': trips.filter(status=VehicleTrip.Status.OVERDUE).count(),
        'unit_usage': unit_usage,
        'active_alerts': active_alerts,
        'query_string': request.GET.copy(),
    }
    context['query_string'].pop('page', None)
    context['query_string'] = context['query_string'].urlencode()
    return render(request, 'operations/usage_list.html', context)


@login_required(login_url='/admin/login/')
def usage_detail(request, trip_id):
    trip = get_object_or_404(_trips_for_user(request.user), pk=trip_id)
    _mark_overdue_trips(_trips_for_user(request.user).filter(pk=trip.pk))
    trip.refresh_from_db()
    tab = request.GET.get('tab', 'journey')
    if tab not in {'journey', 'details', 'attachments', 'logs', 'alerts'}:
        tab = 'journey'
    if request.method == 'GET':
        return _detail_context(request, trip, tab)

    action = request.POST.get('action')
    if action == 'update_route':
        form = TripRouteForm(request.POST, instance=trip)
        if form.is_valid():
            with transaction.atomic():
                trip = form.save()
                TripLog.objects.create(
                    trip=trip,
                    action='Cập nhật thông tin hành trình',
                    detail='Đã cập nhật ghi chú tuyến đường.',
                    performed_by=request.user,
                )
            messages.success(request, 'Thông tin hành trình đã được cập nhật.')
            return redirect(f'{request.path}?tab=journey')
        return _detail_context(request, trip, 'journey', {'route': form}, status=400)

    if action == 'add_log':
        form = TripLogForm(request.POST)
        if form.is_valid():
            TripLog.objects.create(
                trip=trip,
                action='Ghi nhận nhật ký sử dụng',
                detail=form.cleaned_data['detail'],
                performed_by=request.user,
            )
            messages.success(request, 'Đã thêm nội dung vào nhật ký chuyến đi.')
            return redirect(f'{request.path}?tab=logs')
        return _detail_context(request, trip, 'logs', {'log': form}, status=400)

    if action == 'add_attachment':
        form = UsageAttachmentForm(request.POST, request.FILES)
        if form.is_valid():
            attachment = form.save(commit=False)
            attachment.trip = trip
            attachment.uploaded_by = request.user
            attachment.save()
            TripLog.objects.create(
                trip=trip,
                action='Thêm tài liệu chuyến đi',
                detail=attachment.title,
                performed_by=request.user,
            )
            messages.success(request, 'Tài liệu chuyến đi đã được lưu.')
            return redirect(f'{request.path}?tab=attachments')
        return _detail_context(request, trip, 'attachments', {'attachment': form}, status=400)

    if action == 'resolve_alert':
        if not _is_usage_manager(request.user):
            return HttpResponse(status=403)
        alert_id = request.POST.get('alert_id', '')
        alert = get_object_or_404(
            UsageAlert.objects.filter(Q(trip=trip) | Q(vehicle=trip.vehicle), is_resolved=False),
            pk=alert_id,
        )
        alert.is_resolved = True
        alert.resolved_by = request.user
        alert.resolved_at = timezone.now()
        alert.save(update_fields=['is_resolved', 'resolved_by', 'resolved_at'])
        TripLog.objects.create(
            trip=trip,
            action='Xử lý cảnh báo sử dụng',
            detail=alert.title,
            performed_by=request.user,
        )
        messages.success(request, 'Cảnh báo đã được đánh dấu xử lý.')
        return redirect(f'{request.path}?tab=alerts')

    return HttpResponse('Thao tác không hợp lệ.', status=400)


@login_required(login_url='/admin/login/')
def usage_attachment_download(request, trip_id, attachment_id):
    trip = get_object_or_404(_trips_for_user(request.user), pk=trip_id)
    attachment = get_object_or_404(trip.attachments, pk=attachment_id)
    return FileResponse(
        attachment.file.open('rb'),
        as_attachment=True,
        filename=attachment.file.name.rsplit('/', 1)[-1],
    )


def _safe_csv_value(value):
    text = '' if value is None else str(value)
    if text.startswith(('=', '+', '-', '@', '\t', '\r')):
        return "'" + text
    return text


@login_required(login_url='/admin/login/')
def usage_export(request):
    trips, _filters = _filtered_trips(request)
    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = 'attachment; filename="vehicle_usage.csv"'
    writer = csv.writer(response)
    writer.writerow([
        '\ufeffMã chuyến', 'Đơn vị', 'Mục đích', 'Biển số', 'Lái xe',
        'Bắt đầu', 'Kết thúc', 'Km đầu', 'Km cuối', 'Quãng đường (km)',
        'Trạng thái', 'Tình trạng khi trả',
    ])
    for trip in trips.iterator():
        writer.writerow(_safe_csv_value(value) for value in [
            trip.code,
            trip.unit.name,
            trip.purpose,
            trip.vehicle.plate_number,
            trip.driver.full_name if trip.driver_id else '',
            timezone.localtime(trip.starts_at).strftime('%d/%m/%Y %H:%M'),
            timezone.localtime(trip.ends_at).strftime('%d/%m/%Y %H:%M'),
            trip.km_before,
            trip.km_after,
            trip.distance_km,
            trip.get_status_display(),
            trip.return_condition,
        ])
    return response
