from unittest import mock

from django.test import SimpleTestCase

from config.sentry import init_sentry, scrub


class SentryTests(SimpleTestCase):
    def test_off_without_a_dsn(self):
        with mock.patch("sentry_sdk.init") as init:
            init_sentry("")
        init.assert_not_called()

    def test_request_details_are_removed(self):
        event = {
            "request": {"url": "https://example.com/customers/new/", "data": {"email": "a@b.com"}},
            "user": {"id": 1},
        }
        cleaned = scrub(event, {})
        self.assertEqual(cleaned, {"request": {"url": "https://example.com/customers/new/"}})
