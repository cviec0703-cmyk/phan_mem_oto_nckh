from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from apps.accounts.models import Unit
from apps.finance.models import FuelAllocation
from apps.operations.models import VehicleTrip

from .forms import (
    DispatchAssignmentForm,
    InterUnitSupportCostForm,
    InterUnitSupportPaymentForm,
    InterUnitSupportRequestForm,
)
from .models import (
    DispatchOrder,
    InterUnitSupportCost,
    InterUnitSupportEvent,
    InterUnitSupportRequest,
)
from .views import (
    _history,
    _is_dispatch_manager,
    _lock_drivers,
    _lock_vehicle,
    _save_assignment,
    _user_unit,
    _validate_assignment,
)


def _can_manage_unit(user, unit_id):
    return _is_dispatch_manager(user) or getattr(_user_unit(user), 'pk', None) == unit_id


def _record_support_event(support_request, action, actor, note=''):
    InterUnitSupportEvent.objects.create(
        support_request=support_request,
        action=action,
        actor=actor,
        note=note,
    )


def _support_requests_for_user(user):
    requests = InterUnitSupportRequest.objects.select_related(
        'requesting_unit',
        'supporting_unit',
        'requested_by',
        'reviewed_by',
        'dispatch_order',
    ).prefetch_related('other_costs')
    if _is_dispatch_manager(user):
        return requests
    unit = _user_unit(user)
    if not unit:
        return requests.none()
    return requests.filter(
        requesting_unit=unit,
    ) | requests.filter(supporting_unit=unit)


def _support_trip(support_request):
    if not support_request.dispatch_order_id:
        return None
    return VehicleTrip.objects.filter(
        dispatch_order_id=support_request.dispatch_order_id,
    ).select_related('vehicle', 'driver', 'unit').first()


def _format_vnd(value):
    """Format number as Vietnamese currency with dots as thousands separators."""
    try:
        value = float(value)
    except (ValueError, TypeError):
        return value
    if value < 0:
        return '-' + _format_vnd(-value)
    int_part = int(value)
    s = str(int_part)
    groups = []
    while len(s) > 3:
        groups.append(s[-3:])
        s = s[:-3]
    groups.append(s)
    groups.reverse()
    return '.'.join(groups)


def _support_costs(support_request):
    trip = _support_trip(support_request)
    fuel_allocations = FuelAllocation.objects.filter(trip=trip) if trip else FuelAllocation.objects.none()
    fuel_total = sum((allocation.amount for allocation in fuel_allocations), Decimal('0'))
    other_total = support_request.other_costs.aggregate(total=Sum('amount'))['total'] or Decimal('0')
    fuel_total_vnd = _format_vnd(fuel_total)
    return {
        'trip': trip,
        'fuel_allocations': fuel_allocations.select_related('created_by').order_by('issued_at', 'pk'),
        'other_costs': support_request.other_costs.select_related('recorded_by'),
        'fuel_total': fuel_total,
        'fuel_total_vnd': fuel_total_vnd,
        'other_total': other_total,
        'total': fuel_total + other_total,
    }


@login_required(login_url='/admin/login/')
def inter_unit_support_list(request):
    if not _is_dispatch_manager(request.user) and not _user_unit(request.user):
        return HttpResponse(status=403)
    supports = _support_requests_for_user(request.user)
    unit = _user_unit(request.user)
    if _is_dispatch_manager(request.user):
        support_groups = [
            {'title': 'Các yêu cầu xin hỗ trợ', 'items': supports.filter(direction=InterUnitSupportRequest.Direction.REQUEST)},
            {'title': 'Các đề nghị chủ động hỗ trợ', 'items': supports.filter(direction=InterUnitSupportRequest.Direction.OFFER)},
        ]
    else:
        support_groups = [
            {'title': 'Yêu cầu xin hỗ trợ do đơn vị tôi gửi', 'items': supports.filter(direction=InterUnitSupportRequest.Direction.REQUEST, requesting_unit=unit)},
            {'title': 'Yêu cầu xin hỗ trợ gửi đến đơn vị tôi', 'items': supports.filter(direction=InterUnitSupportRequest.Direction.REQUEST, supporting_unit=unit)},
            {'title': 'Đề nghị hỗ trợ do đơn vị tôi gửi', 'items': supports.filter(direction=InterUnitSupportRequest.Direction.OFFER, supporting_unit=unit)},
            {'title': 'Đề nghị hỗ trợ gửi đến đơn vị tôi', 'items': supports.filter(direction=InterUnitSupportRequest.Direction.OFFER, requesting_unit=unit)},
        ]
    return render(request, 'dispatch/support_list.html', {
        'support_groups': support_groups,
        'can_create': bool(unit or _is_dispatch_manager(request.user)),
    })


@login_required(login_url='/admin/login/')
@transaction.atomic
@require_http_methods(['GET', 'POST'])
def inter_unit_support_create(request):
    if not _is_dispatch_manager(request.user) and not _user_unit(request.user):
        return HttpResponse(status=403)
    form = InterUnitSupportRequestForm(request.POST or None, user=request.user)
    if request.method == 'POST' and form.is_valid():
        direction = form.cleaned_data['direction']
        support_request = InterUnitSupportRequest(
            requesting_unit=form.cleaned_data['requesting_unit'],
            supporting_unit=form.cleaned_data['supporting_unit'],
            requested_by=request.user,
            direction=direction,
            incident_reference=form.cleaned_data['incident_reference'],
            priority=form.cleaned_data['priority'],
            requested_vehicle_count=form.cleaned_data['requested_vehicle_count'],
            reimbursement_required=form.cleaned_data['reimbursement_required'],
            purpose=form.cleaned_data['purpose'],
            destination=form.cleaned_data['destination'],
            requested_vehicle_type=form.cleaned_data['requested_vehicle_type'],
            starts_at=form.cleaned_data['starts_at'],
            ends_at=form.cleaned_data['ends_at'],
            reason=form.cleaned_data['reason'],
            status=(
                InterUnitSupportRequest.Status.OFFERED
                if direction == InterUnitSupportRequest.Direction.OFFER
                else InterUnitSupportRequest.Status.PENDING
            ),
        )
        support_request.save()
        _record_support_event(
            support_request,
            'Tạo đề nghị chủ động hỗ trợ' if direction == InterUnitSupportRequest.Direction.OFFER else 'Gửi yêu cầu xin hỗ trợ',
            request.user,
            support_request.reason,
        )
        messages.success(
            request,
            'Đã gửi đề nghị chủ động hỗ trợ đến đơn vị nhận.'
            if direction == InterUnitSupportRequest.Direction.OFFER
            else 'Đã gửi yêu cầu hỗ trợ đến đơn vị được chọn.',
        )
        return redirect('inter_unit_support_detail', support_id=support_request.pk)
    is_offer = form.data.get('direction') == InterUnitSupportRequest.Direction.OFFER
    target_field = 'requesting_unit' if is_offer else 'supporting_unit'
    return render(request, 'dispatch/support_create.html', {
        'form': form,
        'available_support_units': max(
            Unit.objects.filter(is_active=True).count() - 1,
            0,
        ) if _is_dispatch_manager(request.user) else form.fields[target_field].queryset.count(),
        'can_manage_units': _is_dispatch_manager(request.user),
    })


@login_required(login_url='/admin/login/')
@transaction.atomic
@require_http_methods(['GET', 'POST'])
def inter_unit_support_detail(request, support_id):
    support_requests = _support_requests_for_user(request.user)
    if request.method == 'POST':
        support_requests = support_requests.select_for_update()
    support_request = get_object_or_404(support_requests, pk=support_id)
    is_provider = _can_manage_unit(request.user, support_request.supporting_unit_id)
    is_requester = _can_manage_unit(request.user, support_request.requesting_unit_id)
    if not is_provider and not is_requester:
        return HttpResponse(status=403)

    assignment_form = DispatchAssignmentForm(
        request.POST if request.method == 'POST' and request.POST.get('action') == 'accept' else None,
        user=request.user,
        unit=support_request.supporting_unit,
    )
    cost_form = InterUnitSupportCostForm(
        request.POST if request.method == 'POST' and request.POST.get('action') == 'add_cost' else None,
    )
    payment_form = InterUnitSupportPaymentForm(
        request.POST if request.method == 'POST' and request.POST.get('action') == 'record_payment' else None,
    )
    action = request.POST.get('action') if request.method == 'POST' else None
    cost_actions = {'add_cost', 'confirm_provider_cost', 'confirm_receiver_cost', 'record_payment'}
    if action in cost_actions and not support_request.reimbursement_required:
        messages.error(request, 'Hồ sơ này không yêu cầu đối chiếu hoặc hoàn trả chi phí.')
        return redirect('inter_unit_support_detail', support_id=support_request.pk)

    if action == 'accept':
        if not is_provider:
            return HttpResponse(status=403)
        expected_status = (
            InterUnitSupportRequest.Status.ACCEPTED
            if support_request.direction == InterUnitSupportRequest.Direction.OFFER
            else InterUnitSupportRequest.Status.PENDING
        )
        if support_request.status != expected_status:
            messages.error(request, 'Hồ sơ này chưa sẵn sàng để đơn vị cấp phương tiện phân công.')
            return redirect('inter_unit_support_detail', support_id=support_request.pk)
        if not assignment_form.is_valid():
            return render(request, 'dispatch/support_detail.html', {
                **_detail_context(
                    support_request,
                    request.user,
                    assignment_form=assignment_form,
                    cost_form=cost_form,
                    payment_form=payment_form,
                ),
                'support_error': True,
            }, status=400)
        vehicle = assignment_form.cleaned_data['vehicle']
        drivers = list(assignment_form.cleaned_data['drivers'])
        if vehicle.unit_id != support_request.supporting_unit_id or any(
            driver.unit_id != support_request.supporting_unit_id for driver in drivers
        ):
            return HttpResponse(status=403)
        error = _validate_assignment(
            vehicle,
            drivers,
            support_request.starts_at,
            support_request.ends_at,
        )
        if error:
            messages.error(request, error)
            return redirect('inter_unit_support_detail', support_id=support_request.pk)
        try:
            with transaction.atomic():
                locked_vehicle = _lock_vehicle(vehicle.pk)
                locked_drivers = _lock_drivers(drivers)
                error = _validate_assignment(
                    locked_vehicle,
                    locked_drivers,
                    support_request.starts_at,
                    support_request.ends_at,
                )
                if error:
                    messages.error(request, error)
                    return redirect('inter_unit_support_detail', support_id=support_request.pk)
                dispatch_order = DispatchOrder.objects.create(
                    code=f'HT-{support_request.starts_at:%y%m%d}-{support_request.pk:06d}',
                    unit=support_request.supporting_unit,
                    vehicle=locked_vehicle,
                    requester=request.user,
                    purpose=support_request.purpose,
                    starts_at=support_request.starts_at,
                    ends_at=support_request.ends_at,
                    status=DispatchOrder.Status.APPROVED,
                    reason=(
                        f'Hỗ trợ liên đơn vị {support_request.code}; '
                        f'{support_request.requesting_unit.name}; '
                        f'địa điểm: {support_request.destination}. '
                        f'{support_request.reason}'
                    ),
                )
                _save_assignment(dispatch_order, locked_vehicle, locked_drivers, request.user)
                support_request.dispatch_order = dispatch_order
                support_request.status = InterUnitSupportRequest.Status.ASSIGNED
                support_request.reviewed_by = request.user
                support_request.reviewed_at = timezone.now()
                support_request.save(update_fields=(
                    'dispatch_order',
                    'status',
                    'reviewed_by',
                    'reviewed_at',
                    'updated_at',
                ))
                _record_support_event(
                    support_request,
                    'Đơn vị cấp phương tiện tiếp nhận và phân công',
                    request.user,
                    f'Phương tiện {locked_vehicle.plate_number}; tài xế: {", ".join(driver.full_name for driver in locked_drivers)}.',
                )
                _history(
                    dispatch_order,
                    request.user,
                    'Tiếp nhận điều động hỗ trợ liên đơn vị',
                    f'{support_request.code} · hỗ trợ {support_request.requesting_unit.name}.',
                )
        except IntegrityError:
            messages.error(request, 'Không thể nhận yêu cầu do dữ liệu vừa thay đổi. Hãy thử lại.')
            return redirect('inter_unit_support_detail', support_id=support_request.pk)
        messages.success(request, 'Đã nhận yêu cầu, phân công xe và gửi nhiệm vụ đến tài xế.')
        return redirect('inter_unit_support_detail', support_id=support_request.pk)

    if action == 'decline':
        if not is_provider:
            return HttpResponse(status=403)
        expected_status = (
            InterUnitSupportRequest.Status.ACCEPTED
            if support_request.direction == InterUnitSupportRequest.Direction.OFFER
            else InterUnitSupportRequest.Status.PENDING
        )
        if support_request.status != expected_status:
            messages.error(request, 'Hồ sơ này không còn chờ đơn vị cấp phương tiện phản hồi.')
        else:
            note = request.POST.get('response_note', '').strip()
            if not note:
                messages.error(request, 'Cần nêu lý do khi từ chối yêu cầu hỗ trợ.')
            else:
                support_request.status = InterUnitSupportRequest.Status.DECLINED
                support_request.response_note = note
                support_request.reviewed_by = request.user
                support_request.reviewed_at = timezone.now()
                support_request.save(update_fields=(
                    'status',
                    'response_note',
                    'reviewed_by',
                    'reviewed_at',
                    'updated_at',
                ))
                _record_support_event(support_request, 'Đơn vị cấp phương tiện từ chối', request.user, note)
                messages.success(request, 'Đã ghi nhận từ chối đề nghị hỗ trợ.')
        return redirect('inter_unit_support_detail', support_id=support_request.pk)

    if action in ('accept_offer', 'decline_offer'):
        if not is_requester or support_request.direction != InterUnitSupportRequest.Direction.OFFER:
            return HttpResponse(status=403)
        if support_request.status != InterUnitSupportRequest.Status.OFFERED:
            messages.error(request, 'Đề nghị này không còn chờ đơn vị nhận xác nhận.')
        elif action == 'accept_offer':
            support_request.status = InterUnitSupportRequest.Status.ACCEPTED
            support_request.reviewed_by = request.user
            support_request.reviewed_at = timezone.now()
            support_request.response_note = request.POST.get('response_note', '').strip()
            support_request.save(update_fields=(
                'status', 'reviewed_by', 'reviewed_at', 'response_note', 'updated_at',
            ))
            _record_support_event(
                support_request,
                'Đơn vị nhận xác nhận đề nghị hỗ trợ',
                request.user,
                support_request.response_note,
            )
            messages.success(request, 'Đã xác nhận nhu cầu; đơn vị chủ động hỗ trợ có thể phân công nguồn lực.')
        else:
            note = request.POST.get('response_note', '').strip()
            if not note:
                messages.error(request, 'Vui lòng nêu lý do không tiếp nhận đề nghị hỗ trợ.')
            else:
                support_request.status = InterUnitSupportRequest.Status.DECLINED
                support_request.reviewed_by = request.user
                support_request.reviewed_at = timezone.now()
                support_request.response_note = note
                support_request.save(update_fields=(
                    'status', 'reviewed_by', 'reviewed_at', 'response_note', 'updated_at',
                ))
                _record_support_event(support_request, 'Đơn vị nhận từ chối đề nghị hỗ trợ', request.user, note)
                messages.success(request, 'Đã ghi nhận phản hồi từ chối đề nghị hỗ trợ.')
        return redirect('inter_unit_support_detail', support_id=support_request.pk)

    if action == 'add_cost':
        if not is_provider:
            return HttpResponse(status=403)
        if support_request.status != InterUnitSupportRequest.Status.WAITING_CONFIRMATION:
            messages.error(request, 'Chỉ bổ sung chi phí trước khi đơn vị hỗ trợ xác nhận quyết toán.')
            return redirect('inter_unit_support_detail', support_id=support_request.pk)
        if cost_form.is_valid():
            InterUnitSupportCost.objects.create(
                support_request=support_request,
                recorded_by=request.user,
                **cost_form.cleaned_data,
            )
            messages.success(request, 'Đã ghi nhận chi phí hỗ trợ có chứng từ.')
            return redirect('inter_unit_support_detail', support_id=support_request.pk)

    if action == 'confirm_provider_cost':
        if not is_provider:
            return HttpResponse(status=403)
        if support_request.status != InterUnitSupportRequest.Status.WAITING_CONFIRMATION:
            messages.error(request, 'Chi phí chưa ở trạng thái chờ xác nhận của đơn vị hỗ trợ.')
        else:
            costs = _support_costs(support_request)
            support_request.confirmed_fuel_amount = costs['fuel_total']
            support_request.confirmed_other_amount = costs['other_total']
            support_request.confirmed_total = costs['total']
            support_request.provider_confirmed_by = request.user
            support_request.provider_confirmed_at = timezone.now()
            support_request.status = InterUnitSupportRequest.Status.WAITING_RECEIVER
            support_request.save(update_fields=(
                'confirmed_fuel_amount',
                'confirmed_other_amount',
                'confirmed_total',
                'provider_confirmed_by',
                'provider_confirmed_at',
                'status',
                'updated_at',
            ))
            messages.success(request, 'Đã xác nhận chi phí thực tế và chuyển đơn vị đề nghị đối chiếu.')
        return redirect('inter_unit_support_detail', support_id=support_request.pk)

    if action == 'confirm_receiver_cost':
        if not is_requester:
            return HttpResponse(status=403)
        if support_request.status != InterUnitSupportRequest.Status.WAITING_RECEIVER:
            messages.error(request, 'Chi phí chưa chờ đơn vị đề nghị xác nhận.')
        else:
            costs = _support_costs(support_request)
            if (
                costs['fuel_total'] != support_request.confirmed_fuel_amount
                or costs['other_total'] != support_request.confirmed_other_amount
            ):
                support_request.status = InterUnitSupportRequest.Status.WAITING_CONFIRMATION
                support_request.provider_confirmed_by = None
                support_request.provider_confirmed_at = None
                support_request.receiver_confirmed_by = None
                support_request.receiver_confirmed_at = None
                support_request.save(update_fields=(
                    'status',
                    'provider_confirmed_by',
                    'provider_confirmed_at',
                    'receiver_confirmed_by',
                    'receiver_confirmed_at',
                    'updated_at',
                ))
                messages.error(request, 'Chi phí thực tế đã thay đổi; đơn vị hỗ trợ cần đối chiếu và xác nhận lại.')
            else:
                support_request.receiver_confirmed_by = request.user
                support_request.receiver_confirmed_at = timezone.now()
                support_request.status = InterUnitSupportRequest.Status.CONFIRMED
                support_request.save(update_fields=(
                    'receiver_confirmed_by',
                    'receiver_confirmed_at',
                    'status',
                    'updated_at',
                ))
                messages.success(request, 'Hai bên đã xác nhận chi phí hỗ trợ.')
        return redirect('inter_unit_support_detail', support_id=support_request.pk)

    if action == 'record_payment':
        if not is_provider:
            return HttpResponse(status=403)
        if support_request.status != InterUnitSupportRequest.Status.CONFIRMED:
            messages.error(request, 'Chỉ ghi nhận hoàn trả sau khi hai bên xác nhận chi phí.')
            return redirect('inter_unit_support_detail', support_id=support_request.pk)
        costs = _support_costs(support_request)
        if (
            costs['fuel_total'] != support_request.confirmed_fuel_amount
            or costs['other_total'] != support_request.confirmed_other_amount
        ):
            support_request.status = InterUnitSupportRequest.Status.WAITING_CONFIRMATION
            support_request.provider_confirmed_by = None
            support_request.provider_confirmed_at = None
            support_request.receiver_confirmed_by = None
            support_request.receiver_confirmed_at = None
            support_request.save(update_fields=(
                'status',
                'provider_confirmed_by',
                'provider_confirmed_at',
                'receiver_confirmed_by',
                'receiver_confirmed_at',
                'updated_at',
            ))
            messages.error(request, 'Chi phí thực tế đã thay đổi sau khi xác nhận; vui lòng đối chiếu lại trước khi ghi nhận hoàn trả.')
            return redirect('inter_unit_support_detail', support_id=support_request.pk)
        if payment_form.is_valid():
            support_request.paid_amount = support_request.confirmed_total
            support_request.paid_on = payment_form.cleaned_data['paid_on']
            support_request.payment_reference = payment_form.cleaned_data['payment_reference']
            support_request.paid_by = request.user
            support_request.paid_at = timezone.now()
            support_request.status = InterUnitSupportRequest.Status.PAID
            support_request.save(update_fields=(
                'paid_amount',
                'paid_on',
                'payment_reference',
                'paid_by',
                'paid_at',
                'status',
                'updated_at',
            ))
            messages.success(request, 'Đã ghi nhận hoàn trả chi phí hỗ trợ.')
            return redirect('inter_unit_support_detail', support_id=support_request.pk)

    if action == 'cancel':
        initiated_by_provider = support_request.direction == InterUnitSupportRequest.Direction.OFFER
        can_cancel = is_provider if initiated_by_provider else is_requester
        if not can_cancel:
            return HttpResponse(status=403)
        cancellable_statuses = (
            (InterUnitSupportRequest.Status.OFFERED, InterUnitSupportRequest.Status.ACCEPTED)
            if initiated_by_provider
            else (InterUnitSupportRequest.Status.PENDING,)
        )
        if support_request.status not in cancellable_statuses:
            messages.error(request, 'Không thể rút hồ sơ sau khi đơn vị kia đã phản hồi hoặc chuyến đã được phân công.')
        else:
            support_request.status = InterUnitSupportRequest.Status.CANCELLED
            support_request.save(update_fields=('status', 'updated_at'))
            _record_support_event(support_request, 'Đơn vị khởi tạo rút hồ sơ', request.user)
            messages.success(request, 'Đã rút hồ sơ hỗ trợ.')
        return redirect('inter_unit_support_list')

    if action:
        if action == 'add_cost' and not cost_form.is_valid():
            pass
        else:
            return HttpResponse('Thao tác không hợp lệ.', status=400)

    return render(request, 'dispatch/support_detail.html', _detail_context(
        support_request,
        request.user,
        assignment_form=assignment_form,
        cost_form=cost_form,
        payment_form=payment_form,
    ))


def _detail_context(
    support_request,
    user,
    assignment_form=None,
    cost_form=None,
    payment_form=None,
):
    costs = _support_costs(support_request)
    trip = costs['trip']
    return {
        'support': support_request,
        'events': support_request.events.select_related('actor').all(),
        'trip': trip,
        'fuel_allocations': costs['fuel_allocations'],
        'other_costs': costs['other_costs'],
        'actual_fuel_total': costs['fuel_total'],
        'fuel_total_vnd': costs['fuel_total_vnd'],
        'actual_other_total': costs['other_total'],
        'actual_total': costs['total'],
        'is_provider': _can_manage_unit(user, support_request.supporting_unit_id),
        'is_requester': _can_manage_unit(user, support_request.requesting_unit_id),
        'provider_can_assign': (
            support_request.status == InterUnitSupportRequest.Status.PENDING
            if support_request.direction == InterUnitSupportRequest.Direction.REQUEST
            else support_request.status == InterUnitSupportRequest.Status.ACCEPTED
        ),
        'receiver_can_confirm_offer': (
            support_request.direction == InterUnitSupportRequest.Direction.OFFER
            and support_request.status == InterUnitSupportRequest.Status.OFFERED
        ),
        'initiator_can_cancel': (
            _can_manage_unit(user, support_request.supporting_unit_id)
            if support_request.direction == InterUnitSupportRequest.Direction.OFFER
            else _can_manage_unit(user, support_request.requesting_unit_id)
        ),
        'assignment_form': assignment_form or DispatchAssignmentForm(
            user=user,
            unit=support_request.supporting_unit,
        ),
        'cost_form': cost_form or InterUnitSupportCostForm(),
        'payment_form': payment_form or InterUnitSupportPaymentForm(),
    }
