from unittest import mock

from django.test import SimpleTestCase
from storages.backends.s3 import S3Storage

from config.storage import media_storage


class MediaStorageTests(SimpleTestCase):
    def test_no_bucket_keeps_photos_on_disk(self):
        storage = media_storage("", "ap-northeast-1")
        self.assertEqual(storage["BACKEND"], "django.core.files.storage.FileSystemStorage")

    def test_bucket_gives_signed_private_links(self):
        options = media_storage("example-bucket", "ap-northeast-1")["OPTIONS"]
        fake = {"AWS_ACCESS_KEY_ID": "test", "AWS_SECRET_ACCESS_KEY": "test"}
        with mock.patch.dict("os.environ", fake):
            url = S3Storage(**options).url("cars/2026/01/front.jpg")
        self.assertIn("X-Amz-Signature=", url)
        self.assertIn("X-Amz-Expires=600", url)
        self.assertIn("ap-northeast-1", url)
