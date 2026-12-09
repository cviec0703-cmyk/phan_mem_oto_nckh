from django.conf import settings
from django.core.files.storage import FileSystemStorage
from django.utils.deconstruct import deconstructible


@deconstructible
class RepairRequestEvidenceStorage(FileSystemStorage):
    def __init__(self):
        super().__init__(
            location=settings.BASE_DIR / 'private_uploads' / 'repair_evidence',
            base_url=None,
        )

    def url(self, name):
        raise ValueError('Repair evidence is private and must use the authorized download view.')
