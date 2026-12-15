from .models import SystemConfiguration


def system_configuration(request):
    configuration = SystemConfiguration.objects.filter(pk=1).first()
    if configuration is None:
        configuration = SystemConfiguration()
    return {'system_configuration': configuration}

def admin_account_identity(request):
    user = request.user
    if not user.is_authenticated:
        return {'display_name': 'cán bộ', 'position': 'Cán bộ quản lý'}

    profile = getattr(user, 'profile', None)
    display_name = (
        profile.full_name if profile and profile.full_name
        else user.get_full_name() or user.username
    )
    position = profile.position if profile and profile.position else 'Cán bộ quản lý'
    return {'display_name': display_name, 'position': position}
