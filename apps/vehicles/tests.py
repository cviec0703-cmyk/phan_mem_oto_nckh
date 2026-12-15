import json
from datetime import date, timedelta
from io import BytesIO
from pathlib import Path
import tempfile

from django.contrib.auth import get_user_model
from django.core.files.storage import FileSystemStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import SystemAuditLog, Unit, UserProfile
from apps.maintenance.models import InspectionRecord, MaintenancePlan
from apps.vehicles.models import Vehicle, VehicleDocument, VehicleHistory
from openpyxl import Workbook, load_workbook


class VehicleListTests(TestCase):
    def setUp(self):
        self.unit = Unit.objects.create(code='DV-T01', name='Đơn vị thử nghiệm')
        user_model = get_user_model()
        self.user = user_model.objects.create_superuser(
            username='vehicle-list-admin',
            password='Test123!',
        )
        self.client.force_login(self.user)

    def test_vehicle_list_renders_filters_and_rows(self):
        UserProfile.objects.create(
            user=self.user,
            unit=self.unit,
            full_name='Nguyễn Văn An',
            position='Cán bộ quản lý',
        )
        Vehicle.objects.create(
            code='PT-000001',
            plate_number='BCA-001',
            vehicle_type='Toyota Camry',
            manufacture_year=2022,
            unit=self.unit,
            status=Vehicle.Status.READY,
            current_km=48750,
        )

        response = self.client.get(reverse('vehicle_list'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Quản lý hồ sơ phương tiện')
        self.assertContains(response, 'Nguyễn Văn An')
        self.assertContains(response, 'class=\"avatar\">N</div>')
        self.assertContains(response, 'Cán bộ quản lý')
        self.assertContains(response, 'BCA-001')
        self.assertContains(response, '48750')

    def test_vehicle_list_filters_by_plate(self):
        Vehicle.objects.create(code='PT-000001', plate_number='BCA-001', vehicle_type='Toyota', unit=self.unit)
        Vehicle.objects.create(code='PT-000002', plate_number='BCA-002', vehicle_type='Ford', unit=self.unit)

        response = self.client.get(reverse('vehicle_list'), {'q': 'BCA-002'})

        self.assertContains(response, 'BCA-002')
        self.assertNotContains(response, 'BCA-001')

    def test_seed_vehicle_demo_is_idempotent_and_creates_sample_units(self):
        temporary_storage = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_storage.cleanup)
        document_field = VehicleDocument._meta.get_field('file')
        original_storage = document_field.storage
        self.addCleanup(setattr, document_field, 'storage', original_storage)
        document_field.storage = FileSystemStorage(location=temporary_storage.name)

        call_command('seed_vehicle_demo', verbosity=0)
        call_command('seed_vehicle_demo', verbosity=0)

        sample_vehicles = Vehicle.objects.filter(code__startswith='DEMO-PT-')
        sample_units = Unit.objects.filter(code__startswith='DV-DEMO-')
        self.assertEqual(sample_vehicles.count(), 8)
        self.assertEqual(sample_units.count(), 8)
        self.assertEqual(
            sample_vehicles.get(code='DEMO-PT-0001').vehicle_type,
            'Toyota Camry',
        )
        self.assertEqual(
            sample_vehicles.get(code='DEMO-PT-0008').unit.name,
            'Công an huyện Sóc Sơn',
        )
        camry = sample_vehicles.get(code='DEMO-PT-0001')
        self.assertEqual(camry.chassis_number, 'DEMO-CHASSIS-CAMRY-0001')
        self.assertEqual(camry.engine_number, 'DEMO-ENGINE-2AR-0001')
        self.assertEqual(camry.accepted_at, date(2022, 8, 15))
        self.assertEqual(camry.insurance_policy_number, 'DEMO-BH-CA00123-2026')
        self.assertEqual(camry.inspection_records.count(), 1)
        self.assertEqual(camry.technical_assessments.count(), 1)
        self.assertEqual(camry.documents.count(), 1)
        self.assertTrue(Path(camry.documents.first().file.path).is_file())
        self.assertEqual(camry.history.count(), 4)
        details = self.client.get(reverse('vehicle_list'), {
            'selected': camry.pk,
            'panel': '1',
        })
        self.assertContains(details, 'images/vehicles/toyota-camry-demo.png')
        self.assertContains(details, camry.chassis_number)
        self.assertContains(details, camry.insurance_policy_number)
        self.assertContains(details, 'Ảnh phương tiện Toyota Camry (mẫu)')


class VehicleWorkflowTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.user = user_model.objects.create_user(username='vehicle-user', password='Test123!')
        self.admin = user_model.objects.create_superuser(
            username='vehicle-admin',
            email='vehicle-admin@example.local',
            password='Test123!',
        )
        self.unit = Unit.objects.create(code='DV-T01', name='Đơn vị thử nghiệm')
        self.other_unit = Unit.objects.create(code='DV-T02', name='Đơn vị khác')
        UserProfile.objects.create(user=self.user, unit=self.unit, full_name='Người dùng thử')
        from django.contrib.auth.models import Permission
        for codename in ('add_vehicle', 'change_vehicle', 'delete_vehicle'):
            self.user.user_permissions.add(Permission.objects.get(codename=codename))
        self.client.force_login(self.user)
        self.vehicle = Vehicle.objects.create(
            code='PT-000001',
            plate_number='BCA-001',
            vehicle_type='Xe ô tô con',
            brand='Toyota',
            manufacture_year=2022,
            unit=self.unit,
            status=Vehicle.Status.READY,
            current_km=1200,
        )
        self.other_vehicle = Vehicle.objects.create(
            code='PT-000002',
            plate_number='BCA-002',
            vehicle_type='Xe ô tô con',
            unit=self.other_unit,
        )
        self.temp_storage = tempfile.TemporaryDirectory()
        self.file_field = VehicleDocument._meta.get_field('file')
        self.original_storage = self.file_field.storage
        self.file_field.storage = FileSystemStorage(location=self.temp_storage.name)

    def tearDown(self):
        self.file_field.storage = self.original_storage
        self.temp_storage.cleanup()

    def vehicle_payload(self, **overrides):
        payload = {
            'code': self.vehicle.code,
            'plate_number': self.vehicle.plate_number,
            'vehicle_type': self.vehicle.vehicle_type,
            'brand': self.vehicle.brand,
            'manufacture_year': self.vehicle.manufacture_year,
            'chassis_number': '',
            'engine_number': '',
            'origin': '',
            'accepted_at': '',
            'insurance_policy_number': '',
            'insurance_expiry': '',
            'unit': self.unit.pk,
            'status': Vehicle.Status.READY,
            'current_km': self.vehicle.current_km,
            'note': '',
        }
        payload.update(overrides)
        return payload

    def test_vehicle_chat_answers_within_user_vehicle_scope(self):
        self.client.force_login(self.user)
        endpoint = reverse('vehicle_chat')

        response = self.client.post(
            endpoint,
            data=json.dumps({'message': 'Thông tin xe PT-000001'}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        result = response.json()
        self.assertIn('BCA-001', result['answer'])
        self.assertEqual(result['vehicles'][0]['url'], reverse(
            'vehicle_detail',
            args=[self.vehicle.pk],
        ))

        model_result = self.client.post(
            endpoint,
            data=json.dumps({'message': 'Tìm xe Toyota'}),
            content_type='application/json',
        )
        self.assertEqual(
            model_result.json()['vehicles'][0]['plate_number'],
            self.vehicle.plate_number,
        )

        inspection_result = self.client.post(
            endpoint,
            data=json.dumps({'message': 'Xe nào cần kiểm tra đăng kiểm?'}),
            content_type='application/json',
        )
        self.assertEqual(
            inspection_result.json()['vehicles'][0]['plate_number'],
            self.vehicle.plate_number,
        )

        private_result = self.client.post(
            endpoint,
            data=json.dumps({'message': 'Tìm xe PT-000002'}),
            content_type='application/json',
        )
        self.assertEqual(private_result.status_code, 200)
        self.assertEqual(private_result.json()['vehicles'], [])
        self.assertNotIn('BCA-002', private_result.json()['answer'])

        count_result = self.client.post(
            endpoint,
            data=json.dumps({'message': 'Tổng số phương tiện là bao nhiêu?'}),
            content_type='application/json',
        )
        self.assertIn('là 1', count_result.json()['answer'])

        self.vehicle.status = Vehicle.Status.MAINTENANCE
        self.vehicle.save(update_fields=['status'])
        maintenance_result = self.client.post(
            endpoint,
            data=json.dumps({'message': 'Xe nào đang bảo dưỡng?'}),
            content_type='application/json',
        )
        self.assertEqual(
            maintenance_result.json()['vehicles'][0]['plate_number'],
            self.vehicle.plate_number,
        )

    def test_vehicle_chat_reports_live_insurance_expiry_data(self):
        endpoint = reverse('vehicle_chat')
        question = 'Xe nao sap het han bao hiem?'
        self.vehicle.insurance_expiry = date.today() + timedelta(days=30)
        self.vehicle.save(update_fields=['insurance_expiry'])

        due_response = self.client.post(
            endpoint,
            data=json.dumps({'message': question}),
            content_type='application/json',
        )
        due_result = due_response.json()
        self.assertEqual(due_response.status_code, 200)
        self.assertEqual(due_result['count'], 1)
        self.assertEqual(due_result['vehicles'][0]['current_km'], 1200)
        self.assertEqual(
            due_result['vehicles'][0]['insurance_expiry'],
            self.vehicle.insurance_expiry.strftime('%d/%m/%Y'),
        )
        self.assertIn('30 ngày', due_result['answer'])

        self.vehicle.insurance_expiry = date.today() + timedelta(days=31)
        self.vehicle.save(update_fields=['insurance_expiry'])
        outside_window = self.client.post(
            endpoint,
            data=json.dumps({'message': question}),
            content_type='application/json',
        ).json()
        self.assertEqual(outside_window['count'], 0)

        self.vehicle.insurance_expiry = None
        self.vehicle.save(update_fields=['insurance_expiry'])
        missing_date = self.client.post(
            endpoint,
            data=json.dumps({'message': question}),
            content_type='application/json',
        ).json()
        self.assertEqual(missing_date['count'], 1)
        self.assertEqual(missing_date['vehicles'][0]['insurance_expiry'], 'Chưa ghi nhận')

    def test_vehicle_chat_requires_login_and_valid_question(self):
        endpoint = reverse('vehicle_chat')
        self.client.logout()
        anonymous_response = self.client.post(
            endpoint,
            data=json.dumps({'message': 'Tổng số xe?'}),
            content_type='application/json',
        )
        self.assertEqual(anonymous_response.status_code, 401)

        self.client.force_login(self.user)
        invalid = self.client.post(
            endpoint,
            data=json.dumps({'message': ' '}),
            content_type='application/json',
        )
        self.assertEqual(invalid.status_code, 400)

    def test_vehicle_chat_widget_is_available_throughout_vehicle_section(self):
        self.client.force_login(self.user)
        urls = (
            reverse('vehicle_list'),
            reverse('vehicle_detail', args=[self.vehicle.pk]),
            reverse('vehicle_create'),
            reverse('vehicle_import'),
        )
        for url in urls:
            with self.subTest(url=url):
                self.assertContains(self.client.get(url), 'Hỏi trợ lý')

    def test_create_and_update_record_track_history(self):
        self.client.force_login(self.user)
        create_response = self.client.post(reverse('vehicle_create'), self.vehicle_payload(
            code='PT-000003',
            plate_number='bca-003',
            unit=self.unit.pk,
        ))

        self.assertEqual(create_response.status_code, 302)
        created_vehicle = Vehicle.objects.get(code='PT-000003')
        self.assertEqual(created_vehicle.plate_number, 'BCA-003')
        self.assertEqual(created_vehicle.created_by, self.user)
        self.assertTrue(created_vehicle.history.filter(action=VehicleHistory.Action.CREATED).exists())

        update_response = self.client.post(
            reverse('vehicle_edit', args=[created_vehicle.pk]),
            self.vehicle_payload(
                code=created_vehicle.code,
                plate_number=created_vehicle.plate_number,
                unit=self.unit.pk,
                brand='Toyota mới',
                current_km=1600,
            ),
        )

        self.assertEqual(update_response.status_code, 302)
        created_vehicle.refresh_from_db()
        self.assertEqual(created_vehicle.brand, 'Toyota mới')
        self.assertEqual(created_vehicle.current_km, 1600)
        update = created_vehicle.history.get(action=VehicleHistory.Action.UPDATED)
        self.assertEqual(update.changes['brand'], {'old': 'Toyota', 'new': 'Toyota mới'})
        self.assertEqual(update.changes['current_km'], {'old': 1200, 'new': 1600})

    def test_list_and_detail_are_scoped_to_user_unit(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse('vehicle_list'))

        self.assertContains(response, 'BCA-001')
        self.assertNotContains(response, 'BCA-002')
        denied = self.client.get(reverse('vehicle_detail', args=[self.other_vehicle.pk]))
        self.assertEqual(denied.status_code, 404)

    def test_vehicle_delete_is_post_only_and_unit_scoped(self):
        self.client.force_login(self.user)

        get_response = self.client.get(reverse('vehicle_delete', args=[self.vehicle.pk]))
        self.assertEqual(get_response.status_code, 405)

        denied = self.client.post(reverse('vehicle_delete', args=[self.other_vehicle.pk]))
        self.assertEqual(denied.status_code, 404)
        self.assertTrue(Vehicle.objects.filter(pk=self.other_vehicle.pk).exists())
        self.assertTrue(Vehicle.objects.filter(pk=self.vehicle.pk).exists())

    def test_vehicle_delete_is_blocked_when_maintenance_history_exists(self):
        MaintenancePlan.objects.create(
            vehicle=self.vehicle,
            planned_at=date.today(),
            content='Kiểm tra phanh',
        )
        self.client.force_login(self.user)

        response = self.client.post(
            reverse('vehicle_delete', args=[self.vehicle.pk]),
            follow=True,
        )

        self.assertContains(response, 'còn kế hoạch bảo dưỡng')
        self.assertTrue(Vehicle.objects.filter(pk=self.vehicle.pk).exists())
        self.assertTrue(self.vehicle.maintenance_plans.exists())

    def test_vehicle_delete_removes_document_file_and_writes_audit_log(self):
        self.client.force_login(self.user)
        document = VehicleDocument.objects.create(
            vehicle=self.vehicle,
            title='Giấy tờ xe',
            file=SimpleUploadedFile('registration.pdf', b'private vehicle document'),
            uploaded_by=self.user,
        )
        document_path = Path(document.file.path)
        self.assertTrue(document_path.is_file())

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse('vehicle_delete', args=[self.vehicle.pk]),
                follow=True,
            )

        self.assertContains(response, 'Đã xóa hồ sơ phương tiện')
        self.assertFalse(Vehicle.objects.filter(pk=self.vehicle.pk).exists())
        self.assertFalse(VehicleDocument.objects.filter(pk=document.pk).exists())
        self.assertFalse(document_path.exists())
        self.assertTrue(SystemAuditLog.objects.filter(
            actor=self.user,
            app_label=SystemAuditLog.Module.VEHICLES,
            action=SystemAuditLog.Action.DELETE,
            object_pk=str(self.vehicle.pk),
        ).exists())

    def test_vehicle_list_offers_confirmed_delete_action_to_authenticated_user(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse('vehicle_list'))

        self.assertContains(response, reverse('vehicle_delete', args=[self.vehicle.pk]))
        self.assertContains(response, 'Xóa hồ sơ BCA-001')
        self.assertContains(response, 'Thao tác này không thể hoàn tác')

    def test_vehicle_list_can_return_scoped_inline_detail_panel(self):
        self.client.force_login(self.user)
        self.vehicle.chassis_number = 'CHASSIS-12345'
        self.vehicle.engine_number = 'ENGINE-67890'
        self.vehicle.origin = 'Mua sắm công'
        self.vehicle.save()
        InspectionRecord.objects.create(
            vehicle=self.vehicle,
            inspected_at=date.today(),
            expiry_date=date.today() + timedelta(days=365),
            result='Đạt',
            document_number='DK-001',
        )
        VehicleHistory.objects.create(
            vehicle=self.vehicle,
            action=VehicleHistory.Action.CREATED,
            changes={'plate_number': {'old': '—', 'new': self.vehicle.plate_number}},
        )

        response = self.client.get(reverse('vehicle_list'), {
            'selected': self.vehicle.pk,
            'panel': '1',
        })

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'CHASSIS-12345')
        self.assertContains(response, 'ENGINE-67890')
        self.assertContains(response, 'Đơn vị thử nghiệm (DV-T01)')
        self.assertContains(response, 'Mua sắm công')
        self.assertContains(response, 'DK-001')
        self.assertContains(response, 'Hệ thống')
        self.assertNotContains(response, '<!doctype html>')

        self.client.force_login(self.user)
        history_response = self.client.get(
            reverse('vehicle_detail', args=[self.vehicle.pk]),
            {'tab': 'history'},
        )
        self.assertContains(history_response, 'Hệ thống')

        denied = self.client.get(reverse('vehicle_list'), {
            'selected': self.other_vehicle.pk,
            'panel': '1',
        })
        self.assertEqual(denied.status_code, 404)

    def test_user_cannot_create_vehicle_in_another_unit(self):
        self.client.force_login(self.user)

        response = self.client.post(reverse('vehicle_create'), self.vehicle_payload(
            code='PT-000003',
            plate_number='BCA-003',
            unit=self.other_unit.pk,
        ))

        self.assertEqual(response.status_code, 200)
        self.assertFalse(Vehicle.objects.filter(code='PT-000003').exists())

    def test_duplicate_plate_is_rejected_case_insensitively(self):
        self.client.force_login(self.user)

        response = self.client.post(reverse('vehicle_create'), self.vehicle_payload(
            code='PT-000003',
            plate_number='bca-001',
            unit=self.unit.pk,
        ))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Biển số này đã được sử dụng')
        self.assertFalse(Vehicle.objects.filter(code='PT-000003').exists())

    def test_inspection_record_and_validation(self):
        self.client.force_login(self.user)
        future = date.today() + timedelta(days=365)
        url = reverse('vehicle_detail', args=[self.vehicle.pk])

        response = self.client.post(url, {
            'action': 'add_inspection',
            'tab': 'inspections',
            'inspected_at': date.today().isoformat(),
            'expiry_date': future.isoformat(),
            'result': 'Đạt',
            'document_number': 'DK-001',
        })

        self.assertEqual(response.status_code, 302)
        record = InspectionRecord.objects.get(vehicle=self.vehicle)
        self.assertEqual(record.expiry_date, future)
        self.assertTrue(self.vehicle.history.filter(action=VehicleHistory.Action.INSPECTION_ADDED).exists())

        response = self.client.post(url, {
            'action': 'add_inspection',
            'tab': 'inspections',
            'inspected_at': future.isoformat(),
            'expiry_date': date.today().isoformat(),
            'result': 'Đạt',
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(InspectionRecord.objects.filter(vehicle=self.vehicle).count(), 1)

    def test_document_upload_download_and_delete_are_private_and_audited(self):
        self.client.force_login(self.user)
        url = reverse('vehicle_detail', args=[self.vehicle.pk])
        upload = SimpleUploadedFile('registration.pdf', b'private vehicle document', content_type='application/pdf')
        response = self.client.post(url, {
            'action': 'upload_document',
            'tab': 'documents',
            'title': 'Giấy đăng ký',
            'document_type': VehicleDocument.DocumentType.REGISTRATION,
            'file': upload,
            'expiry_date': '',
            'note': '',
        })

        self.assertEqual(response.status_code, 302)
        document = VehicleDocument.objects.get(vehicle=self.vehicle)
        self.assertNotIn('media', document.file.path.lower())
        self.assertTrue(Path(document.file.path).is_relative_to(Path(self.temp_storage.name)))

        download = self.client.get(reverse(
            'vehicle_document_download',
            args=[self.vehicle.pk, document.pk],
        ))
        self.assertEqual(download.status_code, 200)
        self.assertEqual(b''.join(download.streaming_content), b'private vehicle document')

        response = self.client.post(url, {
            'action': 'delete_document',
            'tab': 'documents',
            'document_id': document.pk,
        })
        self.assertEqual(response.status_code, 302)
        self.assertFalse(VehicleDocument.objects.filter(pk=document.pk).exists())
        self.assertTrue(self.vehicle.history.filter(action=VehicleHistory.Action.DOCUMENT_REMOVED).exists())

    def test_document_rejects_unsupported_extension(self):
        self.client.force_login(self.user)
        upload = SimpleUploadedFile('script.exe', b'not allowed')

        response = self.client.post(reverse('vehicle_detail', args=[self.vehicle.pk]), {
            'action': 'upload_document',
            'tab': 'documents',
            'title': 'Tệp không hợp lệ',
            'document_type': VehicleDocument.DocumentType.OTHER,
            'file': upload,
            'expiry_date': '',
            'note': '',
        })

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Chỉ chấp nhận PDF')
        self.assertFalse(VehicleDocument.objects.filter(vehicle=self.vehicle).exists())

    def test_excel_import_is_validated_and_exported(self):
        self.client.force_login(self.admin)
        workbook = Workbook()
        sheet = workbook.active
        sheet.append([
            'Mã phương tiện', 'Biển số', 'Loại xe', 'Hãng xe', 'Năm sản xuất',
            'Số khung', 'Số máy', 'Nguồn gốc', 'Mã đơn vị', 'Trạng thái',
            'Số km hiện tại', 'Ngày tiếp nhận', 'Số hợp đồng bảo hiểm',
            'Hạn bảo hiểm', 'Ghi chú',
        ])
        sheet.append([
            'PT-000003', 'BCA-003', 'Xe ô tô con', 'Toyota', 2023,
            'CHASSIS-3', 'ENGINE-3', 'Việt Nam', self.unit.code, 'READY',
            300, date.today(), '', None, '',
        ])
        output = BytesIO()
        workbook.save(output)
        upload = SimpleUploadedFile(
            'vehicles.xlsx',
            output.getvalue(),
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )

        response = self.client.post(reverse('vehicle_import'), {'file': upload})

        self.assertEqual(response.status_code, 302)
        imported = Vehicle.objects.get(code='PT-000003')
        self.assertEqual(imported.unit, self.unit)
        self.assertTrue(imported.history.filter(action=VehicleHistory.Action.CREATED).exists())

        export = self.client.get(reverse('vehicle_export'), {'q': 'PT-000003'})
        self.assertEqual(export.status_code, 200)
        exported = load_workbook(BytesIO(export.content), read_only=True, data_only=True)
        self.assertEqual(exported.active.max_row, 2)
        self.assertEqual(exported.active.cell(row=2, column=1).value, 'PT-000003')
        exported.close()

    def test_excel_export_treats_user_text_as_text(self):
        self.client.force_login(self.admin)
        self.vehicle.brand = '=1+1'
        self.vehicle.save(update_fields=['brand'])

        response = self.client.get(reverse('vehicle_export'))

        workbook = load_workbook(BytesIO(response.content), read_only=True, data_only=False)
        cell = workbook.active.cell(row=2, column=4)
        self.assertEqual(cell.value, "'=1+1")
        self.assertEqual(cell.data_type, 's')
        workbook.close()

    def test_excel_import_rejects_duplicates_without_partial_save(self):
        self.client.force_login(self.admin)
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(['Mã phương tiện', 'Biển số', 'Loại xe', 'Mã đơn vị'])
        sheet.append(['PT-000003', 'BCA-003', 'Xe con', self.unit.code])
        sheet.append(['PT-000004', 'BCA-001', 'Xe con', self.unit.code])
        output = BytesIO()
        workbook.save(output)
        upload = SimpleUploadedFile('vehicles.xlsx', output.getvalue())

        response = self.client.post(reverse('vehicle_import'), {'file': upload})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'biển số bị trùng')
        self.assertFalse(Vehicle.objects.filter(code='PT-000003').exists())


class VehicleAccessControlTests(TestCase):
    """Kiểm thử hồi quy D-01, D-05 theo mục 5.4 của báo cáo kiểm thử."""

    def setUp(self):
        self.unit = Unit.objects.create(code='DV-T01', name='Đơn vị thử nghiệm')
        user_model = get_user_model()
        self.admin = user_model.objects.create_superuser(
            username='vehicle-ac-admin', password='Test123!'
        )
        self.driver_user = user_model.objects.create_user(
            username='vehicle-driver', password='Test123!'
        )
        UserProfile.objects.create(user=self.driver_user, unit=self.unit)
        self.client.force_login(self.driver_user)

    def test_anonymous_access_to_vehicle_list_is_redirected(self):
        """D-01: GET /vehicles/ khi ẩn danh phải trả 302 tới trang đăng nhập."""
        self.client.logout()
        response = self.client.get(reverse('vehicle_list'))
        self.assertEqual(response.status_code, 302)
        self.assertIn('/admin/login/', response.url)

    def test_anonymous_access_to_vehicle_detail_is_redirected(self):
        """D-01: GET /vehicles/<id>/ khi ẩn danh phải trả 302."""
        self.client.logout()
        vehicle = Vehicle.objects.create(
            code='PT-AC-001', plate_number='BCA-AC-001', vehicle_type='Xe con',
            unit=self.unit, status=Vehicle.Status.READY,
        )
        response = self.client.get(reverse('vehicle_detail', args=[vehicle.pk]))
        self.assertEqual(response.status_code, 302)
        self.assertIn('/admin/login/', response.url)

    def test_driver_cannot_create_vehicle(self):
        """D-05: Tài khoản lái xe gọi GET /vehicles/add/ phải trả 403."""
        response = self.client.get(reverse('vehicle_create'))
        self.assertEqual(response.status_code, 403)

    def test_driver_cannot_edit_vehicle(self):
        """D-05: Tài khoản lái xe gọi GET /vehicles/<id>/edit/ phải trả 403."""
        vehicle = Vehicle.objects.create(
            code='PT-AC-002', plate_number='BCA-AC-002', vehicle_type='Xe con',
            unit=self.unit, status=Vehicle.Status.READY,
        )
        response = self.client.get(reverse('vehicle_edit', args=[vehicle.pk]))
        self.assertEqual(response.status_code, 403)

    def test_driver_cannot_delete_vehicle(self):
        """D-05: Tài khoản lái xe gọi POST /vehicles/<id>/delete/ phải trả 403."""
        vehicle = Vehicle.objects.create(
            code='PT-AC-003', plate_number='BCA-AC-003', vehicle_type='Xe con',
            unit=self.unit, status=Vehicle.Status.READY,
        )
        response = self.client.post(reverse('vehicle_delete', args=[vehicle.pk]))
        self.assertEqual(response.status_code, 403)
