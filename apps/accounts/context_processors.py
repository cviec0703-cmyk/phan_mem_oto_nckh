from .models import SystemConfiguration


def system_configuration(request):
    configuration = SystemConfiguration.objects.filter(pk=1).first()
    if configuration is None:
        configuration = SystemConfiguration()
    return {'system_configuration': configuration}
