import tempfile
from io import BytesIO

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from PIL import Image


def make_image(name="car.jpg", color="red"):
    buffer = BytesIO()
    Image.new("RGB", (20, 20), color).save(buffer, format="JPEG")
    return SimpleUploadedFile(name, buffer.getvalue(), content_type="image/jpeg")


def formset_management(prefix="photos", total=0, initial=0):
    return {
        f"{prefix}-TOTAL_FORMS": str(total),
        f"{prefix}-INITIAL_FORMS": str(initial),
        f"{prefix}-MIN_NUM_FORMS": "0",
        f"{prefix}-MAX_NUM_FORMS": "1000",
    }


class TempMediaMixin:
    def setUp(self):
        super().setUp()
        media_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(media_dir.cleanup)
        override = override_settings(MEDIA_ROOT=media_dir.name)
        override.enable()
        self.addCleanup(override.disable)
