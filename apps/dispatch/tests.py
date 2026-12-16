from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import Unit, UserProfile
from apps.finance.models import FuelAllocation
from apps.maintenance.models import InspectionRecord, MaintenancePlan, TechnicalAssessment
from apps.operations.models import (
    DriverSuggestion,
    TripLog,
    UsageAlert,
    VehicleMileage,
    VehicleTrip,
)
from apps.vehicles.models import Vehicle

from .models import (
    DispatchApproval,
    DispatchHistory,
    DispatchOrder,
    Driver,
    DriverAssignment,
    InterUnitSupportRequest,
    VehicleAssignment,
)


class DispatchWorkflowTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.admin = user_model.objects.create_superuser(
            username='dispatch-admin',
            email='dispatch-admin@example.local',
            password='Test123!',
        )
        self.requester = user_model.objects.create_user(
            username='dispatch-requester',
            password='Test123!',
        )
        self.unit = Unit.objects.create(code='DV-T01', name='Đơn vị thử nghiệm')
        self.other_unit = Unit.objects.create(code='DV-T02', name='Đơn vị khác')
        UserProfile.objects.create(user=self.requester, unit=self.unit, full_name='Người đề nghị')
        self.vehicle = Vehicle.objects.create(
            code='PT-000001',
            plate_number='BCA-001',
            vehicle_type='Xe ô tô con',
            brand='Toyota',
            unit=self.unit,
            status=Vehicle.Status.READY,
            current_km=1200,
        )
        self.other_vehicle = Vehicle.objects.create(
            code='PT-000002',
            plate_number='BCA-002',
            vehicle_type='Xe ô tô con',
            unit=self.unit,
            status=Vehicle.Status.READY,
        )
        self.driver = Driver.objects.create(
            code='LX-0001',
            full_name='Lái xe thử nghiệm',
            unit=self.unit,
            license_code='GPLX-001',
            license_expiry=timezone.localdate() + timedelta(days=365),
        )
        self.other_driver = Driver.objects.create(
            code='LX-0002',
            full_name='Lái xe thứ hai',
            unit=self.unit,
            license_code='GPLX-002',
            license_expiry=timezone.localdate() + timedelta(days=365),
        )

    def create_order(self, *, status=DispatchOrder.Status.PENDING, vehicle=None, starts_at=None, ends_at=None, requester=None):
        starts_at = starts_at or timezone.now() + timedelta(hours=1)
        ends_at = ends_at or starts_at + timedelta(hours=2)
        requester = requester or self.requester
        order = DispatchOrder.objects.create(
            code=f'LD-TEST-{DispatchOrder.objects.count() + 1:04d}',
            unit=self.unit,
            vehicle=vehicle or self.vehicle,
            requester=requester,
            purpose='Công tác nghiệp vụ',
            starts_at=starts_at,
            ends_at=ends_at,
            status=status,
        )
        if vehicle or self.vehicle:
            assigned_vehicle = vehicle or self.vehicle
            assignment = VehicleAssignment.objects.create(
                order=order,
                vehicle=assigned_vehicle,
                assigned_by=requester,
            )
            DriverAssignment.objects.create(assignment=assignment, driver=self.driver)
        return order

    def create_payload(self, *, code='LD-2026-0001', vehicle=None, driver=None, starts_at=None, ends_at=None, unit=None):
        starts_at = starts_at or timezone.now() + timedelta(hours=1)
        ends_at = ends_at or starts_at + timedelta(hours=2)
        return {
            'code': code,
            'unit': (unit or self.unit).pk,
            'purpose': 'Công tác nghiệp vụ',
            'starts_at': timezone.localtime(starts_at).strftime('%Y-%m-%dT%H:%M'),
            'ends_at': timezone.localtime(ends_at).strftime('%Y-%m-%dT%H:%M'),
            'reason': 'Theo kế hoạch công tác',
            'vehicle': vehicle.pk if vehicle else '',
            'drivers': [str((driver or self.driver).pk)] if driver else [],
        }

    def test_list_requires_login_and_renders_for_authenticated_user(self):
        url = reverse('dispatch_list')
        self.assertEqual(self.client.get(url).status_code, 302)
        self.create_order()

        self.client.force_login(self.admin)
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Quản lý phân bổ, điều phối')
        self.assertContains(response, 'Lái xe thử nghiệm · Chờ tài xế xác nhận')
        self.assertContains(response, 'Giao nhiệm vụ tài xế')

    def test_create_and_detail_pages_expose_vehicle_and_driver_assignment(self):
        self.client.force_login(self.admin)
        create_page = self.client.get(reverse('dispatch_create'))
        self.assertContains(create_page, 'Phân công phương tiện và chỉ định tài xế')
        self.assertContains(create_page, 'name="vehicle"')
        self.assertContains(create_page, 'type="checkbox" name="drivers"')

        order = self.create_order()
        detail_page = self.client.get(reverse('dispatch_detail', args=[order.pk]))
        self.assertContains(detail_page, 'Phân công phương tiện và chỉ định tài xế')
        assignment_page = self.client.get(
            reverse('dispatch_detail', args=[order.pk]),
            {'tab': 'assignment'},
        )
        self.assertContains(assignment_page, 'Lưu phân công phương tiện và tài xế')
        self.assertContains(assignment_page, 'type="checkbox" name="drivers"')

    def test_active_driver_without_license_expiry_is_selectable_but_explains_blocker(self):
        incomplete_driver = Driver.objects.create(
            code='LX-0003',
            full_name='Lái xe chưa đủ hồ sơ',
            unit=self.unit,
            license_code='GPLX-003',
            license_expiry=None,
        )
        self.client.force_login(self.admin)

        page = self.client.get(reverse('dispatch_create'))
        self.assertContains(page, f'name="drivers" value="{incomplete_driver.pk}"')
        self.assertContains(page, 'thiếu hạn GPLX')
        self.assertContains(page, 'vẫn hiển thị để bạn nhận biết')
        self.assertContains(page, '/admin/dispatch/driver/')

        response = self.client.post(
            reverse('dispatch_create'),
            self.create_payload(driver=incomplete_driver),
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'chưa có hạn GPLX')
        self.assertFalse(DispatchOrder.objects.filter(code='LD-2026-0001').exists())

    def test_driver_license_expiry_error_shows_expiry_and_dispatch_end_dates(self):
        starts_at = timezone.localtime(timezone.now()) + timedelta(days=2)
        ends_at = starts_at + timedelta(days=3)
        self.driver.license_expiry = (starts_at + timedelta(days=1)).date()
        self.driver.save(update_fields=['license_expiry'])
        self.client.force_login(self.requester)

        page = self.client.get(reverse('dispatch_create'))
        self.assertContains(
            page,
            f'GPLX hết hạn ngày {self.driver.license_expiry:%d/%m/%Y}',
        )

        response = self.client.post(
            reverse('dispatch_create'),
            self.create_payload(
                code='LD-2026-0018',
                vehicle=self.vehicle,
                driver=self.driver,
                starts_at=starts_at,
                ends_at=ends_at,
            ),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            f'GPLX của {self.driver.full_name} hết hạn ngày '
            f'{self.driver.license_expiry:%d/%m/%Y}, trước ngày kết thúc nhiệm vụ '
            f'{ends_at:%d/%m/%Y}.',
        )
        self.assertContains(response, 'Hãy cập nhật hạn GPLX hoặc điều chỉnh thời gian kết thúc nhiệm vụ.')
        self.assertFalse(DispatchOrder.objects.filter(code='LD-2026-0018').exists())

    def test_completed_order_offers_new_task_without_reopening_assignment(self):
        order = DispatchOrder.objects.create(
            code='LD-2026-0020',
            unit=self.unit,
            requester=self.requester,
            purpose='Nhiệm vụ đã hoàn thành',
            starts_at=timezone.now() - timedelta(hours=2),
            ends_at=timezone.now() - timedelta(hours=1),
            status=DispatchOrder.Status.COMPLETED,
        )
        self.client.force_login(self.admin)

        response = self.client.get(reverse('dispatch_detail', args=[order.pk]))

        self.assertContains(response, 'Tạo nhiệm vụ mới cho tài xế')
        self.assertNotContains(response, 'value="assign"')

    def test_dispatch_manager_reviews_driver_suggestions_on_dispatch_page(self):
        approval_suggestion = DriverSuggestion.objects.create(
            driver=self.driver,
            category=DriverSuggestion.Category.DISPATCH,
            title='Điều chỉnh giờ xe',
            description='Đề nghị đến sớm hơn để nhận xe.',
        )
        rejection_suggestion = DriverSuggestion.objects.create(
            driver=self.other_driver,
            category=DriverSuggestion.Category.VEHICLE,
            title='Đề nghị xe mới',
            description='Đề nghị đổi sang loại xe khác.',
        )
        DriverSuggestion.objects.create(
            driver=self.driver,
            title='Đã xử lý trước đó',
            description='Không còn chờ xử lý.',
            status=DriverSuggestion.Status.RESOLVED,
        )

        self.client.force_login(self.admin)
        response = self.client.get(reverse('dispatch_list'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Đề xuất từ lái xe')
        self.assertContains(response, 'Điều chỉnh giờ xe')
        self.assertContains(response, 'Đề nghị xe mới')
        self.assertNotContains(response, 'Đã xử lý trước đó')

        response = self.client.post(reverse('dispatch_list'), {
            'action': 'review_driver_suggestion',
            'suggestion_id': approval_suggestion.pk,
            'decision': 'approve',
            'response': '',
        })
        self.assertRedirects(
            response,
            f'{reverse("dispatch_list")}#driver-suggestions',
            fetch_redirect_response=False,
        )
        approval_suggestion.refresh_from_db()
        self.assertEqual(approval_suggestion.status, DriverSuggestion.Status.RESOLVED)
        self.assertEqual(approval_suggestion.reviewed_by, self.admin)
        self.assertIsNotNone(approval_suggestion.reviewed_at)
        self.assertEqual(approval_suggestion.admin_response, 'Đề xuất đã được duyệt.')

        invalid_decline = self.client.post(reverse('dispatch_list'), {
            'action': 'review_driver_suggestion',
            'suggestion_id': rejection_suggestion.pk,
            'decision': 'decline',
            'response': '',
        })
        self.assertEqual(invalid_decline.status_code, 400)
        self.assertContains(
            invalid_decline,
            'Cần nêu lý do khi không duyệt đề xuất.',
            status_code=400,
        )
        rejection_suggestion.refresh_from_db()
        self.assertEqual(rejection_suggestion.status, DriverSuggestion.Status.PENDING)

        declined = self.client.post(reverse('dispatch_list'), {
            'action': 'review_driver_suggestion',
            'suggestion_id': rejection_suggestion.pk,
            'decision': 'decline',
            'response': 'Chưa thể bố trí xe mới trong đợt này.',
        })
        self.assertRedirects(
            declined,
            f'{reverse("dispatch_list")}#driver-suggestions',
            fetch_redirect_response=False,
        )
        rejection_suggestion.refresh_from_db()
        self.assertEqual(rejection_suggestion.status, DriverSuggestion.Status.DECLINED)
        self.assertEqual(rejection_suggestion.reviewed_by, self.admin)
        self.assertEqual(
            rejection_suggestion.admin_response,
            'Chưa thể bố trí xe mới trong đợt này.',
        )

    def test_non_dispatch_manager_cannot_review_driver_suggestions(self):
        suggestion = DriverSuggestion.objects.create(
            driver=self.driver,
            title='Đề xuất riêng',
            description='Nội dung gửi quản lý.',
        )
        self.client.force_login(self.requester)

        page = self.client.get(reverse('dispatch_list'))
        self.assertNotContains(page, 'Đề xuất từ lái xe')
        response = self.client.post(reverse('dispatch_list'), {
            'action': 'review_driver_suggestion',
            'suggestion_id': suggestion.pk,
            'decision': 'approve',
            'response': '',
        })

        self.assertEqual(response.status_code, 403)
        suggestion.refresh_from_db()
        self.assertEqual(suggestion.status, DriverSuggestion.Status.PENDING)

    def test_requester_creates_order_and_assignment(self):
        self.client.force_login(self.requester)

        response = self.client.post(
            reverse('dispatch_create'),
            self.create_payload(code='LD-2026-0010', vehicle=self.vehicle, driver=self.driver),
        )

        self.assertEqual(response.status_code, 302)
        order = DispatchOrder.objects.get(code='LD-2026-0010')
        self.assertEqual(order.status, DispatchOrder.Status.PENDING)
        self.assertEqual(order.requester, self.requester)
        self.assertEqual(order.vehicle, self.vehicle)
        self.assertEqual(list(order.assignment.drivers.values_list('driver_id', flat=True)), [self.driver.pk])
        self.assertTrue(order.history.filter(action='Tạo và trình đề nghị').exists())

    def test_create_rejects_overlapping_vehicle_schedule(self):
        starts_at = timezone.now() + timedelta(hours=1)
        existing = self.create_order(
            status=DispatchOrder.Status.APPROVED,
            starts_at=starts_at,
            ends_at=starts_at + timedelta(hours=4),
        )
        self.client.force_login(self.admin)

        response = self.client.post(
            reverse('dispatch_create'),
            self.create_payload(
                code='LD-2026-0011',
                starts_at=starts_at + timedelta(hours=1),
                ends_at=starts_at + timedelta(hours=2),
                vehicle=self.vehicle,
                driver=self.other_driver,
            ),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'lịch điều động trùng thời gian')
        self.assertFalse(DispatchOrder.objects.filter(code='LD-2026-0011').exists())
        self.assertEqual(existing.vehicle, self.vehicle)

    def test_create_rejects_driver_schedule_conflict(self):
        starts_at = timezone.now() + timedelta(hours=1)
        self.create_order(
            status=DispatchOrder.Status.APPROVED,
            vehicle=self.vehicle,
            starts_at=starts_at,
            ends_at=starts_at + timedelta(hours=3),
        )
        self.client.force_login(self.admin)

        response = self.client.post(
            reverse('dispatch_create'),
            self.create_payload(
                code='LD-2026-0012',
                vehicle=self.other_vehicle,
                driver=self.driver,
                starts_at=starts_at + timedelta(hours=1),
                ends_at=starts_at + timedelta(hours=2),
            ),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'lái xe')
        self.assertFalse(DispatchOrder.objects.filter(code='LD-2026-0012').exists())

    def test_create_rejects_vehicle_with_failed_technical_assessment(self):
        TechnicalAssessment.objects.create(
            vehicle=self.vehicle,
            condition='Không đạt',
            is_ready=False,
        )
        self.client.force_login(self.requester)

        response = self.client.post(
            reverse('dispatch_create'),
            self.create_payload(code='LD-2026-0013', vehicle=self.vehicle, driver=self.driver),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'chưa đủ điều kiện')
        self.assertFalse(DispatchOrder.objects.filter(code='LD-2026-0013').exists())

    def test_create_rejects_vehicle_with_overdue_maintenance_plan(self):
        MaintenancePlan.objects.create(
            vehicle=self.vehicle,
            planned_at=timezone.localdate() - timedelta(days=1),
            content='Bảo dưỡng quá hạn',
        )
        self.client.force_login(self.requester)

        response = self.client.post(
            reverse('dispatch_create'),
            self.create_payload(code='LD-2026-0016', vehicle=self.vehicle, driver=self.driver),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'lịch bảo dưỡng quá hạn')
        self.assertFalse(DispatchOrder.objects.filter(code='LD-2026-0016').exists())

    def test_create_rejects_vehicle_with_inspection_expiring_before_dispatch_end(self):
        starts_at = timezone.now() + timedelta(days=2)
        ends_at = starts_at + timedelta(days=2)
        InspectionRecord.objects.create(
            vehicle=self.vehicle,
            inspected_at=timezone.localdate(),
            expiry_date=(starts_at + timedelta(days=1)).date(),
            result='Đạt',
        )
        self.client.force_login(self.requester)

        response = self.client.post(
            reverse('dispatch_create'),
            self.create_payload(
                code='LD-2026-0014',
                vehicle=self.vehicle,
                driver=self.driver,
                starts_at=starts_at,
                ends_at=ends_at,
            ),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Đăng kiểm')
        self.assertFalse(DispatchOrder.objects.filter(code='LD-2026-0014').exists())

    def test_create_rejects_vehicle_with_failed_inspection_result(self):
        InspectionRecord.objects.create(
            vehicle=self.vehicle,
            inspected_at=timezone.localdate(),
            expiry_date=timezone.localdate() + timedelta(days=180),
            result='Không đạt',
        )
        self.client.force_login(self.requester)

        response = self.client.post(
            reverse('dispatch_create'),
            self.create_payload(code='LD-2026-0017', vehicle=self.vehicle, driver=self.driver),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Kết quả đăng kiểm gần nhất không đạt')
        self.assertFalse(DispatchOrder.objects.filter(code='LD-2026-0017').exists())

    def test_regular_user_cannot_create_for_another_unit_or_view_its_orders(self):
        other_order = DispatchOrder.objects.create(
            code='LD-2026-0099',
            unit=self.other_unit,
            requester=self.admin,
            purpose='Nhiệm vụ khác',
            starts_at=timezone.now() + timedelta(hours=1),
            ends_at=timezone.now() + timedelta(hours=2),
        )
        self.client.force_login(self.requester)

        response = self.client.post(
            reverse('dispatch_create'),
            self.create_payload(code='LD-2026-0015', unit=self.other_unit),
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(DispatchOrder.objects.filter(code='LD-2026-0015').exists())
        self.assertEqual(
            self.client.get(reverse('dispatch_detail', args=[other_order.pk])).status_code,
            404,
        )

    def test_requester_and_dispatch_manager_can_approve_own_orders_only(self):
        # Requester KHÔNG được tự duyệt đề nghị của chính mình (D-06).
        own_order = self.create_order(
            requester=self.requester,
            starts_at=timezone.now() + timedelta(days=1),
        )
        self.client.force_login(self.requester)
        response = self.client.post(reverse('dispatch_detail', args=[own_order.pk]), {
            'action': 'approve',
            'result': DispatchApproval.Result.APPROVED,
            'reason': 'OK',
        })
        self.assertEqual(response.status_code, 403)
        own_order.refresh_from_db()
        self.assertEqual(own_order.status, DispatchOrder.Status.PENDING)
        self.assertFalse(own_order.approvals.exists())

        # Dispatch manager KHÔNG được duyệt đơn do chính mình đề nghị (D-06).
        manager = get_user_model().objects.create_user(username='dm-own', password='Test123!')
        manager.user_permissions.add(Permission.objects.get(
            content_type__app_label='dispatch',
            codename='change_dispatchorder',
        ))
        UserProfile.objects.create(user=manager, unit=self.unit, full_name='Quản lý điều phối')
        manager_own_order = self.create_order(
            requester=manager,
            vehicle=self.other_vehicle,
            starts_at=timezone.now() + timedelta(days=2),
        )
        self.client.force_login(manager)
        response = self.client.post(reverse('dispatch_detail', args=[manager_own_order.pk]), {
            'action': 'approve',
            'result': DispatchApproval.Result.APPROVED,
            'reason': 'OK',
        })
        self.assertEqual(response.status_code, 403)
        manager_own_order.refresh_from_db()
        self.assertEqual(manager_own_order.status, DispatchOrder.Status.PENDING)

        # Dispatch manager CO thể duyệt đơn do NGƯỜI KHÁC đề nghị (D-06).
        other_order = self.create_order(
            requester=self.admin,
            vehicle=self.vehicle,
            starts_at=timezone.now() + timedelta(days=3),
        )
        response = self.client.post(reverse('dispatch_detail', args=[other_order.pk]), {
            'action': 'approve',
            'result': DispatchApproval.Result.APPROVED,
            'reason': 'Đủ điều kiện.',
        })
        self.assertEqual(response.status_code, 302)
        other_order.refresh_from_db()
        self.assertEqual(other_order.status, DispatchOrder.Status.APPROVED)
        self.assertEqual(other_order.approvals.get().approver, manager)

    def test_approval_revision_resubmission_and_history(self):
        order = self.create_order()
        self.client.force_login(self.admin)

        response = self.client.post(reverse('dispatch_detail', args=[order.pk]), {
            'action': 'approve',
            'result': DispatchApproval.Result.REVISION,
            'reason': 'Bổ sung kế hoạch công tác',
        })
        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        self.assertEqual(order.status, DispatchOrder.Status.REVISION)
        self.assertEqual(order.approvals.count(), 1)

        self.client.force_login(self.requester)
        payload = self.create_payload(
            code='LD-2026-0030',
            vehicle=self.vehicle,
            driver=self.driver,
            starts_at=order.starts_at + timedelta(minutes=10),
            ends_at=order.ends_at + timedelta(minutes=10),
        )
        response = self.client.post(reverse('dispatch_edit', args=[order.pk]), payload)
        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        self.assertEqual(order.status, DispatchOrder.Status.PENDING)
        self.assertTrue(order.history.filter(action='Cập nhật và trình lại đề nghị').exists())

    def test_full_approval_start_finish_and_handover_lifecycle(self):
        now = timezone.now()
        order = self.create_order(
            starts_at=now - timedelta(minutes=1),
            ends_at=now + timedelta(hours=1),
        )
        self.client.force_login(self.admin)
        approved = self.client.post(reverse('dispatch_detail', args=[order.pk]), {
            'action': 'approve',
            'result': DispatchApproval.Result.APPROVED,
            'reason': 'Đủ điều kiện',
        })
        self.assertEqual(approved.status_code, 302)
        order.refresh_from_db()
        self.assertEqual(order.status, DispatchOrder.Status.APPROVED)

        self.client.force_login(self.requester)
        DriverAssignment.objects.filter(assignment__order=order).update(
            status=DriverAssignment.Status.ACCEPTED,
        )
        started = self.client.post(reverse('dispatch_detail', args=[order.pk]), {'action': 'start'})
        self.assertEqual(started.status_code, 302)
        order.refresh_from_db()
        self.vehicle.refresh_from_db()
        trip = VehicleTrip.objects.get(dispatch_order=order)
        self.assertEqual(order.status, DispatchOrder.Status.IN_USE)
        self.assertEqual(trip.driver, self.driver)
        self.assertEqual(trip.km_before, 1200)
        self.assertEqual(self.vehicle.status, Vehicle.Status.IN_USE)
        self.assertTrue(VehicleMileage.objects.filter(trip=trip, is_start=True, km_value=1200).exists())
        overdue_alert = UsageAlert.objects.create(
            trip=trip,
            vehicle=self.vehicle,
            title=f'Chuyến đi {trip.code} đã quá hạn',
            severity='WARNING',
        )

        finished = self.client.post(reverse('dispatch_detail', args=[order.pk]), {
            'action': 'finish',
            'km_after': 1250,
            'return_condition': 'Xe bàn giao nguyên trạng.',
            'return_status': VehicleTrip.ReturnStatus.MAINTENANCE,
        })
        self.assertEqual(finished.status_code, 302)
        order.refresh_from_db()
        trip.refresh_from_db()
        self.vehicle.refresh_from_db()
        self.assertEqual(order.status, DispatchOrder.Status.REVIEW)
        self.assertEqual(trip.status, VehicleTrip.Status.COMPLETED)
        self.assertEqual(trip.distance_km, 50)
        self.assertEqual(self.vehicle.current_km, 1250)
        self.assertEqual(self.vehicle.status, Vehicle.Status.IN_USE)
        self.assertTrue(VehicleMileage.objects.filter(trip=trip, is_start=False, km_value=1250).exists())
        overdue_alert.refresh_from_db()
        self.assertTrue(overdue_alert.is_resolved)
        self.assertEqual(overdue_alert.resolved_by, self.requester)

        handed_over = self.client.post(reverse('dispatch_detail', args=[order.pk]), {'action': 'handover'})
        self.assertEqual(handed_over.status_code, 302)
        order.refresh_from_db()
        self.vehicle.refresh_from_db()
        self.assertEqual(order.status, DispatchOrder.Status.COMPLETED)
        self.assertEqual(self.vehicle.status, Vehicle.Status.MAINTENANCE)
        self.assertEqual(trip.logs.count(), 3)
        self.assertTrue(order.history.filter(action='Xác nhận bàn giao phương tiện').exists())

    def test_resaving_assignment_preserves_response_and_new_driver_waits(self):
        order = self.create_order(
            status=DispatchOrder.Status.APPROVED,
            starts_at=timezone.now() + timedelta(hours=1),
        )
        original_assignment = DriverAssignment.objects.get(
            assignment__order=order,
            driver=self.driver,
        )
        original_assignment.status = DriverAssignment.Status.ACCEPTED
        original_assignment.responded_at = timezone.now()
        original_assignment.save(update_fields=['status', 'responded_at'])
        self.client.force_login(self.requester)

        payload = {
            'action': 'assign',
            'vehicle': self.vehicle.pk,
            'drivers': [self.driver.pk],
        }
        saved = self.client.post(reverse('dispatch_detail', args=[order.pk]), payload)
        self.assertEqual(saved.status_code, 302)
        original_assignment.refresh_from_db()
        self.assertEqual(original_assignment.status, DriverAssignment.Status.ACCEPTED)

        payload['drivers'] = [self.other_driver.pk]
        reassigned = self.client.post(reverse('dispatch_detail', args=[order.pk]), payload)
        self.assertEqual(reassigned.status_code, 302)
        self.assertFalse(DriverAssignment.objects.filter(pk=original_assignment.pk).exists())
        self.assertEqual(
            DriverAssignment.objects.get(
                assignment__order=order,
                driver=self.other_driver,
            ).status,
            DriverAssignment.Status.WAITING,
        )

    def test_resaving_declined_assignment_resets_response_for_driver(self):
        order = self.create_order(
            status=DispatchOrder.Status.APPROVED,
            starts_at=timezone.now() + timedelta(hours=1),
        )
        assignment = DriverAssignment.objects.get(
            assignment__order=order,
            driver=self.driver,
        )
        assignment.status = DriverAssignment.Status.DECLINED
        assignment.responded_at = timezone.now()
        assignment.response_note = 'Không thể nhận lịch này.'
        assignment.save(update_fields=['status', 'responded_at', 'response_note'])
        self.client.force_login(self.requester)

        response = self.client.post(reverse('dispatch_detail', args=[order.pk]), {
            'action': 'assign',
            'vehicle': self.vehicle.pk,
            'drivers': [self.driver.pk],
        })

        self.assertEqual(response.status_code, 302)
        assignment.refresh_from_db()
        self.assertEqual(assignment.status, DriverAssignment.Status.WAITING)
        self.assertIsNone(assignment.responded_at)
        self.assertEqual(assignment.response_note, '')

    def test_assigned_driver_can_start_and_finish_from_driver_portal(self):
        now = timezone.now()
        order = self.create_order(
            status=DispatchOrder.Status.APPROVED,
            starts_at=now - timedelta(minutes=1),
            ends_at=now + timedelta(hours=1),
        )
        self.driver.user = self.requester
        self.driver.save(update_fields=['user'])
        self.client.force_login(self.requester)

        unconfirmed_start = self.client.post(reverse('dispatch_detail', args=[order.pk]), {
            'action': 'start',
            'from_driver_app': '1',
            'km_before': '1210',
        })
        self.assertRedirects(
            unconfirmed_start,
            settings.DRIVER_PORTAL_URL,
            fetch_redirect_response=False,
        )
        self.assertFalse(VehicleTrip.objects.filter(dispatch_order=order).exists())

        with override_settings(ROOT_URLCONF='apps.operations.driver_urls'):
            accepted = self.client.post(reverse('driver_portal'), {
                'action': 'accept_assignment',
                'order_id': order.pk,
            })
            self.assertRedirects(accepted, reverse('driver_portal'))
        self.assertEqual(
            DriverAssignment.objects.get(assignment__order=order).status,
            DriverAssignment.Status.ACCEPTED,
        )

        started = self.client.post(reverse('dispatch_detail', args=[order.pk]), {
            'action': 'start',
            'from_driver_app': '1',
            'km_before': '1210',
        })

        self.assertRedirects(started, settings.DRIVER_PORTAL_URL, fetch_redirect_response=False)
        trip = VehicleTrip.objects.get(dispatch_order=order)
        self.assertEqual(trip.km_before, 1210)
        with override_settings(ROOT_URLCONF='apps.operations.driver_urls'):
            portal = self.client.get(reverse('driver_portal'))
            self.assertContains(portal, trip.code)
            self.assertContains(portal, 'Kết thúc chuyến')
            fuel_response = self.client.post(reverse('driver_portal'), {
                'action': 'report_fuel',
                'trip_id': trip.pk,
                'issued_at': timezone.localdate().isoformat(),
                'km': '1240',
                'liters': '20',
                'unit_price': '25000',
            })
            self.assertRedirects(fuel_response, reverse('driver_portal'))
        self.assertTrue(FuelAllocation.objects.filter(trip=trip, km=1240).exists())

        rejected_finish = self.client.post(reverse('dispatch_detail', args=[order.pk]), {
            'action': 'finish',
            'from_driver_app': '1',
            'km_after': '1239',
            'return_condition': 'Xe bàn giao bình thường.',
            'return_status': VehicleTrip.ReturnStatus.READY,
        })
        self.assertRedirects(rejected_finish, settings.DRIVER_PORTAL_URL, fetch_redirect_response=False)
        order.refresh_from_db()
        self.assertEqual(order.status, DispatchOrder.Status.IN_USE)

        finished = self.client.post(reverse('dispatch_detail', args=[order.pk]), {
            'action': 'finish',
            'from_driver_app': '1',
            'km_after': '1250',
            'return_condition': 'Xe bàn giao bình thường.',
            'return_status': VehicleTrip.ReturnStatus.READY,
        })

        self.assertRedirects(finished, settings.DRIVER_PORTAL_URL, fetch_redirect_response=False)
        trip.refresh_from_db()
        order.refresh_from_db()
        self.vehicle.refresh_from_db()
        self.assertEqual(trip.status, VehicleTrip.Status.COMPLETED)
        self.assertEqual(trip.distance_km, 40)
        # Feature #7: driver finish moves order to REVIEW; admin confirms handover separately.
        self.assertEqual(order.status, DispatchOrder.Status.REVIEW)
        self.assertEqual(self.vehicle.status, Vehicle.Status.IN_USE)

        # Admin confirms handover (separate flow)
        self.client.force_login(self.admin)
        handed_over = self.client.post(reverse('dispatch_detail', args=[order.pk]), {
            'action': 'handover',
        })
        self.assertEqual(handed_over.status_code, 302)
        trip.refresh_from_db()
        order.refresh_from_db()
        self.vehicle.refresh_from_db()
        self.assertEqual(order.status, DispatchOrder.Status.COMPLETED)
        self.assertEqual(self.vehicle.status, Vehicle.Status.READY)
        self.assertEqual(
            DriverAssignment.objects.get(assignment__order=order).status,
            DriverAssignment.Status.COMPLETED,
        )
        self.assertTrue(trip.logs.filter(
            action='Tài xế gửi cập nhật hoàn thành, chờ xác nhận bàn giao',
        ).exists())
        self.assertTrue(trip.logs.filter(action='Xác nhận bàn giao phương tiện').exists())
        with override_settings(ROOT_URLCONF='vehicle_management.urls'):
            usage_response = self.client.get(reverse('usage_list'))
        self.assertContains(usage_response, trip.code)

    def test_finish_rejects_decreasing_odometer(self):
        now = timezone.now()
        order = self.create_order(
            status=DispatchOrder.Status.IN_USE,
            starts_at=now - timedelta(minutes=5),
            ends_at=now + timedelta(hours=1),
        )
        trip = VehicleTrip.objects.create(
            code='CV-2026-000001',
            dispatch_order=order,
            vehicle=self.vehicle,
            driver=self.driver,
            unit=self.unit,
            purpose=order.purpose,
            starts_at=now - timedelta(minutes=5),
            ends_at=order.ends_at,
            km_before=1200,
        )
        self.client.force_login(self.requester)

        response = self.client.post(reverse('dispatch_detail', args=[order.pk]), {
            'action': 'finish',
            'km_after': 1199,
            'return_condition': 'Bình thường',
            'return_status': VehicleTrip.ReturnStatus.READY,
        })

        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        trip.refresh_from_db()
        self.assertEqual(order.status, DispatchOrder.Status.IN_USE)
        self.assertIsNone(trip.km_after)

    def test_cancel_requires_reason_and_records_history(self):
        order = self.create_order()
        self.client.force_login(self.requester)

        self.client.post(reverse('dispatch_detail', args=[order.pk]), {
            'action': 'cancel',
            'reason': '',
        })
        order.refresh_from_db()
        self.assertEqual(order.status, DispatchOrder.Status.PENDING)

        response = self.client.post(reverse('dispatch_detail', args=[order.pk]), {
            'action': 'cancel',
            'reason': 'Thay đổi kế hoạch',
        })
        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        self.assertEqual(order.status, DispatchOrder.Status.CANCELLED)
        self.assertTrue(order.history.filter(action='Hủy đề nghị').exists())

    def test_schedule_export_and_print_are_available_with_unit_scope(self):
        order = self.create_order()
        self.client.force_login(self.requester)

        self.assertEqual(self.client.get(reverse('dispatch_schedule')).status_code, 200)
        printed = self.client.get(reverse('dispatch_print', args=[order.pk]))
        self.assertEqual(printed.status_code, 200)
        self.assertContains(printed, 'PHIẾU ĐIỀU ĐỘNG PHƯƠNG TIỆN')
        exported = self.client.get(reverse('dispatch_export'))
        self.assertEqual(exported.status_code, 200)
        self.assertIn('text/csv', exported['Content-Type'])

    def test_detail_and_approval_history_render(self):
        order = self.create_order()
        DispatchApproval.objects.create(
            order=order,
            approver=self.admin,
            result=DispatchApproval.Result.REVISION,
            reason='Bổ sung hồ sơ',
        )
        DispatchHistory.objects.create(
            order=order,
            action='Tiếp nhận đề nghị',
            performed_by=self.requester,
        )
        self.client.force_login(self.requester)

        detail = self.client.get(reverse('dispatch_detail', args=[order.pk]))
        approvals = self.client.get(reverse('dispatch_detail', args=[order.pk]), {'tab': 'approvals'})
        history = self.client.get(reverse('dispatch_detail', args=[order.pk]), {'tab': 'history'})

        self.assertContains(detail, 'Thông tin đề nghị')
        self.assertContains(approvals, 'Bổ sung hồ sơ')
        self.assertContains(history, 'Tiếp nhận đề nghị')


class InterUnitSupportWorkflowTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.requester = user_model.objects.create_user(username='support-requester', password='Test123!')
        self.provider_user = user_model.objects.create_user(username='support-provider', password='Test123!')
        self.requesting_unit = Unit.objects.create(code='DV-S01', name='Công an Ninh Thuận')
        self.supporting_unit = Unit.objects.create(code='DV-S02', name='Công an Khánh Hòa')
        UserProfile.objects.create(
            user=self.requester,
            unit=self.requesting_unit,
            full_name='Cán bộ Ninh Thuận',
        )
        UserProfile.objects.create(
            user=self.provider_user,
            unit=self.supporting_unit,
            full_name='Cán bộ Khánh Hòa',
        )
        self.vehicle = Vehicle.objects.create(
            code='PT-SUPPORT-01',
            plate_number='79A-SUP01',
            vehicle_type='Xe ô tô con',
            unit=self.supporting_unit,
            current_km=10000,
            status=Vehicle.Status.READY,
        )
        self.driver = Driver.objects.create(
            code='LX-SUPPORT-01',
            full_name='Tài xế hỗ trợ',
            unit=self.supporting_unit,
            user=self.provider_user,
            license_code='GPLX-SUP-01',
            license_expiry=timezone.localdate() + timedelta(days=365),
        )
        self.client.force_login(self.requester)

    def create_support_request(self):
        starts_at = timezone.now() + timedelta(hours=1)
        ends_at = starts_at + timedelta(hours=4)
        response = self.client.post(reverse('inter_unit_support_create'), {
            'direction': InterUnitSupportRequest.Direction.REQUEST,
            'requesting_unit': self.requesting_unit.pk,
            'supporting_unit': self.supporting_unit.pk,
            'incident_reference': 'SC-2026-001',
            'priority': InterUnitSupportRequest.Priority.NORMAL,
            'requested_vehicle_count': 1,
            'reimbursement_required': 'on',
            'purpose': 'Hỗ trợ ứng phó sự cố',
            'destination': 'Khu vực giáp ranh',
            'requested_vehicle_type': 'Xe ô tô con',
            'starts_at': timezone.localtime(starts_at).strftime('%Y-%m-%dT%H:%M'),
            'ends_at': timezone.localtime(ends_at).strftime('%Y-%m-%dT%H:%M'),
            'reason': 'Cần tăng cường phương tiện trong thời gian xử lý sự cố.',
        })
        self.assertEqual(response.status_code, 302)
        support = InterUnitSupportRequest.objects.get()
        self.assertContains(
            self.client.get(reverse('inter_unit_support_list')),
            support.code,
        )
        self.assertContains(
            self.client.get(reverse('inter_unit_support_detail', args=[support.pk])),
            'Công an Khánh Hòa',
        )
        return support

    def test_request_provider_assignment_actual_cost_confirmation_and_repayment(self):
        support = self.create_support_request()
        self.assertEqual(support.status, InterUnitSupportRequest.Status.PENDING)
        self.assertTrue(support.code.startswith(f'SP-{timezone.localdate():%Y}-'))
        self.assertTrue(support.reimbursement_required)
        self.assertTrue(support.events.filter(action='Gửi yêu cầu xin hỗ trợ').exists())

        self.client.force_login(self.provider_user)
        accepted = self.client.post(
            reverse('inter_unit_support_detail', args=[support.pk]),
            {
                'action': 'accept',
                'vehicle': self.vehicle.pk,
                'drivers': [self.driver.pk],
            },
        )
        self.assertEqual(accepted.status_code, 302)
        support.refresh_from_db()
        order = support.dispatch_order
        self.assertEqual(support.status, InterUnitSupportRequest.Status.ASSIGNED)
        self.assertEqual(order.unit, self.supporting_unit)
        self.assertEqual(order.vehicle, self.vehicle)
        self.assertEqual(order.status, DispatchOrder.Status.APPROVED)

        assignment = DriverAssignment.objects.get(assignment__order=order)
        with override_settings(ROOT_URLCONF='apps.operations.driver_urls'):
            accepted_by_driver = self.client.post(reverse('driver_portal'), {
                'action': 'accept_assignment',
                'order_id': order.pk,
            })
        self.assertEqual(accepted_by_driver.status_code, 302)
        assignment.refresh_from_db()
        self.assertEqual(assignment.status, DriverAssignment.Status.ACCEPTED)

        starts_at = timezone.now() - timedelta(minutes=1)
        order.starts_at = starts_at
        order.ends_at = timezone.now() + timedelta(hours=2)
        order.save(update_fields=['starts_at', 'ends_at', 'updated_at'])
        support.starts_at = order.starts_at
        support.ends_at = order.ends_at
        support.save(update_fields=['starts_at', 'ends_at', 'updated_at'])
        self.client.post(reverse('dispatch_detail', args=[order.pk]), {
            'action': 'start',
            'from_driver_app': '1',
            'km_before': '10000',
        })
        order.refresh_from_db()
        support.refresh_from_db()
        self.assertEqual(order.status, DispatchOrder.Status.IN_USE)
        self.assertEqual(support.status, InterUnitSupportRequest.Status.IN_PROGRESS)
        trip = VehicleTrip.objects.get(dispatch_order=order)
        allocation = FuelAllocation.objects.create(
            code='SUP-FUEL-01',
            vehicle=self.vehicle,
            trip=trip,
            unit=self.supporting_unit,
            issued_at=timezone.localdate(),
            km=10050,
            liters='20',
            unit_price='25000',
            document_number='FUEL-SUPPORT-01',
            created_by=self.provider_user,
        )

        finished = self.client.post(reverse('dispatch_detail', args=[order.pk]), {
            'action': 'finish',
            'from_driver_app': '1',
            'km_after': '10100',
            'return_condition': 'Phương tiện bàn giao bình thường.',
            'return_status': VehicleTrip.ReturnStatus.READY,
        })
        self.assertEqual(finished.status_code, 302)
        support.refresh_from_db()
        self.assertEqual(support.status, InterUnitSupportRequest.Status.WAITING_CONFIRMATION)
        self.assertContains(
            self.client.get(reverse('inter_unit_support_detail', args=[support.pk])),
            'Chi phí thực tế cần thu hồi',
        )

        invalid_cost = self.client.post(
            reverse('inter_unit_support_detail', args=[support.pk]),
            {
                'action': 'add_cost',
                'category': 'TOLL',
                'occurred_on': timezone.localdate().isoformat(),
                'amount': '0',
                'description': 'Phí không hợp lệ',
                'document_reference': '',
            },
        )
        self.assertEqual(invalid_cost.status_code, 200)
        self.assertFalse(support.other_costs.exists())

        cost_added = self.client.post(
            reverse('inter_unit_support_detail', args=[support.pk]),
            {
                'action': 'add_cost',
                'category': 'TOLL',
                'occurred_on': timezone.localdate().isoformat(),
                'amount': '50000',
                'description': 'Phí cầu đường',
                'document_reference': 'TOLL-001',
            },
        )
        self.assertEqual(cost_added.status_code, 302)
        self.client.post(
            reverse('inter_unit_support_detail', args=[support.pk]),
            {'action': 'confirm_provider_cost'},
        )
        support.refresh_from_db()
        self.assertEqual(support.status, InterUnitSupportRequest.Status.WAITING_RECEIVER)
        allocation.refresh_from_db()
        self.assertEqual(support.confirmed_fuel_amount, allocation.amount)
        self.assertEqual(support.confirmed_other_amount, 50000)
        self.assertEqual(support.confirmed_total, allocation.amount + 50000)

        self.client.force_login(self.requester)
        receiver_confirmation = self.client.post(
            reverse('inter_unit_support_detail', args=[support.pk]),
            {'action': 'confirm_receiver_cost'},
        )
        self.assertEqual(receiver_confirmation.status_code, 302)
        support.refresh_from_db()
        self.assertEqual(support.status, InterUnitSupportRequest.Status.CONFIRMED)

        self.client.force_login(self.provider_user)
        allocation.unit_price = '26000'
        allocation.save(update_fields=['unit_price'])
        payment = self.client.post(
            reverse('inter_unit_support_detail', args=[support.pk]),
            {
                'action': 'record_payment',
                'paid_on': timezone.localdate().isoformat(),
                'payment_reference': 'PAY-SUPPORT-001',
            },
        )
        self.assertEqual(payment.status_code, 302)
        support.refresh_from_db()
        self.assertEqual(
            support.status,
            InterUnitSupportRequest.Status.WAITING_CONFIRMATION,
        )

        self.client.post(
            reverse('inter_unit_support_detail', args=[support.pk]),
            {'action': 'confirm_provider_cost'},
        )
        self.client.force_login(self.requester)
        self.client.post(
            reverse('inter_unit_support_detail', args=[support.pk]),
            {'action': 'confirm_receiver_cost'},
        )
        self.client.force_login(self.provider_user)
        payment = self.client.post(
            reverse('inter_unit_support_detail', args=[support.pk]),
            {
                'action': 'record_payment',
                'paid_on': timezone.localdate().isoformat(),
                'payment_reference': 'PAY-SUPPORT-002',
            },
        )
        self.assertEqual(payment.status_code, 302)
        support.refresh_from_db()
        self.assertEqual(support.status, InterUnitSupportRequest.Status.PAID)
        self.assertEqual(support.paid_amount, support.confirmed_total)
        self.assertEqual(support.payment_reference, 'PAY-SUPPORT-002')

    def create_support_offer(self):
        starts_at = timezone.now() + timedelta(hours=1)
        ends_at = starts_at + timedelta(hours=4)
        response = self.client.post(reverse('inter_unit_support_create'), {
            'direction': InterUnitSupportRequest.Direction.OFFER,
            'requesting_unit': self.supporting_unit.pk,
            'supporting_unit': self.requesting_unit.pk,
            'incident_reference': 'SC-OFFER-001',
            'priority': InterUnitSupportRequest.Priority.URGENT,
            'requested_vehicle_count': 1,
            'reimbursement_required': 'on',
            'purpose': 'Chủ động tăng cường lực lượng',
            'destination': 'Khu vực giáp ranh',
            'requested_vehicle_type': 'Xe ô tô con',
            'starts_at': timezone.localtime(starts_at).strftime('%Y-%m-%dT%H:%M'),
            'ends_at': timezone.localtime(ends_at).strftime('%Y-%m-%dT%H:%M'),
            'reason': 'Đơn vị có thể cử xe sang phối hợp.',
        })
        self.assertEqual(response.status_code, 302)
        return InterUnitSupportRequest.objects.get(direction=InterUnitSupportRequest.Direction.OFFER)

    def test_offer_requires_receiver_confirmation_before_provider_assignment(self):
        offer = self.create_support_offer()
        self.assertEqual(offer.status, InterUnitSupportRequest.Status.OFFERED)
        self.assertEqual(offer.supporting_unit, self.requesting_unit)
        self.assertEqual(offer.requesting_unit, self.supporting_unit)

        self.client.force_login(self.provider_user)
        receiver_page = self.client.get(reverse('inter_unit_support_detail', args=[offer.pk]))
        self.assertContains(receiver_page, 'Phản hồi đề nghị hỗ trợ')
        self.assertContains(receiver_page, 'value="accept_offer"')
        self.assertContains(
            self.client.get(reverse('inter_unit_support_list')),
            'Đề nghị hỗ trợ gửi đến đơn vị tôi',
        )

        self.client.force_login(self.requester)
        premature_assignment = self.client.post(
            reverse('inter_unit_support_detail', args=[offer.pk]),
            {'action': 'accept', 'vehicle': self.vehicle.pk, 'drivers': [self.driver.pk]},
        )
        self.assertEqual(premature_assignment.status_code, 302)
        offer.refresh_from_db()
        self.assertIsNone(offer.dispatch_order)

        self.client.force_login(self.provider_user)
        receiver_response = self.client.post(
            reverse('inter_unit_support_detail', args=[offer.pk]),
            {'action': 'accept_offer', 'response_note': 'Đồng ý phối hợp.'},
        )
        self.assertEqual(receiver_response.status_code, 302)
        offer.refresh_from_db()
        self.assertEqual(offer.status, InterUnitSupportRequest.Status.ACCEPTED)
        self.assertTrue(offer.events.filter(action='Đơn vị nhận xác nhận đề nghị hỗ trợ').exists())

        provider_vehicle = Vehicle.objects.create(
            code='PT-OFFER-01', plate_number='85A-OFF01', vehicle_type='Xe ô tô con',
            unit=self.requesting_unit, current_km=4000, status=Vehicle.Status.READY,
        )
        provider_driver = Driver.objects.create(
            code='LX-OFFER-01', full_name='Tài xế chủ động hỗ trợ', unit=self.requesting_unit,
            license_code='GPLX-OFF-01', license_expiry=timezone.localdate() + timedelta(days=365),
        )
        self.client.force_login(self.requester)
        assignment = self.client.post(
            reverse('inter_unit_support_detail', args=[offer.pk]),
            {'action': 'accept', 'vehicle': provider_vehicle.pk, 'drivers': [provider_driver.pk]},
        )
        self.assertEqual(assignment.status_code, 302)
        offer.refresh_from_db()
        self.assertEqual(offer.status, InterUnitSupportRequest.Status.ASSIGNED)
        self.assertEqual(offer.dispatch_order.unit, self.requesting_unit)
        self.assertTrue(offer.events.filter(action='Đơn vị cấp phương tiện tiếp nhận và phân công').exists())

    def test_receiver_can_decline_offer_with_reason(self):
        offer = self.create_support_offer()
        self.client.force_login(self.provider_user)
        response = self.client.post(
            reverse('inter_unit_support_detail', args=[offer.pk]),
            {'action': 'decline_offer', 'response_note': 'Đơn vị đang xử lý nhiệm vụ khẩn khác.'},
        )
        self.assertEqual(response.status_code, 302)
        offer.refresh_from_db()
        self.assertEqual(offer.status, InterUnitSupportRequest.Status.DECLINED)
        self.assertEqual(offer.response_note, 'Đơn vị đang xử lý nhiệm vụ khẩn khác.')
        self.assertTrue(offer.events.filter(action='Đơn vị nhận từ chối đề nghị hỗ trợ').exists())

    def test_support_without_reimbursement_completes_after_handover(self):
        support = self.create_support_request()
        support.reimbursement_required = False
        support.save(update_fields=['reimbursement_required', 'updated_at'])
        self.client.force_login(self.provider_user)
        assignment_response = self.client.post(
            reverse('inter_unit_support_detail', args=[support.pk]),
            {'action': 'accept', 'vehicle': self.vehicle.pk, 'drivers': [self.driver.pk]},
        )
        self.assertEqual(assignment_response.status_code, 302)
        support.refresh_from_db()
        order = support.dispatch_order
        with override_settings(ROOT_URLCONF='apps.operations.driver_urls'):
            self.client.post(reverse('driver_portal'), {'action': 'accept_assignment', 'order_id': order.pk})

        order.starts_at = timezone.now() - timedelta(minutes=1)
        order.ends_at = timezone.now() + timedelta(hours=2)
        order.save(update_fields=['starts_at', 'ends_at', 'updated_at'])
        start_response = self.client.post(reverse('dispatch_detail', args=[order.pk]), {
            'action': 'start', 'from_driver_app': '1', 'km_before': '10000',
        })
        self.assertEqual(start_response.status_code, 302)
        finish_response = self.client.post(reverse('dispatch_detail', args=[order.pk]), {
            'action': 'finish', 'from_driver_app': '1', 'km_after': '10100',
            'return_condition': 'Bàn giao bình thường.', 'return_status': VehicleTrip.ReturnStatus.READY,
        })
        self.assertEqual(finish_response.status_code, 302)
        support.refresh_from_db()
        self.assertEqual(support.status, InterUnitSupportRequest.Status.IN_PROGRESS)

        self.client.force_login(self.provider_user)
        handover = self.client.post(reverse('dispatch_detail', args=[order.pk]), {'action': 'handover', 'from_driver_app': '1'})
        self.assertEqual(handover.status_code, 302)
        support.refresh_from_db()
        self.assertEqual(support.status, InterUnitSupportRequest.Status.COMPLETED)
        detail = self.client.get(reverse('inter_unit_support_detail', args=[support.pk]))
        self.assertNotContains(detail, 'Chi phí thực tế cần thu hồi')
        self.assertFalse(support.other_costs.exists())
        self.client.force_login(self.provider_user)
        blocked_cost = self.client.post(reverse('inter_unit_support_detail', args=[support.pk]), {
            'action': 'add_cost',
            'category': 'TOLL',
            'occurred_on': timezone.localdate().isoformat(),
            'amount': '50000',
            'description': 'Không thu hồi',
            'document_reference': 'NO-REIMBURSE',
        })
        self.assertEqual(blocked_cost.status_code, 302)
        self.assertFalse(support.other_costs.exists())
        self.assertTrue(support.events.filter(action='Hoàn thành hỗ trợ liên đơn vị').exists())

    def test_unrelated_unit_cannot_access_or_respond_to_support(self):
        support = self.create_support_request()
        unrelated_user = get_user_model().objects.create_user(
            username='support-unrelated',
            password='Test123!',
        )
        unrelated_unit = Unit.objects.create(code='DV-S03', name='Đơn vị khác')
        UserProfile.objects.create(
            user=unrelated_user,
            unit=unrelated_unit,
            full_name='Cán bộ không liên quan',
        )
        self.client.force_login(unrelated_user)

        self.assertEqual(
            self.client.get(reverse('inter_unit_support_detail', args=[support.pk])).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(
                reverse('inter_unit_support_detail', args=[support.pk]),
                {'action': 'accept'},
            ).status_code,
            404,
        )
