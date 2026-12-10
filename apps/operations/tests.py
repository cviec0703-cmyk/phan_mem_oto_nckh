import csv
import tempfile
import json
import uuid
from datetime import timedelta
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.files.storage import FileSystemStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import SystemAuditLog, Unit, UserProfile
from apps.dispatch.models import (
    DispatchHistory,
    DispatchOrder,
    Driver,
    DriverAssignment,
    VehicleAssignment,
)
from apps.finance.models import FuelAllocation
from apps.maintenance.models import RepairRequest
from apps.operations.models import (
    DriverGpsPosition,
    DriverNotification,
    DriverSuggestion,
    TripLog,
    UsageAlert,
    UsageAttachment,
    VehicleConditionPhoto,
    VehicleTrip,
)
from apps.operations.storage import UsageAttachmentStorage
from apps.vehicles.models import Vehicle


class UsageWorkflowTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.user = user_model.objects.create_user(username='usage-user', password='Test123!')
        self.manager = user_model.objects.create_superuser(
            username='usage-admin',
            email='usage-admin@example.local',
            password='Test123!',
        )
        self.unit = Unit.objects.create(code='DV-U01', name='Đơn vị sử dụng')
        self.other_unit = Unit.objects.create(code='DV-U02', name='Đơn vị khác')
        UserProfile.objects.create(user=self.user, unit=self.unit, full_name='Cán bộ sử dụng')
        self.vehicle = Vehicle.objects.create(
            code='PT-U0001',
            plate_number='BCA-U01',
            vehicle_type='Toyota',
            unit=self.unit,
            current_km=1200,
        )
        self.other_vehicle = Vehicle.objects.create(
            code='PT-U0002',
            plate_number='BCA-U02',
            vehicle_type='Ford',
            unit=self.other_unit,
        )
        self.driver = Driver.objects.create(
            code='LD-U001',
            full_name='Nguyễn Văn Sử dụng',
            unit=self.unit,
        )
        now = timezone.now()
        self.trip = VehicleTrip.objects.create(
            code='CV-U-001',
            vehicle=self.vehicle,
            driver=self.driver,
            unit=self.unit,
            purpose='Công tác nghiệp vụ',
            starts_at=now,
            ends_at=now,
            distance_km=48,
            km_before=1200,
            km_after=1248,
            status=VehicleTrip.Status.COMPLETED,
        )
        self.other_trip = VehicleTrip.objects.create(
            code='CV-U-002',
            vehicle=self.other_vehicle,
            unit=self.other_unit,
            purpose='Ngoài đơn vị',
            starts_at=now,
            ends_at=now,
            status=VehicleTrip.Status.IN_PROGRESS,
        )
        self.temp_storage = tempfile.TemporaryDirectory()
        self.file_field = UsageAttachment._meta.get_field('file')
        self.original_storage = self.file_field.storage
        self.file_field.storage = FileSystemStorage(location=self.temp_storage.name)
        self.client.force_login(self.user)

    def tearDown(self):
        self.file_field.storage = self.original_storage
        self.temp_storage.cleanup()

    def test_usage_list_shows_scoped_trips_and_filter_counts(self):
        response = self.client.get(reverse('usage_list'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Quản lý sử dụng')
        self.assertContains(response, 'CV-U-001')
        self.assertNotContains(response, 'CV-U-002')
        self.assertEqual(response.context['total_trips'], 1)

    def test_anonymous_user_is_redirected_to_login(self):
        self.client.logout()
        response = self.client.get(reverse('usage_list'))
        self.assertRedirects(
            response,
            '/admin/login/?next=/operations/',
            fetch_redirect_response=False,
        )

    def test_regular_user_cannot_view_other_unit_trip_or_export_it(self):
        response = self.client.get(reverse('usage_detail', args=[self.other_trip.pk]))
        self.assertEqual(response.status_code, 404)
        export = self.client.get(reverse('usage_export'))
        self.assertNotContains(export, 'CV-U-002')

    def test_trip_detail_renders_real_journey_and_dispatch_context(self):
        TripLog.objects.create(
            trip=self.trip,
            action='Bắt đầu sử dụng phương tiện',
            detail='Số km đầu: 1200.',
            performed_by=self.user,
        )
        response = self.client.get(reverse('usage_detail', args=[self.trip.pk]))
        self.assertContains(response, 'Chi tiết chuyến đi')
        self.assertContains(response, 'Nguyễn Văn Sử dụng')
        self.assertContains(response, '1200')
        self.assertEqual(response.context['logs'].count(), 1)

    def test_expired_in_progress_trip_creates_overdue_alert_and_log(self):
        stale_trip = VehicleTrip.objects.create(
            code='CV-U-LATE',
            vehicle=self.vehicle,
            unit=self.unit,
            purpose='Chuyến quá hạn',
            starts_at=timezone.now() - timedelta(hours=3),
            ends_at=timezone.now() - timedelta(hours=1),
            status=VehicleTrip.Status.IN_PROGRESS,
        )
        self.client.get(reverse('usage_list'))
        stale_trip.refresh_from_db()
        self.assertEqual(stale_trip.status, VehicleTrip.Status.OVERDUE)
        alert = UsageAlert.objects.get(trip=stale_trip, is_resolved=False)
        self.assertEqual(alert.severity, 'WARNING')
        self.assertTrue(TripLog.objects.filter(
            trip=stale_trip,
            action='Tự động xác định chuyến quá hạn',
        ).exists())
        self.assertTrue(SystemAuditLog.objects.filter(
            actor=self.user,
            app_label=SystemAuditLog.Module.OPERATIONS,
            model_name='vehicle trip',
            object_pk=str(stale_trip.pk),
            action=SystemAuditLog.Action.UPDATE,
        ).exists())

    def test_route_update_persists_and_adds_audit_log(self):
        response = self.client.post(
            reverse('usage_detail', args=[self.trip.pk]),
            {'action': 'update_route', 'route_note': 'Trụ sở – địa điểm công tác'},
        )
        self.assertRedirects(response, f'{reverse("usage_detail", args=[self.trip.pk])}?tab=journey')
        self.trip.refresh_from_db()
        self.assertEqual(self.trip.route_note, 'Trụ sở – địa điểm công tác')
        self.assertTrue(TripLog.objects.filter(trip=self.trip, action='Cập nhật thông tin hành trình').exists())

    def test_staff_can_add_trip_log(self):
        response = self.client.post(
            reverse('usage_detail', args=[self.trip.pk]),
            {'action': 'add_log', 'detail': 'Đã hoàn thành công tác.'},
        )
        self.assertRedirects(response, f'{reverse("usage_detail", args=[self.trip.pk])}?tab=logs')
        log = TripLog.objects.get(trip=self.trip)
        self.assertEqual(log.detail, 'Đã hoàn thành công tác.')
        self.assertEqual(log.performed_by, self.user)

    def test_attachment_is_stored_privately_and_download_is_unit_scoped(self):
        response = self.client.post(
            f'{reverse("usage_detail", args=[self.trip.pk])}?tab=attachments',
            {
                'action': 'add_attachment',
                'title': 'Biên bản công tác',
                'file': SimpleUploadedFile('bien-ban.pdf', b'%PDF test', content_type='application/pdf'),
            },
        )
        self.assertRedirects(response, f'{reverse("usage_detail", args=[self.trip.pk])}?tab=attachments')
        attachment = UsageAttachment.objects.get(trip=self.trip)
        download = self.client.get(reverse(
            'usage_attachment_download',
            args=[self.trip.pk, attachment.pk],
        ))
        self.assertEqual(download.status_code, 200)
        self.assertEqual(b''.join(download.streaming_content), b'%PDF test')
        self.assertEqual(
            self.client.get(reverse(
                'usage_attachment_download',
                args=[self.other_trip.pk, attachment.pk],
            )).status_code,
            404,
        )
        with self.assertRaises(ValueError):
            UsageAttachmentStorage().url(attachment.file.name)

    def test_manager_approval_of_attachment_notifies_driver(self):
        driver_user = get_user_model().objects.create_user(
            username='attachment-driver',
            password='Test123!',
        )
        self.driver.user = driver_user
        self.driver.save(update_fields=['user'])
        attachment = UsageAttachment.objects.create(
            trip=self.trip,
            title='Hóa đơn nhiên liệu',
            file=SimpleUploadedFile('hoa-don.png', b'\x89PNG\r\n\x1a\nsample', content_type='image/png'),
            uploaded_by=self.user,
        )
        self.client.force_login(self.manager)

        response = self.client.post(
            f'{reverse("attachment_review_queue")}?status=PENDING',
            {
                'action': 'approve_attachment',
                'attachment_id': attachment.pk,
                'review_note': 'Hợp lệ',
            },
        )

        self.assertRedirects(
            response,
            f'{reverse("attachment_review_queue")}?status=PENDING',
        )
        attachment.refresh_from_db()
        self.assertEqual(attachment.review_status, UsageAttachment.ReviewStatus.APPROVED)
        self.assertTrue(DriverNotification.objects.filter(
            driver=self.driver,
            title='Chứng từ đã được duyệt (quản lý)',
        ).exists())

    def test_invalid_attachment_extension_is_rejected(self):
        response = self.client.post(
            f'{reverse("usage_detail", args=[self.trip.pk])}?tab=attachments',
            {
                'action': 'add_attachment',
                'title': 'Tệp không hợp lệ',
                'file': SimpleUploadedFile('payload.exe', b'not executable', content_type='application/octet-stream'),
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(UsageAttachment.objects.filter(trip=self.trip).exists())

    def test_manager_can_resolve_alert_and_resolution_is_audited(self):
        alert = UsageAlert.objects.create(
            trip=self.trip,
            vehicle=self.vehicle,
            title='Cần kiểm tra biên bản',
            severity='WARNING',
        )
        self.client.force_login(self.manager)
        response = self.client.post(
            reverse('usage_detail', args=[self.trip.pk]),
            {'action': 'resolve_alert', 'alert_id': alert.pk},
        )
        self.assertRedirects(response, f'{reverse("usage_detail", args=[self.trip.pk])}?tab=alerts')
        alert.refresh_from_db()
        self.assertTrue(alert.is_resolved)
        self.assertEqual(alert.resolved_by, self.manager)
        self.assertIsNotNone(alert.resolved_at)
        self.assertTrue(TripLog.objects.filter(trip=self.trip, action='Xử lý cảnh báo sử dụng').exists())

    def test_export_contains_real_trip_data_and_escapes_spreadsheet_formulas(self):
        self.trip.purpose = '=HYPERLINK("https://example.invalid")'
        self.trip.save(update_fields=['purpose'])
        response = self.client.get(reverse('usage_export'))
        self.assertEqual(response.status_code, 200)
        rows = list(csv.reader(StringIO(response.content.decode('utf-8-sig'))))
        self.assertEqual(rows[1][0], 'CV-U-001')
        self.assertEqual(rows[1][2], '\'=HYPERLINK("https://example.invalid")')


@override_settings(ROOT_URLCONF='apps.operations.driver_urls')
class DriverPortalTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.user = user_model.objects.create_user(username='driver-portal-user', password='Test123!')
        self.unit = Unit.objects.create(code='DV-D01', name='Đơn vị lái xe')
        self.vehicle = Vehicle.objects.create(
            code='PT-D0001',
            plate_number='BCA-D01',
            vehicle_type='Xe ô tô con',
            unit=self.unit,
            current_km=1500,
        )
        self.driver = Driver.objects.create(
            code='LD-D001',
            full_name='Lái xe cổng thông tin',
            unit=self.unit,
            user=self.user,
        )
        self.trip = VehicleTrip.objects.create(
            code='CV-D-001',
            vehicle=self.vehicle,
            driver=self.driver,
            unit=self.unit,
            purpose='Công tác',
            starts_at=timezone.now() - timedelta(minutes=10),
            ends_at=timezone.now() + timedelta(hours=1),
            km_before=1500,
            status=VehicleTrip.Status.IN_PROGRESS,
        )
        self.client.force_login(self.user)

    def test_driver_portal_shows_assigned_trip_and_install_resources(self):
        response = self.client.get(reverse('driver_portal'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.trip.code)
        self.assertContains(response, 'Ghi nhận tiếp nhiên liệu')
        self.assertContains(response, 'Chia sẻ vị trí GPS')
        self.assertContains(response, 'data-driver-gps-start')
        self.assertEqual(
            self.client.get(reverse('driver_service_worker')).status_code,
            200,
        )
        self.assertContains(
            self.client.get(reverse('driver_service_worker')),
            'vehicle-driver-pwa-v4',
        )
        self.assertContains(
            self.client.get(reverse('driver_service_worker')),
            '/static/css/driver.css',
        )
        self.assertContains(
            self.client.get(reverse('driver_service_worker')),
            '/static/js/driver-gps.js',
        )
        self.assertEqual(
            self.client.get(reverse('driver_offline')).status_code,
            200,
        )

    def test_driver_can_start_trip_with_multiple_condition_images(self):
        now = timezone.now()
        order = DispatchOrder.objects.create(
            code='DD-DRIVER-START-001',
            unit=self.unit,
            vehicle=self.vehicle,
            requester=self.user,
            purpose='Công tác kiểm thử ảnh',
            starts_at=now - timedelta(minutes=10),
            ends_at=now + timedelta(hours=2),
            status=DispatchOrder.Status.APPROVED,
        )
        assignment = VehicleAssignment.objects.create(
            order=order,
            vehicle=self.vehicle,
            assigned_by=self.user,
        )
        DriverAssignment.objects.create(
            assignment=assignment,
            driver=self.driver,
            status=DriverAssignment.Status.ACCEPTED,
        )

        response = self.client.post(reverse('driver_portal'), {
            'action': 'start',
            'order_id': order.pk,
            'km_before': self.vehicle.current_km,
            'condition_notes': 'Ảnh kiểm tra tình trạng xe',
            'condition_images': [
                SimpleUploadedFile('truoc.png', b'\x89PNG\r\n\x1a\nfront', content_type='image/png'),
                SimpleUploadedFile('sau.png', b'\x89PNG\r\n\x1a\nrear', content_type='image/png'),
            ],
        })

        self.assertRedirects(response, reverse('driver_portal'))
        trip = VehicleTrip.objects.get(dispatch_order=order)
        self.assertEqual(trip.status, VehicleTrip.Status.IN_PROGRESS)
        self.assertEqual(VehicleConditionPhoto.objects.filter(trip=trip).count(), 2)

    def test_driver_can_review_pending_dispatch_but_must_wait_for_admin_approval(self):
        starts_at = timezone.now() + timedelta(days=2)
        order = DispatchOrder.objects.create(
            code='DD-DRIVER-PENDING-001',
            unit=self.unit,
            vehicle=self.vehicle,
            requester=self.user,
            purpose='Công tác chờ duyệt',
            starts_at=starts_at,
            ends_at=starts_at + timedelta(hours=3),
            status=DispatchOrder.Status.PENDING,
        )
        assignment = VehicleAssignment.objects.create(
            order=order,
            vehicle=self.vehicle,
            assigned_by=self.user,
        )
        driver_assignment = DriverAssignment.objects.create(
            assignment=assignment,
            driver=self.driver,
        )

        page = self.client.get(reverse('driver_portal'))

        self.assertContains(page, order.code)
        self.assertContains(page, 'Chờ quản lý duyệt')
        self.assertContains(page, '1 nhiệm vụ cần xem xét')
        self.assertContains(page, 'Bạn có thể xác nhận nhận nhiệm vụ sau khi đề nghị được duyệt.')
        self.assertContains(page, 'Xem chi tiết chuyến')
        self.assertContains(page, 'Phản hồi cho quản trị viên')
        self.assertContains(page, 'name="reason"')
        self.assertContains(page, 'Gửi phản hồi cho admin')
        self.assertNotContains(page, 'accept_assignment')

        premature_accept = self.client.post(reverse('driver_portal'), {
            'action': 'accept_assignment',
            'order_id': order.pk,
        })
        self.assertEqual(premature_accept.status_code, 404)
        driver_assignment.refresh_from_db()
        self.assertEqual(driver_assignment.status, DriverAssignment.Status.WAITING)

        order.status = DispatchOrder.Status.APPROVED
        order.save(update_fields=['status', 'updated_at'])
        approved_page = self.client.get(reverse('driver_portal'))
        self.assertContains(approved_page, 'Xác nhận nhận nhiệm vụ')
        self.assertNotContains(approved_page, 'Chờ quản lý duyệt')

    def test_driver_can_report_assigned_order_and_admin_can_reply(self):
        starts_at = timezone.now() + timedelta(days=2)
        order = DispatchOrder.objects.create(
            code='DD-DRIVER-REPORT-001',
            unit=self.unit,
            vehicle=self.vehicle,
            requester=self.user,
            purpose='Công tác cần báo cáo',
            starts_at=starts_at,
            ends_at=starts_at + timedelta(hours=3),
            status=DispatchOrder.Status.PENDING,
        )
        assignment = VehicleAssignment.objects.create(
            order=order,
            vehicle=self.vehicle,
            assigned_by=self.user,
        )
        driver_assignment = DriverAssignment.objects.create(
            assignment=assignment,
            driver=self.driver,
        )
        reason = 'Không thể nhận xe đúng giờ do đang ở nhiệm vụ khác.'

        report_response = self.client.post(reverse('driver_portal'), {
            'action': 'report_assignment',
            'order_id': order.pk,
            'reason': reason,
        })

        self.assertRedirects(report_response, reverse('driver_portal'))
        suggestion = DriverSuggestion.objects.get(driver=self.driver)
        self.assertEqual(suggestion.dispatch_order, order)
        self.assertEqual(suggestion.category, DriverSuggestion.Category.DISPATCH)
        self.assertEqual(suggestion.description, reason)
        self.assertEqual(suggestion.status, DriverSuggestion.Status.PENDING)
        driver_assignment.refresh_from_db()
        self.assertEqual(driver_assignment.status, DriverAssignment.Status.WAITING)
        self.assertEqual(order.status, DispatchOrder.Status.PENDING)
        self.assertTrue(DispatchHistory.objects.filter(
            order=order,
            action='Tài xế gửi báo cáo nhiệm vụ',
            detail__contains=reason,
        ).exists())
        self.assertContains(
            self.client.get(reverse('driver_portal')),
            'Báo cáo lý do đã gửi và đang chờ quản lý xem xét.',
        )

        duplicate = self.client.post(reverse('driver_portal'), {
            'action': 'report_assignment',
            'order_id': order.pk,
            'reason': reason,
        })
        self.assertRedirects(duplicate, reverse('driver_portal'))
        self.assertEqual(DriverSuggestion.objects.filter(
            driver=self.driver,
            dispatch_order=order,
            status=DriverSuggestion.Status.PENDING,
        ).count(), 1)

        administrator = get_user_model().objects.create_superuser(
            username='driver-report-admin',
            email='driver-report-admin@example.local',
            password='Test123!',
        )
        self.client.force_login(administrator)
        with override_settings(ROOT_URLCONF='vehicle_management.urls'):
            dispatch_page = self.client.get(reverse('dispatch_list'))
            self.assertContains(dispatch_page, order.code)
            self.assertContains(dispatch_page, 'Báo cáo nhiệm vụ')
            self.assertContains(dispatch_page, reason)
            reviewed = self.client.post(reverse('dispatch_list'), {
                'action': 'review_driver_suggestion',
                'suggestion_id': suggestion.pk,
                'decision': 'approve',
                'response': 'Đã tiếp nhận, quản lý sẽ liên hệ để điều chỉnh.',
            })
        self.assertEqual(reviewed.status_code, 302)
        suggestion.refresh_from_db()
        self.assertEqual(suggestion.status, DriverSuggestion.Status.RESOLVED)
        self.assertEqual(suggestion.dispatch_order, order)

        self.client.force_login(self.user)
        driver_page = self.client.get(reverse('driver_portal'))
        self.assertContains(driver_page, 'Đã tiếp nhận, quản lý sẽ liên hệ để điều chỉnh.')

    def test_driver_assignment_report_requires_reason_and_assignment_ownership(self):
        starts_at = timezone.now() + timedelta(days=2)
        own_order = DispatchOrder.objects.create(
            code='DD-DRIVER-REPORT-002',
            unit=self.unit,
            vehicle=self.vehicle,
            requester=self.user,
            purpose='Công tác cần báo cáo',
            starts_at=starts_at,
            ends_at=starts_at + timedelta(hours=3),
            status=DispatchOrder.Status.APPROVED,
        )
        own_assignment = VehicleAssignment.objects.create(
            order=own_order,
            vehicle=self.vehicle,
            assigned_by=self.user,
        )
        DriverAssignment.objects.create(assignment=own_assignment, driver=self.driver)

        invalid = self.client.post(reverse('driver_portal'), {
            'action': 'report_assignment',
            'order_id': own_order.pk,
            'reason': '   ',
        })
        self.assertEqual(invalid.status_code, 400)
        self.assertContains(invalid, 'Hãy nhập lý do cần quản lý xem xét.', status_code=400)
        self.assertFalse(DriverSuggestion.objects.filter(dispatch_order=own_order).exists())

        other_order = DispatchOrder.objects.create(
            code='DD-DRIVER-REPORT-003',
            unit=self.unit,
            vehicle=self.vehicle,
            requester=self.user,
            purpose='Nhiệm vụ của tài xế khác',
            starts_at=starts_at,
            ends_at=starts_at + timedelta(hours=3),
            status=DispatchOrder.Status.APPROVED,
        )
        other_assignment = VehicleAssignment.objects.create(
            order=other_order,
            vehicle=self.vehicle,
            assigned_by=self.user,
        )
        DriverAssignment.objects.create(
            assignment=other_assignment,
            driver=Driver.objects.create(
                code='LD-D002',
                full_name='Lái xe khác',
                unit=self.unit,
            ),
        )
        unauthorized = self.client.post(reverse('driver_portal'), {
            'action': 'report_assignment',
            'order_id': other_order.pk,
            'reason': 'Không được báo cáo chuyến được giao cho tài xế khác.',
        })
        self.assertEqual(unauthorized.status_code, 404)
        self.assertFalse(DriverSuggestion.objects.filter(dispatch_order=other_order).exists())

    def test_driver_can_share_latest_gps_and_stop_clears_the_position(self):
        session_id = str(uuid.uuid4())
        payload = {
            'action': 'update',
            'session_id': session_id,
            'trip_id': self.trip.pk,
            'latitude': 12.245678,
            'longitude': 109.193456,
            'accuracy_m': 8.5,
        }

        response = self.client.post(
            reverse('driver_gps_update'),
            data=json.dumps(payload),
            content_type='application/json',
        )

        self.assertEqual(response.status_code, 200)
        position = DriverGpsPosition.objects.get(driver=self.driver)
        self.assertTrue(position.is_sharing)
        self.assertEqual(position.trip, self.trip)
        self.assertEqual(position.vehicle, self.vehicle)
        self.assertEqual(str(position.latitude), '12.245678')
        self.assertEqual(str(position.longitude), '109.193456')
        self.assertIsNotNone(position.recorded_at)

        stopped = self.client.post(
            reverse('driver_gps_update'),
            data=json.dumps({'action': 'stop', 'session_id': session_id}),
            content_type='application/json',
        )
        self.assertEqual(stopped.status_code, 200)
        position.refresh_from_db()
        self.assertFalse(position.is_sharing)
        self.assertIsNone(position.latitude)
        self.assertIsNone(position.longitude)
        self.assertIsNone(position.trip)
        self.assertIsNone(position.vehicle)

        late_update = self.client.post(
            reverse('driver_gps_update'),
            data=json.dumps(payload),
            content_type='application/json',
        )
        self.assertEqual(late_update.status_code, 409)

    def test_driver_gps_rejects_invalid_coordinates_and_unassigned_trips(self):
        session_id = str(uuid.uuid4())
        invalid_coordinates = self.client.post(
            reverse('driver_gps_update'),
            data=json.dumps({
                'action': 'update',
                'session_id': session_id,
                'trip_id': self.trip.pk,
                'latitude': 91,
                'longitude': 109,
                'accuracy_m': 5,
            }),
            content_type='application/json',
        )
        self.assertEqual(invalid_coordinates.status_code, 400)
        self.assertFalse(DriverGpsPosition.objects.filter(driver=self.driver).exists())

        unassigned_trip = VehicleTrip.objects.create(
            code='CV-D-GPS-OTHER',
            vehicle=self.vehicle,
            unit=self.unit,
            purpose='Chuyến chưa phân công',
            starts_at=timezone.now(),
            ends_at=timezone.now() + timedelta(hours=1),
            status=VehicleTrip.Status.IN_PROGRESS,
        )
        forbidden_trip = self.client.post(
            reverse('driver_gps_update'),
            data=json.dumps({
                'action': 'update',
                'session_id': session_id,
                'trip_id': unassigned_trip.pk,
                'latitude': 12,
                'longitude': 109,
                'accuracy_m': 5,
            }),
            content_type='application/json',
        )
        self.assertEqual(forbidden_trip.status_code, 403)
        self.assertFalse(DriverGpsPosition.objects.filter(driver=self.driver).exists())

    def test_driver_gps_rejects_a_second_sharing_session(self):
        active_session = uuid.uuid4()
        DriverGpsPosition.objects.create(
            driver=self.driver,
            vehicle=self.vehicle,
            trip=self.trip,
            latitude='12.000000',
            longitude='109.000000',
            session_id=active_session,
            is_sharing=True,
            recorded_at=timezone.now(),
        )

        response = self.client.post(
            reverse('driver_gps_update'),
            data=json.dumps({
                'action': 'update',
                'session_id': str(uuid.uuid4()),
                'trip_id': self.trip.pk,
                'latitude': 12.1,
                'longitude': 109.1,
                'accuracy_m': 5,
            }),
            content_type='application/json',
        )

        self.assertEqual(response.status_code, 409)
        position = DriverGpsPosition.objects.get(driver=self.driver)
        self.assertEqual(position.session_id, active_session)
        self.assertEqual(str(position.latitude), '12.000000')

    def test_driver_can_start_a_new_session_after_old_position_expires(self):
        DriverGpsPosition.objects.create(
            driver=self.driver,
            vehicle=self.vehicle,
            trip=self.trip,
            latitude='12.000000',
            longitude='109.000000',
            session_id=uuid.uuid4(),
            is_sharing=True,
            recorded_at=timezone.now() - timedelta(minutes=6),
        )

        response = self.client.post(
            reverse('driver_gps_update'),
            data=json.dumps({
                'action': 'update',
                'session_id': str(uuid.uuid4()),
                'trip_id': self.trip.pk,
                'latitude': 12.1,
                'longitude': 109.1,
                'accuracy_m': 5,
            }),
            content_type='application/json',
        )

        self.assertEqual(response.status_code, 200)
        position = DriverGpsPosition.objects.get(driver=self.driver)
        self.assertTrue(position.is_sharing)
        self.assertEqual(str(position.latitude), '12.100000')

    def test_driver_can_accept_or_decline_only_their_pending_assignments(self):
        now = timezone.now()
        orders = []
        for index in (1, 2):
            order = DispatchOrder.objects.create(
                code=f'DD-DRIVER-{index:03d}',
                unit=self.unit,
                vehicle=self.vehicle,
                requester=self.user,
                purpose='Công tác',
                starts_at=now + timedelta(hours=index),
                ends_at=now + timedelta(hours=index + 1),
                status=DispatchOrder.Status.APPROVED,
            )
            assignment = VehicleAssignment.objects.create(
                order=order,
                vehicle=self.vehicle,
                assigned_by=self.user,
            )
            DriverAssignment.objects.create(assignment=assignment, driver=self.driver)
            orders.append(order)

        page = self.client.get(reverse('driver_portal'))
        self.assertContains(page, 'Chờ tài xế xác nhận')

        accepted = self.client.post(reverse('driver_portal'), {
            'action': 'accept_assignment',
            'order_id': orders[0].pk,
        })
        self.assertRedirects(accepted, reverse('driver_portal'))
        accepted_assignment = DriverAssignment.objects.get(
            assignment__order=orders[0],
            driver=self.driver,
        )
        self.assertEqual(accepted_assignment.status, DriverAssignment.Status.ACCEPTED)
        self.assertIsNotNone(accepted_assignment.responded_at)
        self.assertTrue(DispatchHistory.objects.filter(
            order=orders[0],
            action='Tài xế xác nhận nhận nhiệm vụ',
            performed_by=self.user,
        ).exists())

        missing_reason = self.client.post(reverse('driver_portal'), {
            'action': 'decline_assignment',
            'order_id': orders[1].pk,
        })
        self.assertRedirects(missing_reason, reverse('driver_portal'))
        declined_assignment = DriverAssignment.objects.get(
            assignment__order=orders[1],
            driver=self.driver,
        )
        self.assertEqual(declined_assignment.status, DriverAssignment.Status.WAITING)

        declined = self.client.post(reverse('driver_portal'), {
            'action': 'decline_assignment',
            'order_id': orders[1].pk,
            'decline_reason': 'Đang được phân công nhiệm vụ khác.',
        })
        self.assertRedirects(declined, reverse('driver_portal'))
        declined_assignment.refresh_from_db()
        self.assertEqual(declined_assignment.status, DriverAssignment.Status.DECLINED)
        self.assertEqual(declined_assignment.response_note, 'Đang được phân công nhiệm vụ khác.')
        self.assertTrue(DispatchHistory.objects.filter(
            order=orders[1],
            action='Tài xế từ chối nhiệm vụ',
            performed_by=self.user,
            detail__contains='Đang được phân công nhiệm vụ khác.',
        ).exists())

    def test_driver_can_record_fuel_for_assigned_active_trip(self):
        response = self.client.post(reverse('driver_portal'), {
            'action': 'report_fuel',
            'trip_id': self.trip.pk,
            'issued_at': timezone.localdate().isoformat(),
            'km': '1510',
            'liters': '12.50',
            'unit_price': '25000',
            'document_number': 'HD-DRIVER-01',
        })

        self.assertRedirects(response, reverse('driver_portal'))
        allocation = FuelAllocation.objects.get(trip=self.trip)
        self.assertEqual(allocation.km, 1510)
        self.assertEqual(allocation.created_by, self.user)
        self.assertTrue(TripLog.objects.filter(
            trip=self.trip,
            action='Ghi nhận tiếp nhiên liệu',
        ).exists())

    def test_driver_can_report_issue_and_unassigned_trip_is_not_accessible(self):
        storage_directory = tempfile.TemporaryDirectory()
        evidence_field = RepairRequest._meta.get_field('evidence')
        original_storage = evidence_field.storage
        evidence_field.storage = FileSystemStorage(location=storage_directory.name)
        try:
            response = self.client.post(reverse('driver_portal'), {
                'action': 'report_issue',
                'trip_id': self.trip.pk,
                'description': 'Phát hiện tiếng ồn bất thường ở bánh trước.',
                'evidence': SimpleUploadedFile(
                    'tieng-on.png',
                    b'\x89PNG\r\n\x1a\nsample-image-data',
                    content_type='image/png',
                ),
            })

            self.assertRedirects(response, reverse('driver_portal'))
            repair = RepairRequest.objects.get(
                vehicle=self.vehicle,
                requested_by=self.user,
            )
            self.assertTrue(repair.evidence.name.endswith('tieng-on.png'))
            with repair.evidence.open('rb') as saved_evidence:
                self.assertEqual(saved_evidence.read(), b'\x89PNG\r\n\x1a\nsample-image-data')
        finally:
            evidence_field.storage = original_storage
            storage_directory.cleanup()

        self.assertTrue(UsageAlert.objects.filter(
            trip=self.trip,
            is_resolved=False,
            severity='WARNING',
        ).exists())

        other_trip = VehicleTrip.objects.create(
            code='CV-D-OTHER',
            vehicle=self.vehicle,
            unit=self.unit,
            purpose='Chuyến không được phân công',
            starts_at=timezone.now(),
            ends_at=timezone.now() + timedelta(hours=1),
            status=VehicleTrip.Status.IN_PROGRESS,
        )
        forbidden = self.client.post(reverse('driver_portal'), {
            'action': 'report_issue',
            'trip_id': other_trip.pk,
            'description': 'Không được phép báo cáo cho chuyến khác.',
        })

        self.assertEqual(forbidden.status_code, 404)
        self.assertFalse(RepairRequest.objects.filter(
            vehicle=self.vehicle,
            description='Không được phép báo cáo cho chuyến khác.',
        ).exists())

    def test_driver_issue_report_rejects_non_image_evidence(self):
        response = self.client.post(reverse('driver_portal'), {
            'action': 'report_issue',
            'trip_id': self.trip.pk,
            'description': 'Phát hiện hư hỏng.',
            'evidence': SimpleUploadedFile(
                'not-an-image.jpg',
                b'not actually a jpeg',
                content_type='image/jpeg',
            ),
        })

        self.assertEqual(response.status_code, 400)
        self.assertContains(response, 'không phải ảnh JPG', status_code=400)
        self.assertFalse(RepairRequest.objects.filter(vehicle=self.vehicle).exists())

    def test_unlinked_account_cannot_open_driver_portal(self):
        self.driver.user = None
        self.driver.save(update_fields=['user'])

        response = self.client.get(reverse('driver_portal'))

        self.assertEqual(response.status_code, 403)
        self.assertContains(response, 'Tài khoản chưa được liên kết', status_code=403)

    def test_driver_can_log_out_without_admin_access(self):
        response = self.client.post(reverse('driver_logout'))

        self.assertRedirects(response, reverse('driver_login'), fetch_redirect_response=False)
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_driver_can_submit_suggestion_visible_in_driver_and_dispatch_pages(self):
        response = self.client.post(reverse('driver_portal'), {
            'action': 'submit_suggestion',
            'category': DriverSuggestion.Category.DISPATCH,
            'title': 'Điều chỉnh giờ nhận xe',
            'description': 'Đề nghị bố trí nhận xe sớm hơn 15 phút để kiểm tra phương tiện.',
        })

        self.assertRedirects(response, reverse('driver_portal'))
        suggestion = DriverSuggestion.objects.get(driver=self.driver)
        self.assertEqual(suggestion.status, DriverSuggestion.Status.PENDING)
        self.assertContains(self.client.get(reverse('driver_portal')), 'Điều chỉnh giờ nhận xe')

        administrator = get_user_model().objects.create_superuser(
            username='driver-suggestion-admin',
            email='driver-suggestion-admin@example.local',
            password='Test123!',
        )
        self.client.force_login(administrator)
        with override_settings(ROOT_URLCONF='vehicle_management.urls'):
            dispatch_response = self.client.get(reverse('dispatch_list'))
        self.assertEqual(dispatch_response.status_code, 200)
        self.assertContains(dispatch_response, 'Đề xuất từ lái xe')
        self.assertContains(dispatch_response, 'Điều chỉnh giờ nhận xe')

    def test_invalid_suggestion_is_not_created(self):
        response = self.client.post(reverse('driver_portal'), {
            'action': 'submit_suggestion',
            'category': DriverSuggestion.Category.OTHER,
            'title': '   ',
            'description': '   ',
        })

        self.assertEqual(response.status_code, 400)
        self.assertEqual(DriverSuggestion.objects.count(), 0)
