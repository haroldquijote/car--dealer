import tempfile
from io import BytesIO

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from PIL import Image


def make_login(username, *, manager=False):
    """A login with the password "pass12345". A manager is in the Managers group."""
    user = get_user_model().objects.create_user(username, password="pass12345")
    if manager:
        group, _ = Group.objects.get_or_create(name="Managers")
        user.groups.add(group)
    return user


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
