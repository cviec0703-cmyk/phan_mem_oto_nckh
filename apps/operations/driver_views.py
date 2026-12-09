import json
import uuid
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from apps.dispatch.models import DispatchHistory, DispatchOrder, Driver, DriverAssignment
from apps.finance.models import FuelAllocation
from apps.maintenance.models import RepairRequest

from .driver_forms import (
    DriverAssignmentReportForm,
    DriverFuelEntryForm,
    DriverIssueForm,
    DriverSuggestionForm,
)
from .models import DriverGpsPosition, DriverSuggestion, TripLog, UsageAlert, VehicleTrip


def _assigned_trips(driver):
    return VehicleTrip.objects.filter(
        Q(driver=driver)
        | Q(dispatch_order__assignment__drivers__driver=driver)
    ).select_related(
        'vehicle',
        'unit',
        'driver',
        'dispatch_order',
    ).distinct()


def _render_driver_portal(
    request,
    driver,
    bound_form=None,
    bound_action=None,
    bound_trip_id=None,
    bound_suggestion_form=None,
    bound_assignment_report_form=None,
    bound_report_order_id=None,
    status=200,
):
    active_trips = list(
        _assigned_trips(driver).filter(
            status__in=(VehicleTrip.Status.IN_PROGRESS, VehicleTrip.Status.OVERDUE),
        ).order_by('ends_at', 'pk')
    )
    trip_cards = []
    for trip in active_trips:
        latest_fuel = FuelAllocation.objects.filter(trip=trip).order_by('-issued_at', '-pk').first()
        minimum_km = max(
            trip.km_before or 0,
            trip.vehicle.current_km,
            latest_fuel.km if latest_fuel else 0,
        )
        fuel_form = DriverFuelEntryForm(
            initial={'km': minimum_km},
            minimum_km=minimum_km,
        )
        issue_form = DriverIssueForm()
        if trip.pk == bound_trip_id:
            if bound_action == 'report_fuel':
                fuel_form = bound_form
            elif bound_action == 'report_issue':
                issue_form = bound_form
        trip_cards.append({
            'trip': trip,
            'minimum_km': minimum_km,
            'fuel_form': fuel_form,
            'issue_form': issue_form,
        })

    active_order_ids = _assigned_trips(driver).filter(
        status__in=(VehicleTrip.Status.IN_PROGRESS, VehicleTrip.Status.OVERDUE),
        dispatch_order__isnull=False,
    ).values_list('dispatch_order_id', flat=True)
    assigned_orders = list(DispatchOrder.objects.filter(
        assignment__drivers__driver=driver,
        status__in=(DispatchOrder.Status.PENDING, DispatchOrder.Status.APPROVED),
    ).exclude(pk__in=active_order_ids).select_related(
        'vehicle',
        'unit',
        'requester',
        'requester__profile',
    ).distinct().order_by('starts_at', 'pk'))
    assignment_by_order = {
        driver_assignment.assignment.order_id: driver_assignment
        for driver_assignment in DriverAssignment.objects.filter(
            driver=driver,
            assignment__order__in=assigned_orders,
        ).select_related('assignment')
    }
    assigned_order_rows = [
        {
            'order': order,
            'driver_assignment': assignment_by_order[order.pk],
            'approval_pending': order.status == DispatchOrder.Status.PENDING,
            'can_report': assignment_by_order[order.pk].status in (
                DriverAssignment.Status.WAITING,
                DriverAssignment.Status.ACCEPTED,
            ),
        }
        for order in assigned_orders
        if order.pk in assignment_by_order
    ]
    reportable_order_ids = [
        row['order'].pk for row in assigned_order_rows if row['can_report']
    ]
    pending_report_order_ids = set(DriverSuggestion.objects.filter(
        driver=driver,
        dispatch_order_id__in=reportable_order_ids,
        status=DriverSuggestion.Status.PENDING,
    ).values_list('dispatch_order_id', flat=True))
    for row in assigned_order_rows:
        row['has_pending_report'] = row['order'].pk in pending_report_order_ids
        row['report_form'] = (
            bound_assignment_report_form
            if row['order'].pk == bound_report_order_id and bound_assignment_report_form
            else DriverAssignmentReportForm()
        )
    pending_approval_order_count = sum(
        row['approval_pending'] for row in assigned_order_rows
    )
    waiting_order_count = sum(
        not row['approval_pending']
        and row['driver_assignment'].status == DriverAssignment.Status.WAITING
        for row in assigned_order_rows
    )
    accepted_order_count = sum(
        not row['approval_pending']
        and row['driver_assignment'].status == DriverAssignment.Status.ACCEPTED
        for row in assigned_order_rows
    )
    completed_trips = list(
        _assigned_trips(driver).filter(status=VehicleTrip.Status.COMPLETED)
        .order_by('-ends_at', '-pk')[:5]
    )
    suggestions_query = DriverSuggestion.objects.filter(driver=driver).select_related(
        'reviewed_by',
        'dispatch_order',
    )
    suggestions = list(suggestions_query[:5])
    return render(request, 'driver/home.html', {
        'driver': driver,
        'trip_cards': trip_cards,
        'assigned_order_rows': assigned_order_rows,
        'assigned_order_count': len(assigned_order_rows),
        'pending_approval_order_count': pending_approval_order_count,
        'waiting_order_count': waiting_order_count,
        'accepted_order_count': accepted_order_count,
        'driver_notification_count': pending_approval_order_count + waiting_order_count,
        'active_trip_count': len(active_trips),
        'gps_trips': active_trips,
        'finish_trip_count': sum(bool(trip.dispatch_order_id) for trip in active_trips),
        'completed_trips': completed_trips,
        'completed_trip_count': _assigned_trips(driver).filter(
            status=VehicleTrip.Status.COMPLETED,
        ).count(),
        'suggestions': suggestions,
        'suggestion_count': suggestions_query.count(),
        'suggestion_form': bound_suggestion_form or DriverSuggestionForm(),
        'now': timezone.now(),
        'return_status_choices': VehicleTrip.ReturnStatus.choices,
        'driver_portal_user_id': request.user.pk,
    }, status=status)


@login_required(login_url='driver_login')
@require_http_methods(['GET', 'POST'])
def driver_portal(request):
    driver = Driver.objects.filter(
        user=request.user,
        is_active=True,
    ).select_related('unit').first()
    if not driver:
        return render(request, 'driver/unlinked.html', status=403)

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'submit_suggestion':
            form = DriverSuggestionForm(request.POST)
            if not form.is_valid():
                return _render_driver_portal(
                    request,
                    driver,
                    bound_suggestion_form=form,
                    status=400,
                )
            with transaction.atomic():
                DriverSuggestion.objects.create(
                    driver=driver,
                    **form.cleaned_data,
                )
            messages.success(request, 'Đề xuất đã được gửi đến quản trị viên.')
            return redirect('driver_portal')

        if action == 'report_assignment':
            order_id = request.POST.get('order_id', '').strip()
            if not order_id.isdigit():
                return HttpResponse(status=404)
            eligible_orders = DispatchOrder.objects.filter(
                assignment__drivers__driver=driver,
                assignment__drivers__status__in=(
                    DriverAssignment.Status.WAITING,
                    DriverAssignment.Status.ACCEPTED,
                ),
                status__in=(DispatchOrder.Status.PENDING, DispatchOrder.Status.APPROVED),
            ).distinct()
            order = get_object_or_404(eligible_orders, pk=order_id)
            form = DriverAssignmentReportForm(request.POST)
            if not form.is_valid():
                return _render_driver_portal(
                    request,
                    driver,
                    bound_assignment_report_form=form,
                    bound_report_order_id=order.pk,
                    status=400,
                )
            with transaction.atomic():
                order = get_object_or_404(
                    DispatchOrder.objects.select_for_update().filter(
                        assignment__drivers__driver=driver,
                        assignment__drivers__status__in=(
                            DriverAssignment.Status.WAITING,
                            DriverAssignment.Status.ACCEPTED,
                        ),
                        status__in=(
                            DispatchOrder.Status.PENDING,
                            DispatchOrder.Status.APPROVED,
                        ),
                    ).distinct(),
                    pk=order.pk,
                )
                get_object_or_404(
                    DriverAssignment.objects.select_for_update().filter(
                        driver=driver,
                        status__in=(
                            DriverAssignment.Status.WAITING,
                            DriverAssignment.Status.ACCEPTED,
                        ),
                    ),
                    assignment__order=order,
                )
                pending_report = DriverSuggestion.objects.filter(
                    driver=driver,
                    dispatch_order=order,
                    status=DriverSuggestion.Status.PENDING,
                ).exists()
                if pending_report:
                    messages.info(request, 'Báo cáo nhiệm vụ này đang chờ quản lý xem xét.')
                    return redirect('driver_portal')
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
            messages.success(
                request,
                'Báo cáo đã gửi cho quản trị viên; phân công vẫn được giữ nguyên trong lúc chờ phản hồi.',
            )
            return redirect('driver_portal')

        if action in ('accept_assignment', 'decline_assignment'):
            order_id = request.POST.get('order_id', '')
            decline_reason = request.POST.get('decline_reason', '').strip()
            if action == 'decline_assignment':
                if not decline_reason:
                    messages.error(request, 'Vui lòng nhập lý do từ chối nhiệm vụ.')
                    return redirect('driver_portal')
                if len(decline_reason) > 500:
                    messages.error(request, 'Lý do từ chối không được vượt quá 500 ký tự.')
                    return redirect('driver_portal')
            with transaction.atomic():
                driver_assignment = get_object_or_404(
                    DriverAssignment.objects.select_for_update().filter(
                        driver=driver,
                        assignment__order__status=DispatchOrder.Status.APPROVED,
                    ).select_related('assignment__order'),
                    assignment__order_id=order_id,
                )
                if driver_assignment.status != DriverAssignment.Status.WAITING:
                    messages.error(request, 'Nhiệm vụ này không còn chờ xác nhận.')
                    return redirect('driver_portal')
                accepted = action == 'accept_assignment'
                driver_assignment.status = (
                    DriverAssignment.Status.ACCEPTED
                    if accepted
                    else DriverAssignment.Status.DECLINED
                )
                driver_assignment.responded_at = timezone.now()
                driver_assignment.response_note = '' if accepted else decline_reason
                driver_assignment.save(update_fields=['status', 'responded_at', 'response_note'])
                DispatchHistory.objects.create(
                    order=driver_assignment.assignment.order,
                    action=(
                        'Tài xế xác nhận nhận nhiệm vụ'
                        if accepted
                        else 'Tài xế từ chối nhiệm vụ'
                    ),
                    performed_by=request.user,
                    detail=driver.full_name if accepted else f'{driver.full_name}: {decline_reason}',
                )
            messages.success(
                request,
                'Đã xác nhận nhận nhiệm vụ.'
                if accepted
                else 'Đã ghi nhận từ chối nhiệm vụ; điều phối viên có thể phân công lại.',
            )
            return redirect('driver_portal')

        trip_id = request.POST.get('trip_id', '')
        trip = get_object_or_404(_assigned_trips(driver).filter(
            status__in=(VehicleTrip.Status.IN_PROGRESS, VehicleTrip.Status.OVERDUE),
        ), pk=trip_id)

        if action == 'report_fuel':
            latest_fuel = FuelAllocation.objects.filter(trip=trip).order_by('-issued_at', '-pk').first()
            minimum_km = max(
                trip.km_before or 0,
                trip.vehicle.current_km,
                latest_fuel.km if latest_fuel else 0,
            )
            form = DriverFuelEntryForm(request.POST, minimum_km=minimum_km)
            if not form.is_valid():
                return _render_driver_portal(
                    request,
                    driver,
                    bound_form=form,
                    bound_action=action,
                    bound_trip_id=trip.pk,
                    status=400,
                )
            with transaction.atomic():
                trip = get_object_or_404(
                    _assigned_trips(driver).select_for_update().filter(
                        status__in=(VehicleTrip.Status.IN_PROGRESS, VehicleTrip.Status.OVERDUE),
                    ),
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
                    detail=(
                        f'{allocation.liters} lít tại {allocation.km} km; '
                        f'chứng từ: {allocation.document_number or "không có"}.'
                    ),
                    performed_by=request.user,
                )
            messages.success(request, 'Đã ghi nhận lần tiếp nhiên liệu.')
            return redirect('driver_portal')

        if action == 'report_issue':
            form = DriverIssueForm(request.POST, request.FILES)
            if not form.is_valid():
                return _render_driver_portal(
                    request,
                    driver,
                    bound_form=form,
                    bound_action=action,
                    bound_trip_id=trip.pk,
                    status=400,
                )
            description = form.cleaned_data['description']
            with transaction.atomic():
                trip = get_object_or_404(
                    _assigned_trips(driver).select_for_update().filter(
                        status__in=(VehicleTrip.Status.IN_PROGRESS, VehicleTrip.Status.OVERDUE),
                    ),
                    pk=trip.pk,
                )
                repair = RepairRequest(
                    vehicle=trip.vehicle,
                    description=description,
                    requested_by=request.user,
                )
                if form.cleaned_data.get('evidence'):
                    repair.evidence = form.cleaned_data['evidence']
                repair.save()
                alert_title = f'Báo sự cố từ lái xe: {description[:250]}'
                UsageAlert.objects.get_or_create(
                    trip=trip,
                    title=alert_title,
                    is_resolved=False,
                    defaults={
                        'vehicle': trip.vehicle,
                        'severity': 'WARNING',
                    },
                )
                TripLog.objects.create(
                    trip=trip,
                    action='Lái xe báo sự cố phương tiện',
                    detail=f'Yêu cầu sửa chữa #{repair.pk}: {description}',
                    performed_by=request.user,
                )
            messages.success(request, 'Đã gửi sự cố đến bộ phận kỹ thuật.')
            return redirect('driver_portal')

        if action == 'finish':
            latest_fuel = FuelAllocation.objects.filter(trip=trip).order_by('-issued_at', '-pk').first()
            minimum_km = max(
                trip.km_before or 0,
                trip.vehicle.current_km,
                latest_fuel.km if latest_fuel else 0,
            )
            km_after = request.POST.get('km_after', '').strip()
            return_condition = request.POST.get('return_condition', '').strip()
            return_status = request.POST.get('return_status', '').strip()

            if not km_after or not km_after.isdigit():
                messages.error(request, 'Vui lòng nhập số km kết thúc hợp lệ.')
                return redirect('driver_portal')
            km_after = int(km_after)
            if km_after < minimum_km:
                messages.error(
                    request,
                    'Số km kết thúc không thể thấp hơn số km khi nhận xe hoặc lần tiếp nhiên liệu gần nhất.'
                )
                return redirect('driver_portal')
            if not return_condition:
                messages.error(request, 'Vui lòng mô tả tình trạng xe khi bàn giao.')
                return redirect('driver_portal')
            valid_statuses = {value for value, _label in VehicleTrip.ReturnStatus.choices}
            if return_status not in valid_statuses:
                messages.error(request, 'Trạng thái phương tiện không hợp lệ.')
                return redirect('driver_portal')

            with transaction.atomic():
                trip = get_object_or_404(
                    _assigned_trips(driver).select_for_update().filter(
                        status__in=(VehicleTrip.Status.IN_PROGRESS, VehicleTrip.Status.OVERDUE),
                    ),
                    pk=trip.pk,
                )
                trip.km_after = km_after
                trip.distance_km = km_after - (trip.km_before or 0)
                trip.return_condition = return_condition
                trip.return_status = return_status
                trip.ends_at = timezone.now()
                trip.status = VehicleTrip.Status.COMPLETED
                trip.save(update_fields=[
                    'km_after', 'distance_km', 'return_condition', 'return_status',
                    'ends_at', 'status', 'updated_at',
                ])
                vehicle = trip.vehicle
                vehicle.current_km = km_after
                vehicle.status = return_status
                vehicle.save(update_fields=['current_km', 'status', 'updated_at'])
                order = trip.dispatch_order
                if order:
                    order.status = DispatchOrder.Status.COMPLETED
                    order.save(update_fields=['status', 'updated_at'])
                    DispatchHistory.objects.create(
                        order=order,
                        action='Tài xế cập nhật hoàn thành tại cổng lái xe',
                        performed_by=request.user,
                        detail=(
                            f'Số km cuối: {km_after}; tình trạng xe: '
                            f'{dict(VehicleTrip.ReturnStatus.choices)[return_status]}. '
                            f'Chờ quản trị viên xác nhận bàn giao.'
                        ),
                    )
                TripLog.objects.create(
                    trip=trip,
                    action='Tài xế cập nhật hoàn thành tại cổng lái xe',
                    detail=(
                        f'Số km cuối: {km_after}; quãng đường: {trip.distance_km} km; '
                        f'tình trạng xe: {return_status}; {return_condition}'
                    ),
                    performed_by=request.user,
                )
            messages.success(
                request,
                'Đã gửi cập nhật hoàn thành chuyến. Số liệu sẽ được quản trị viên xác nhận bàn giao.'
            )
            return redirect('driver_portal')

        return HttpResponse('Thao tác không hợp lệ.', status=400)

    return _render_driver_portal(request, driver)


@login_required(login_url='driver_login')
@require_http_methods(['POST'])
def driver_dispatch_action(request, order_id):
    if not Driver.objects.filter(user=request.user, is_active=True).exists():
        return HttpResponse('Tài khoản không được liên kết với hồ sơ lái xe đang hoạt động.', status=403)
    if request.POST.get('from_driver_app') != '1':
        return HttpResponse('Thao tác chỉ được phép gửi từ ứng dụng lái xe.', status=400)

    from apps.dispatch.views import dispatch_detail

    return dispatch_detail(request, order_id)


def driver_offline(request):
    return render(request, 'driver/offline.html')


def driver_service_worker(request):
    response = render(
        request,
        'driver/service-worker.js',
        content_type='application/javascript',
    )
    response['Service-Worker-Allowed'] = '/'
    return response


@never_cache
@require_http_methods(['POST'])
def driver_gps_update(request):
    if not request.user.is_authenticated:
        return JsonResponse({'detail': 'Vui lòng đăng nhập lại.'}, status=401)
    if request.content_type != 'application/json':
        return JsonResponse({'detail': 'Yêu cầu phải gửi dữ liệu JSON.'}, status=415)
    if len(request.body) > 4096:
        return JsonResponse({'detail': 'Dữ liệu GPS vượt quá kích thước cho phép.'}, status=413)
    try:
        payload = json.loads(request.body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({'detail': 'Dữ liệu GPS không đúng định dạng JSON.'}, status=400)
    if not isinstance(payload, dict):
        return JsonResponse({'detail': 'Dữ liệu GPS không hợp lệ.'}, status=400)

    driver = Driver.objects.filter(user=request.user, is_active=True).first()
    if not driver:
        return JsonResponse({'detail': 'Tài khoản chưa liên kết với hồ sơ lái xe đang hoạt động.'}, status=403)

    try:
        session_id = uuid.UUID(str(payload.get('session_id', '')))
    except (ValueError, AttributeError):
        return JsonResponse({'detail': 'Phiên chia sẻ GPS không hợp lệ.'}, status=400)

    action = payload.get('action')
    if action == 'stop':
        with transaction.atomic():
            position, _ = DriverGpsPosition.objects.select_for_update().get_or_create(driver=driver)
            if position.is_sharing and position.session_id != session_id:
                return JsonResponse(
                    {'detail': 'GPS đang được chia sẻ từ một phiên khác.'},
                    status=409,
                )
            position.is_sharing = False
            position.vehicle = None
            position.trip = None
            position.latitude = None
            position.longitude = None
            position.accuracy_m = None
            position.session_id = session_id
            position.recorded_at = None
            position.save(update_fields=(
                'is_sharing',
                'vehicle',
                'trip',
                'latitude',
                'longitude',
                'accuracy_m',
                'session_id',
                'recorded_at',
                'updated_at',
            ))
        return JsonResponse({'sharing': False})

    if action != 'update':
        return JsonResponse({'detail': 'Thao tác GPS không hợp lệ.'}, status=400)

    def parse_decimal(value):
        if isinstance(value, bool) or value is None:
            return None
        try:
            number = Decimal(str(value))
        except (InvalidOperation, ValueError):
            return None
        return number if number.is_finite() else None

    latitude = parse_decimal(payload.get('latitude'))
    longitude = parse_decimal(payload.get('longitude'))
    accuracy = parse_decimal(payload.get('accuracy_m'))
    if (
        latitude is None
        or longitude is None
        or not Decimal('-90') <= latitude <= Decimal('90')
        or not Decimal('-180') <= longitude <= Decimal('180')
        or (payload.get('accuracy_m') is not None and accuracy is None)
        or (accuracy is not None and not Decimal('0') <= accuracy <= Decimal('10000'))
    ):
        return JsonResponse({'detail': 'Tọa độ GPS hoặc độ chính xác không hợp lệ.'}, status=400)

    try:
        trip_id = int(payload.get('trip_id'))
    except (TypeError, ValueError):
        return JsonResponse({'detail': 'Cần chọn chuyến đang được phân công.'}, status=400)

    now = timezone.now()
    with transaction.atomic():
        trip = _assigned_trips(driver).select_for_update(of=('self',)).filter(
            status__in=(VehicleTrip.Status.IN_PROGRESS, VehicleTrip.Status.OVERDUE),
            pk=trip_id,
        ).select_related('vehicle').first()
        if not trip:
            return JsonResponse(
                {'detail': 'Chuyến không còn hoạt động hoặc không được phân công cho bạn.'},
                status=403,
            )

        position, _ = DriverGpsPosition.objects.select_for_update().get_or_create(driver=driver)
        if (
            position.is_sharing
            and position.recorded_at
            and (now - position.recorded_at).total_seconds() > 300
        ):
            position.is_sharing = False
            position.vehicle = None
            position.trip = None
            position.latitude = None
            position.longitude = None
            position.accuracy_m = None
            position.recorded_at = None
            position.save(update_fields=(
                'is_sharing',
                'vehicle',
                'trip',
                'latitude',
                'longitude',
                'accuracy_m',
                'recorded_at',
                'updated_at',
            ))
        if position.is_sharing and position.session_id != session_id:
            return JsonResponse(
                {'detail': 'GPS đang được chia sẻ từ một phiên khác. Hãy dừng phiên đó trước.'},
                status=409,
            )
        if not position.is_sharing and position.session_id == session_id:
            return JsonResponse(
                {'detail': 'Phiên chia sẻ GPS này đã dừng. Hãy bật chia sẻ lại.'},
                status=409,
            )
        if (
            position.is_sharing
            and position.recorded_at
            and (now - position.recorded_at).total_seconds() < 5
        ):
            return JsonResponse(
                {'detail': 'Vui lòng chờ trước khi gửi vị trí GPS tiếp theo.'},
                status=429,
            )

        position.vehicle = trip.vehicle
        position.trip = trip
        position.latitude = latitude.quantize(Decimal('0.000001'))
        position.longitude = longitude.quantize(Decimal('0.000001'))
        position.accuracy_m = accuracy.quantize(Decimal('0.01')) if accuracy is not None else None
        position.session_id = session_id
        position.is_sharing = True
        position.recorded_at = now
        position.save(update_fields=(
            'vehicle',
            'trip',
            'latitude',
            'longitude',
            'accuracy_m',
            'session_id',
            'is_sharing',
            'recorded_at',
            'updated_at',
        ))

    return JsonResponse({
        'sharing': True,
        'recorded_at': timezone.localtime(now).isoformat(),
    })
