from django.contrib import admin

from .models import SystemConfiguration, Unit, UserProfile
from .signals import record_system_configuration_change


@admin.register(Unit)
class UnitAdmin(admin.ModelAdmin):
    list_display = ('code', 'name', 'parent', 'is_active')
    search_fields = ('code', 'name')


@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):
    list_display = ('full_name', 'user', 'unit', 'is_active')
    list_filter = ('unit', 'is_active')


@admin.register(SystemConfiguration)
class SystemConfigurationAdmin(admin.ModelAdmin):
    list_display = ('system_name', 'organization_name', 'updated_by', 'updated_at')
    readonly_fields = ('updated_by', 'updated_at')

    def save_model(self, request, obj, form, change):
        created = not change
        changes = []
        if created:
            changes.extend(
                f'{form.fields[field_name].label}: — → {form.cleaned_data[field_name]}'
                for field_name in form.changed_data
            )
        else:
            for field_name in form.changed_data:
                old_value = form.initial.get(field_name)
                new_value = form.cleaned_data[field_name]
                old_display = str(old_value) if old_value not in ('', None) else '—'
                new_display = str(new_value) if new_value not in ('', None) else '—'
                changes.append(
                    f'{form.fields[field_name].label}: {old_display} → {new_display}'
                )
        if change and not form.changed_data:
            return
        obj.updated_by = request.user
        super().save_model(request, obj, form, change)
        if form.changed_data:
            record_system_configuration_change(
                obj,
                request.user,
                request.META.get('REMOTE_ADDR'),
                changes,
                created=created,
            )

    def has_add_permission(self, request):
        return not SystemConfiguration.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False
