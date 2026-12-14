import os

from django.contrib.auth.decorators import login_required
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, render

from apps.dispatch.models import Driver

from .driver_views import _assigned_trips
from .models import DriverGpsPosition, DriverNotification, UsageAttachment, VehicleTrip


@login_required
def driver_attachment_download(request, attachment_id):
    driver = Driver.objects.filter(user=request.user, is_active=True).first()
    if not driver:
        return render(request, 'driver/unlinked.html', status=403)
    attachment = get_object_or_404(
        UsageAttachment.objects.select_related('trip'),
        pk=attachment_id,
    )
    if not _assigned_trips(driver).filter(pk=attachment.trip_id).exists():
        raise Http404
    try:
        file = attachment.file.open('rb')
    except Exception:
        raise Http404
    filename = os.path.basename(attachment.file.name) or 'chung-tu.pdf'
    return FileResponse(file, as_attachment=True, filename=filename)


@login_required
def driver_trip_detail(request, trip_id):
    driver = Driver.objects.filter(user=request.user, is_active=True).select_related('unit').first()
    if not driver:
        return render(request, 'driver/unlinked.html', status=403)

    trip = get_object_or_404(_assigned_trips(driver), pk=trip_id)
    logs = list(trip.logs.select_related('performed_by').order_by('recorded_at', 'pk'))
    fuel = list(trip.fuel_allocations.select_related('created_by').order_by('-issued_at', '-pk'))
    latest_fuel = fuel[0] if fuel else None
    latest_fuel_km = latest_fuel.km if latest_fuel else 0
    attachments = list(trip.attachments.select_related('uploaded_by').order_by('-created_at'))
    position = DriverGpsPosition.objects.filter(driver=driver).first()

    active_statuses = (
        VehicleTrip.Status.IN_PROGRESS,
        VehicleTrip.Status.OVERDUE,
        VehicleTrip.Status.COMPLETED,
    )
    stages = [
        {
            'key': 'received',
            'label': 'Nhận xe',
            'done': trip.km_before is not None or trip.status in active_statuses,
        },
        {
            'key': 'driving',
            'label': 'Đang chạy',
            'done': trip.status in active_statuses,
        },
        {'key': 'documents', 'label': 'Nộp chứng từ', 'done': False},
        {'key': 'completed', 'label': 'Hoàn thành', 'done': trip.status == VehicleTrip.Status.COMPLETED},
    ]
    if trip.status == VehicleTrip.Status.COMPLETED:
        stages[2]['done'] = True
        stages[3]['done'] = True
    else:
        stages[2]['done'] = bool(attachments) or any(
            'chứng từ' in (log.action or '').lower() or 'biên bản' in (log.action or '').lower()
            for log in logs
        )

    completed_steps = sum(1 for stage in stages if stage['done'])
    progress_percent = round(completed_steps / len(stages) * 100)
    current_stage = next((stage for stage in stages if not stage['done']), stages[-1])
    if trip.status == VehicleTrip.Status.COMPLETED:
        progress_note = 'Chuyến đã hoàn thành. Đã ghi nhận toàn bộ các bước.'
    else:
        progress_note = f"Đang ở bước: {current_stage['label']}."

    return render(request, 'driver/trip_detail.html', {
        'driver': driver,
        'trip': trip,
        'logs': logs,
        'fuel': fuel,
        'attachments': attachments,
        'position': position,
        'stages': stages,
        'progress_percent': progress_percent,
        'progress_note': progress_note,
        'current_stage_key': current_stage['key'],
        'minimum_km': max(trip.km_before or 0, trip.vehicle.current_km, latest_fuel_km),
        'return_status_choices': VehicleTrip.ReturnStatus.choices,
        'driver_notification_count': DriverNotification.objects.filter(driver=driver, is_read=False).count(),
    })