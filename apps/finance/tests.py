from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import SystemConfiguration, Unit, UserProfile
from apps.finance.models import FuelAllocation, FuelSettlement, FuelStandard, VehicleExpense
from apps.operations.models import VehicleTrip
from apps.vehicles.models import Vehicle


class FinanceListTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser(
            'finance-admin',
            'finance-admin@example.local',
            'Test123!',
        )
        self.unit = Unit.objects.create(code='DV-T01', name='Đơn vị thử nghiệm')
        self.vehicle = Vehicle.objects.create(
            code='PT-000001',
            plate_number='CA-00021',
            vehicle_type='Toyota Camry',
            unit=self.unit,
        )
        self.trip = VehicleTrip.objects.create(
            code='CV-2025-142',
            vehicle=self.vehicle,
            unit=self.unit,
            purpose='Công tác nghiệp vụ',
            starts_at=timezone.now(),
            ends_at=timezone.now(),
        )
        self.standard = FuelStandard.objects.create(
            vehicle_type='Toyota Camry',
            liters_per_100km=Decimal('10'),
            effective_from=timezone.localdate(),
        )
        self.allocation = FuelAllocation.objects.create(
            code='CP-2025-001',
            vehicle=self.vehicle,
            trip=self.trip,
            unit=self.unit,
            issued_at=timezone.localdate(),
            km=120,
            liters=Decimal('12'),
        )
        self.client.force_login(self.admin)

    def test_finance_page_renders_real_fuel_data(self):
        response = self.client.get(reverse('finance_list'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Quản lý nhiên liệu, chi phí')
        self.assertContains(response, 'Tiêu hao định mức')
        self.assertContains(response, 'CA-00021')
        self.assertEqual(response.context['total_liters'], Decimal('12'))
        self.assertEqual(response.context['standard_liters'], Decimal('12.00'))

    def test_fuel_deviation_threshold_comes_from_system_configuration(self):
        SystemConfiguration.objects.update_or_create(
            pk=1,
            defaults={'fuel_deviation_percent': 5},
        )
        FuelAllocation.objects.filter(pk=self.allocation.pk).update(liters=Decimal('12.7'))

        response = self.client.get(reverse('finance_list'))

        self.assertEqual(response.context['over_count'], 1)

    def test_regular_user_sees_only_allocations_in_their_unit(self):
        other_unit = Unit.objects.create(code='DV-T02', name='Đơn vị khác')
        other_vehicle = Vehicle.objects.create(
            code='PT-000002',
            plate_number='CA-00022',
            vehicle_type='Xe tải',
            unit=other_unit,
        )
        FuelAllocation.objects.create(
            code='CP-2025-002',
            vehicle=other_vehicle,
            unit=other_unit,
            issued_at=timezone.localdate(),
            km=100,
            liters=Decimal('10'),
        )
        user = get_user_model().objects.create_user('finance-unit-user')
        UserProfile.objects.create(user=user, unit=self.unit, full_name='Cán bộ')
        self.client.force_login(user)

        response = self.client.get(reverse('finance_list'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['rows'].paginator.count, 1)
        self.assertContains(response, 'CA-00021')
        self.assertNotContains(response, 'CA-00022')

    def test_allocation_form_sets_unit_from_vehicle_and_creator(self):
        response = self.client.post(reverse('fuel_allocation_create'), {
            'code': 'cp-new-1',
            'vehicle': self.vehicle.pk,
            'trip': '',
            'issued_at': timezone.localdate().isoformat(),
            'km': 50,
            'liters': '7.50',
            'unit_price': '25000',
            'document_number': 'HD-01',
        })

        self.assertRedirects(response, f"{reverse('finance_list')}?tab=allocations")
        allocation = FuelAllocation.objects.get(code='CP-NEW-1')
        self.assertEqual(allocation.unit, self.unit)
        self.assertEqual(allocation.created_by, self.admin)

    def test_allocation_cannot_link_a_trip_from_another_vehicle(self):
        other_vehicle = Vehicle.objects.create(
            code='PT-000009',
            plate_number='CA-00029',
            vehicle_type='Toyota Camry',
            unit=self.unit,
        )
        response = self.client.post(reverse('fuel_allocation_create'), {
            'code': 'CP-MISMATCH',
            'vehicle': other_vehicle.pk,
            'trip': self.trip.pk,
            'issued_at': timezone.localdate().isoformat(),
            'km': 50,
            'liters': '7.50',
            'unit_price': '25000',
            'document_number': '',
        })

        self.assertEqual(response.status_code, 200)
        self.assertFalse(FuelAllocation.objects.filter(code='CP-MISMATCH').exists())
        self.assertContains(response, 'Chuyến xe phải thuộc đúng phương tiện')

    def test_settlement_records_a_snapshot_and_rejects_duplicate_settlement(self):
        response = self.client.post(reverse('fuel_settle', args=[self.allocation.pk]))
        self.assertRedirects(response, f"{reverse('finance_list')}?tab=settlements")
        settlement = FuelSettlement.objects.get(allocation=self.allocation)
        self.assertEqual(settlement.standard_liters, Decimal('12.00'))
        self.assertEqual(settlement.actual_liters, Decimal('12'))
        self.assertEqual(settlement.status, FuelSettlement.Status.NORMAL)
        self.assertEqual(settlement.settled_by, self.admin)

        self.client.post(reverse('fuel_settle', args=[self.allocation.pk]))
        self.assertEqual(FuelSettlement.objects.filter(allocation=self.allocation).count(), 1)

    def test_settlement_requires_an_effective_standard(self):
        allocation = FuelAllocation.objects.create(
            code='CP-NO-STD',
            vehicle=self.vehicle,
            unit=self.unit,
            issued_at=timezone.localdate(),
            km=100,
            liters=Decimal('10'),
        )
        self.standard.delete()

        response = self.client.post(reverse('fuel_settle', args=[allocation.pk]))

        self.assertRedirects(response, f"{reverse('finance_list')}?tab=settlements")
        self.assertFalse(FuelSettlement.objects.filter(allocation=allocation).exists())

    def test_expense_requires_review_then_settlement(self):
        expense = VehicleExpense.objects.create(
            vehicle=self.vehicle,
            expense_type='Phí cầu đường',
            occurred_at=timezone.localdate(),
            amount=Decimal('50000'),
            created_by=self.admin,
        )
        self.client.post(reverse('vehicle_expense_transition', args=[expense.pk, 'approve']))
        expense.refresh_from_db()
        self.assertEqual(expense.status, VehicleExpense.Status.APPROVED)
        self.assertEqual(expense.reviewed_by, self.admin)

        self.client.post(reverse('vehicle_expense_transition', args=[expense.pk, 'settle']))
        expense.refresh_from_db()
        self.assertEqual(expense.status, VehicleExpense.Status.SETTLED)
        self.assertEqual(expense.settled_by, self.admin)
        self.assertIsNotNone(expense.settled_at)

    def test_rejected_expense_requires_a_reason(self):
        expense = VehicleExpense.objects.create(
            vehicle=self.vehicle,
            expense_type='Phí cầu đường',
            occurred_at=timezone.localdate(),
            amount=Decimal('50000'),
        )

        self.client.post(reverse('vehicle_expense_transition', args=[expense.pk, 'reject']))

        expense.refresh_from_db()
        self.assertEqual(expense.status, VehicleExpense.Status.RECORDED)

        self.client.post(
            reverse('vehicle_expense_transition', args=[expense.pk, 'reject']),
            {'note': 'Thiếu chứng từ'},
        )
        expense.refresh_from_db()
        self.assertEqual(expense.status, VehicleExpense.Status.REJECTED)
        self.assertEqual(expense.review_note, 'Thiếu chứng từ')

    def test_standard_periods_for_same_vehicle_type_cannot_overlap(self):
        response = self.client.post(reverse('fuel_standard_create'), {
            'vehicle_type': 'Toyota Camry',
            'liters_per_100km': '11',
            'effective_from': timezone.localdate().isoformat(),
            'effective_to': '',
            'basis': '',
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(FuelStandard.objects.filter(vehicle_type='Toyota Camry').count(), 1)
        self.assertContains(response, 'Thời hạn định mức bị trùng')

    def test_expense_export_escapes_spreadsheet_formulas(self):
        VehicleExpense.objects.create(
            vehicle=self.vehicle,
            expense_type='Phí cầu đường',
            occurred_at=timezone.localdate(),
            amount=Decimal('50000'),
            reference='=SUM(1,1)',
        )

        response = self.client.get(reverse('finance_export'), {'tab': 'expenses'})

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"'=SUM(1,1)", response.content)

    def test_finance_requires_login(self):
        self.client.logout()

        response = self.client.get(reverse('finance_list'))

        self.assertEqual(response.status_code, 302)

    def test_regular_user_cannot_settle_fuel(self):
        user = get_user_model().objects.create_user('finance-member')
        UserProfile.objects.create(user=user, unit=self.unit, full_name='Cán bộ')
        self.client.force_login(user)

        response = self.client.post(reverse('fuel_settle', args=[self.allocation.pk]))

        self.assertEqual(response.status_code, 403)

    def test_rejected_expenses_are_excluded_from_reports(self):
        VehicleExpense.objects.create(
            vehicle=self.vehicle,
            expense_type='Khoản bị từ chối',
            occurred_at=timezone.localdate(),
            amount=Decimal('50000'),
            status=VehicleExpense.Status.REJECTED,
        )

        response = self.client.get(reverse('reports'), {
            'start': timezone.localdate().isoformat(),
            'end': timezone.localdate().isoformat(),
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['other_expense_amount'], Decimal('0'))
