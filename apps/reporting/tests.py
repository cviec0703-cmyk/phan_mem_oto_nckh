import csv
from io import StringIO
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.conf import settings
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import SystemConfiguration, Unit, UserProfile
from apps.dispatch.models import DispatchOrder, Driver
from apps.finance.models import FuelAllocation, VehicleExpense
from apps.maintenance.models import (
    InspectionRecord,
    MaintenanceCost,
    MaintenanceRecord,
    RepairRecord,
    TechnicalAlert,
)
from apps.operations.models import DriverGpsPosition, DriverSuggestion, UsageAlert, VehicleTrip
from apps.vehicles.models import Vehicle
from apps.reporting.templatetags.reporting_tags import format_vnd


class VndFormatTests(SimpleTestCase):
    def test_formats_large_amounts_with_dot_grouping(self):
        self.assertEqual(format_vnd(Decimal('205900000')), '205.900.000')
        self.assertEqual(format_vnd(0), '0')

    def test_rounds_half_up_and_preserves_negative_sign(self):
        self.assertEqual(format_vnd(Decimal('1234.5')), '1.235')
        self.assertEqual(format_vnd(Decimal('-1234.5')), '-1.235')


class DashboardTests(TestCase):
    def test_dashboard_returns_expected_kpis(self):
        unit = Unit.objects.create(code='DV-T01', name='Đơn vị thử nghiệm')
        Vehicle.objects.create(
            code='PT-000001',
            plate_number='BCA-001',
            vehicle_type='Xe công vụ',
            unit=unit,
            status=Vehicle.Status.READY,
        )

        user = get_user_model().objects.create_superuser(
            username='dashboard-user', password='Test123!'
        )
        self.client.force_login(user)

        response = self.client.get(reverse('dashboard'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Tổng phương tiện')
        self.assertEqual(response.context['total_vehicles'], 1)
        self.assertEqual(response.context['notification_alerts'], [])
        self.assertContains(response, 'Hiện không có thông báo cần xử lý.')

    def test_driver_account_is_redirected_to_its_separate_port(self):
        user = get_user_model().objects.create_user('separate-driver')
        unit = Unit.objects.create(code='DV-PORT', name='Đơn vị tài xế')
        Driver.objects.create(
            code='DR-PORT',
            full_name='Tài xế tách cổng',
            unit=unit,
            user=user,
        )
        self.client.force_login(user)

        response = self.client.get(reverse('dashboard'))

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], settings.DRIVER_PORTAL_URL)

    def test_dashboard_renders_reference_sections_and_gps_empty_state(self):
        user = get_user_model().objects.create_user('dashboard-user-2')
        self.client.force_login(user)

        response = self.client.get(reverse('dashboard'))

        self.assertEqual(response.status_code, 200)
        for title in (
            'Thống kê theo loại phương tiện',
            'Lịch công tác',
            'Cảnh báo &amp; Thông báo',
            'Biểu đồ tình hình sử dụng phương tiện',
            'Bản đồ vị trí phương tiện (GPS)',
        ):
            self.assertContains(response, title)
        self.assertContains(response, 'dashboard-card-icon')
        self.assertContains(response, 'Chưa có dữ liệu GPS')
        self.assertNotContains(response, 'BCA-001.23')

    def test_dashboard_gps_endpoint_scopes_positions_and_expires_old_coordinates(self):
        user = get_user_model().objects.create_user('gps-scoped-user')
        unit = Unit.objects.create(code='DV-GPS-1', name='Đơn vị GPS được phép')
        other_unit = Unit.objects.create(code='DV-GPS-2', name='Đơn vị GPS khác')
        UserProfile.objects.create(user=user, unit=unit)
        vehicle = Vehicle.objects.create(
            code='PT-GPS-1',
            plate_number='GPS-001',
            vehicle_type='Xe công vụ',
            unit=unit,
        )
        other_vehicle = Vehicle.objects.create(
            code='PT-GPS-2',
            plate_number='GPS-002',
            vehicle_type='Xe công vụ',
            unit=other_unit,
        )
        now = timezone.now()
        trip = VehicleTrip.objects.create(
            code='TRIP-GPS-1',
            vehicle=vehicle,
            unit=unit,
            purpose='Chuyến GPS được phép',
            starts_at=now,
            ends_at=now + timedelta(hours=1),
            status=VehicleTrip.Status.IN_PROGRESS,
        )
        other_trip = VehicleTrip.objects.create(
            code='TRIP-GPS-2',
            vehicle=other_vehicle,
            unit=other_unit,
            purpose='Chuyến GPS ngoài đơn vị',
            starts_at=now,
            ends_at=now + timedelta(hours=1),
            status=VehicleTrip.Status.IN_PROGRESS,
        )
        driver = Driver.objects.create(
            code='DR-GPS-1',
            full_name='Tài xế GPS được phép',
            unit=unit,
        )
        other_driver = Driver.objects.create(
            code='DR-GPS-2',
            full_name='Tài xế GPS khác',
            unit=other_unit,
        )
        expired_driver = Driver.objects.create(
            code='DR-GPS-3',
            full_name='Tài xế GPS đã cũ',
            unit=unit,
        )
        DriverGpsPosition.objects.create(
            driver=driver,
            vehicle=vehicle,
            trip=trip,
            latitude='12.245678',
            longitude='109.193456',
            accuracy_m='8.50',
            session_id='11111111-1111-4111-8111-111111111111',
            is_sharing=True,
            recorded_at=now,
        )
        DriverGpsPosition.objects.create(
            driver=other_driver,
            vehicle=other_vehicle,
            trip=other_trip,
            latitude='13.000000',
            longitude='110.000000',
            session_id='33333333-3333-4333-8333-333333333333',
            is_sharing=True,
            recorded_at=now,
        )
        expired_position = DriverGpsPosition.objects.create(
            driver=expired_driver,
            vehicle=vehicle,
            trip=trip,
            latitude='13.000000',
            longitude='110.000000',
            session_id='22222222-2222-4222-8222-222222222222',
            is_sharing=True,
            recorded_at=now - timedelta(minutes=6),
        )

        self.client.force_login(user)
        response = self.client.get(reverse('dashboard_vehicle_gps'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()['positions']), 1)
        self.assertEqual(response.json()['positions'][0]['vehicle'], 'GPS-001')
        self.assertEqual(response.json()['positions'][0]['status'], 'online')
        expired_position.refresh_from_db()
        self.assertFalse(expired_position.is_sharing)
        self.assertIsNone(expired_position.latitude)
        self.assertIsNone(expired_position.longitude)

    def test_dashboard_gps_endpoint_requires_authentication_and_unit_scope(self):
        endpoint = reverse('dashboard_vehicle_gps')
        self.assertEqual(self.client.get(endpoint).status_code, 401)

        user = get_user_model().objects.create_user('gps-no-unit-user')
        self.client.force_login(user)
        self.assertEqual(self.client.get(endpoint).status_code, 403)

    def test_dashboard_uses_live_status_schedule_and_inspection_data(self):
        user = get_user_model().objects.create_user('dashboard-user')
        unit = Unit.objects.create(code='DV-DASH', name='Đơn vị trang chủ')
        ready = Vehicle.objects.create(
            code='PT-DASH-01',
            plate_number='DASH-001',
            vehicle_type='Xe công vụ',
            unit=unit,
            status=Vehicle.Status.READY,
        )
        Vehicle.objects.create(
            code='PT-DASH-02',
            plate_number='DASH-002',
            vehicle_type='Xe tải',
            unit=unit,
            status=Vehicle.Status.MAINTENANCE,
        )
        UserProfile.objects.create(user=user, unit=unit, full_name='Cán bộ trang chủ', position='Trực ban')
        SystemConfiguration.objects.update_or_create(
            pk=1,
            defaults={'inspection_alert_days': 7},
        )
        InspectionRecord.objects.create(
            vehicle=ready,
            inspected_at=timezone.localdate() - timedelta(days=300),
            expiry_date=timezone.localdate() + timedelta(days=3),
            result='Đạt',
        )
        TechnicalAlert.objects.create(
            vehicle=ready,
            alert_type='ENGINE',
            title='Cần kiểm tra hệ thống động cơ',
            severity='HIGH',
        )
        DispatchOrder.objects.create(
            code='DD-DASH-01',
            unit=unit,
            requester=user,
            purpose='Công tác kiểm tra',
            starts_at=timezone.now() + timedelta(days=1),
            ends_at=timezone.now() + timedelta(days=1, hours=2),
            status=DispatchOrder.Status.PENDING,
        )

        self.client.force_login(user)
        response = self.client.get(reverse('dashboard'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['total_vehicles'], 2)
        self.assertEqual(response.context['ready_vehicles'], 1)
        self.assertEqual(response.context['maintenance_vehicles'], 1)
        self.assertEqual(response.context['attention_vehicles'], 1)
        self.assertEqual(response.context['alert_count'], 3)
        self.assertEqual(len(response.context['notification_alerts']), 3)
        self.assertEqual(response.context['display_name'], 'Cán bộ trang chủ')
        self.assertEqual(len(response.context['schedule_orders']), 1)
        self.assertContains(response, 'data-notification-button')
        self.assertContains(response, 'aria-controls="notification-panel"')
        self.assertContains(response, 'Cần kiểm tra hệ thống động cơ')
        self.assertContains(response, 'DASH-001')
        self.assertContains(response, 'Cần kiểm tra hệ thống động cơ')

    def test_dashboard_chart_compares_real_trips_for_two_weeks(self):
        unit = Unit.objects.create(code='DV-CHART', name='Đơn vị biểu đồ')
        vehicle = Vehicle.objects.create(
            code='PT-CHART',
            plate_number='CHART-001',
            vehicle_type='Xe công vụ',
            unit=unit,
        )
        now = timezone.now()
        VehicleTrip.objects.create(
            code='TRIP-CURRENT',
            vehicle=vehicle,
            unit=unit,
            purpose='Chuyến hiện tại',
            starts_at=now,
            ends_at=now + timedelta(hours=1),
            status=VehicleTrip.Status.COMPLETED,
        )
        VehicleTrip.objects.create(
            code='TRIP-PREVIOUS',
            vehicle=vehicle,
            unit=unit,
            purpose='Chuyến tuần trước',
            starts_at=now - timedelta(days=8),
            ends_at=now - timedelta(days=8) + timedelta(hours=1),
            status=VehicleTrip.Status.COMPLETED,
        )
        VehicleTrip.objects.create(
            code='TRIP-CANCELLED',
            vehicle=vehicle,
            unit=unit,
            purpose='Chuyến đã hủy',
            starts_at=now,
            ends_at=now + timedelta(hours=1),
            status=VehicleTrip.Status.CANCELLED,
        )
        chart_user = get_user_model().objects.create_user('chart-user')
        UserProfile.objects.create(user=chart_user, unit=unit)
        self.client.force_login(chart_user)

        response = self.client.get(reverse('dashboard'))

        self.assertEqual(response.context['usage_current_values'][-1], 1)
        self.assertEqual(response.context['usage_previous_values'][5], 1)
        self.assertContains(response, '7 ngày gần nhất')
        self.assertNotContains(response, '21.0287')

    def test_schedule_falls_back_to_recent_real_dispatches(self):
        user = get_user_model().objects.create_user('schedule-user')
        unit = Unit.objects.create(code='DV-SCHEDULE', name='Đơn vị lịch')
        UserProfile.objects.create(user=user, unit=unit)
        starts_at = timezone.now() - timedelta(hours=2)
        DispatchOrder.objects.create(
            code='DD-OLD-01',
            unit=unit,
            requester=user,
            purpose='Nhiệm vụ gần đây',
            starts_at=starts_at,
            ends_at=starts_at + timedelta(hours=1),
            status=DispatchOrder.Status.PENDING,
        )

        self.client.force_login(user)
        response = self.client.get(reverse('dashboard'))

        self.assertEqual(response.context['schedule_title'], 'Lịch công tác gần đây')
        self.assertEqual(len(response.context['schedule_orders']), 1)
        self.assertContains(response, 'Nhiệm vụ gần đây')

    def test_dashboard_shows_usage_alert_and_scopes_regular_user_to_unit(self):
        user = get_user_model().objects.create_user('scoped-dashboard')
        unit = Unit.objects.create(code='DV-SCOPE', name='Đơn vị giới hạn')
        other_unit = Unit.objects.create(code='DV-OTHER', name='Đơn vị khác')
        vehicle = Vehicle.objects.create(
            code='PT-SCOPE',
            plate_number='SCOPE-001',
            vehicle_type='Xe công vụ',
            unit=unit,
        )
        Vehicle.objects.create(
            code='PT-OTHER',
            plate_number='OTHER-001',
            vehicle_type='Xe tải',
            unit=other_unit,
        )
        UserProfile.objects.create(user=user, unit=unit, full_name='Cán bộ giới hạn')
        UsageAlert.objects.create(vehicle=vehicle, title='Chuyến đi chưa bàn giao', severity='WARNING')

        self.client.force_login(user)
        response = self.client.get(reverse('dashboard'))

        self.assertEqual(response.context['total_vehicles'], 1)
        self.assertEqual(response.context['attention_vehicles'], 1)
        self.assertEqual(response.context['alert_count'], 1)
        self.assertEqual(
            [row['unit__name'] for row in response.context['unit_statuses']],
            ['Đơn vị giới hạn'],
        )

    def test_dashboard_includes_open_driver_suggestions_only_for_authorized_staff(self):
        admin = get_user_model().objects.create_superuser(
            'dashboard-admin',
            'dashboard-admin@example.local',
            'Test123!',
        )
        unit = Unit.objects.create(code='DV-SUGGESTION', name='Đơn vị đề xuất')
        driver = Driver.objects.create(
            code='DR-SUGGESTION',
            full_name='Lái xe thử nghiệm',
            unit=unit,
        )
        suggestion = DriverSuggestion.objects.create(
            driver=driver,
            category=DriverSuggestion.Category.VEHICLE,
            title='Đề nghị kiểm tra phanh',
            description='Phanh có tiếng kêu khi vận hành.',
        )
        DriverSuggestion.objects.create(
            driver=driver,
            title='Đề xuất đã xử lý',
            description='Đề xuất này không cần thông báo.',
            status=DriverSuggestion.Status.RESOLVED,
        )

        self.client.force_login(admin)
        response = self.client.get(reverse('dashboard'))

        self.assertEqual(response.context['alert_count'], 1)
        self.assertEqual(len(response.context['notification_alerts']), 1)
        self.assertEqual(
            response.context['notification_alerts'][0]['url'],
            f'{reverse("dispatch_list")}#driver-suggestions',
        )
        self.assertContains(response, 'Đề nghị kiểm tra phanh')
        self.assertContains(response, 'data-suggestion-count="1"')
        self.assertContains(
            response,
            f'data-suggestions-url="{reverse("dashboard_driver_suggestion_notifications")}"',
        )

        regular_user = get_user_model().objects.create_user('dashboard-regular')
        UserProfile.objects.create(user=regular_user, unit=unit)
        self.client.force_login(regular_user)
        response = self.client.get(reverse('dashboard'))

        self.assertEqual(response.context['alert_count'], 0)
        self.assertNotContains(response, 'Đề nghị kiểm tra phanh')

    def test_driver_suggestion_notification_endpoint_is_live_and_permission_scoped(self):
        admin = get_user_model().objects.create_superuser(
            'notification-admin',
            'notification-admin@example.local',
            'Test123!',
        )
        unit = Unit.objects.create(code='DV-NOTIFICATION', name='Đơn vị thông báo')
        driver = Driver.objects.create(
            code='DR-NOTIFICATION',
            full_name='Lái xe thông báo',
            unit=unit,
        )
        suggestion = DriverSuggestion.objects.create(
            driver=driver,
            title='Cần kiểm tra đèn xe',
            description='Đèn pha hoạt động không ổn định.',
        )
        DriverSuggestion.objects.create(
            driver=driver,
            title='Đề xuất đã phản hồi',
            description='Không còn chờ xử lý.',
            status=DriverSuggestion.Status.RESOLVED,
        )

        self.client.force_login(admin)
        response = self.client.get(reverse('dashboard_driver_suggestion_notifications'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['count'], 1)
        self.assertEqual(response.json()['items'][0]['id'], suggestion.pk)
        self.assertEqual(
            response.json()['items'][0]['url'],
            f'{reverse("dispatch_list")}#driver-suggestions',
        )

        regular_user = get_user_model().objects.create_user('notification-regular')
        self.client.force_login(regular_user)
        self.assertEqual(
            self.client.get(reverse('dashboard_driver_suggestion_notifications')).status_code,
            403,
        )

        self.client.logout()
        self.assertEqual(
            self.client.get(reverse('dashboard_driver_suggestion_notifications')).status_code,
            401,
        )


class ReportsTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser(
            'report-admin',
            'report-admin@example.local',
            'Test123!',
        )
        self.unit = Unit.objects.create(code='RP-01', name='Đơn vị báo cáo')
        self.other_unit = Unit.objects.create(code='RP-02', name='Đơn vị khác')
        self.vehicle = Vehicle.objects.create(
            code='RP-V01',
            plate_number='RP-001',
            vehicle_type='Xe công vụ',
            unit=self.unit,
            status=Vehicle.Status.READY,
        )
        self.other_vehicle = Vehicle.objects.create(
            code='RP-V02',
            plate_number='RP-002',
            vehicle_type='Xe tải',
            unit=self.other_unit,
            status=Vehicle.Status.MAINTENANCE,
        )
        self.today = timezone.localdate()
        self.trip = VehicleTrip.objects.create(
            code='RP-T01',
            vehicle=self.vehicle,
            unit=self.unit,
            purpose='Công tác',
            starts_at=timezone.now(),
            ends_at=timezone.now() + timedelta(hours=2),
            status=VehicleTrip.Status.COMPLETED,
        )
        DispatchOrder.objects.create(
            code='RP-D01',
            unit=self.unit,
            requester=self.admin,
            purpose='Công tác',
            starts_at=timezone.now(),
            ends_at=timezone.now() + timedelta(hours=2),
            status=DispatchOrder.Status.PENDING,
        )
        self.client.force_login(self.admin)

    def test_report_aggregates_date_and_unit_filtered_data(self):
        FuelAllocation.objects.create(
            code='RP-F01',
            vehicle=self.vehicle,
            trip=self.trip,
            unit=self.unit,
            issued_at=self.today,
            km=100,
            liters=Decimal('20.00'),
            unit_price=Decimal('2000.00'),
        )
        FuelAllocation.objects.create(
            code='RP-F02',
            vehicle=self.other_vehicle,
            unit=self.other_unit,
            issued_at=self.today,
            km=50,
            liters=Decimal('10.00'),
            unit_price=Decimal('3000.00'),
        )
        VehicleExpense.objects.create(
            vehicle=self.vehicle,
            expense_type='Phí cầu đường',
            occurred_at=self.today,
            amount=Decimal('5000.00'),
        )
        MaintenanceRecord.objects.create(
            vehicle=self.vehicle,
            performed_at=self.today,
            content='Thay dầu',
            cost=Decimal('12000.00'),
        )

        response = self.client.get(reverse('reports'), {
            'start': self.today.isoformat(),
            'end': self.today.isoformat(),
            'unit': self.unit.pk,
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['vehicle_counts']['total'], 1)
        self.assertEqual(response.context['trip_counts']['completed'], 1)
        self.assertEqual(response.context['order_counts']['pending'], 1)
        self.assertEqual(response.context['fuel_liters'], Decimal('20.00'))
        self.assertEqual(response.context['fuel_amount'], Decimal('40000'))
        self.assertEqual(response.context['other_expense_amount'], Decimal('5000'))
        self.assertEqual(response.context['maintenance_amount'], Decimal('12000'))
        self.assertEqual([row['unit'].pk for row in response.context['unit_rows']], [self.unit.pk])

    def test_report_is_scoped_to_regular_users_unit(self):
        user = get_user_model().objects.create_user('unit-user', password='Test123!')
        UserProfile.objects.create(user=user, unit=self.unit, full_name='Cán bộ đơn vị')
        self.client.force_login(user)

        response = self.client.get(reverse('reports'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['vehicle_counts']['total'], 1)
        self.assertEqual([row['unit'].pk for row in response.context['unit_rows']], [self.unit.pk])

        response = self.client.get(reverse('reports'), {'unit': self.other_unit.pk})

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context['filters_form'].is_valid())
        self.assertEqual(response.context['vehicle_counts']['total'], 0)

    def test_invalid_date_range_returns_no_report_data(self):
        response = self.client.get(reverse('reports'), {
            'start': self.today.isoformat(),
            'end': (self.today - timedelta(days=1)).isoformat(),
        })

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context['filters_form'].is_valid())
        self.assertEqual(response.context['vehicle_counts']['total'], 0)

    def test_csv_export_uses_filters_and_escapes_formula_values(self):
        formula_unit = Unit.objects.create(code=' =1+1', name='Đơn vị xuất CSV')
        formula_vehicle = Vehicle.objects.create(
            code='RP-V03',
            plate_number='RP-003',
            vehicle_type='Xe công vụ',
            unit=formula_unit,
        )
        FuelAllocation.objects.create(
            code='RP-F03',
            vehicle=formula_vehicle,
            unit=formula_unit,
            issued_at=self.today,
            km=10,
            liters=Decimal('2.00'),
            unit_price=Decimal('1000.00'),
        )

        response = self.client.get(reverse('reports'), {
            'start': self.today.isoformat(),
            'end': self.today.isoformat(),
            'unit': formula_unit.pk,
            'export': 'csv',
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'text/csv; charset=utf-8')
        content = response.content.decode('utf-8-sig')
        self.assertIn("' =1+1", content)
        self.assertIn(',2,2000,', response.content.decode('utf-8-sig'))
        rows = list(csv.reader(StringIO(content)))
        self.assertEqual(len(rows[0]), len(rows[1]))

    def test_summary_pdf_export_returns_pdf_document(self):
        response = self.client.get(reverse('reports'), {
            'start': self.today.isoformat(),
            'end': self.today.isoformat(),
            'export': 'summary_pdf',
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertTrue(response.content.startswith(b'%PDF'))

    def test_detail_exports_apply_date_and_unit_filters(self):
        other_trip = VehicleTrip.objects.create(
            code='RP-T02',
            vehicle=self.other_vehicle,
            unit=self.other_unit,
            purpose='Ngoài đơn vị',
            starts_at=timezone.now(),
            ends_at=timezone.now() + timedelta(hours=1),
        )
        DispatchOrder.objects.create(
            code='RP-D02',
            unit=self.other_unit,
            requester=self.admin,
            purpose='Ngoài đơn vị',
            starts_at=timezone.now(),
            ends_at=timezone.now() + timedelta(hours=1),
            status=DispatchOrder.Status.PENDING,
        )
        params = {
            'start': self.today.isoformat(),
            'end': self.today.isoformat(),
            'unit': self.unit.pk,
        }

        trip_export = self.client.get(reverse('reports'), {**params, 'export': 'trips'})
        order_export = self.client.get(reverse('reports'), {**params, 'export': 'orders'})
        vehicle_export = self.client.get(reverse('reports'), {**params, 'export': 'vehicles'})

        trip_csv = trip_export.content.decode('utf-8-sig')
        order_csv = order_export.content.decode('utf-8-sig')
        vehicle_csv = vehicle_export.content.decode('utf-8-sig')
        self.assertIn(self.trip.code, trip_csv)
        self.assertNotIn(other_trip.code, trip_csv)
        self.assertIn('RP-D01', order_csv)
        self.assertNotIn('RP-D02', order_csv)
        self.assertIn(self.vehicle.plate_number, vehicle_csv)
        self.assertNotIn(self.other_vehicle.plate_number, vehicle_csv)

    def test_cost_export_combines_real_cost_ledgers_without_losing_categories(self):
        FuelAllocation.objects.create(
            code='RP-COST-FUEL',
            vehicle=self.vehicle,
            unit=self.unit,
            issued_at=self.today,
            km=100,
            liters=Decimal('15.00'),
            unit_price=Decimal('25000.00'),
            document_number='HD-FUEL-01',
        )
        VehicleExpense.objects.create(
            vehicle=self.vehicle,
            expense_type='Phí cầu đường',
            occurred_at=self.today,
            amount=Decimal('5000.00'),
            reference='REF-EXP-01',
        )
        MaintenanceRecord.objects.create(
            vehicle=self.vehicle,
            performed_at=self.today,
            content='Bảo dưỡng định kỳ',
            cost=Decimal('12000.00'),
        )
        RepairRecord.objects.create(
            vehicle=self.vehicle,
            started_at=self.today,
            description='Thay lốp',
            cost=Decimal('8000.00'),
        )
        MaintenanceCost.objects.create(
            vehicle=self.vehicle,
            category='Vật tư ghi sổ riêng',
            occurred_at=self.today,
            amount=Decimal('3000.00'),
            reference='REF-TECH-01',
        )

        response = self.client.get(reverse('reports'), {
            'start': self.today.isoformat(),
            'end': self.today.isoformat(),
            'unit': self.unit.pk,
            'export': 'costs',
        })

        self.assertEqual(response.status_code, 200)
        content = response.content.decode('utf-8-sig')
        self.assertIn('Nhiên liệu', content)
        self.assertIn('Chi phí phương tiện', content)
        self.assertIn('Bảo dưỡng', content)
        self.assertIn('Sửa chữa', content)
        self.assertIn('Chi phí kỹ thuật ghi sổ riêng', content)
        self.assertIn('HD-FUEL-01', content)
        self.assertIn('REF-TECH-01', content)

    def test_reports_include_cancelled_and_distance_metrics(self):
        VehicleTrip.objects.create(
            code='RP-T-CANCEL',
            vehicle=self.vehicle,
            unit=self.unit,
            purpose='Chuyến bị hủy',
            starts_at=timezone.now(),
            ends_at=timezone.now() + timedelta(hours=1),
            distance_km=321,
            status=VehicleTrip.Status.CANCELLED,
        )
        DispatchOrder.objects.create(
            code='RP-D-REVISION',
            unit=self.unit,
            requester=self.admin,
            purpose='Cần bổ sung',
            starts_at=timezone.now(),
            ends_at=timezone.now() + timedelta(hours=1),
            status=DispatchOrder.Status.REVISION,
        )
        DispatchOrder.objects.create(
            code='RP-D-CANCEL',
            unit=self.unit,
            requester=self.admin,
            purpose='Đã hủy',
            starts_at=timezone.now(),
            ends_at=timezone.now() + timedelta(hours=1),
            status=DispatchOrder.Status.CANCELLED,
        )

        response = self.client.get(reverse('reports'), {
            'start': self.today.isoformat(),
            'end': self.today.isoformat(),
            'unit': self.unit.pk,
        })

        self.assertEqual(response.context['trip_counts']['cancelled'], 1)
        self.assertEqual(response.context['trip_counts']['distance_km'], 321)
        self.assertEqual(response.context['order_counts']['revision'], 1)
        self.assertEqual(response.context['order_counts']['cancelled'], 1)

    def test_report_requires_authentication(self):
        self.client.logout()

        response = self.client.get(reverse('reports'))

        self.assertEqual(response.status_code, 302)
        self.assertIn('/admin/login/', response['Location'])


class FinanceAccessControlTests(TestCase):
    """Kiểm thử hồi quy D-04 theo mục 5.4 của báo cáo kiểm thử."""

    def setUp(self):
        self.unit = Unit.objects.create(code='FIN-T01', name='Đơn vị tài chính')

    def test_anonymous_access_to_finance_is_redirected_to_admin_login(self):
        """D-04: Ẩn danh truy cập /finance/ phải trả 302 tới /admin/login/?next=..."""
        response = self.client.get(reverse('finance_list'))
        self.assertEqual(response.status_code, 302)
        self.assertIn('/admin/login/', response.url)
        self.assertIn('next=/finance/', response.url)

    def test_anonymous_access_to_finance_export_is_redirected(self):
        """D-04: Ẩn danh truy cập /finance/export/ phải trả 302 tới trang đăng nhập."""
        response = self.client.get(reverse('finance_export'))
        self.assertEqual(response.status_code, 302)
        self.assertIn('/admin/login/', response.url)
