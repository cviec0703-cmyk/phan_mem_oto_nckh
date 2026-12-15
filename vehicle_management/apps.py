from django.contrib.admin.apps import AdminConfig


class TransportationAdminConfig(AdminConfig):
    default_site = 'apps.accounts.custom_admin.TransportationAdminSite'
