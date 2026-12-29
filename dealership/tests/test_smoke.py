from django.test import TestCase
from django.urls import reverse


class SmokeTests(TestCase):
    def test_home_requires_login(self):
        response = self.client.get(reverse("dealership:home"))
        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response["Location"])

    def test_login_page_renders(self):
        response = self.client.get(reverse("login"))
        self.assertEqual(response.status_code, 200)

    def test_healthz_is_public_and_checks_database(self):
        response = self.client.get(reverse("dealership:healthz"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})
