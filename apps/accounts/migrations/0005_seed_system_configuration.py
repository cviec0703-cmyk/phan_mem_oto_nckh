from django.db import migrations


def create_default_configuration(apps, schema_editor):
    configuration_model = apps.get_model('accounts', 'SystemConfiguration')
    configuration_model.objects.using(schema_editor.connection.alias).get_or_create(pk=1)


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0004_systemauditlog'),
    ]

    operations = [
        migrations.RunPython(create_default_configuration, migrations.RunPython.noop),
    ]
