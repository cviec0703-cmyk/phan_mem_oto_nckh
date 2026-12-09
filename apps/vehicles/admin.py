from django.contrib import admin

# Register your models here.
from django.contrib import admin

from .models import Vehicle


@admin.register(Vehicle)
class VehicleAdmin(admin.ModelAdmin):
    list_display = ('code', 'plate_number', 'vehicle_type', 'manufacture_year', 'unit', 'status', 'current_km')
    list_filter = ('status', 'unit', 'vehicle_type')
    search_fields = ('code', 'plate_number', 'brand')
