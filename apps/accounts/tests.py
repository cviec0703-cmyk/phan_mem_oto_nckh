from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import SystemAuditLog, SystemConfiguration, Unit, UserProfile


class UserAdministrationTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser(
            'admin-test',
            'admin@example.local',
            'Test123!',
        )
        self.unit = Unit.objects.create(code='DV-TEST', name='Đơn vị thử nghiệm')

    def test_administrator_can_open_user_list(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse('user_list'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Quản trị người dùng')

    def test_administrator_can_create_user(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse('user_create'), {
            'username': 'canbo001',
            'full_name': 'Cán bộ thử nghiệm',
            'email': 'canbo001@example.local',
            'password': 'K9!rVx-26qZ#F',
            'unit': self.unit.id,
            'employee_code': 'CB-001',
            'position': 'Cán bộ phụ trách',
            'phone': '0900000000',
            'is_active': 'on',
        })
        self.assertEqual(response.status_code, 302)
        user = get_user_model().objects.get(username='canbo001')
        self.assertTrue(user.check_password('K9!rVx-26qZ#F'))
        self.assertEqual(user.profile.unit, self.unit)
        self.assertTrue(user.is_active)

    def test_create_rejects_weak_password_and_unknown_unit(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse('user_create'), {
            'username': 'weak-password-user',
            'full_name': 'Tài khoản yếu',
            'password': '123',
            'unit': '999999',
            'is_active': 'on',
        })

        self.assertEqual(response.status_code, 200)
        self.assertFalse(get_user_model().objects.filter(username='weak-password-user').exists())
        self.assertIn('password', response.context['form'].errors)
        self.assertIn('unit', response.context['form'].errors)

    def test_create_rejects_duplicate_username_and_malformed_email(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse('user_create'), {
            'username': self.admin.username,
            'full_name': 'Tài khoản trùng',
            'email': 'not-an-email',
            'password': 'K9!rVx-26qZ#F',
            'is_active': 'on',
        })

        self.assertEqual(response.status_code, 200)
        self.assertIn('username', response.context['form'].errors)
        self.assertIn('email', response.context['form'].errors)
        self.assertEqual(get_user_model().objects.filter(username=self.admin.username).count(), 1)

    def test_user_edit_get_does_not_create_profile(self):
        user = get_user_model().objects.create_user('profileless', password='K9!rVx-26qZ#F')
        self.client.force_login(self.admin)

        response = self.client.get(reverse('user_edit', args=[user.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertFalse(UserProfile.objects.filter(user=user).exists())

    def test_user_edit_validates_password_and_keeps_existing_password(self):
        user = get_user_model().objects.create_user('password-change', password='K9!rVx-26qZ#F')
        UserProfile.objects.create(user=user, full_name='Password Change', unit=self.unit)
        self.client.force_login(self.admin)

        response = self.client.post(reverse('user_edit', args=[user.pk]), {
            'username': user.username,
            'full_name': 'Password Change',
            'email': '',
            'password': '123',
            'unit': self.unit.pk,
            'is_active': 'on',
        })

        user.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertTrue(user.check_password('K9!rVx-26qZ#F'))
        self.assertIn('password', response.context['form'].errors)

    def test_user_edit_saves_roles_and_audits_role_change(self):
        role = Group.objects.create(name='Điều phối')
        user = get_user_model().objects.create_user('role-change', password='K9!rVx-26qZ#F')
        self.client.force_login(self.admin)

        response = self.client.post(reverse('user_edit', args=[user.pk]), {
            'username': user.username,
            'full_name': 'Role Change',
            'email': '',
            'password': '',
            'roles': [role.pk],
            'is_active': 'on',
        })

        self.assertEqual(response.status_code, 302)
        self.assertIn(role, user.groups.all())
        self.assertTrue(
            SystemAuditLog.objects.filter(
                actor=self.admin,
                object_pk=str(user.pk),
                description__icontains='vai trò: Điều phối',
            ).exists()
        )

    def test_user_cannot_deactivate_self(self):
        self.client.force_login(self.admin)

        response = self.client.post(reverse('user_edit', args=[self.admin.pk]), {
            'username': self.admin.username,
            'full_name': '',
            'email': self.admin.email,
            'password': '',
            'is_active': '',
        })

        self.admin.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertTrue(self.admin.is_active)
        self.assertContains(response, 'không thể tự khóa')

    def test_last_user_admin_cannot_remove_own_admin_role(self):
        role = Group.objects.create(name='User administrators')
        permission = Permission.objects.get(
            content_type__app_label='auth',
            codename='change_user',
        )
        role.permissions.add(permission)
        administrator = get_user_model().objects.create_user(
            'group-admin',
            password='K9!rVx-26qZ#F',
        )
        administrator.groups.add(role)
        self.admin.is_active = False
        self.admin.save(update_fields=['is_active'])
        self.client.force_login(administrator)

        response = self.client.post(reverse('user_edit', args=[administrator.pk]), {
            'username': administrator.username,
            'full_name': '',
            'email': '',
            'password': '',
            'is_active': 'on',
        })

        administrator.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertIn(role, administrator.groups.all())
        self.assertContains(response, 'quản trị viên cuối cùng')

    def test_bulk_status_updates_profile_and_writes_audit_log(self):
        user = get_user_model().objects.create_user('bulk-target', password='K9!rVx-26qZ#F')
        profile = UserProfile.objects.create(user=user, full_name='Bulk Target', is_active=True)
        self.client.force_login(self.admin)

        response = self.client.post(reverse('user_bulk_action'), {
            'action': 'deactivate',
            'user_ids': [user.pk],
        })

        user.refresh_from_db()
        profile.refresh_from_db()
        self.assertRedirects(response, reverse('user_list'))
        self.assertFalse(user.is_active)
        self.assertFalse(profile.is_active)
        self.assertTrue(
            SystemAuditLog.objects.filter(
                actor=self.admin,
                object_pk=str(user.pk),
                description='Tài khoản được tạm khóa.',
            ).exists()
        )

    def test_bulk_cannot_deactivate_current_admin(self):
        self.client.force_login(self.admin)

        response = self.client.post(reverse('user_bulk_action'), {
            'action': 'deactivate',
            'user_ids': [self.admin.pk],
        })

        self.admin.refresh_from_db()
        self.assertRedirects(response, reverse('user_list'))
        self.assertTrue(self.admin.is_active)

    def test_invalid_user_filters_do_not_raise_server_error(self):
        self.client.force_login(self.admin)

        response = self.client.get(reverse('user_list'), {'status': 'unknown', 'unit': 'bad'})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Bộ lọc không hợp lệ')
        self.assertEqual(len(response.context['users']), 0)

    def test_administrator_can_save_system_configuration(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse('system_settings'), {
            'system_name': 'Quản lý phương tiện',
            'organization_name': 'Công an tỉnh mẫu',
            'support_email': 'support@example.local',
            'maintenance_alert_days': 21,
            'inspection_alert_days': 14,
            'fuel_deviation_percent': 12,
        })

        self.assertRedirects(response, reverse('system_settings'))
        configuration = SystemConfiguration.objects.get(pk=1)
        self.assertEqual(configuration.maintenance_alert_days, 21)
        self.assertEqual(configuration.inspection_alert_days, 14)
        self.assertEqual(configuration.fuel_deviation_percent, 12)
        self.assertEqual(configuration.updated_by, self.admin)
        audit = SystemAuditLog.objects.get(
            actor=self.admin,
            model_name='system configuration',
            object_pk='1',
        )
        self.assertIn('Tên hệ thống', audit.description)
        self.assertIn('Quản lý phương tiện', audit.description)
        settings_page = self.client.get(reverse('system_settings'))
        self.assertContains(settings_page, 'mailto:support@example.local')
        self.assertContains(settings_page, 'min="1"')

    def test_opening_settings_does_not_create_or_modify_configuration(self):
        SystemConfiguration.objects.filter(pk=1).delete()
        self.client.force_login(self.admin)

        response = self.client.get(reverse('system_settings'))

        self.assertEqual(response.status_code, 200)
        self.assertFalse(SystemConfiguration.objects.filter(pk=1).exists())
        self.assertContains(response, 'Hệ thống quản lý phương tiện ô tô')

    def test_saved_branding_is_used_in_other_pages(self):
        configuration = SystemConfiguration.objects.get(pk=1)
        configuration.system_name = 'Đội xe công vụ'
        configuration.organization_name = 'Cơ quan kiểm thử'
        configuration.save()
        self.client.force_login(self.admin)

        response = self.client.get(reverse('user_list'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'CƠ QUAN KIỂM THỬ')
        self.assertContains(response, 'ĐỘI XE CÔNG VỤ')

    def test_saving_without_changes_does_not_update_metadata(self):
        self.client.force_login(self.admin)
        data = {
            'system_name': 'Hệ thống quản lý phương tiện ô tô',
            'organization_name': 'Công an tỉnh',
            'support_email': '',
            'maintenance_alert_days': 30,
            'inspection_alert_days': 30,
            'fuel_deviation_percent': 10,
        }

        response = self.client.post(reverse('system_settings'), data)

        self.assertEqual(response.status_code, 302)
        self.assertIsNone(SystemConfiguration.objects.get(pk=1).updated_by)
        self.assertContains(self.client.get(reverse('system_settings')), 'Không có thay đổi mới để lưu')

    def test_invalid_alert_threshold_is_not_saved(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse('system_settings'), {
            'system_name': 'Quản lý phương tiện',
            'organization_name': 'Công an tỉnh mẫu',
            'support_email': 'invalid-email',
            'maintenance_alert_days': 500,
            'inspection_alert_days': 14,
            'fuel_deviation_percent': 101,
        })

        self.assertEqual(response.status_code, 200)
        configuration = SystemConfiguration.objects.get(pk=1)
        self.assertEqual(configuration.maintenance_alert_days, 30)
        self.assertEqual(configuration.inspection_alert_days, 30)
        self.assertEqual(configuration.fuel_deviation_percent, 10)
        self.assertIsNone(configuration.updated_by)
        self.assertIn('support_email', response.context['form'].errors)
        self.assertIn('maintenance_alert_days', response.context['form'].errors)
        self.assertIn('fuel_deviation_percent', response.context['form'].errors)

    def test_non_admin_cannot_open_system_configuration(self):
        user = get_user_model().objects.create_user('regular', password='Test123!')
        self.client.force_login(user)

        response = self.client.get(reverse('system_settings'))

        self.assertEqual(response.status_code, 302)

    def test_non_admin_cannot_change_system_configuration(self):
        user = get_user_model().objects.create_user('regular-settings', password='Test123!')
        self.client.force_login(user)

        response = self.client.post(reverse('system_settings'), {
            'system_name': 'Unauthorized change',
            'organization_name': 'Unauthorized',
            'support_email': '',
            'maintenance_alert_days': 1,
            'inspection_alert_days': 1,
            'fuel_deviation_percent': 0,
        })

        self.assertEqual(response.status_code, 302)
        self.assertNotEqual(
            SystemConfiguration.objects.get(pk=1).system_name,
            'Unauthorized change',
        )

    def test_user_changes_are_audited_and_searchable(self):
        self.client.force_login(self.admin)
        self.client.post(reverse('user_create'), {
            'username': 'audited-user',
            'full_name': 'Người dùng được ghi nhật ký',
            'email': 'audited@example.local',
            'password': 'K9!rVx-26qZ#F',
            'unit': self.unit.id,
            'employee_code': 'CB-099',
        })

        audit = SystemAuditLog.objects.filter(
            actor=self.admin,
            object_repr__icontains='audited-user',
        ).first()
        self.assertIsNotNone(audit)
        self.assertNotIn('Test123!', audit.description)
        response = self.client.get(reverse('system_audit_log'), {'q': 'audited-user'})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'audited-user')

    def test_non_admin_cannot_read_audit_log(self):
        user = get_user_model().objects.create_user('regular-audit', password='Test123!')
        self.client.force_login(user)

        response = self.client.get(reverse('system_audit_log'))

        self.assertEqual(response.status_code, 302)

    def test_audit_log_filters_by_date_module_action_actor_and_search(self):
        today = timezone.localdate()
        matching = SystemAuditLog.objects.create(
            actor=self.admin,
            action=SystemAuditLog.Action.CREATE,
            app_label=SystemAuditLog.Module.ACCOUNTS,
            model_name='Vehicle',
            object_pk='VH-100',
            object_repr='Xe thử nghiệm',
            description='Đã tạo hồ sơ phương tiện',
            ip_address='192.0.2.10',
        )
        old_log = SystemAuditLog.objects.create(
            actor=self.admin,
            action=SystemAuditLog.Action.UPDATE,
            app_label=SystemAuditLog.Module.FINANCE,
            model_name='FuelAllocation',
            object_pk='FA-10',
            object_repr='Cấp phát nhiên liệu',
            description='Đã cập nhật',
            ip_address='192.0.2.11',
        )
        old_log.created_at = timezone.now() - timedelta(days=2)
        old_log.save(update_fields=['created_at'])
        self.client.force_login(self.admin)

        response = self.client.get(reverse('system_audit_log'), {
            'q': '192.0.2.10',
            'start': today.isoformat(),
            'end': today.isoformat(),
            'app': SystemAuditLog.Module.ACCOUNTS,
            'action': SystemAuditLog.Action.CREATE,
            'actor': self.admin.pk,
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context['logs'].object_list), [matching])

    def test_invalid_audit_filter_returns_no_logs_instead_of_unfiltered_data(self):
        SystemAuditLog.objects.create(
            actor=self.admin,
            action=SystemAuditLog.Action.CREATE,
            app_label=SystemAuditLog.Module.ACCOUNTS,
            model_name='User',
            object_pk='1',
            object_repr='Sensitive audit row',
            description='Test record',
        )
        today = timezone.localdate()
        self.client.force_login(self.admin)

        response = self.client.get(reverse('system_audit_log'), {
            'start': (today + timedelta(days=1)).isoformat(),
            'end': today.isoformat(),
        })

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['form'].non_field_errors())
        self.assertEqual(response.context['logs'].paginator.count, 0)
        self.assertNotContains(response, 'Sensitive audit row')

    def test_audit_pagination_preserves_active_filters(self):
        SystemAuditLog.objects.bulk_create([
            SystemAuditLog(
                actor=self.admin,
                action=SystemAuditLog.Action.UPDATE,
                app_label=SystemAuditLog.Module.ACCOUNTS,
                model_name='User',
                object_pk=str(index),
                object_repr=f'Filtered audit row {index}',
                description='target-entry',
            )
            for index in range(25)
        ])
        self.client.force_login(self.admin)

        response = self.client.get(reverse('system_audit_log'), {
            'q': 'target-entry',
            'app': SystemAuditLog.Module.ACCOUNTS,
            'page': 2,
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['logs'].number, 2)
        self.assertContains(response, 'q=target-entry&amp;app=accounts&amp;page=1')


class LogoutAccessControlTests(TestCase):
    """Kiểm thử hồi quy D-03 theo mục 5.4 của báo cáo kiểm thử."""

    def setUp(self):
        self.admin = get_user_model().objects.create_superuser(
            'logout-admin', 'logout@example.local', 'Test123!'
        )
        self.client.force_login(self.admin)

    def test_logout_via_get_returns_405_and_session_remains(self):
        """D-03: GET /admin/logout/ phải trả 405 Method Not Allowed và không kết thúc phiên."""
        response = self.client.get('/admin/logout/')
        self.assertEqual(response.status_code, 405)

        # Phiên vẫn còn hiệu lực: truy cập trang yêu cầu đăng nhập vẫn thành công
        response = self.client.get(reverse('user_list'))
        self.assertEqual(response.status_code, 200)
