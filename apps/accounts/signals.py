from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from .audit_context import get_audit_request_context
from .models import SystemAuditLog, SystemConfiguration


IGNORED_APP_LABELS = {'admin', 'contenttypes', 'sessions'}


def record_model_change(instance, action):
    app_label = instance._meta.app_label
    if app_label in IGNORED_APP_LABELS or isinstance(instance, SystemAuditLog):
        return
    if app_label == 'auth':
        app_label = SystemAuditLog.Module.ACCOUNTS

    actor, ip_address = get_audit_request_context()
    if actor is None:
        return

    object_repr = str(instance)[:300]
    model_name = instance._meta.verbose_name
    action_label = dict(SystemAuditLog.Action.choices)[action]
    SystemAuditLog.objects.create(
        actor=actor,
        action=action,
        app_label=app_label,
        model_name=str(model_name)[:100],
        object_pk=str(instance.pk)[:100],
        object_repr=object_repr,
        description=f'{action_label} {model_name}: {object_repr}'[:500],
        ip_address=ip_address,
    )


def record_system_configuration_change(configuration, actor, ip_address, changes, created=False):
    action = SystemAuditLog.Action.CREATE if created else SystemAuditLog.Action.UPDATE
    verb = 'Tạo cấu hình hệ thống' if created else 'Cập nhật cấu hình hệ thống'
    details = '; '.join(changes)
    SystemAuditLog.objects.create(
        actor=actor,
        action=action,
        app_label=SystemAuditLog.Module.ACCOUNTS,
        model_name=str(configuration._meta.verbose_name)[:100],
        object_pk=str(configuration.pk),
        object_repr=str(configuration)[:300],
        description=(f'{verb}; {details}.' if details else verb)[:500],
        ip_address=ip_address or None,
    )


@receiver(post_save)
def audit_model_save(sender, instance, created, raw=False, **kwargs):
    if raw or isinstance(instance, SystemConfiguration):
        return
    action = SystemAuditLog.Action.CREATE if created else SystemAuditLog.Action.UPDATE
    record_model_change(instance, action)


@receiver(post_delete)
def audit_model_delete(sender, instance, **kwargs):
    record_model_change(instance, SystemAuditLog.Action.DELETE)
