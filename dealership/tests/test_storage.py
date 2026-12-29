from unittest import mock
from urllib.parse import urlsplit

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

    def test_photo_links_use_the_bucket_region(self):
        # S3's global address rejects a new Tokyo bucket's signed links.
        options = media_storage("example-bucket", "ap-northeast-1")["OPTIONS"]
        storage = S3Storage(**options, access_key="test", secret_key="test")
        host = urlsplit(storage.url("car_photos/a.jpg")).netloc
        self.assertEqual(host, "example-bucket.s3.ap-northeast-1.amazonaws.com")
