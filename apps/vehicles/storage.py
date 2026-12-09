from django.conf import settings
from django.core.files.storage import FileSystemStorage
from django.utils.deconstruct import deconstructible


@deconstructible
class VehicleDocumentStorage(FileSystemStorage):
    def __init__(self):
        super().__init__(
            location=settings.BASE_DIR / 'private_uploads' / 'vehicle_documents',
            base_url=None,
        )

    def url(self, name):
        raise ValueError('Vehicle documents are private and must be served by the authorized download view.')
