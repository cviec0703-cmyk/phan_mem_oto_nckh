from django.utils import timezone

from apps.vehicles.models import Vehicle

from .models import TechnicalAlert, TechnicalAssessment, inspection_result_is_passed


def record_inspection_readiness(inspection, actor):
    alerts = TechnicalAlert.objects.filter(
        vehicle=inspection.vehicle,
        source_key__startswith='inspection-record:',
        is_resolved=False,
    )
    resolved_at = timezone.now()
    for alert in alerts:
        alert.is_resolved = True
        alert.resolution_note = 'Đã ghi nhận kết quả đăng kiểm mới.'
        alert.resolved_by = actor
        alert.resolved_at = resolved_at
        alert.save(update_fields=['is_resolved', 'resolution_note', 'resolved_by', 'resolved_at'])
    if inspection_result_is_passed(inspection.result):
        return None

    assessment = TechnicalAssessment.objects.create(
        vehicle=inspection.vehicle,
        condition='Không đạt đăng kiểm',
        is_ready=False,
        note=f'Kết quả đăng kiểm không đạt: {inspection.result}.',
        assessed_by=actor,
    )
    vehicle = Vehicle.objects.select_for_update().get(pk=inspection.vehicle_id)
    if vehicle.status not in (Vehicle.Status.IN_USE, Vehicle.Status.RETIRED):
        vehicle.status = Vehicle.Status.MAINTENANCE
        vehicle.save(update_fields=['status', 'updated_at'])
    return assessment
