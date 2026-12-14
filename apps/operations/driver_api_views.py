import json
import uuid
from decimal import Decimal

from django.contrib.auth import authenticate, login, logout
from django.db import transaction
from django.http import JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_http_methods

from apps.dispatch.models import DispatchHistory, DispatchOrder, Driver, DriverAssignment
from apps.finance.models import FuelAllocation
from apps.maintenance.models import RepairRequest, TechnicalAlert, TechnicalAssessment
from apps.vehicles.models import Vehicle

from .driver_forms import (
    DriverAssessmentForm,
    DriverAssignmentReportForm,
    DriverFuelEntryForm,
    DriverIssueForm,
    DriverReceiptForm,
    DriverSuggestionForm,
    DriverTripStartForm,
)
from .models import (
    DriverGpsPosition,
    DriverNotification,
    DriverSuggestion,
    TripLog,
    UsageAlert,
    UsageAttachment,
    VehicleConditionPhoto,
    VehicleMileage,
    VehicleTrip,
)


def _json_body(request):
    if request.content_type and 'application/json' in request.content_type:
        try:
            return json.loads(request.body.decode('utf-8') or '{}')
        except (ValueError, UnicodeDecodeError):
            return None
    return {}


def _driver_or_403(request):
    if not request.user.is_authenticated:
        return None, JsonResponse({'ok': False, 'error': 'unauthenticated'}, status=401)
    driver = Driver.objects.filter(user=request.user, is_active=True).select_related('unit').first()
    if not driver:
        return None, JsonResponse({'ok': False, 'error': 'no_driver_profile'}, status=403)
    return driver, None


def _serialize_driver(driver):
    return {
        'id': driver.pk,
        'code': driver.code,
        'full_name': driver.full_name,
        'license_code': driver.license_code,
        'license_expiry': driver.license_expiry.isoformat() if driver.license_expiry else None,
        'is_active': driver.is_active,
        'unit': {'id': driver.unit_id, 'name': driver.unit.name} if driver.unit_id else None,
    }


def _serialize_order(order, assignment=None):
    vehicle = order.vehicle
    data = {
        'id': order.pk,
        'code': order.code,
        'status': order.status,
        'status_display': order.get_status_display(),
        'purpose': order.purpose,
        'reason': order.reason,
        'starts_at': timezone.localtime(order.starts_at).isoformat() if order.starts_at else None,
        'ends_at': timezone.localtime(order.ends_at).isoformat() if order.ends_at else None,
        'vehicle': None,
    }
    if vehicle:
        data['vehicle'] = {
            'id': vehicle.pk,
            'plate_number': vehicle.plate_number,
            'vehicle_type': vehicle.vehicle_type,
            'brand': vehicle.brand,
            'current_km': vehicle.current_km,
            'status': vehicle.status,
        }
    if assignment:
        data['assignment_status'] = assignment.status
        data['assignment_status_display'] = assignment.get_status_display()
        data['assignment_response_note'] = assignment.response_note
    return data


def _serialize_trip(trip):
    return {
        'id': trip.pk,
        'code': trip.code,
        'status': trip.status,
        'status_display': trip.get_status_display(),
        'purpose': trip.purpose,
        'starts_at': timezone.localtime(trip.starts_at).isoformat() if trip.starts_at else None,
        'ends_at': timezone.localtime(trip.ends_at).isoformat() if trip.ends_at else None,
        'km_before': trip.km_before,
        'km_after': trip.km_after,
        'distance_km': trip.distance_km,
        'return_status': trip.return_status,
        'return_condition': trip.return_condition,
        'dispatch_order_id': trip.dispatch_order_id,
        'vehicle': {
            'id': trip.vehicle_id,
            'plate_number': trip.vehicle.plate_number,
            'vehicle_type': trip.vehicle.vehicle_type,
            'current_km': trip.vehicle.current_km,
        } if trip.vehicle_id else None,
    }


def _serialize_notification(n):
    return {
        'id': n.pk,
        'title': n.title,
        'message': n.message,
        'level': n.level,
        'is_read': n.is_read,
        'created_at': timezone.localtime(n.created_at).isoformat(),
        'dispatch_order_id': n.dispatch_order_id,
        'dispatch_order_code': n.dispatch_order.code if n.dispatch_order_id else None,
    }


@ensure_csrf_cookie
@require_http_methods(['GET'])
def api_csrf(request):
    return JsonResponse({'ok': True, 'csrfToken': get_token(request)})


@require_http_methods(['POST'])
def api_login(request):
    body = _json_body(request)
    if body is None:
        return JsonResponse({'ok': False, 'error': 'invalid_json'}, status=400)
    # also support form-encoded
    username = (body.get('username') or request.POST.get('username') or '').strip()
    password = body.get('password') or request.POST.get('password') or ''
    user = authenticate(request, username=username, password=password)
    if user is None:
        return JsonResponse({'ok': False, 'error': 'invalid_credentials'}, status=401)
    if not user.is_active:
        return JsonResponse({'ok': False, 'error': 'inactive_user'}, status=403)
    driver = Driver.objects.filter(user=user, is_active=True).select_related('unit').first()
    if not driver:
        return JsonResponse({'ok': False, 'error': 'no_driver_profile'}, status=403)
    login(request, user)
    return JsonResponse({'ok': True, 'csrfToken': get_token(request), 'driver': _serialize_driver(driver)})


@require_http_methods(['POST'])
def api_logout(request):
    logout(request)
    return JsonResponse({'ok': True})


@require_http_methods(['GET'])
def api_me(request):
    driver, err = _driver_or_403(request)
    if err:
        return err
    return JsonResponse({'ok': True, 'driver': _serialize_driver(driver)})


def _assigned_trips_qs(driver):
    from django.db.models import Q
    return VehicleTrip.objects.filter(
        Q(driver=driver) | Q(dispatch_order__assignment__drivers__driver=driver)
    ).select_related('vehicle', 'unit', 'dispatch_order').distinct()


@require_http_methods(['GET'])
def api_dashboard(request):
    driver, err = _driver_or_403(request)
    if err:
        return err

    active_trips = list(_assigned_trips_qs(driver).filter(
        status__in=(VehicleTrip.Status.IN_PROGRESS, VehicleTrip.Status.OVERDUE),
    ).order_by('ends_at', 'pk'))
    active_order_ids = [t.dispatch_order_id for t in active_trips if t.dispatch_order_id]
    assigned_orders = list(DispatchOrder.objects.filter(
        assignment__drivers__driver=driver,
        status__in=(DispatchOrder.Status.PENDING, DispatchOrder.Status.APPROVED),
    ).exclude(pk__in=active_order_ids).select_related('vehicle', 'unit').distinct().order_by('starts_at', 'pk'))
    assignment_by_order = {
        da.assignment.order_id: da
        for da in DriverAssignment.objects.filter(driver=driver, assignment__order__in=assigned_orders).select_related('assignment')
    }
    assignments = []
    for o in assigned_orders:
        da = assignment_by_order.get(o.pk)
        if not da:
            continue
        item = _serialize_order(o, da)
        item['approval_pending'] = o.status == DispatchOrder.Status.PENDING
        item['can_start'] = (
            da.status == DriverAssignment.Status.ACCEPTED
            and o.status == DispatchOrder.Status.APPROVED
            and o.vehicle_id is not None
            and o.starts_at <= timezone.now()
        )
        assignments.append(item)

    completed = list(_assigned_trips_qs(driver).filter(status=VehicleTrip.Status.COMPLETED).order_by('-ends_at', '-pk')[:10])
    completed_rows = []
    for t in completed:
        marker = f'[Đánh giá từ tài xế {driver.full_name} - chuyến {t.code}]'
        completed_rows.append({
            **_serialize_trip(t),
            'already_assessed': TechnicalAssessment.objects.filter(vehicle=t.vehicle, note__startswith=marker).exists(),
        })

    notifications = list(DriverNotification.objects.filter(driver=driver).order_by('-created_at', '-pk')[:10])
    unread = DriverNotification.objects.filter(driver=driver, is_read=False).count()

    return JsonResponse({
        'ok': True,
        'driver': _serialize_driver(driver),
        'assignments': assignments,
        'active_trips': [_serialize_trip(t) for t in active_trips],
        'completed_trips': completed_rows,
        'notifications': [_serialize_notification(n) for n in notifications],
        'unread_notification_count': unread,
        'server_time': timezone.now().isoformat(),
    })


@require_http_methods(['POST'])
def api_assignment_action(request, order_id):
    driver, err = _driver_or_403(request)
    if err:
        return err
    body = _json_body(request)
    if body is None:
        return JsonResponse({'ok': False, 'error': 'invalid_json'}, status=400)
    action = (body.get('action') or request.POST.get('action') or '').strip()
    if action not in ('accept', 'decline', 'report'):
        return JsonResponse({'ok': False, 'error': 'invalid_action'}, status=400)

    if action == 'report':
        form = DriverAssignmentReportForm(body or request.POST)
        if not form.is_valid():
            return JsonResponse({'ok': False, 'errors': form.errors}, status=400)
        with transaction.atomic():
            order = get_object_or_404(
                DispatchOrder.objects.select_for_update().filter(
                    assignment__drivers__driver=driver,
                    assignment__drivers__status__in=(DriverAssignment.Status.WAITING, DriverAssignment.Status.ACCEPTED),
                    status__in=(DispatchOrder.Status.PENDING, DispatchOrder.Status.APPROVED),
                ).distinct(),
                pk=order_id,
            )
            get_object_or_404(
                DriverAssignment.objects.select_for_update().filter(
                    driver=driver,
                    status__in=(DriverAssignment.Status.WAITING, DriverAssignment.Status.ACCEPTED),
                ),
                assignment__order=order,
            )
            pending = DriverSuggestion.objects.filter(
                driver=driver, dispatch_order=order, status=DriverSuggestion.Status.PENDING
            ).exists()
            if pending:
                return JsonResponse({'ok': True, 'message': 'already_pending'})
            reason = form.cleaned_data['reason']
            DriverSuggestion.objects.create(
                driver=driver,
                dispatch_order=order,
                category=DriverSuggestion.Category.DISPATCH,
                title=f'Báo cáo nhiệm vụ {order.code}',
                description=reason,
            )
            DispatchHistory.objects.create(
                order=order,
                action='Tài xế gửi báo cáo nhiệm vụ',
                performed_by=request.user,
                detail=f'{driver.full_name}: {reason}',
            )
        return JsonResponse({'ok': True})

    decline_reason = (body.get('decline_reason') or request.POST.get('decline_reason') or '').strip()
    if action == 'decline':
        if not decline_reason:
            return JsonResponse({'ok': False, 'error': 'decline_reason_required'}, status=400)
        if len(decline_reason) > 500:
            return JsonResponse({'ok': False, 'error': 'decline_reason_too_long'}, status=400)
    with transaction.atomic():
        driver_assignment = get_object_or_404(
            DriverAssignment.objects.select_for_update().filter(
                driver=driver,
                assignment__order__status=DispatchOrder.Status.APPROVED,
            ).select_related('assignment__order'),
            assignment__order_id=order_id,
        )
        if driver_assignment.status != DriverAssignment.Status.WAITING:
            return JsonResponse({'ok': False, 'error': 'not_waiting'}, status=409)
        accepted = action == 'accept'
        driver_assignment.status = DriverAssignment.Status.ACCEPTED if accepted else DriverAssignment.Status.DECLINED
        driver_assignment.responded_at = timezone.now()
        driver_assignment.response_note = '' if accepted else decline_reason
        driver_assignment.save(update_fields=['status', 'responded_at', 'response_note'])
        DispatchHistory.objects.create(
            order=driver_assignment.assignment.order,
            action='Tài xế xác nhận nhận nhiệm vụ' if accepted else 'Tài xế từ chối nhiệm vụ',
            performed_by=request.user,
            detail=driver.full_name if accepted else f'{driver.full_name}: {decline_reason}',
        )
    return JsonResponse({'ok': True, 'status': driver_assignment.status})


@require_http_methods(['POST'])
def api_start_trip(request, order_id):
    driver, err = _driver_or_403(request)
    if err:
        return err
    body = _json_body(request)
    if body is None:
        return JsonResponse({'ok': False, 'error': 'invalid_json'}, status=400)
    # accept both json and multipart
    data = body if body else request.POST
    order = DispatchOrder.objects.filter(
        pk=order_id,
        assignment__drivers__driver=driver,
        status=DispatchOrder.Status.APPROVED,
    ).select_related('vehicle').first()
    min_km = order.vehicle.current_km if order and order.vehicle else 0
    form = DriverTripStartForm(data, request.FILES, minimum_km=min_km)
    if not form.is_valid():
        return JsonResponse({'ok': False, 'errors': form.errors}, status=400)

    km_before = form.cleaned_data['km_before']
    condition_notes = form.cleaned_data.get('condition_notes') or ''
    condition_images = request.FILES.getlist('condition_images')
    # basic validation of images if provided via multipart
    max_size = 5 * 1024 * 1024
    signatures = {
        '.jpg': lambda h: h.startswith(b'\xff\xd8\xff'),
        '.jpeg': lambda h: h.startswith(b'\xff\xd8\xff'),
        '.png': lambda h: h.startswith(b'\x89PNG\r\n\x1a\n'),
    }
    import pathlib
    for img_file in condition_images:
        ext = pathlib.Path(img_file.name).suffix.lower()
        sig = signatures.get(ext)
        header = img_file.read(8)
        img_file.seek(0)
        if img_file.size > max_size or not sig or not sig(header):
            return JsonResponse({'ok': False, 'error': 'invalid_image', 'file': img_file.name}, status=400)

    with transaction.atomic():
        order = get_object_or_404(
            DispatchOrder.objects.select_for_update().filter(
                status=DispatchOrder.Status.APPROVED,
                assignment__drivers__driver=driver,
                assignment__drivers__status=DriverAssignment.Status.ACCEPTED,
            ).distinct(),
            pk=order_id,
        )
        vehicle = order.vehicle
        if not vehicle:
            return JsonResponse({'ok': False, 'error': 'no_vehicle'}, status=400)
        if vehicle.status not in (Vehicle.Status.READY, Vehicle.Status.ASSIGNED):
            return JsonResponse({'ok': False, 'error': 'vehicle_not_ready'}, status=409)
        from apps.dispatch.views import _has_schedule_conflict, _driver_has_schedule_conflict
        starts_at = timezone.now()
        ends_at = order.ends_at
        if _has_schedule_conflict(DispatchOrder, vehicle, starts_at, ends_at, order):
            return JsonResponse({'ok': False, 'error': 'vehicle_schedule_conflict'}, status=409)
        if _driver_has_schedule_conflict(driver, starts_at, ends_at, order):
            return JsonResponse({'ok': False, 'error': 'driver_schedule_conflict'}, status=409)

        trip, created = VehicleTrip.objects.get_or_create(
            dispatch_order=order,
            defaults={
                'code': f'CV-{timezone.localtime(starts_at).year}-{order.pk:06d}',
                'vehicle': vehicle,
                'driver': driver,
                'unit': order.unit,
                'purpose': order.purpose,
                'starts_at': starts_at,
                'ends_at': ends_at,
                'km_before': km_before,
                'status': VehicleTrip.Status.IN_PROGRESS,
                'route_note': order.reason,
            },
        )
        if not created:
            return JsonResponse({'ok': False, 'error': 'trip_exists'}, status=409)
        vehicle.status = Vehicle.Status.IN_USE
        vehicle.current_km = km_before
        vehicle.save(update_fields=['status', 'current_km', 'updated_at'])
        order.status = DispatchOrder.Status.IN_USE
        order.save(update_fields=['status', 'updated_at'])
        VehicleMileage.objects.create(trip=trip, km_value=km_before, is_start=True)
        TripLog.objects.create(
            trip=trip,
            action='Tài xế bắt đầu sử dụng phương tiện',
            detail=f'Số km đầu: {km_before}. Tình trạng xe khi nhận: {condition_notes or "Không ghi chú"}.',
            performed_by=request.user,
        )
        DispatchHistory.objects.create(
            order=order,
            action='Tài xế bắt đầu chuyến tại cổng lái xe',
            performed_by=request.user,
            detail=f'Số km đầu: {km_before}. Tình trạng xe khi nhận: {condition_notes or "Không ghi chú"}.',
        )
        for img_file in condition_images:
            VehicleConditionPhoto.objects.create(trip=trip, image=img_file, note=condition_notes or 'Tình trạng xe khi nhận')
    return JsonResponse({'ok': True, 'trip': _serialize_trip(trip)})


def _get_active_trip(driver, trip_id):
    return get_object_or_404(
        _assigned_trips_qs(driver).filter(status__in=(VehicleTrip.Status.IN_PROGRESS, VehicleTrip.Status.OVERDUE)),
        pk=trip_id,
    )


@require_http_methods(['POST'])
def api_trip_fuel(request, trip_id):
    driver, err = _driver_or_403(request)
    if err:
        return err
    body = _json_body(request)
    if body is None:
        return JsonResponse({'ok': False, 'error': 'invalid_json'}, status=400)
    data = body if body else request.POST
    trip = _get_active_trip(driver, trip_id)
    latest_fuel = FuelAllocation.objects.filter(trip=trip).order_by('-issued_at', '-pk').first()
    minimum_km = max(trip.km_before or 0, trip.vehicle.current_km, latest_fuel.km if latest_fuel else 0)
    form = DriverFuelEntryForm(data, minimum_km=minimum_km)
    if not form.is_valid():
        return JsonResponse({'ok': False, 'errors': form.errors}, status=400)
    with transaction.atomic():
        trip = get_object_or_404(
            _assigned_trips_qs(driver).select_for_update().filter(status__in=(VehicleTrip.Status.IN_PROGRESS, VehicleTrip.Status.OVERDUE)),
            pk=trip.pk,
        )
        allocation = FuelAllocation(
            code=f"DRV-{timezone.localdate():%y%m%d}-{uuid.uuid4().hex[:12]}",
            vehicle=trip.vehicle,
            trip=trip,
            unit=trip.unit,
            issued_at=form.cleaned_data['issued_at'],
            km=form.cleaned_data['km'],
            liters=form.cleaned_data['liters'],
            unit_price=form.cleaned_data['unit_price'],
            document_number=form.cleaned_data['document_number'],
            created_by=request.user,
        )
        allocation.full_clean()
        allocation.save()
        TripLog.objects.create(
            trip=trip,
            action='Ghi nhận tiếp nhiên liệu',
            detail=f'{allocation.liters} lít tại {allocation.km} km; chứng từ: {allocation.document_number or "không có"}.',
            performed_by=request.user,
        )
    return JsonResponse({'ok': True, 'allocation_id': allocation.pk, 'code': allocation.code})


@require_http_methods(['POST'])
def api_trip_issue(request, trip_id):
    driver, err = _driver_or_403(request)
    if err:
        return err
    body = _json_body(request)
    if body is None:
        return JsonResponse({'ok': False, 'error': 'invalid_json'}, status=400)
    data = body if body else request.POST
    form = DriverIssueForm(data, request.FILES)
    if not form.is_valid():
        return JsonResponse({'ok': False, 'errors': form.errors}, status=400)
    description = form.cleaned_data['description']
    with transaction.atomic():
        trip = get_object_or_404(
            _assigned_trips_qs(driver).select_for_update().filter(status__in=(VehicleTrip.Status.IN_PROGRESS, VehicleTrip.Status.OVERDUE)),
            pk=trip_id,
        )
        repair = RepairRequest(vehicle=trip.vehicle, description=description, requested_by=request.user)
        if form.cleaned_data.get('evidence'):
            repair.evidence = form.cleaned_data['evidence']
        repair.save()
        alert_title = f'Báo sự cố từ lái xe: {description[:250]}'
        UsageAlert.objects.get_or_create(
            trip=trip, title=alert_title, is_resolved=False,
            defaults={'vehicle': trip.vehicle, 'severity': 'WARNING'},
        )
        TripLog.objects.create(
            trip=trip,
            action='Lái xe báo sự cố phương tiện',
            detail=f'Yêu cầu sửa chữa #{repair.pk}: {description}',
            performed_by=request.user,
        )
    return JsonResponse({'ok': True, 'repair_request_id': repair.pk})


@require_http_methods(['POST'])
def api_trip_finish(request, trip_id):
    driver, err = _driver_or_403(request)
    if err:
        return err
    body = _json_body(request)
    if body is None:
        return JsonResponse({'ok': False, 'error': 'invalid_json'}, status=400)
    data = body if body else request.POST
    trip = _get_active_trip(driver, trip_id)
    latest_fuel = FuelAllocation.objects.filter(trip=trip).order_by('-issued_at', '-pk').first()
    minimum_km = max(trip.km_before or 0, trip.vehicle.current_km, latest_fuel.km if latest_fuel else 0)

    km_after = str(data.get('km_after', '')).strip()
    return_condition = str(data.get('return_condition', '')).strip()
    return_status = str(data.get('return_status', '')).strip()
    if not km_after.isdigit():
        return JsonResponse({'ok': False, 'error': 'invalid_km_after'}, status=400)
    km_after = int(km_after)
    if km_after < minimum_km:
        return JsonResponse({'ok': False, 'error': 'km_after_too_small', 'minimum_km': minimum_km}, status=400)
    if not return_condition:
        return JsonResponse({'ok': False, 'error': 'return_condition_required'}, status=400)
    valid_statuses = {v for v, _ in VehicleTrip.ReturnStatus.choices}
    if return_status not in valid_statuses:
        return JsonResponse({'ok': False, 'error': 'invalid_return_status'}, status=400)

    with transaction.atomic():
        trip = get_object_or_404(
            _assigned_trips_qs(driver).select_for_update().filter(status__in=(VehicleTrip.Status.IN_PROGRESS, VehicleTrip.Status.OVERDUE)),
            pk=trip.pk,
        )
        trip.km_after = km_after
        trip.distance_km = km_after - (trip.km_before or 0)
        trip.return_condition = return_condition
        trip.return_status = return_status
        trip.ends_at = timezone.now()
        trip.status = VehicleTrip.Status.COMPLETED
        trip.save(update_fields=['km_after', 'distance_km', 'return_condition', 'return_status', 'ends_at', 'status', 'updated_at'])
        vehicle = trip.vehicle
        vehicle.current_km = km_after
        # Vehicle status is applied when admin confirms handover (separate flow #7).
        vehicle.save(update_fields=['current_km', 'status', 'updated_at'])
        order = trip.dispatch_order
        if order:
            order.status = DispatchOrder.Status.REVIEW
            order.save(update_fields=['status', 'updated_at'])
            DispatchHistory.objects.create(
                order=order,
                action='Tài xế cập nhật hoàn thành, chờ xác nhận bàn giao',
                performed_by=request.user,
                detail=f'Số km cuối: {km_after}; tình trạng xe đề xuất: {dict(VehicleTrip.ReturnStatus.choices)[return_status]}. Chờ quản trị viên xác nhận bàn giao.',
            )
        TripLog.objects.create(
            trip=trip,
            action='Tài xế cập nhật hoàn thành, chờ xác nhận bàn giao',
            detail=f'Số km cuối: {km_after}; quãng đường: {trip.distance_km} km; tình trạng xe đề xuất: {return_status}; {return_condition}',
            performed_by=request.user,
        )
    return JsonResponse({'ok': True, 'trip': _serialize_trip(trip)})


@require_http_methods(['POST'])
def api_trip_receipt(request, trip_id):
    driver, err = _driver_or_403(request)
    if err:
        return err
    trip = _get_active_trip(driver, trip_id)
    form = DriverReceiptForm(request.POST, request.FILES)
    if not form.is_valid():
        return JsonResponse({'ok': False, 'errors': form.errors}, status=400)
    receipt_type = dict(form.fields['receipt_type'].choices).get(form.cleaned_data['receipt_type'], 'Chứng từ')
    title = f"[{receipt_type}] {form.cleaned_data['title']}".strip()
    with transaction.atomic():
        trip = get_object_or_404(
            _assigned_trips_qs(driver).select_for_update().filter(status__in=(VehicleTrip.Status.IN_PROGRESS, VehicleTrip.Status.OVERDUE)),
            pk=trip.pk,
        )
        attachment = UsageAttachment.objects.create(
            trip=trip, title=title[:200], file=form.cleaned_data['file'], uploaded_by=request.user
        )
        TripLog.objects.create(
            trip=trip,
            action='Tài xế nộp chứng từ/biên bản',
            detail=f'{title} (tệp: {attachment.file.name.rsplit("/", 1)[-1]})',
            performed_by=request.user,
        )
    return JsonResponse({'ok': True, 'attachment_id': attachment.pk, 'title': attachment.title})


@require_http_methods(['POST'])
def api_trip_assessment(request, trip_id):
    driver, err = _driver_or_403(request)
    if err:
        return err
    body = _json_body(request)
    if body is None:
        return JsonResponse({'ok': False, 'error': 'invalid_json'}, status=400)
    data = body if body else request.POST
    form = DriverAssessmentForm(data)
    if not form.is_valid():
        return JsonResponse({'ok': False, 'errors': form.errors}, status=400)
    trip = get_object_or_404(_assigned_trips_qs(driver).filter(status=VehicleTrip.Status.COMPLETED), pk=trip_id)
    condition = dict(form.fields['condition'].choices).get(form.cleaned_data['condition'], form.cleaned_data['condition'])
    note = form.cleaned_data['note']
    is_ready = form.cleaned_data['condition'] == 'BINH_THUONG'
    marker = f'[Đánh giá từ tài xế {driver.full_name} - chuyến {trip.code}]'
    with transaction.atomic():
        trip = get_object_or_404(_assigned_trips_qs(driver).select_for_update().filter(status=VehicleTrip.Status.COMPLETED), pk=trip.pk)
        if TechnicalAssessment.objects.filter(vehicle=trip.vehicle, note__startswith=marker).exists():
            return JsonResponse({'ok': False, 'error': 'already_assessed'}, status=409)
        TechnicalAssessment.objects.create(
            vehicle=trip.vehicle,
            condition=condition,
            is_ready=is_ready,
            note=(f'{marker} {note}').strip(),
            assessed_by=request.user,
        )
        TripLog.objects.create(
            trip=trip,
            action='Tài xế đánh giá tình trạng xe',
            detail=f'{condition}. {note or "Không có ghi chú."}',
            performed_by=request.user,
        )
        if not is_ready:
            TechnicalAlert.objects.create(
                vehicle=trip.vehicle,
                alert_type='DRIVER_ASSESSMENT',
                title=f'Tài xế báo xe cần chú ý ({trip.vehicle.plate_number}) - chuyến {trip.code}',
                severity=TechnicalAlert.Severity.WARNING,
                due_at=timezone.localdate(),
            )
    return JsonResponse({'ok': True})


@require_http_methods(['POST'])
def api_suggestion(request):
    driver, err = _driver_or_403(request)
    if err:
        return err
    body = _json_body(request)
    if body is None:
        return JsonResponse({'ok': False, 'error': 'invalid_json'}, status=400)
    data = body if body else request.POST
    form = DriverSuggestionForm(data)
    if not form.is_valid():
        return JsonResponse({'ok': False, 'errors': form.errors}, status=400)
    suggestion = DriverSuggestion.objects.create(driver=driver, **form.cleaned_data)
    return JsonResponse({'ok': True, 'suggestion_id': suggestion.pk})



@require_http_methods(["GET"])
def api_suggestion_list(request):
    """AJAX endpoint for paginated suggestion history"""
    from apps.operations.models import DriverSuggestion
    
    driver, err = _driver_or_403(request)
    if err:
        return err

    page = int(request.GET.get("page", 1))
    page_size = int(request.GET.get("page_size", 5))

    suggestions = DriverSuggestion.objects.filter(driver=driver).select_related(
        "dispatch_order", "driver"
    ).order_by("-created_at")

    total = suggestions.count()
    suggestions = suggestions[(page - 1) * page_size : page * page_size]

    data = []
    for s in suggestions:
        # Format admin_response safely
        admin_resp = None
        if s.admin_response:
            if len(s.admin_response) > 50:
                admin_resp = s.admin_response[:50] + '...'
            else:
                admin_resp = s.admin_response
        
        data.append(
            {
                "pk": s.pk,
                "title": s.title,
                "category": s.get_category_display(),
                "status": s.get_status_display(),
                "created_at": s.created_at.strftime("%d/%m/%Y %H:%M"),
                "description": s.description[:100] + ("..." if len(s.description) > 100 else ""),
                "dispatch_order_code": s.dispatch_order.code if s.dispatch_order else None,
                "admin_response": admin_resp,
            }
        )

    return JsonResponse(
        {
            "ok": True,
            "suggestions": data,
            "total": total,
            "page": page,
            "page_size": page_size,
            "has_next": (page * page_size) < total,
        }
    )
