import json
import mimetypes
import re
import unicodedata
from datetime import date, datetime, timedelta
from io import BytesIO
from pathlib import Path
from zipfile import BadZipFile

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import OuterRef, Q, Subquery
from django.db.models.functions import Lower
from django.db.models.deletion import ProtectedError
from django.http import FileResponse, HttpResponse, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST
from openpyxl import Workbook, load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from apps.accounts.models import SystemConfiguration, Unit
from apps.maintenance.models import InspectionRecord
from apps.maintenance.services import record_inspection_readiness

from .forms import InspectionRecordForm, VehicleDocumentForm, VehicleForm
from .models import Vehicle, VehicleDocument, VehicleHistory


IMPORT_HEADERS = {
    'Mã phương tiện': 'code',
    'Biển số': 'plate_number',
    'Loại xe': 'vehicle_type',
    'Hãng xe': 'brand',
    'Năm sản xuất': 'manufacture_year',
    'Số khung': 'chassis_number',
    'Số máy': 'engine_number',
    'Nguồn gốc': 'origin',
    'Mã đơn vị': 'unit_code',
    'Trạng thái': 'status',
    'Số km hiện tại': 'current_km',
    'Ngày tiếp nhận': 'accepted_at',
    'Số hợp đồng bảo hiểm': 'insurance_policy_number',
    'Hạn bảo hiểm': 'insurance_expiry',
    'Ghi chú': 'note',
}
REQUIRED_IMPORT_HEADERS = {'Mã phương tiện', 'Biển số', 'Loại xe'}
STATUS_CODES = {value for value, _label in Vehicle.Status.choices}


def _is_administrator(user):
    return user.is_authenticated and (user.is_superuser or user.has_perm('auth.change_user'))


def _require_vehicle_permission(request, perm):
    if request.user.is_superuser or request.user.has_perm(perm):
        return None
    return HttpResponseForbidden('Bạn không có quyền thực hiện thao tác này với hồ sơ phương tiện.')


def _user_unit(user):
    profile = getattr(user, 'profile', None)
    return getattr(profile, 'unit', None)


def _vehicles_for_user(user):
    vehicles = Vehicle.objects.select_related('unit')
    if _is_administrator(user):
        return vehicles
    unit = _user_unit(user)
    if not unit:
        return vehicles.none()
    return vehicles.filter(unit=unit)


def _visible_units(user):
    if _is_administrator(user):
        return Unit.objects.filter(is_active=True)
    unit = _user_unit(user)
    return Unit.objects.filter(pk=unit.pk) if unit else Unit.objects.none()


def _filtered_vehicles(request):
    vehicles = _vehicles_for_user(request.user) if request.user.is_authenticated else Vehicle.objects.none()

    search = request.GET.get('q', '').strip()
    unit_id = request.GET.get('unit', '').strip()
    status = request.GET.get('status', '').strip()
    vehicle_type = request.GET.get('type', '').strip()
    year = request.GET.get('year', '').strip()

    if search:
        vehicles = vehicles.filter(
            Q(code__icontains=search)
            | Q(plate_number__icontains=search)
            | Q(vehicle_type__icontains=search)
            | Q(brand__icontains=search)
            | Q(unit__name__icontains=search)
        )
    if unit_id.isdigit():
        vehicles = vehicles.filter(unit_id=int(unit_id))
    if status in STATUS_CODES:
        vehicles = vehicles.filter(status=status)
    if vehicle_type:
        vehicles = vehicles.filter(vehicle_type=vehicle_type)
    if year.isdigit():
        vehicles = vehicles.filter(manufacture_year=int(year))

    filters = {'q': search, 'unit': unit_id, 'status': status, 'type': vehicle_type, 'year': year}
    return vehicles, filters


def _record_history(vehicle, actor, action, changes=None):
    VehicleHistory.objects.create(
        vehicle=vehicle,
        actor=actor,
        action=action,
        changes=changes or {},
    )


def _field_value(vehicle, field_name):
    if field_name == 'unit':
        return vehicle.unit.name
    if field_name in {'status'}:
        return vehicle.get_status_display()
    value = getattr(vehicle, field_name)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


def _vehicle_form_context(form, heading, submit_label):
    return {'form': form, 'heading': heading, 'submit_label': submit_label}


def _safe_excel_value(value):
    if isinstance(value, str) and value.startswith(('=', '+', '-', '@', '\t', '\r')):
        return "'" + value
    return value


@login_required(login_url='/admin/login/')
def vehicle_list(request):
    vehicles, filters = _filtered_vehicles(request)
    all_visible = _vehicles_for_user(request.user) if request.user.is_authenticated else Vehicle.objects.all()
    latest_inspection = InspectionRecord.objects.filter(vehicle_id=OuterRef('pk')).order_by('-inspected_at', '-pk')
    all_visible = all_visible.annotate(
        latest_inspection_expiry=Subquery(latest_inspection.values('expiry_date')[:1])
    )
    config = SystemConfiguration.objects.filter(pk=1).first()
    inspection_alert_days = config.inspection_alert_days if config else 30
    inspection_deadline = timezone.localdate() + timedelta(days=inspection_alert_days)

    paginator = Paginator(vehicles, 10)
    page = paginator.get_page(request.GET.get('page'))

    selected_vehicle = None
    selected_latest_inspection = None
    selected_technical_assessment = None
    selected_documents = ()
    selected_history = ()
    selected_id = request.GET.get('selected')
    if selected_id and selected_id.isdigit():
        selected_vehicle = get_object_or_404(all_visible, pk=int(selected_id))
        selected_latest_inspection = selected_vehicle.inspection_records.order_by('-inspected_at', '-pk').first()
        selected_technical_assessment = selected_vehicle.technical_assessments.order_by(
            '-assessed_at', '-pk'
        ).first()
        selected_documents = selected_vehicle.documents.all()
        selected_history = selected_vehicle.history.select_related('actor')[:10]

    retained = request.GET.copy()
    retained.pop('page', None)
    retained.pop('selected', None)
    context = {
        'vehicles': page,
        'page_obj': page,
        'selected_vehicle': selected_vehicle,
        'selected_latest_inspection': selected_latest_inspection,
        'selected_technical_assessment': selected_technical_assessment,
        'selected_documents': selected_documents,
        'selected_history': selected_history,
        'units': _visible_units(request.user) if request.user.is_authenticated else Unit.objects.filter(is_active=True),
        'vehicle_types': all_visible.order_by().values_list('vehicle_type', flat=True).distinct(),
        'years': all_visible.exclude(manufacture_year=None).order_by().values_list('manufacture_year', flat=True).distinct().order_by('-manufacture_year'),
        'status_choices': Vehicle.Status.choices,
        'total_vehicles': all_visible.count(),
        'ready_vehicles': all_visible.filter(status=Vehicle.Status.READY).count(),
        'maintenance_vehicles': all_visible.filter(status=Vehicle.Status.MAINTENANCE).count(),
        'inspection_count': all_visible.filter(
            Q(status=Vehicle.Status.PAUSED)
            | Q(latest_inspection_expiry__lte=inspection_deadline)
            | Q(latest_inspection_expiry__isnull=True)
        ).count(),
        'filters': filters,
        'filter_query': retained.urlencode(),
    }
    if request.GET.get('panel') == '1' and selected_vehicle:
        return render(request, 'vehicles/_vehicle_detail_panel.html', context)
    return render(request, 'vehicles/vehicle_list.html', context)


def _normalize_chat_text(value):
    normalized = unicodedata.normalize('NFD', value.casefold())
    return ''.join(char for char in normalized if unicodedata.category(char) != 'Mn').replace('đ', 'd')


def _vehicle_chat_terms(question):
    stop_words = {
        'xe', 'phuong', 'tien', 'ho', 'so', 'ma', 'bien', 'tim', 'tra', 'cuu',
        'thong', 'tin', 'cho', 'biet', 'toi', 'xin', 'hoi', 'giup', 've', 'co',
        'nao', 'la', 'gi', 'the', 'hien', 'trang', 'thai', 'tong', 'bao', 'nhieu',
        'danh', 'sach', 'liet', 'ke', 'dang', 'san', 'sang', 'hoat', 'dong',
        'bao', 'duong', 'sua', 'chua', 'kiem', 'tra', 'dinh', 'gom', 'bao', 'gom', 'hiem', 'gia',
        'tu', 'nam', 'san', 'xuat', 'doi', 'don', 'vi', 'quan', 'ly', 'han', 'het',
        'sap', 'den', 'hien', 'tai', 'duoc', 'khong', 'co', 'cua', 'minh', 'can',
    }
    return [
        term for term in re.findall(r'[^\W\d_]+', question, flags=re.UNICODE)
        if _normalize_chat_text(term) not in stop_words
    ]


def _filter_chat_vehicle_terms(vehicles, terms):
    for term in terms:
        vehicles = vehicles.filter(
            Q(vehicle_type__icontains=term)
            | Q(brand__icontains=term)
            | Q(unit__name__icontains=term)
        )
    return vehicles


def _chat_vehicle_data(vehicle):
    latest_inspection = vehicle.inspection_records.order_by(
        '-inspected_at', '-pk'
    ).first()
    return {
        'plate_number': vehicle.plate_number,
        'code': vehicle.code,
        'vehicle_type': vehicle.vehicle_type,
        'status': vehicle.get_status_display(),
        'unit': vehicle.unit.name,
        'current_km': vehicle.current_km,
        'inspection_expiry': (
            latest_inspection.expiry_date.strftime('%d/%m/%Y')
            if latest_inspection and latest_inspection.expiry_date else 'Chưa ghi nhận'
        ),
        'insurance_expiry': (
            vehicle.insurance_expiry.strftime('%d/%m/%Y')
            if vehicle.insurance_expiry else 'Chưa ghi nhận'
        ),
        'url': reverse('vehicle_detail', args=[vehicle.pk]),
    }

def _vehicles_needing_inspection(vehicles):
    latest_inspection = InspectionRecord.objects.filter(
        vehicle_id=OuterRef('pk')
    ).order_by('-inspected_at', '-pk')
    alert_days = SystemConfiguration.objects.filter(pk=1).values_list(
        'inspection_alert_days', flat=True
    ).first()
    deadline = timezone.localdate() + timedelta(days=30 if alert_days is None else alert_days)
    return vehicles.annotate(
        latest_inspection_expiry=Subquery(latest_inspection.values('expiry_date')[:1])
    ).filter(
        Q(status=Vehicle.Status.PAUSED)
        | Q(latest_inspection_expiry__lte=deadline)
        | Q(latest_inspection_expiry__isnull=True)
    )


def _vehicles_needing_insurance(vehicles):
    deadline = timezone.localdate() + timedelta(days=30)
    return vehicles.filter(
        Q(insurance_expiry__lte=deadline)
        | Q(insurance_expiry__isnull=True)
    )


def _vehicle_chat_answer(question, visible_vehicles):
    normalized = _normalize_chat_text(question)
    insurance_alert = 'bao hiem' in normalized and any(
        term in normalized for term in ('het han', 'sap het', 'den han', 'gia han')
    )
    if any(term in normalized for term in ('xin chao', 'chao ban', 'tro giup', 'giup toi')):
        return (
            'Xin chào! Tôi có thể thống kê phương tiện, tìm hồ sơ theo biển số/mã xe, '
            'hoặc cho biết xe đang bảo dưỡng và xe cần kiểm tra đăng kiểm.',
            [],
            0,
        )

    identifier_tokens = [
        token for token in re.findall(r'[\w.-]+', question, flags=re.UNICODE)
        if any(char.isdigit() for char in token) and len(token) >= 3
    ]
    if identifier_tokens:
        matched_vehicles = visible_vehicles.none()
        for token in identifier_tokens:
            lookup = Q(code__icontains=token) | Q(plate_number__icontains=token)
            if token.isdigit() and len(token) == 4:
                lookup |= Q(manufacture_year=int(token))
            matched_vehicles = visible_vehicles.filter(lookup)
            if matched_vehicles.exists():
                break
        if matched_vehicles.exists():
            count = matched_vehicles.count()
            results = list(matched_vehicles.order_by('code')[:5])
            if count == 1:
                vehicle = results[0]
                latest_inspection = vehicle.inspection_records.order_by(
                    '-inspected_at', '-pk'
                ).first()
                inspection_expiry = (
                    latest_inspection.expiry_date.strftime('%d/%m/%Y')
                    if latest_inspection else 'Chưa ghi nhận'
                )
                insurance_expiry = (
                    vehicle.insurance_expiry.strftime('%d/%m/%Y')
                    if vehicle.insurance_expiry else 'Chưa ghi nhận'
                )
                answer = (
                    f'Hồ sơ {vehicle.plate_number} ({vehicle.code}): '
                    f'{vehicle.vehicle_type}, năm sản xuất {vehicle.manufacture_year or "chưa ghi nhận"}; '
                    f'đơn vị {vehicle.unit.name}; trạng thái {vehicle.get_status_display()}; '
                    f'{vehicle.current_km:,} km. Hạn đăng kiểm: {inspection_expiry}; '
                    f'hạn bảo hiểm: {insurance_expiry}; có {vehicle.documents.count()} tài liệu đính kèm.'
                )
            else:
                answer = f'Tìm thấy {count} hồ sơ khớp. Chọn hồ sơ cần xem bên dưới.'
            return answer, [_chat_vehicle_data(vehicle) for vehicle in results], count
        return (
            'Không tìm thấy hồ sơ khớp với mã, biển số hoặc năm sản xuất đó trong phạm vi bạn được phép xem.',
            [],
            0,
        )

    search_terms = _vehicle_chat_terms(question)
    if any(term in normalized for term in ('tong so', 'bao nhieu', 'thong ke')):
        if insurance_alert:
            matching = _vehicles_needing_insurance(visible_vehicles)
            label = 'đã hết hạn, sắp hết hạn trong 30 ngày tới hoặc chưa ghi nhận bảo hiểm'
        elif 'bao duong' in normalized or 'sua chua' in normalized:
            matching = visible_vehicles.filter(status=Vehicle.Status.MAINTENANCE)
            label = 'đang bảo dưỡng/sửa chữa'
        elif 'san sang' in normalized:
            matching = visible_vehicles.filter(status=Vehicle.Status.READY)
            label = 'sẵn sàng hoạt động'
        elif any(term in normalized for term in ('kiem tra', 'dang kiem')):
            matching = _vehicles_needing_inspection(visible_vehicles)
            label = 'cần kiểm tra hoặc chưa ghi nhận đăng kiểm'
        else:
            matching = visible_vehicles
            label = 'phương tiện'

        matching = _filter_chat_vehicle_terms(matching, search_terms)

        count = matching.count()
        results = list(matching.select_related('unit').order_by('code')[:5])
        answer = (
            f'Tổng số {label} trong phạm vi bạn được phép xem là {count}.'
            if label == 'phương tiện' else f'Có {count} phương tiện {label}.'
        )
        if results:
            answer += ' Chọn hồ sơ bên dưới để xem chi tiết.'
        return answer, [_chat_vehicle_data(vehicle) for vehicle in results], count

    if insurance_alert:
        matching = _filter_chat_vehicle_terms(
            _vehicles_needing_insurance(visible_vehicles),
            search_terms,
        )
        count = matching.count()
        results = list(matching.select_related('unit').order_by('code')[:5])
        return (
            f'Có {count} phương tiện đã hết hạn, sắp hết hạn trong 30 ngày tới hoặc chưa ghi nhận bảo hiểm.'
            + (' Chọn hồ sơ bên dưới để xem chi tiết.' if results else ''),
            [_chat_vehicle_data(vehicle) for vehicle in results],
            count,
        )

    status_filter = None
    status_label = ''
    if 'bao duong' in normalized or 'sua chua' in normalized:
        status_filter = Vehicle.Status.MAINTENANCE
        status_label = 'đang bảo dưỡng/sửa chữa'
    elif 'san sang' in normalized:
        status_filter = Vehicle.Status.READY
        status_label = 'sẵn sàng hoạt động'
    elif any(term in normalized for term in ('kiem tra', 'dang kiem')):
        matching = _filter_chat_vehicle_terms(
            _vehicles_needing_inspection(visible_vehicles),
            search_terms,
        )
        count = matching.count()
        results = list(matching.select_related('unit').order_by('code')[:5])
        return (
            f'Có {count} phương tiện cần kiểm tra hoặc chưa ghi nhận đăng kiểm.'
            + (' Chọn hồ sơ bên dưới để xem chi tiết.' if results else ''),
            [_chat_vehicle_data(vehicle) for vehicle in results],
            count,
        )
    if status_filter:
        matching = _filter_chat_vehicle_terms(
            visible_vehicles.filter(status=status_filter),
            search_terms,
        )
        count = matching.count()
        results = list(matching.select_related('unit').order_by('code')[:5])
        return (
            f'Có {count} phương tiện {status_label}.'
            + (' Chọn hồ sơ bên dưới để xem chi tiết.' if results else ''),
            [_chat_vehicle_data(vehicle) for vehicle in results],
            count,
        )

    if 'ho so' in normalized and any(term in normalized for term in ('gom', 'thong tin', 'bao gom')):
        return (
            'Hồ sơ phương tiện gồm thông tin nhận dạng (mã, biển số, loại xe, số khung/số máy), '
            'đơn vị quản lý, trạng thái, số km, nguồn gốc/tiếp nhận, bảo hiểm, đăng kiểm, '
            'tài liệu đính kèm và lịch sử thay đổi.',
            [],
            0,
        )

    if search_terms:
        matching = _filter_chat_vehicle_terms(visible_vehicles, search_terms)
        count = matching.count()
        results = list(matching.select_related('unit').order_by('code')[:5])
        return (
            f'Tìm thấy {count} phương tiện khớp với nội dung bạn hỏi.'
            + (' Chọn hồ sơ bên dưới để xem chi tiết.' if results else ''),
            [_chat_vehicle_data(vehicle) for vehicle in results],
            count,
        )

    return (
        'Tôi hiện chỉ hỗ trợ tra cứu hồ sơ phương tiện. Bạn có thể hỏi “Tổng số xe là bao nhiêu?”, '
        '“Xe nào đang bảo dưỡng?”, “Xe nào cần kiểm tra đăng kiểm?” hoặc nhập biển số/mã phương tiện.',
        [],
        0,
    )


@require_POST
def vehicle_chat(request):
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'Vui lòng đăng nhập để tra cứu hồ sơ phương tiện.'}, status=401)

    try:
        payload = json.loads(request.body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({'error': 'Nội dung gửi lên không phải JSON hợp lệ.'}, status=400)
    if not isinstance(payload, dict) or not isinstance(payload.get('message'), str):
        return JsonResponse({'error': 'Vui lòng gửi câu hỏi dạng văn bản.'}, status=400)

    question = payload['message'].strip()
    if not question or len(question) > 300:
        return JsonResponse({'error': 'Câu hỏi phải có từ 1 đến 300 ký tự.'}, status=400)

    answer, vehicles, count = _vehicle_chat_answer(
        question,
        _vehicles_for_user(request.user).select_related('unit'),
    )
    return JsonResponse({'answer': answer, 'vehicles': vehicles, 'count': count})


@login_required(login_url='/admin/login/')
def vehicle_create(request):
    forbidden = _require_vehicle_permission(request, 'vehicles.add_vehicle')
    if forbidden:
        return forbidden
    form = VehicleForm(request.POST or None, user=request.user)
    if request.method == 'POST' and form.is_valid():
        try:
            with transaction.atomic():
                vehicle = form.save(commit=False)
                vehicle.created_by = request.user
                vehicle.updated_by = request.user
                vehicle.save()
                _record_history(vehicle, request.user, VehicleHistory.Action.CREATED, {
                    'code': vehicle.code,
                    'plate_number': vehicle.plate_number,
                    'unit': vehicle.unit.name,
                    'status': vehicle.get_status_display(),
                })
        except IntegrityError:
            form.add_error(None, 'Mã phương tiện hoặc biển số đã được sử dụng.')
        else:
            messages.success(request, 'Đã tạo hồ sơ phương tiện.')
            return redirect('vehicle_detail', vehicle_id=vehicle.pk)
    return render(
        request,
        'vehicles/vehicle_form.html',
        _vehicle_form_context(form, 'Thêm phương tiện', 'Lưu hồ sơ'),
    )


@login_required(login_url='/admin/login/')
def vehicle_edit(request, vehicle_id):
    forbidden = _require_vehicle_permission(request, 'vehicles.change_vehicle')
    if forbidden:
        return forbidden
    vehicle = get_object_or_404(_vehicles_for_user(request.user), pk=vehicle_id)
    form = VehicleForm(request.POST or None, instance=vehicle, user=request.user)
    if request.method == 'POST' and form.is_valid():
        try:
            with transaction.atomic():
                original_vehicle = Vehicle.objects.select_related('unit').get(pk=vehicle.pk)
                fields = form.changed_data
                changes = {
                    field: {
                        'old': _field_value(original_vehicle, field),
                        'new': _field_value(form.instance, field),
                    }
                    for field in fields
                }
                updated_vehicle = form.save(commit=False)
                updated_vehicle.updated_by = request.user
                updated_vehicle.save()
                _record_history(
                    updated_vehicle,
                    request.user,
                    VehicleHistory.Action.UPDATED,
                    changes,
                )
        except IntegrityError:
            form.add_error(None, 'Mã phương tiện hoặc biển số đã được sử dụng.')
        else:
            messages.success(request, 'Đã cập nhật hồ sơ phương tiện.')
            return redirect('vehicle_detail', vehicle_id=vehicle.pk)
    return render(
        request,
        'vehicles/vehicle_form.html',
        _vehicle_form_context(form, f'Cập nhật {vehicle.plate_number}', 'Lưu thay đổi'),
    )


@login_required(login_url='/admin/login/')
@require_POST
def vehicle_delete(request, vehicle_id):
    forbidden = _require_vehicle_permission(request, 'vehicles.delete_vehicle')
    if forbidden:
        return forbidden
    with transaction.atomic():
        vehicle = get_object_or_404(
            _vehicles_for_user(request.user).select_for_update(),
            pk=vehicle_id,
        )
        retained_records = (
            (vehicle.dispatch_orders, 'lịch điều phối'),
            (vehicle.assignments, 'phân công điều phối'),
            (vehicle.trips, 'lịch sử chuyến xe'),
            (vehicle.fuel_allocations, 'cấp phát nhiên liệu'),
            (vehicle.expenses, 'chi phí'),
            (vehicle.maintenance_plans, 'kế hoạch bảo dưỡng'),
            (vehicle.maintenance_records, 'lịch sử bảo dưỡng'),
            (vehicle.repair_requests, 'yêu cầu sửa chữa'),
            (vehicle.repair_records, 'lịch sử sửa chữa'),
            (vehicle.inspection_records, 'hồ sơ đăng kiểm'),
            (vehicle.technical_assessments, 'đánh giá kỹ thuật'),
            (vehicle.technical_costs, 'chi phí kỹ thuật'),
            (vehicle.technical_alerts, 'cảnh báo kỹ thuật'),
            (vehicle.usage_alerts, 'cảnh báo sử dụng'),
        )
        blocking_record = next(
            (label for records, label in retained_records if records.exists()),
            None,
        )
        if blocking_record:
            messages.error(
                request,
                f'Không thể xóa phương tiện vì còn {blocking_record}. '
                'Hãy lưu trữ hồ sơ phương tiện thay vì xóa dữ liệu lịch sử.',
            )
            return redirect('vehicle_list')

        if vehicle.driver_gps_positions.filter(is_sharing=True).exists():
            messages.error(
                request,
                'Không thể xóa phương tiện khi vẫn đang có tài xế chia sẻ GPS.',
            )
            return redirect('vehicle_list')

        document_files = [
            (document.file.storage, document.file.name)
            for document in vehicle.documents.all()
            if document.file
        ]
        try:
            with transaction.atomic():
                vehicle.delete()
        except ProtectedError:
            messages.error(
                request,
                'Không thể xóa phương tiện vì dữ liệu nghiệp vụ khác đang tham chiếu đến hồ sơ này.',
            )
            return redirect('vehicle_list')

        for storage, file_name in document_files:
            transaction.on_commit(
                lambda storage=storage, file_name=file_name: storage.delete(file_name)
            )

    messages.success(request, 'Đã xóa hồ sơ phương tiện.')
    return redirect('vehicle_list')


@login_required(login_url='/admin/login/')
def vehicle_detail(request, vehicle_id):
    vehicle = get_object_or_404(_vehicles_for_user(request.user), pk=vehicle_id)
    active_tab = request.GET.get('tab', 'info')
    if active_tab not in {'info', 'history', 'documents', 'inspections'}:
        active_tab = 'info'

    document_form = VehicleDocumentForm()
    inspection_form = InspectionRecordForm()
    if request.method == 'POST':
        forbidden = _require_vehicle_permission(request, 'vehicles.change_vehicle')
        if forbidden:
            return forbidden
        action = request.POST.get('action')
        active_tab = request.POST.get('tab', 'info')
        if action == 'upload_document':
            active_tab = 'documents'
            document_form = VehicleDocumentForm(request.POST, request.FILES)
            if document_form.is_valid():
                document = document_form.save(commit=False)
                document.vehicle = vehicle
                document.uploaded_by = request.user
                document.save()
                _record_history(vehicle, request.user, VehicleHistory.Action.DOCUMENT_ADDED, {
                    'title': document.title,
                    'document_type': document.get_document_type_display(),
                })
                messages.success(request, 'Đã tải tài liệu lên hồ sơ phương tiện.')
                return redirect(f'{request.path}?tab=documents')
        elif action == 'add_inspection':
            active_tab = 'inspections'
            inspection_form = InspectionRecordForm(request.POST)
            if inspection_form.is_valid():
                with transaction.atomic():
                    inspection = inspection_form.save(commit=False)
                    inspection.vehicle = vehicle
                    inspection.save()
                    record_inspection_readiness(inspection, request.user)
                    _record_history(vehicle, request.user, VehicleHistory.Action.INSPECTION_ADDED, {
                        'inspected_at': inspection.inspected_at.isoformat(),
                        'expiry_date': inspection.expiry_date.isoformat(),
                        'result': inspection.result,
                        'document_number': inspection.document_number,
                    })
                messages.success(request, 'Đã ghi nhận kết quả đăng kiểm.')
                return redirect(f'{request.path}?tab=inspections')
        elif action == 'delete_document':
            document = get_object_or_404(vehicle.documents, pk=request.POST.get('document_id'))
            file_name = document.file.name
            _record_history(vehicle, request.user, VehicleHistory.Action.DOCUMENT_REMOVED, {
                'title': document.title,
                'file_name': Path(file_name).name,
            })
            document.delete()
            transaction.on_commit(lambda: document.file.storage.delete(file_name))
            messages.success(request, 'Đã xóa tài liệu khỏi hồ sơ.')
            return redirect(f'{request.path}?tab=documents')
        else:
            return HttpResponse('Thao tác không hợp lệ.', status=400)

    config = SystemConfiguration.objects.filter(pk=1).first()
    inspection_alert_days = config.inspection_alert_days if config else 30
    context = {
        'vehicle': vehicle,
        'active_tab': active_tab,
        'documents': vehicle.documents.all(),
        'history': vehicle.history.select_related('actor'),
        'inspections': vehicle.inspection_records.order_by('-inspected_at', '-pk'),
        'latest_inspection': vehicle.inspection_records.order_by('-inspected_at', '-pk').first(),
        'inspection_alert_days': inspection_alert_days,
        'today': timezone.localdate(),
        'document_form': document_form,
        'inspection_form': inspection_form,
    }
    return render(request, 'vehicles/vehicle_detail.html', context)


@login_required(login_url='/admin/login/')
def vehicle_expiry_reminders(request):
    user = request.user
    vehicles = Vehicle.objects.select_related('unit')
    if not _is_vehicle_manager(user):
        unit = getattr(getattr(user, 'profile', None), 'unit', None)
        vehicles = vehicles.filter(unit=unit) if unit else vehicles.none()
    today = timezone.localdate()
    soon = today + timedelta(days=30)

    rows = []
    for v in vehicles.order_by('unit__name', 'code'):
        # insurance
        if v.insurance_expiry:
            days = (v.insurance_expiry - today).days
            if days <= 30:
                rows.append({'vehicle': v, 'kind': 'Bảo hiểm', 'name': v.insurance_policy_number or 'Bảo hiểm xe', 'expiry': v.insurance_expiry, 'days': days, 'status': 'Hết hạn' if days < 0 else 'Sắp hết hạn'})
        # document expiries
        for doc in v.documents.exclude(expiry_date__isnull=True):
            days = (doc.expiry_date - today).days
            if days <= 30:
                rows.append({'vehicle': v, 'kind': doc.get_document_type_display(), 'name': doc.title, 'expiry': doc.expiry_date, 'days': days, 'status': 'Hết hạn' if days < 0 else 'Sắp hết hạn'})
        # latest inspection from maintenance
        try:
            from apps.maintenance.models import InspectionRecord
            insp = InspectionRecord.objects.filter(vehicle=v).order_by('-expiry_date', '-inspected_at').first()
            if insp and insp.expiry_date:
                days = (insp.expiry_date - today).days
                if days <= 30:
                    rows.append({'vehicle': v, 'kind': 'Đăng kiểm', 'name': insp.document_number or 'Đăng kiểm', 'expiry': insp.expiry_date, 'days': days, 'status': 'Hết hạn' if days < 0 else 'Sắp hết hạn'})
        except Exception:
            pass

    rows.sort(key=lambda r: (r['days'], r['vehicle'].code))
    return render(request, 'vehicles/expiry_reminders.html', {
        'rows': rows,
        'today': today,
        'soon': soon,
    })


@login_required(login_url='/admin/login/')
def vehicle_qr(request, vehicle_id):
    vehicle = get_object_or_404(_vehicles_for_user(request.user), pk=vehicle_id)
    detail_url = request.build_absolute_uri(reverse('vehicle_detail', args=[vehicle.pk]))
    import qrcode, io
    qr = qrcode.QRCode(box_size=8, border=2)
    qr.add_data(detail_url)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    buf.seek(0)
    return HttpResponse(buf.getvalue(), content_type='image/png')


@login_required(login_url='/admin/login/')
def vehicle_document_download(request, vehicle_id, document_id):
    vehicle = get_object_or_404(_vehicles_for_user(request.user), pk=vehicle_id)
    document = get_object_or_404(vehicle.documents, pk=document_id)
    content_type, _encoding = mimetypes.guess_type(document.file.name)
    return FileResponse(
        document.file.open('rb'),
        as_attachment=True,
        filename=Path(document.file.name).name,
        content_type=content_type or 'application/octet-stream',
    )


@login_required(login_url='/admin/login/')
def vehicle_export(request):
    vehicles, _filters = _filtered_vehicles(request)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = 'Phuong tien'
    sheet.append(list(IMPORT_HEADERS.keys()))
    for vehicle in vehicles.select_related('unit').iterator():
        sheet.append([_safe_excel_value(value) for value in [
            vehicle.code,
            vehicle.plate_number,
            vehicle.vehicle_type,
            vehicle.brand,
            vehicle.manufacture_year,
            vehicle.chassis_number,
            vehicle.engine_number,
            vehicle.origin,
            vehicle.unit.code,
            vehicle.status,
            vehicle.current_km,
            vehicle.accepted_at,
            vehicle.insurance_policy_number,
            vehicle.insurance_expiry,
            vehicle.note,
        ]])
    for column in sheet.columns:
        column_letter = column[0].column_letter
        sheet.column_dimensions[column_letter].width = min(
            max(max(len(str(cell.value or '')) for cell in column) + 2, 14),
            40,
        )
    output = BytesIO()
    workbook.save(output)
    output.seek(0)
    response = HttpResponse(
        output.getvalue(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = 'attachment; filename="vehicle_records.xlsx"'
    return response


@login_required(login_url='/admin/login/')
def vehicle_import_template(request):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = 'Phuong tien'
    sheet.append(list(IMPORT_HEADERS.keys()))
    sheet.append([
        'PT-000001',
        '99A-12345',
        'Xe ô tô con',
        'Toyota',
        2022,
        'VIN-EXAMPLE',
        'ENGINE-EXAMPLE',
        'Việt Nam',
        _user_unit(request.user).code if _user_unit(request.user) else 'DV-001',
        Vehicle.Status.READY,
        0,
        date.today(),
        '',
        None,
        '',
    ])
    output = BytesIO()
    workbook.save(output)
    output.seek(0)
    response = HttpResponse(
        output.getvalue(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = 'attachment; filename="vehicle_import_template.xlsx"'
    return response


def _excel_cell_value(value, field_name=None):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if field_name in {'accepted_at', 'insurance_expiry'} and isinstance(value, str):
        try:
            return date.fromisoformat(value.strip())
        except ValueError:
            return value
    return value


@login_required(login_url='/admin/login/')
def vehicle_import(request):
    errors = []
    imported_count = 0
    if request.method == 'POST':
        uploaded_file = request.FILES.get('file')
        if not uploaded_file:
            errors.append('Vui lòng chọn tệp Excel .xlsx.')
        elif Path(uploaded_file.name).suffix.lower() != '.xlsx':
            errors.append('Chỉ chấp nhận tệp Excel định dạng .xlsx.')
        elif uploaded_file.size > 5 * 1024 * 1024:
            errors.append('Tệp nhập không được vượt quá 5 MB.')
        else:
            try:
                workbook = load_workbook(uploaded_file, read_only=True, data_only=True)
            except (BadZipFile, InvalidFileException, OSError, ValueError):
                errors.append('Không thể đọc tệp Excel. Hãy kiểm tra định dạng và thử lại.')
            else:
                sheet = workbook.active
                if sheet.max_row > 5001:
                    errors.append('Mỗi lần nhập tối đa 5.000 phương tiện.')
                else:
                    headers = [str(value).strip() if value is not None else '' for value in next(sheet.iter_rows(min_row=1, max_row=1, values_only=True), ())]
                    missing_headers = REQUIRED_IMPORT_HEADERS - set(headers)
                    if missing_headers:
                        errors.append('Thiếu cột bắt buộc: ' + ', '.join(sorted(missing_headers)))
                    else:
                        header_indexes = {header: index for index, header in enumerate(headers) if header in IMPORT_HEADERS}
                        forms_to_save = []
                        seen_codes = set()
                        seen_plates = set()
                        own_unit = _user_unit(request.user)
                        for row_number, row in enumerate(sheet.iter_rows(min_row=2, values_only=True), start=2):
                            if not any(value is not None and str(value).strip() for value in row):
                                continue
                            payload = {}
                            for header, field_name in IMPORT_HEADERS.items():
                                index = header_indexes.get(header)
                                if index is not None and index < len(row):
                                    payload[field_name] = _excel_cell_value(row[index], field_name)

                            unit_code = str(payload.pop('unit_code', '') or '').strip()
                            if _is_administrator(request.user):
                                unit = Unit.objects.filter(code__iexact=unit_code, is_active=True).first() if unit_code else None
                                if not unit:
                                    errors.append(f'Dòng {row_number}: mã đơn vị không tồn tại hoặc đang ngừng hoạt động.')
                                    continue
                                payload['unit'] = unit.pk
                            elif own_unit:
                                if unit_code and unit_code.casefold() != own_unit.code.casefold():
                                    errors.append(f'Dòng {row_number}: chỉ được nhập phương tiện thuộc đơn vị {own_unit.code}.')
                                    continue
                                payload['unit'] = own_unit.pk
                            else:
                                errors.append('Tài khoản chưa được gán đơn vị để nhập phương tiện.')
                                break

                            payload.setdefault('status', Vehicle.Status.READY)
                            payload.setdefault('current_km', 0)
                            code_key = str(payload.get('code', '')).strip().casefold()
                            plate_key = str(payload.get('plate_number', '')).strip().casefold()
                            if code_key in seen_codes or Vehicle.objects.filter(code__iexact=code_key).exists():
                                errors.append(f'Dòng {row_number}: mã phương tiện bị trùng.')
                                continue
                            if plate_key in seen_plates or Vehicle.objects.annotate(
                                normalized_plate=Lower('plate_number')
                            ).filter(normalized_plate=plate_key).exists():
                                errors.append(f'Dòng {row_number}: biển số bị trùng.')
                                continue
                            seen_codes.add(code_key)
                            seen_plates.add(plate_key)

                            form = VehicleForm(data=payload, user=request.user)
                            if not form.is_valid():
                                detail = '; '.join(
                                    f'{field}: {", ".join(messages)}'
                                    for field, messages in form.errors.items()
                                )
                                errors.append(f'Dòng {row_number}: {detail}')
                                continue
                            forms_to_save.append(form)
                        if not errors and not forms_to_save:
                            errors.append('Tệp không có dòng phương tiện hợp lệ để nhập.')
                        if not errors:
                            try:
                                with transaction.atomic():
                                    for form in forms_to_save:
                                        vehicle = form.save(commit=False)
                                        vehicle.created_by = request.user
                                        vehicle.updated_by = request.user
                                        vehicle.save()
                                        _record_history(vehicle, request.user, VehicleHistory.Action.CREATED, {
                                            'source': 'Excel import',
                                            'code': vehicle.code,
                                            'plate_number': vehicle.plate_number,
                                            'unit': vehicle.unit.name,
                                        })
                            except IntegrityError:
                                errors.append('Dữ liệu bị trùng với hồ sơ vừa được tạo. Không có dòng nào được nhập.')
                            else:
                                imported_count = len(forms_to_save)
                workbook.close()
        if imported_count:
            messages.success(request, f'Đã nhập thành công {imported_count} hồ sơ phương tiện.')
            return redirect('vehicle_list')
    return render(request, 'vehicles/vehicle_import.html', {
        'errors': errors,
        'imported_count': imported_count,
        'max_file_size_mb': 5,
    })
