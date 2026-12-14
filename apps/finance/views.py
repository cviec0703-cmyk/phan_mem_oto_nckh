import csv
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q, Sum
from django.db.models.functions import TruncMonth
from django.http import HttpResponse, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.accounts.models import SystemConfiguration, Unit
from apps.operations.models import VehicleTrip
from apps.vehicles.models import Vehicle

from .forms import FuelAllocationForm, FuelStandardForm, VehicleExpenseForm
from .models import FuelAllocation, FuelSettlement, FuelStandard, VehicleExpense


TAB_NAMES = {
    'allocations': 'Cấp phát nhiên liệu',
    'standards': 'Định mức nhiên liệu',
    'settlements': 'Quyết toán nhiên liệu',
    'expenses': 'Chi phí phương tiện',
}
MONEY_QUANTUM = Decimal('0.01')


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


def _is_finance_manager(user):
    return bool(
        user.is_authenticated
        and (
            user.is_superuser
            or user.has_perm('auth.change_user')
            or user.has_perm('finance.change_fuelallocation')
        )
    )


def _user_unit(user):
    return getattr(getattr(user, 'profile', None), 'unit', None)


def _visible_units(user):
    if _is_finance_manager(user):
        return Unit.objects.filter(is_active=True)
    unit = _user_unit(user)
    return Unit.objects.filter(pk=unit.pk) if unit else Unit.objects.none()


def _allocations_for_user(user):
    allocations = FuelAllocation.objects.select_related(
        'vehicle', 'vehicle__unit', 'trip', 'unit', 'created_by', 'settlement',
    )
    if _is_finance_manager(user):
        return allocations
    unit = _user_unit(user)
    return allocations.filter(unit=unit) if unit else allocations.none()


def _expenses_for_user(user):
    expenses = VehicleExpense.objects.select_related('vehicle', 'vehicle__unit', 'created_by')
    if _is_finance_manager(user):
        return expenses
    unit = _user_unit(user)
    return expenses.filter(vehicle__unit=unit) if unit else expenses.none()


def _date_filters(request, queryset, field):
    start_text = request.GET.get('start', '').strip()
    end_text = request.GET.get('end', '').strip()
    start = _parse_filter_date(request, start_text, 'Ngày bắt đầu')
    end = _parse_filter_date(request, end_text, 'Ngày kết thúc')
    if start and end and start > end:
        messages.error(request, 'Ngày bắt đầu không được sau ngày kết thúc.')
        start = end = None
    queryset = _filter_date_range(queryset, field, start, end)
    return queryset, start_text, end_text, start, end


def _filter_date_range(queryset, field, start, end):
    if start:
        queryset = queryset.filter(**{f'{field}__gte': start})
    if end:
        queryset = queryset.filter(**{f'{field}__lte': end})
    return queryset


def _parse_filter_date(request, value, label):
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        messages.error(request, f'{label} không hợp lệ.')
        return None


def _apply_unit_filter(request, user, queryset, field):
    unit_id = request.GET.get('unit', '').strip()
    if _is_finance_manager(user):
        if unit_id.isdigit():
            queryset = queryset.filter(**{field: unit_id})
        elif unit_id:
            messages.error(request, 'Đơn vị lọc không hợp lệ.')
    else:
        unit = _user_unit(user)
        queryset = queryset.filter(**{field: unit.pk}) if unit else queryset.none()
    return queryset, unit_id


def _standard_for(allocation, standards):
    matching = [
        standard for standard in standards
        if standard.vehicle_type.casefold() == allocation.vehicle.vehicle_type.casefold()
        and standard.effective_from <= allocation.issued_at
        and (standard.effective_to is None or standard.effective_to >= allocation.issued_at)
    ]
    return max(matching, key=lambda standard: standard.effective_from, default=None)


def _fuel_row(allocation, standards, deviation_percent):
    settled = getattr(allocation, 'settlement', None)
    standard = _standard_for(allocation, standards)
    if settled:
        standard_liters = settled.standard_liters
        deviation = settled.deviation_liters
        status = settled.status
        is_settled = True
    elif standard:
        standard_liters = (
            Decimal(allocation.km) * standard.liters_per_100km / Decimal('100')
        ).quantize(MONEY_QUANTUM, rounding=ROUND_HALF_UP)
        deviation = (allocation.liters - standard_liters).quantize(MONEY_QUANTUM)
        allowed = standard_liters * (
            Decimal('1') + Decimal(deviation_percent) / Decimal('100')
        )
        status = FuelSettlement.Status.OVER if allocation.liters > allowed else FuelSettlement.Status.NORMAL
        is_settled = False
    else:
        standard_liters = deviation = None
        status = 'NO_STANDARD'
        is_settled = False
    return {
        'allocation': allocation,
        'standard_liters': standard_liters,
        'deviation': deviation,
        'status': status,
        'is_settled': is_settled,
    }


def _csv_safe(value):
    text = '' if value is None else str(value)
    formula_text = text.lstrip(' \t\r\n')
    return f"'{text}" if formula_text.startswith(('=', '+', '-', '@')) else text


@login_required
def finance_list(request):
    configuration, _ = SystemConfiguration.objects.get_or_create(pk=1)
    tab = request.GET.get('tab', 'allocations')
    if tab not in TAB_NAMES:
        tab = 'allocations'

    allocations, start_text, end_text, start_date, end_date = _date_filters(
        request, _allocations_for_user(request.user), 'issued_at',
    )
    allocations, unit_id = _apply_unit_filter(request, request.user, allocations, 'unit_id')
    search = request.GET.get('q', '').strip()
    purpose = request.GET.get('purpose', '').strip()
    if purpose:
        allocations = allocations.filter(trip__purpose__icontains=purpose)
    if search:
        allocations = allocations.filter(
            Q(code__icontains=search)
            | Q(vehicle__plate_number__icontains=search)
            | Q(vehicle__code__icontains=search)
            | Q(trip__code__icontains=search)
        )

    expenses = _filter_date_range(_expenses_for_user(request.user), 'occurred_at', start_date, end_date)
    expenses, _ = _apply_unit_filter(request, request.user, expenses, 'vehicle__unit_id')
    if search:
        expenses = expenses.filter(
            Q(expense_type__icontains=search)
            | Q(reference__icontains=search)
            | Q(vehicle__plate_number__icontains=search)
            | Q(vehicle__code__icontains=search)
        )

    standards = list(FuelStandard.objects.all())
    allocations = allocations.order_by('-issued_at', '-pk')
    expense_total = expenses.exclude(status=VehicleExpense.Status.REJECTED).aggregate(
        total=Sum('amount'),
    )['total'] or Decimal('0')
    total_liters = allocations.aggregate(total=Sum('liters'))['total'] or Decimal('0')
    allocation_records = list(allocations)
    rows = [
        _fuel_row(allocation, standards, configuration.fuel_deviation_percent)
        for allocation in allocation_records
    ]
    over_count = sum(row['status'] == FuelSettlement.Status.OVER for row in rows)
    standard_total = sum(
        (row['standard_liters'] for row in rows if row['standard_liters'] is not None),
        Decimal('0'),
    )
    fuel_cost_total = sum(
        (allocation.amount for allocation in allocation_records),
        Decimal('0'),
    )
    fuel_cost_total_vnd = _format_vnd(fuel_cost_total)
    normal_count = sum(row['status'] == FuelSettlement.Status.NORMAL for row in rows)
    assessed_count = sum(row['status'] in (FuelSettlement.Status.NORMAL, FuelSettlement.Status.OVER) for row in rows)
    normal_percent = round(normal_count * 100 / assessed_count, 1) if assessed_count else 0

    paginator = Paginator(rows, 10)
    page = paginator.get_page(request.GET.get('alloc_page'))
    expense_page = Paginator(expenses, 10).get_page(request.GET.get('expense_page'))

    today = timezone.localdate()
    recent_months = []
    year, month = today.year, today.month
    for _ in range(6):
        recent_months.append(date(year, month, 1))
        month -= 1
        if month == 0:
            month, year = 12, year - 1
    recent_months.reverse()
    monthly_totals = {
        entry['month']: entry['total'] or Decimal('0')
        for entry in allocations.order_by().annotate(month=TruncMonth('issued_at'))
        .values('month')
        .annotate(total=Sum('liters'))
    }
    chart_months = [
        {'label': f'T{month.month}/{month.year}', 'liters': monthly_totals.get(month, Decimal('0'))}
        for month in recent_months
    ]
    max_chart_liters = max((item['liters'] for item in chart_months), default=Decimal('0'))
    for item in chart_months:
        item['height'] = round(float(item['liters'] / max_chart_liters) * 100) if max_chart_liters else 0

    unit_totals = list(
        allocations.values('unit__name')
        .annotate(total=Sum('liters'))
        .order_by('-total')[:5]
    )
    max_unit_liters = max((entry['total'] or Decimal('0') for entry in unit_totals), default=Decimal('0'))
    for entry in unit_totals:
        entry['height'] = (
            round(float(entry['total'] / max_unit_liters) * 100)
            if max_unit_liters else 0
        )

    query = request.GET.copy()
    query.pop('page', None)
    query['tab'] = tab
    export_url = f'{reverse("finance_export")}?{query.urlencode()}'
    tab_urls = {}
    for tab_key in TAB_NAMES:
        tab_query = query.copy()
        tab_query['tab'] = tab_key
        tab_urls[tab_key] = f'{reverse("finance_list")}?{tab_query.urlencode()}'

    context = {
        'tab': tab,
        'tab_names': TAB_NAMES,
        'tabs': [
            {'key': key, 'label': label, 'url': tab_urls[key]}
            for key, label in TAB_NAMES.items()
        ],
        'tab_urls': tab_urls,
        'rows': page,
        'page_obj': page,
        'expenses': expense_page,
        'expense_page': expense_page,
        'expense_total': expense_total,
        'standards': standards,
        'units': _visible_units(request.user),
        'filters': {
            'start': start_text,
            'end': end_text,
            'unit': unit_id,
            'purpose': purpose,
            'q': search,
        },
        'total_liters': total_liters,
        'standard_liters': standard_total,
        'actual_liters': total_liters,
        'fuel_cost_total': fuel_cost_total,
        'over_count': over_count,
        'normal_percent': normal_percent,
        'assessed_count': assessed_count,
        'fuel_deviation_percent': configuration.fuel_deviation_percent,
        'chart_months': chart_months,
        'unit_totals': unit_totals,
        'can_manage': _is_finance_manager(request.user),
        'export_url': export_url,
    }
    return render(request, 'finance/finance_list.html', context)


@login_required
def fuel_standard_form(request, pk=None):
    if not _is_finance_manager(request.user):
        return HttpResponseForbidden('Bạn không có quyền quản lý định mức nhiên liệu.')
    instance = get_object_or_404(FuelStandard, pk=pk) if pk else None
    form = FuelStandardForm(request.POST or None, instance=instance)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Đã lưu định mức nhiên liệu.')
        return redirect(f'{_finance_url()}?tab=standards')
    return render(request, 'finance/form.html', {
        'form': form,
        'title': 'Cập nhật định mức nhiên liệu' if instance else 'Thêm định mức nhiên liệu',
        'cancel_url': f'{_finance_url()}?tab=standards',
    })


@login_required
def fuel_allocation_form(request, pk=None):
    instance = get_object_or_404(_allocations_for_user(request.user), pk=pk) if pk else None
    if instance and hasattr(instance, 'settlement'):
        return HttpResponseForbidden('Không thể sửa cấp phát nhiên liệu đã quyết toán.')
    if instance and not _is_finance_manager(request.user) and instance.created_by_id != request.user.pk:
        return HttpResponseForbidden('Chỉ người tạo hoặc quản lý tài chính được sửa cấp phát này.')
    form = FuelAllocationForm(
        request.POST or None,
        instance=instance,
        user=request.user,
    )
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Đã lưu cấp phát nhiên liệu.')
        return redirect(f'{_finance_url()}?tab=allocations')
    return render(request, 'finance/form.html', {
        'form': form,
        'title': 'Cập nhật cấp phát nhiên liệu' if instance else 'Thêm cấp phát nhiên liệu',
        'cancel_url': f'{_finance_url()}?tab=allocations',
    })


@login_required
@require_POST
def fuel_allocation_delete(request, pk):
    if not _is_finance_manager(request.user):
        return HttpResponseForbidden('Bạn không có quyền xóa cấp phát nhiên liệu.')
    allocation = get_object_or_404(_allocations_for_user(request.user), pk=pk)
    if hasattr(allocation, 'settlement'):
        messages.error(request, 'Không thể xóa cấp phát đã quyết toán.')
    else:
        allocation.delete()
        messages.success(request, 'Đã xóa cấp phát nhiên liệu.')
    return redirect(f'{_finance_url()}?tab=allocations')


@login_required
@require_POST
def fuel_settle(request, pk):
    if not _is_finance_manager(request.user):
        return HttpResponseForbidden('Chỉ quản lý tài chính được quyết toán nhiên liệu.')
    allocation = get_object_or_404(_allocations_for_user(request.user), pk=pk)
    if hasattr(allocation, 'settlement'):
        messages.error(request, 'Cấp phát này đã được quyết toán.')
        return redirect(f'{_finance_url()}?tab=settlements')

    standard = FuelStandard.objects.filter(
        vehicle_type__iexact=allocation.vehicle.vehicle_type,
        effective_from__lte=allocation.issued_at,
    ).filter(
        Q(effective_to__isnull=True) | Q(effective_to__gte=allocation.issued_at),
    ).order_by('-effective_from').first()
    if not standard:
        messages.error(request, 'Chưa có định mức hiệu lực cho loại xe tại ngày cấp phát.')
        return redirect(f'{_finance_url()}?tab=settlements')

    standard_liters = (
        Decimal(allocation.km) * standard.liters_per_100km / Decimal('100')
    ).quantize(MONEY_QUANTUM, rounding=ROUND_HALF_UP)
    deviation = (allocation.liters - standard_liters).quantize(MONEY_QUANTUM)
    configuration = SystemConfiguration.objects.get_or_create(pk=1)[0]
    allowed_liters = standard_liters * (
        Decimal('1') + Decimal(configuration.fuel_deviation_percent) / Decimal('100')
    )
    status = (
        FuelSettlement.Status.OVER
        if allocation.liters > allowed_liters
        else FuelSettlement.Status.NORMAL
    )
    with transaction.atomic():
        _, created = FuelSettlement.objects.get_or_create(
            allocation=allocation,
            defaults={
                'standard_liters': standard_liters,
                'actual_liters': allocation.liters,
                'deviation_liters': deviation,
                'status': status,
                'settled_by': request.user,
            },
        )
    if not created:
        messages.error(request, 'Cấp phát này vừa được quyết toán bởi thao tác khác.')
        return redirect(f'{_finance_url()}?tab=settlements')
    messages.success(request, 'Đã quyết toán cấp phát nhiên liệu.')
    return redirect(f'{_finance_url()}?tab=settlements')


@login_required
def vehicle_expense_form(request, pk=None):
    instance = get_object_or_404(_expenses_for_user(request.user), pk=pk) if pk else None
    if instance and instance.status != VehicleExpense.Status.RECORDED:
        return HttpResponseForbidden('Chỉ chi phí đang ghi nhận mới được chỉnh sửa.')
    if instance and not _is_finance_manager(request.user) and instance.created_by_id != request.user.pk:
        return HttpResponseForbidden('Chỉ người tạo hoặc quản lý tài chính được sửa chi phí này.')
    form = VehicleExpenseForm(request.POST or None, instance=instance, user=request.user)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Đã lưu chi phí phương tiện.')
        return redirect(f'{_finance_url()}?tab=expenses')
    return render(request, 'finance/form.html', {
        'form': form,
        'title': 'Cập nhật chi phí phương tiện' if instance else 'Ghi nhận chi phí phương tiện',
        'cancel_url': f'{_finance_url()}?tab=expenses',
    })


@login_required
@require_POST
def vehicle_expense_delete(request, pk):
    if not _is_finance_manager(request.user):
        return HttpResponseForbidden('Bạn không có quyền xóa chi phí phương tiện.')
    expense = get_object_or_404(_expenses_for_user(request.user), pk=pk)
    if expense.status != VehicleExpense.Status.RECORDED:
        messages.error(request, 'Chỉ chi phí đang ghi nhận mới được xóa.')
    else:
        expense.delete()
        messages.success(request, 'Đã xóa chi phí phương tiện.')
    return redirect(f'{_finance_url()}?tab=expenses')


@login_required
@require_POST
def vehicle_expense_transition(request, pk, action):
    if not _is_finance_manager(request.user):
        return HttpResponseForbidden('Chỉ quản lý tài chính được duyệt và quyết toán chi phí.')
    expense = get_object_or_404(_expenses_for_user(request.user), pk=pk)
    now = timezone.now()
    if action in ('approve', 'reject') and expense.status == VehicleExpense.Status.RECORDED:
        expense.status = (
            VehicleExpense.Status.APPROVED
            if action == 'approve'
            else VehicleExpense.Status.REJECTED
        )
        expense.reviewed_by = request.user
        expense.reviewed_at = now
        expense.review_note = request.POST.get('note', '').strip()
        if action == 'reject' and not expense.review_note:
            messages.error(request, 'Vui lòng nhập lý do từ chối chi phí.')
            return redirect(f'{_finance_url()}?tab=expenses')
        expense.save(update_fields=['status', 'reviewed_by', 'reviewed_at', 'review_note'])
        messages.success(request, 'Đã cập nhật trạng thái chi phí.')
    elif action == 'settle' and expense.status == VehicleExpense.Status.APPROVED:
        expense.status = VehicleExpense.Status.SETTLED
        expense.settled_by = request.user
        expense.settled_at = now
        expense.save(update_fields=['status', 'settled_by', 'settled_at'])
        messages.success(request, 'Đã quyết toán chi phí phương tiện.')
    else:
        messages.error(request, 'Trạng thái hiện tại không cho phép thao tác này.')
    return redirect(f'{_finance_url()}?tab=expenses')


@login_required
def finance_export(request):
    tab = request.GET.get('tab', 'allocations')
    if tab not in TAB_NAMES:
        tab = 'allocations'
    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="finance-{tab}.csv"'
    response.write('\ufeff')
    writer = csv.writer(response)
    if tab in ('allocations', 'settlements'):
        allocations, _, _, _, _ = _date_filters(request, _allocations_for_user(request.user), 'issued_at')
        allocations, _ = _apply_unit_filter(request, request.user, allocations, 'unit_id')
        search = request.GET.get('q', '').strip()
        purpose = request.GET.get('purpose', '').strip()
        if purpose:
            allocations = allocations.filter(trip__purpose__icontains=purpose)
        if search:
            allocations = allocations.filter(
                Q(code__icontains=search)
                | Q(vehicle__plate_number__icontains=search)
                | Q(vehicle__code__icontains=search)
                | Q(trip__code__icontains=search)
            )
        writer.writerow([
            'Mã cấp phát', 'Ngày', 'Đơn vị', 'Biển số', 'Loại xe', 'Mã chuyến',
            'Km', 'Lít thực tế', 'Đơn giá', 'Thành tiền', 'Lít định mức',
            'Chênh lệch', 'Trạng thái quyết toán',
        ])
        configuration = SystemConfiguration.objects.get_or_create(pk=1)[0]
        standards = list(FuelStandard.objects.all())
        for allocation in allocations.select_related(
            'vehicle', 'unit', 'trip', 'settlement',
        ).order_by('-issued_at', '-pk'):
            row = _fuel_row(allocation, standards, configuration.fuel_deviation_percent)
            writer.writerow([
                _csv_safe(allocation.code),
                allocation.issued_at.isoformat(),
                _csv_safe(allocation.unit.name),
                _csv_safe(allocation.vehicle.plate_number),
                _csv_safe(allocation.vehicle.vehicle_type),
                _csv_safe(allocation.trip.code if allocation.trip else ''),
                allocation.km,
                allocation.liters,
                allocation.unit_price,
                allocation.amount,
                row['standard_liters'] if row['standard_liters'] is not None else '',
                row['deviation'] if row['deviation'] is not None else '',
                row['status'],
            ])
    elif tab == 'expenses':
        expenses, _, _, start_date, end_date = _date_filters(
            request, _expenses_for_user(request.user), 'occurred_at',
        )
        expenses, _ = _apply_unit_filter(request, request.user, expenses, 'vehicle__unit_id')
        search = request.GET.get('q', '').strip()
        if search:
            expenses = expenses.filter(
                Q(expense_type__icontains=search)
                | Q(reference__icontains=search)
                | Q(vehicle__plate_number__icontains=search)
                | Q(vehicle__code__icontains=search)
            )
        writer.writerow(['Ngày', 'Đơn vị', 'Biển số', 'Loại chi phí', 'Số tiền', 'Tham chiếu', 'Trạng thái'])
        for expense in expenses.select_related('vehicle', 'vehicle__unit').order_by('-occurred_at', '-pk'):
            writer.writerow([
                expense.occurred_at.isoformat(),
                _csv_safe(expense.vehicle.unit.name),
                _csv_safe(expense.vehicle.plate_number),
                _csv_safe(expense.expense_type),
                expense.amount,
                _csv_safe(expense.reference),
                expense.get_status_display(),
            ])
    else:
        if not _is_finance_manager(request.user):
            return HttpResponseForbidden('Bạn không có quyền xuất danh mục định mức.')
        writer.writerow(['Loại xe', 'Lít/100 km', 'Hiệu lực từ', 'Hiệu lực đến', 'Căn cứ'])
        for standard in FuelStandard.objects.order_by('vehicle_type', '-effective_from'):
            writer.writerow([
                _csv_safe(standard.vehicle_type),
                standard.liters_per_100km,
                standard.effective_from.isoformat(),
                standard.effective_to.isoformat() if standard.effective_to else '',
                _csv_safe(standard.basis),
            ])
    return response


def _finance_url():
    return reverse('finance_list')
