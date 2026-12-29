from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.test import TestCase

from dealership.models import Car, CarPhoto

from .helpers import TempMediaMixin


class MediaAccessTests(TempMediaMixin, TestCase):
    def setUp(self):
        super().setUp()
        car = Car.objects.create(
            vin="JTDB0000000000401", make="Toyota", model="Vios", year=2024, price=1
        )
        photo = CarPhoto(car=car, is_primary=True)
        photo.image.save("front.jpg", ContentFile(b"jpeg-bytes"), save=True)
        self.url = photo.image.url
        self.user = get_user_model().objects.create_user("staff", password="pass12345")

    def test_media_url_points_under_media_path(self):
        self.assertTrue(self.url.startswith("/media/cars/"))

    def test_anonymous_request_is_redirected_to_login(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response["Location"])

    def test_logged_in_staff_can_fetch_photo(self):
        self.client.force_login(self.user)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b"".join(response.streaming_content), b"jpeg-bytes")

    def test_missing_file_returns_404(self):
        self.client.force_login(self.user)
        response = self.client.get("/media/cars/does-not-exist.jpg")
        self.assertEqual(response.status_code, 404)
