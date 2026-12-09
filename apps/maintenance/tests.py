import csv
import tempfile
from datetime import timedelta
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.files.storage import FileSystemStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import Unit, UserProfile
from apps.maintenance.models import (
    InspectionRecord,
    MaintenanceCost,
    MaintenancePlan,
    MaintenanceRecord,
    RepairRecord,
    RepairRequest,
    SparePart,
    TechnicalAlert,
    TechnicalAssessment,
)
from apps.vehicles.models import Vehicle


class MaintenanceListTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.user = user_model.objects.create_user(username='maintenance-user', password='Test123!')
        self.manager = user_model.objects.create_superuser(
            username='maintenance-admin',
            email='maintenance-admin@example.local',
            password='Test123!',
        )
        self.unit = Unit.objects.create(code='DV-T01', name='Đơn vị thử nghiệm')
        self.other_unit = Unit.objects.create(code='DV-T02', name='Đơn vị khác')
        UserProfile.objects.create(user=self.user, unit=self.unit, full_name='Cán bộ kỹ thuật')
        self.vehicle = Vehicle.objects.create(
            code='PT-000001',
            plate_number='CA-00123',
            vehicle_type='Toyota Camry',
            manufacture_year=2022,
            unit=self.unit,
            status=Vehicle.Status.READY,
            current_km=48750,
        )
        self.other_vehicle = Vehicle.objects.create(
            code='PT-000002',
            plate_number='CA-00124',
            vehicle_type='Ford',
            unit=self.other_unit,
        )
        self.client.force_login(self.user)

    def test_maintenance_list_renders_live_data_and_requires_login(self):
        response = self.client.get(reverse('maintenance_list'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Quản lý kỹ thuật')
        self.assertContains(response, 'CA-00123')
        self.assertEqual(response.context['total_vehicles'], 1)

        self.client.logout()
        anonymous = self.client.get(reverse('maintenance_list'))
        self.assertRedirects(
            anonymous,
            '/admin/login/?next=/maintenance/',
            fetch_redirect_response=False,
        )

    def test_maintenance_detail_and_tabs_are_scoped_to_user_unit(self):
        response = self.client.get(reverse('maintenance_list'), {'selected': self.vehicle.pk})
        self.assertContains(response, 'Chi tiết kế hoạch bảo dưỡng')
        self.assertContains(response, '48750 km')

        hidden = self.client.get(reverse('maintenance_list'), {'selected': self.other_vehicle.pk})
        self.assertEqual(hidden.status_code, 404)
        for tab in ('vehicles', 'plans', 'repairs', 'inspections', 'alerts', 'history', 'assessments', 'costs', 'parts'):
            with self.subTest(tab=tab):
                self.assertEqual(self.client.get(reverse('maintenance_list'), {'tab': tab}).status_code, 200)

    def test_unavailable_vehicle_is_not_exposed_in_unit_scoped_forms(self):
        response = self.client.get(reverse('repair_request_create'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'CA-00123')
        self.assertNotContains(response, 'CA-00124')

    def test_driver_issue_evidence_download_is_private_and_visible_in_repairs(self):
        storage_directory = tempfile.TemporaryDirectory()
        evidence_field = RepairRequest._meta.get_field('evidence')
        original_storage = evidence_field.storage
        evidence_field.storage = FileSystemStorage(location=storage_directory.name)
        try:
            repair = RepairRequest.objects.create(
                vehicle=self.vehicle,
                description='Kiểm tra tiếng ồn bánh trước.',
                requested_by=self.user,
                evidence=SimpleUploadedFile(
                    'tieng-on.png',
                    b'\x89PNG\r\n\x1a\nsample-image-data',
                    content_type='image/png',
                ),
            )

            download = self.client.get(reverse(
                'repair_request_evidence_download',
                args=[repair.pk],
            ))
            self.assertEqual(download.status_code, 200)
            self.assertEqual(b''.join(download.streaming_content), b'\x89PNG\r\n\x1a\nsample-image-data')
            download.close()

            repairs = self.client.get(reverse('maintenance_list'), {'tab': 'repairs'})
            self.assertContains(repairs, 'Tải ảnh sự cố')

            other_repair = RepairRequest.objects.create(
                vehicle=self.other_vehicle,
                description='Yêu cầu ngoài đơn vị.',
                requested_by=self.user,
            )
            denied = self.client.get(reverse(
                'repair_request_evidence_download',
                args=[other_repair.pk],
            ))
            self.assertEqual(denied.status_code, 404)
        finally:
            evidence_field.storage = original_storage
            storage_directory.cleanup()


class MaintenanceWorkflowTests(MaintenanceListTests):
    def test_plan_create_start_complete_and_assessment_restore_vehicle(self):
        self.client.force_login(self.manager)
        create = self.client.post(reverse('maintenance_plan_create'), {
            'vehicle': self.vehicle.pk,
            'planned_at': timezone.localdate().isoformat(),
            'planned_km': '49000',
            'content': 'Thay dầu và kiểm tra phanh',
            'service_unit': 'Xưởng kỹ thuật',
            'estimated_cost': '2500000',
        })
        self.assertRedirects(create, '/maintenance/?tab=plans')
        plan = MaintenancePlan.objects.get(vehicle=self.vehicle)
        self.assertEqual(plan.created_by, self.manager)

        start = self.client.post(
            reverse('maintenance_plan_action', args=[plan.pk]),
            {'action': 'start'},
        )
        self.assertRedirects(start, '/maintenance/?tab=plans')
        plan.refresh_from_db()
        self.vehicle.refresh_from_db()
        self.assertEqual(plan.status, MaintenancePlan.Status.IN_PROGRESS)
        self.assertEqual(self.vehicle.status, Vehicle.Status.MAINTENANCE)

        complete = self.client.post(reverse('maintenance_plan_complete', args=[plan.pk]), {
            'performed_at': timezone.localdate().isoformat(),
            'km_at_service': '48760',
            'content': 'Thay dầu, kiểm tra phanh và lốp',
            'service_unit': 'Xưởng kỹ thuật',
            'cost': '2400000',
        })
        self.assertRedirects(complete, '/maintenance/?tab=history')
        plan.refresh_from_db()
        self.vehicle.refresh_from_db()
        record = MaintenanceRecord.objects.get(plan=plan)
        self.assertEqual(plan.status, MaintenancePlan.Status.COMPLETED)
        self.assertEqual(record.performed_by, self.manager)
        self.assertEqual(self.vehicle.current_km, 48760)
        self.assertEqual(self.vehicle.status, Vehicle.Status.MAINTENANCE)
        self.assertTrue(MaintenanceCost.objects.filter(
            vehicle=self.vehicle,
            category='Bảo dưỡng',
            amount='2400000',
        ).exists())

        assessed = self.client.post(reverse('assessment_create'), {
            'vehicle': self.vehicle.pk,
            'condition': 'Tốt',
            'is_ready': 'on',
            'note': 'Đã kiểm tra sau bảo dưỡng',
        })
        self.assertRedirects(assessed, '/maintenance/?tab=assessments')
        self.vehicle.refresh_from_db()
        self.assertEqual(self.vehicle.status, Vehicle.Status.READY)
        self.assertTrue(TechnicalAssessment.objects.filter(vehicle=self.vehicle, is_ready=True).exists())

    def test_plan_cannot_start_while_vehicle_is_in_use(self):
        self.client.force_login(self.manager)
        self.vehicle.status = Vehicle.Status.IN_USE
        self.vehicle.save(update_fields=['status'])
        plan = MaintenancePlan.objects.create(
            vehicle=self.vehicle,
            planned_at=timezone.localdate(),
            content='Kiểm tra phanh',
        )
        response = self.client.post(
            reverse('maintenance_plan_action', args=[plan.pk]),
            {'action': 'start'},
        )
        self.assertRedirects(response, '/maintenance/?tab=plans')
        plan.refresh_from_db()
        self.assertEqual(plan.status, MaintenancePlan.Status.PENDING)

    def test_repair_request_and_completion_record_cost(self):
        self.client.force_login(self.user)
        created = self.client.post(reverse('repair_request_create'), {
            'vehicle': self.vehicle.pk,
            'description': 'Phanh phát tiếng kêu',
        })
        self.assertRedirects(created, '/maintenance/?tab=repairs')
        repair = RepairRequest.objects.get(vehicle=self.vehicle)
        self.vehicle.refresh_from_db()
        self.assertEqual(repair.requested_by, self.user)
        self.assertEqual(self.vehicle.status, Vehicle.Status.MAINTENANCE)

        self.client.force_login(self.manager)
        started = self.client.post(
            reverse('repair_request_action', args=[repair.pk]),
            {'action': 'start'},
        )
        self.assertRedirects(started, '/maintenance/?tab=repairs')
        repair.refresh_from_db()
        repair_record = RepairRecord.objects.get(request=repair)
        self.assertEqual(repair.status, RepairRequest.Status.IN_PROGRESS)
        self.assertIsNone(repair_record.completed_at)

        completed_at = timezone.localdate()
        completed = self.client.post(reverse('repair_request_complete', args=[repair.pk]), {
            'completed_at': completed_at.isoformat(),
            'description': 'Thay má phanh',
            'cost': '850000',
        })
        self.assertRedirects(completed, '/maintenance/?tab=history')
        repair.refresh_from_db()
        repair_record.refresh_from_db()
        self.assertEqual(repair.status, RepairRequest.Status.COMPLETED)
        self.assertEqual(repair_record.description, 'Thay má phanh')
        self.assertTrue(MaintenanceCost.objects.filter(
            category='Sửa chữa',
            amount='850000',
        ).exists())

    def test_repair_request_cannot_be_submitted_for_vehicle_in_other_unit(self):
        response = self.client.post(reverse('repair_request_create'), {
            'vehicle': self.other_vehicle.pk,
            'description': 'Yêu cầu ngoài đơn vị',
        })
        self.assertEqual(response.status_code, 200)
        self.assertFalse(RepairRequest.objects.filter(vehicle=self.other_vehicle).exists())

    def test_inspection_validation_and_nearest_expiry_alert(self):
        self.client.force_login(self.manager)
        inspected_at = timezone.localdate()
        invalid = self.client.post(reverse('inspection_create'), {
            'vehicle': self.vehicle.pk,
            'inspected_at': inspected_at.isoformat(),
            'expiry_date': (inspected_at - timedelta(days=1)).isoformat(),
            'result': 'Đạt',
            'document_number': 'DK-01',
        })
        self.assertEqual(invalid.status_code, 200)
        self.assertFalse(InspectionRecord.objects.filter(vehicle=self.vehicle).exists())

        valid = self.client.post(reverse('inspection_create'), {
            'vehicle': self.vehicle.pk,
            'inspected_at': inspected_at.isoformat(),
            'expiry_date': (inspected_at + timedelta(days=3)).isoformat(),
            'result': 'Đạt',
            'document_number': 'DK-02',
        })
        self.assertRedirects(valid, '/maintenance/?tab=inspections')
        alert = TechnicalAlert.objects.get(
            vehicle=self.vehicle,
            alert_type='INSPECTION_DUE',
            is_resolved=False,
        )
        self.assertEqual(alert.severity, 'WARNING')

    def test_failed_inspection_marks_vehicle_not_ready(self):
        self.client.force_login(self.manager)
        today = timezone.localdate()
        response = self.client.post(reverse('inspection_create'), {
            'vehicle': self.vehicle.pk,
            'inspected_at': today.isoformat(),
            'expiry_date': (today + timedelta(days=30)).isoformat(),
            'result': 'Không đạt',
            'document_number': 'DK-FAIL',
        })
        self.assertRedirects(response, '/maintenance/?tab=inspections')
        self.vehicle.refresh_from_db()
        assessment = TechnicalAssessment.objects.get(vehicle=self.vehicle)
        self.assertEqual(self.vehicle.status, Vehicle.Status.MAINTENANCE)
        self.assertFalse(assessment.is_ready)
        self.assertEqual(assessment.assessed_by, self.manager)
        self.client.get(reverse('maintenance_list'), {'tab': 'alerts'})
        self.assertTrue(TechnicalAlert.objects.filter(
            vehicle=self.vehicle,
            alert_type='INSPECTION_FAILED',
            severity='HIGH',
            is_resolved=False,
        ).exists())

    def test_overdue_plan_creates_alert_and_manager_can_resolve_with_note(self):
        self.client.force_login(self.manager)
        plan = MaintenancePlan.objects.create(
            vehicle=self.vehicle,
            planned_at=timezone.localdate() - timedelta(days=2),
            content='Bảo dưỡng quá hạn',
        )
        self.client.get(reverse('maintenance_list'), {'tab': 'alerts'})
        plan.refresh_from_db()
        self.assertEqual(plan.status, MaintenancePlan.Status.OVERDUE)
        alert = TechnicalAlert.objects.get(source_key=f'maintenance-plan:{plan.pk}:{plan.planned_at.isoformat()}')
        self.assertEqual(alert.severity, 'OVERDUE')

        resolved = self.client.post(
            reverse('technical_alert_resolve', args=[alert.pk]),
            {'resolution_note': 'Đã kiểm tra và lập lịch mới.'},
        )
        self.assertRedirects(resolved, '/maintenance/?tab=alerts')
        alert.refresh_from_db()
        self.assertTrue(alert.is_resolved)
        self.assertEqual(alert.resolution_note, 'Đã kiểm tra và lập lịch mới.')
        self.assertEqual(alert.resolved_by, self.manager)
        self.assertIsNotNone(alert.resolved_at)

    def test_export_is_unit_scoped_and_escapes_spreadsheet_formulas(self):
        MaintenancePlan.objects.create(
            vehicle=self.vehicle,
            planned_at=timezone.localdate() + timedelta(days=1),
            content='=HYPERLINK("https://example.invalid")',
        )
        MaintenancePlan.objects.create(
            vehicle=self.other_vehicle,
            planned_at=timezone.localdate() + timedelta(days=1),
            content='Ngoài đơn vị',
        )
        response = self.client.get(reverse('maintenance_export'), {'tab': 'plans'})
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'Ngoài đơn vị')
        rows = list(csv.reader(StringIO(response.content.decode('utf-8-sig'))))
        self.assertEqual(rows[1][5], '\'=HYPERLINK("https://example.invalid")')
        vehicle_export = self.client.get(reverse('maintenance_export'), {'tab': 'vehicles'})
        self.assertEqual(vehicle_export.status_code, 200)
        self.assertContains(vehicle_export, 'CA-00123')
        self.assertNotContains(vehicle_export, 'CA-00124')

    def test_spare_part_catalogue_can_be_created_and_updated(self):
        self.client.force_login(self.manager)
        created = self.client.post(reverse('spare_part_create'), {
            'code': ' brk-01 ',
            'name': 'Má phanh',
            'unit': 'Bộ',
            'unit_price': '450000',
        })
        self.assertRedirects(created, '/maintenance/?tab=parts')
        part = SparePart.objects.get()
        self.assertEqual(part.code, 'BRK-01')
        updated = self.client.post(reverse('spare_part_edit', args=[part.pk]), {
            'code': 'BRK-01',
            'name': 'Má phanh trước',
            'unit': 'Bộ',
            'unit_price': '470000',
        })
        self.assertRedirects(updated, '/maintenance/?tab=parts')
        part.refresh_from_db()
        self.assertEqual(part.name, 'Má phanh trước')
