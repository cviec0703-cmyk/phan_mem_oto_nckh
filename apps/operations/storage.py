from django.conf import settings
from django.core.files.storage import FileSystemStorage
from django.utils.deconstruct import deconstructible


@deconstructible
class UsageAttachmentStorage(FileSystemStorage):
    def __init__(self):
        super().__init__(
            location=settings.BASE_DIR / 'private_uploads' / 'usage_attachments',
            base_url=None,
        )

    def url(self, name):
        raise ValueError('Usage attachments are private and must be served by the authorized download view.')
