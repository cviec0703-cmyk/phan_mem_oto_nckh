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
from apps.maintenance.models import RepairRequest, TechnicalAssessment, TechnicalAlert
from apps.vehicles.models import Vehicle

from .driver_forms import (
    DriverAssignmentReportForm,
    DriverAssessmentForm,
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
    bound_start_form=None,
    bound_start_order_id=None,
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
        receipt_form = DriverReceiptForm()
        if trip.pk == bound_trip_id and bound_action == 'upload_receipt':
            receipt_form = bound_form
        trip_cards.append({
            'trip': trip,
            'minimum_km': minimum_km,
            'fuel_form': fuel_form,
            'issue_form': issue_form,
            'receipt_form': receipt_form,
            'recent_attachments': list(trip.attachments.order_by('-created_at')[:3]),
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
        if (
            bound_start_form
            and bound_start_order_id
            and str(row['order'].pk) == str(bound_start_order_id)
        ):
            row['start_form'] = bound_start_form
        else:
            min_km = row['order'].vehicle.current_km if row['order'].vehicle else 0
            row['start_form'] = DriverTripStartForm(minimum_km=min_km, initial={'km_before': min_km})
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
    completed_trip_rows = []
    for trip in completed_trips:
        marker = f'[Đánh giá từ tài xế {driver.full_name} - chuyến {trip.code}]'
        already_assessed = TechnicalAssessment.objects.filter(
            vehicle=trip.vehicle,
            note__startswith=marker,
        ).exists()
        assessment_form = DriverAssessmentForm()
        if bound_action == 'submit_assessment' and str(bound_trip_id) == str(trip.pk) and bound_form is not None:
            assessment_form = bound_form
        completed_trip_rows.append({
            'trip': trip,
            'already_assessed': already_assessed,
            'assessment_form': assessment_form,
        })
    suggestions_query = DriverSuggestion.objects.filter(driver=driver).select_related(
        'reviewed_by',
        'dispatch_order',
    )
    suggestions = list(suggestions_query[:5])
    notifications = list(
        DriverNotification.objects.filter(driver=driver).order_by('-created_at', '-pk')[:10]
    )
    unread_notification_count = DriverNotification.objects.filter(driver=driver, is_read=False).count()
    return render(request, 'driver/home.html', {
        'driver': driver,
        'trip_cards': trip_cards,
        'assigned_order_rows': assigned_order_rows,
        'assigned_order_count': len(assigned_order_rows),
        'pending_approval_order_count': pending_approval_order_count,
        'waiting_order_count': waiting_order_count,
        'accepted_order_count': accepted_order_count,
        'driver_notification_count': pending_approval_order_count + waiting_order_count + unread_notification_count,
        'driver_notifications': notifications,
        'unread_notification_count': unread_notification_count,
        'active_trip_count': len(active_trips),
        'gps_trips': active_trips,
        'finish_trip_count': sum(bool(trip.dispatch_order_id) for trip in active_trips),
        'completed_trips': completed_trips,
        'completed_trip_rows': completed_trip_rows,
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
        trip = None
        if action == 'submit_assessment':
            trip = get_object_or_404(
                _assigned_trips(driver).filter(status=VehicleTrip.Status.COMPLETED),
                pk=trip_id,
            )
        elif action in ('report_fuel', 'report_issue', 'upload_receipt', 'finish'):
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

        if action == 'submit_assessment':
            form = DriverAssessmentForm(request.POST)
            if not form.is_valid():
                return _render_driver_portal(
                    request,
                    driver,
                    bound_form=form,
                    bound_action=action,
                    bound_trip_id=trip.pk,
                    status=400,
                )
            condition = dict(form.fields['condition'].choices).get(
                form.cleaned_data['condition'], form.cleaned_data['condition']
            )
            note = form.cleaned_data['note']
            is_ready = form.cleaned_data['condition'] == 'BINH_THUONG'
            with transaction.atomic():
                trip = get_object_or_404(
                    _assigned_trips(driver).select_for_update().filter(
                        status=VehicleTrip.Status.COMPLETED,
                    ),
                    pk=trip.pk,
                )
                # avoid duplicate assessment by same driver for same trip
                marker = f'[Đánh giá từ tài xế {driver.full_name} - chuyến {trip.code}]'
                existing = TechnicalAssessment.objects.filter(
                    vehicle=trip.vehicle,
                    note__startswith=marker,
                ).exists()
                if existing:
                    messages.info(request, 'Bạn đã gửi đánh giá cho chuyến này rồi.')
                    return redirect('driver_portal')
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
            messages.success(request, 'Đã gửi đánh giá tình trạng xe cho quản trị/đơn vị kỹ thuật.')
            return redirect('driver_portal')

        if action == 'upload_receipt':
            form = DriverReceiptForm(request.POST, request.FILES)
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
                receipt_type = dict(form.fields['receipt_type'].choices).get(
                    form.cleaned_data['receipt_type'], 'Chứng từ'
                )
                title = f"[{receipt_type}] {form.cleaned_data['title']}".strip()
                attachment = UsageAttachment.objects.create(
                    trip=trip,
                    title=title[:200],
                    file=form.cleaned_data['file'],
                    uploaded_by=request.user,
                )
                TripLog.objects.create(
                    trip=trip,
                    action='Tài xế nộp chứng từ/biên bản',
                    detail=f'{title} (tệp: {attachment.file.name.rsplit("/", 1)[-1]})',
                    performed_by=request.user,
                )
            messages.success(request, 'Đã nộp chứng từ/biên bản cho chuyến.')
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
                        detail=(
                            f'Số km cuối: {km_after}; tình trạng xe đề xuất: '
                            f'{dict(VehicleTrip.ReturnStatus.choices)[return_status]}. '
                            f'Chờ quản trị viên xác nhận bàn giao.'
                        ),
                    )
                TripLog.objects.create(
                    trip=trip,
                    action='Tài xế cập nhật hoàn thành, chờ xác nhận bàn giao',
                    detail=(
                        f'Số km cuối: {km_after}; quãng đường: {trip.distance_km} km; '
                        f'tình trạng xe đề xuất: {return_status}; {return_condition}'
                    ),
                    performed_by=request.user,
                )
            messages.success(
                request,
                'Đã gửi cập nhật hoàn thành chuyến. Chờ quản trị viên xác nhận bàn giao phương tiện.'
            )
            return redirect('driver_portal')

        if action == 'start':
            order_id = request.POST.get('order_id', '').strip()
            if not order_id.isdigit():
                messages.error(request, 'Mã đơn hàng không hợp lệ.')
                return redirect('driver_portal')

            # determine minimum km from order vehicle for validation
            target_order = DispatchOrder.objects.filter(
                pk=order_id,
                assignment__drivers__driver=driver,
                status=DispatchOrder.Status.APPROVED,
            ).select_related('vehicle').first()
            min_km = target_order.vehicle.current_km if target_order and target_order.vehicle else 0

            form = DriverTripStartForm(
                request.POST,
                request.FILES,
                minimum_km=min_km,
            )
            if not form.is_valid():
                return _render_driver_portal(
                    request,
                    driver,
                    bound_start_form=form,
                    bound_start_order_id=order_id,
                    status=400,
                )

            km_before = form.cleaned_data['km_before']
            condition_notes = form.cleaned_data.get('condition_notes') or ''
            condition_images = request.FILES.getlist('condition_images')
            # validate all uploaded images
            image_errors = []
            max_size = 5 * 1024 * 1024
            signatures = {
                '.jpg': lambda h: h.startswith(b'\xff\xd8\xff'),
                '.jpeg': lambda h: h.startswith(b'\xff\xd8\xff'),
                '.png': lambda h: h.startswith(b'\x89PNG\r\n\x1a\n'),
            }
            for img_file in condition_images:
                if img_file.size > max_size:
                    image_errors.append(f'{img_file.name}: vượt quá 5 MB.')
                    continue
                ext = __import__('pathlib').Path(img_file.name).suffix.lower()
                sig = signatures.get(ext)
                if not sig:
                    image_errors.append(f'{img_file.name}: chỉ chấp nhận JPG/JPEG/PNG.')
                    continue
                header = img_file.read(8)
                img_file.seek(0)
                if not sig(header):
                    image_errors.append(f'{img_file.name}: không phải ảnh hợp lệ.')
            if image_errors:
                from django.contrib import messages as _messages
                _messages.error(request, 'Ảnh không hợp lệ: ' + ' '.join(image_errors))
                return _render_driver_portal(
                    request, driver,
                    bound_start_form=form,
                    bound_start_order_id=order_id,
                    status=400,
                )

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
                    messages.error(request, 'Đơn hàng này chưa được phân công phương tiện.')
                    return redirect('driver_portal')
                if vehicle.status not in (Vehicle.Status.READY, Vehicle.Status.ASSIGNED):
                    messages.error(
                        request,
                        'Phương tiện hiện không ở trạng thái sẵn sàng để bắt đầu chuyến.'
                    )
                    return redirect('driver_portal')

                # Kiểm tra lịch trùng của xe và tài xế
                from apps.dispatch.views import (
                    _has_schedule_conflict,
                    _driver_has_schedule_conflict,
                    RESERVED_STATUSES,
                    ACTIVE_STATUSES,
                )
                starts_at = timezone.now()
                ends_at = order.ends_at
                if _has_schedule_conflict(
                    DispatchOrder, vehicle, starts_at, ends_at, order
                ):
                    messages.error(
                        request,
                        'Phương tiện đã có lịch điều động trùng thời gian hoặc đang được sử dụng.'
                    )
                    return redirect('driver_portal')
                if _driver_has_schedule_conflict(
                    driver, starts_at, ends_at, order
                ):
                    messages.error(
                        request,
                        'Tài xế đã có lịch điều động trùng thời gian hoặc đang thực hiện chuyến khác.'
                    )
                    return redirect('driver_portal')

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
                    messages.error(request, 'Chuyến sử dụng đã được tạo trước đó.')
                    return redirect('driver_portal')

                vehicle.status = Vehicle.Status.IN_USE
                vehicle.current_km = km_before
                vehicle.save(update_fields=['status', 'current_km', 'updated_at'])

                order.status = DispatchOrder.Status.IN_USE
                order.save(update_fields=['status', 'updated_at'])

                VehicleMileage.objects.create(trip=trip, km_value=km_before, is_start=True)
                TripLog.objects.create(
                    trip=trip,
                    action='Tài xế bắt đầu sử dụng phương tiện',
                    detail=(
                        f'Số km đầu: {km_before}. '
                        f'Tình trạng xe khi nhận: {condition_notes or "Không ghi chú"}.'
                    ),
                    performed_by=request.user,
                )
                DispatchHistory.objects.create(
                    order=order,
                    action='Tài xế bắt đầu chuyến tại cổng lái xe',
                    performed_by=request.user,
                    detail=(
                        f'Số km đầu: {km_before}. '
                        f'Tình trạng xe khi nhận: {condition_notes or "Không ghi chú"}.'
                    ),
                )

                # Lưu ảnh tình trạng xe nhận (nếu có)
                for img_file in condition_images:
                    VehicleConditionPhoto.objects.create(
                        trip=trip,
                        image=img_file,
                        note=condition_notes or 'Tình trạng xe khi nhận',
                    )

            messages.success(
                request,
                f'Đã bắt đầu chuyến {trip.code}. Số km đầu: {km_before} km.'
            )
            return redirect('driver_portal')

        return HttpResponse('Thao tác không hợp lệ.', status=400)


    return _render_driver_portal(request, driver)


@login_required(login_url='driver_login')
@require_http_methods(['GET'])
def driver_notifications_feed(request):
    driver = Driver.objects.filter(user=request.user, is_active=True).first()
    if not driver:
        return JsonResponse({'ok': False, 'error': 'forbidden'}, status=403)
    items = []
    for n in DriverNotification.objects.filter(driver=driver).order_by('-created_at', '-pk')[:10]:
        items.append({
            'id': n.pk,
            'title': n.title,
            'message': n.message,
            'level': n.level,
            'is_read': n.is_read,
            'created_at': timezone.localtime(n.created_at).strftime('%d/%m/%Y %H:%M'),
            'order_code': n.dispatch_order.code if n.dispatch_order_id else '',
        })
    unread = DriverNotification.objects.filter(driver=driver, is_read=False).count()
    return JsonResponse({'ok': True, 'unread': unread, 'items': items})


@login_required(login_url='driver_login')
@require_http_methods(['POST'])
def driver_notifications_read(request):
    driver = Driver.objects.filter(user=request.user, is_active=True).first()
    if not driver:
        return JsonResponse({'ok': False, 'error': 'forbidden'}, status=403)
    DriverNotification.objects.filter(driver=driver, is_read=False).update(is_read=True)
    return JsonResponse({'ok': True, 'unread': 0})


@login_required(login_url='driver_login')
@require_http_methods(['POST'])
def driver_dispatch_action(request, order_id):
    if not Driver.objects.filter(user=request.user, is_active=True).exists():
        return HttpResponse('Tài khoản không được liên kết với hồ sơ lái xe đang hoạt động.', status=403)
    if request.POST.get('from_driver_app') != '1':
        return HttpResponse('Thao tác chỉ được phép gửi từ ứng dụng lái xe.', status=400)

    from apps.dispatch.views import dispatch_detail

    return dispatch_detail(request, order_id)


@login_required(login_url='driver_login')
@require_http_methods(['GET'])
def driver_history(request):
    driver = Driver.objects.filter(user=request.user, is_active=True).select_related('unit').first()
    if not driver:
        return render(request, 'driver/unlinked.html', status=403)

    trip_logs = list(
        TripLog.objects.filter(
            Q(performed_by=request.user) | Q(trip__driver=driver) | Q(trip__dispatch_order__assignment__drivers__driver=driver)
        ).select_related('trip', 'trip__vehicle').distinct().order_by('-recorded_at', '-pk')[:100]
    )
    dispatch_histories = list(
        DispatchHistory.objects.filter(
            Q(performed_by=request.user) | Q(order__assignment__drivers__driver=driver)
        ).select_related('order', 'performed_by').distinct().order_by('-created_at', '-pk')[:100]
    )
    fuel_allocations = list(
        FuelAllocation.objects.filter(
            Q(created_by=request.user) | Q(trip__driver=driver) | Q(trip__dispatch_order__assignment__drivers__driver=driver)
        ).select_related('vehicle', 'trip').distinct().order_by('-issued_at', '-pk')[:50]
    )
    suggestions = list(
        DriverSuggestion.objects.filter(driver=driver).select_related('dispatch_order').order_by('-created_at', '-pk')[:50]
    )
    notifications = list(
        DriverNotification.objects.filter(driver=driver).order_by('-created_at', '-pk')[:50]
    )

    events = []
    for log in trip_logs:
        events.append({
            'time': log.recorded_at,
            'kind': 'Chuyến xe',
            'title': log.action,
            'detail': log.detail,
            'ref': log.trip.code if log.trip_id else '',
        })
    for h in dispatch_histories:
        events.append({
            'time': h.created_at,
            'kind': 'Điều động',
            'title': h.action,
            'detail': h.detail,
            'ref': h.order.code if h.order_id else '',
        })
    for f in fuel_allocations:
        events.append({
            'time': timezone.make_aware(timezone.datetime.combine(f.issued_at, timezone.datetime.min.time())) if timezone.is_naive(timezone.datetime.combine(f.issued_at, timezone.datetime.min.time())) else timezone.datetime.combine(f.issued_at, timezone.datetime.min.time()),
            'kind': 'Nhiên liệu',
            'title': f'Cấp phát nhiên liệu {f.code}',
            'detail': f'{f.liters} lít tại {f.km} km · {f.vehicle.plate_number if f.vehicle_id else ""}',
            'ref': f.trip.code if f.trip_id else '',
        })
    for s in suggestions:
        events.append({
            'time': s.created_at,
            'kind': 'Đề xuất',
            'title': s.title,
            'detail': f'{s.get_status_display()} - {s.description[:120]}',
            'ref': s.dispatch_order.code if s.dispatch_order_id else '',
        })
    for n in notifications:
        events.append({
            'time': n.created_at,
            'kind': 'Thông báo',
            'title': n.title,
            'detail': n.message,
            'ref': n.dispatch_order.code if n.dispatch_order_id else '',
        })

    # normalize datetimes for sorting
    normalized = []
    for e in events:
        t = e['time']
        if t is None:
            continue
        if timezone.is_naive(t):
            t = timezone.make_aware(t)
        e['time'] = t
        normalized.append(e)
    normalized.sort(key=lambda x: x['time'], reverse=True)

    return render(request, 'driver/history.html', {
        'driver': driver,
        'events': normalized[:200],
        'event_count': len(normalized[:200]),
    })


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
