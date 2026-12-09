from datetime import date
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.core.files import File
from django.db import IntegrityError, transaction

from apps.accounts.models import Unit
from apps.maintenance.models import InspectionRecord, TechnicalAssessment
from apps.vehicles.models import Vehicle, VehicleDocument, VehicleHistory


DEMO_VEHICLES = (
    ('Toyota Camry', '2022', 'Phòng Cảnh sát giao thông'),
    ('Hyundai Elantra', '2021', 'Văn phòng Công an tỉnh'),
    ('Ford Ranger', '2020', 'Phòng An ninh mạng'),
    ('Mitsubishi Triton', '2023', 'Phòng Cảnh sát cơ động'),
    ('Toyota Fortuner', '2021', 'Phòng Hậu cần'),
    ('Kia Carnival', '2022', 'Công an huyện Đông Anh'),
    ('Mazda CX-5', '2023', 'Công an huyện Gia Lâm'),
    ('Hyundai SantaFe', '2021', 'Công an huyện Sóc Sơn'),
)

CAMRY_DEMO_IMAGE = Path('static/images/vehicles/toyota-camry-demo.png')
CAMRY_DEMO_DOCUMENT_TITLE = 'Ảnh phương tiện Toyota Camry (mẫu)'


def _populate_camry_demo_profile(vehicle):
    profile = {
        'chassis_number': 'DEMO-CHASSIS-CAMRY-0001',
        'engine_number': 'DEMO-ENGINE-2AR-0001',
        'origin': 'Mua sắm công - hợp đồng minh họa năm 2022',
        'accepted_at': date(2022, 8, 15),
        'insurance_policy_number': 'DEMO-BH-CA00123-2026',
        'insurance_expiry': date(2027, 12, 31),
        'note': 'Xe phục vụ công tác tuần tra và điều hành. Dữ liệu minh họa, không dùng cho nghiệp vụ thật.',
    }
    changed_fields = []
    for field, value in profile.items():
        if not getattr(vehicle, field):
            setattr(vehicle, field, value)
            changed_fields.append(field)
    if changed_fields:
        vehicle.save(update_fields=changed_fields)

    VehicleHistory.objects.get_or_create(
        vehicle=vehicle,
        action=VehicleHistory.Action.CREATED,
        changes={
            'code': {'old': '—', 'new': vehicle.code},
            'plate_number': {'old': '—', 'new': vehicle.plate_number},
        },
    )
    VehicleHistory.objects.get_or_create(
        vehicle=vehicle,
        action=VehicleHistory.Action.UPDATED,
        changes={
            field: {'old': '—', 'new': str(value)}
            for field, value in profile.items()
        },
    )

    inspection, _ = InspectionRecord.objects.get_or_create(
        vehicle=vehicle,
        document_number='DEMO-DK-CA00123-2026',
        defaults={
            'inspected_at': date(2026, 7, 14),
            'expiry_date': date(2027, 7, 13),
            'result': 'Đạt - dữ liệu minh họa',
        },
    )
    VehicleHistory.objects.get_or_create(
        vehicle=vehicle,
        action=VehicleHistory.Action.INSPECTION_ADDED,
        changes={
            'inspected_at': {'old': '—', 'new': inspection.inspected_at.isoformat()},
            'expiry_date': {'old': '—', 'new': inspection.expiry_date.isoformat()},
            'result': {'old': '—', 'new': inspection.result},
            'document_number': {'old': '—', 'new': inspection.document_number},
        },
    )

    TechnicalAssessment.objects.get_or_create(
        vehicle=vehicle,
        note='Đánh giá mẫu do lệnh seed_vehicle_demo tạo.',
        defaults={
            'condition': 'Tốt - bảo dưỡng định kỳ đúng hạn',
            'is_ready': True,
        },
    )

    image_path = settings.BASE_DIR / CAMRY_DEMO_IMAGE
    if not image_path.is_file():
        raise CommandError(f'Không tìm thấy ảnh mẫu phương tiện: {image_path}')
    document = VehicleDocument.objects.filter(
        vehicle=vehicle,
        title=CAMRY_DEMO_DOCUMENT_TITLE,
    ).first()
    if document is None:
        document = VehicleDocument(
            vehicle=vehicle,
            title=CAMRY_DEMO_DOCUMENT_TITLE,
            document_type=VehicleDocument.DocumentType.OTHER,
            note='Ảnh minh họa được cung cấp cho hồ sơ demo.',
        )
    if not document.file:
        with image_path.open('rb') as image_file:
            document.file.save(image_path.name, File(image_file), save=False)
        document.save()
    VehicleHistory.objects.get_or_create(
        vehicle=vehicle,
        action=VehicleHistory.Action.DOCUMENT_ADDED,
        changes={
            'title': {'old': '—', 'new': CAMRY_DEMO_DOCUMENT_TITLE},
            'document_type': {'old': '—', 'new': VehicleDocument.DocumentType.OTHER.label},
        },
    )


class Command(BaseCommand):
    help = 'Create sample vehicles and a complete Toyota Camry demo profile.'

    def handle(self, *args, **options):
        created_units = 0
        created_vehicles = 0

        with transaction.atomic():
            parent_unit, _ = Unit.objects.get_or_create(
                code='DV-001',
                defaults={'name': 'Công an Tỉnh'},
            )

            for index, (vehicle_type, year, unit_name) in enumerate(DEMO_VEHICLES, start=1):
                unit_code = f'DV-DEMO-{index:02d}'
                unit, unit_created = Unit.objects.get_or_create(
                    code=unit_code,
                    defaults={'name': unit_name, 'parent': parent_unit},
                )
                if unit.name != unit_name:
                    raise CommandError(
                        f'Mã đơn vị {unit_code} đã tồn tại với tên khác: {unit.name}.'
                    )
                created_units += int(unit_created)

                vehicle_code = f'DEMO-PT-{index:04d}'
                plate_number = f'CA-{123 + index - 1:05d}'
                vehicle_defaults = {
                    'plate_number': plate_number,
                    'vehicle_type': vehicle_type,
                    'brand': vehicle_type.split(' ', 1)[0],
                    'manufacture_year': int(year),
                    'unit': unit,
                    'current_km': 48750 + (index - 1) * 2750,
                    'status': Vehicle.Status.READY,
                }

                try:
                    vehicle, vehicle_created = Vehicle.objects.get_or_create(
                        code=vehicle_code,
                        defaults=vehicle_defaults,
                    )
                except IntegrityError as error:
                    raise CommandError(
                        f'Không thể tạo xe mẫu {plate_number}; mã hoặc biển số đã được dùng.'
                    ) from error

                if not vehicle_created and (
                    vehicle.plate_number != plate_number
                    or vehicle.vehicle_type != vehicle_type
                    or vehicle.unit_id != unit.pk
                ):
                    raise CommandError(
                        f'Mã phương tiện {vehicle_code} đã tồn tại nhưng không khớp dữ liệu mẫu.'
                    )
                created_vehicles += int(vehicle_created)
                if index == 1:
                    _populate_camry_demo_profile(vehicle)

        self.stdout.write(self.style.SUCCESS(
            f'Created {created_vehicles} sample vehicles and {created_units} sample units '
            f'({len(DEMO_VEHICLES)} sample vehicles total).'
        ))
