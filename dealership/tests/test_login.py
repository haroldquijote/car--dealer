"""Failed-login limit (site and admin), the removed reset pages, and password change."""

from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.db.models import F
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from dealership.access import record_failed_login
from dealership.models import Agent, FailedLogin, Manager

from .helpers import make_login

PASSWORD = "pass12345"
WRONG = "not-the-password"
BLOCKED = "Too many wrong tries. Wait 15 minutes and try again."


class LoginLimitMixin:
    def attempt(self, username, password=WRONG):
        return self.client.post(reverse("login"), {"username": username, "password": password})

    def fail_times(self, count, username="ana"):
        for _ in range(count):
            self.attempt(username)

    def age_every_row(self, minutes):
        FailedLogin.objects.update(
            failed_at=F("failed_at") - timedelta(minutes=minutes),
            blocked_until=F("blocked_until") - timedelta(minutes=minutes),
        )


class SiteLoginLimitTests(LoginLimitMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.user = make_login("ana", manager=True)

    def test_sixth_try_is_refused_even_with_the_right_password(self):
        self.fail_times(5)
        response = self.attempt("ana", PASSWORD)
        self.assertContains(response, BLOCKED)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_five_wrong_tries_are_allowed_and_the_right_one_logs_in(self):
        self.fail_times(4)
        response = self.attempt("ana", PASSWORD)
        self.assertRedirects(response, reverse("dealership:home"), fetch_redirect_response=False)

    def test_login_works_again_after_fifteen_minutes(self):
        self.fail_times(5)
        self.age_every_row(16)
        response = self.attempt("ana", PASSWORD)
        self.assertRedirects(response, reverse("dealership:home"), fetch_redirect_response=False)

    def test_still_blocked_just_before_fifteen_minutes(self):
        self.fail_times(5)
        self.age_every_row(14)
        self.assertContains(self.attempt("ana", PASSWORD), BLOCKED)

    def test_a_correct_login_clears_the_count(self):
        self.fail_times(4)
        self.attempt("ana", PASSWORD)
        self.client.logout()
        self.assertEqual(FailedLogin.objects.count(), 0)
        self.fail_times(4)
        response = self.attempt("ana", PASSWORD)
        self.assertRedirects(response, reverse("dealership:home"), fetch_redirect_response=False)

    def test_refused_tries_are_not_counted(self):
        self.fail_times(5)
        self.fail_times(3)
        self.assertEqual(FailedLogin.objects.count(), 5)

    def test_message_is_the_same_whether_or_not_the_name_exists(self):
        self.fail_times(5, username="ana")
        existing = self.attempt("ana")
        self.fail_times(5, username="nobody-here")
        unknown = self.attempt("nobody-here")
        self.assertContains(existing, BLOCKED)
        self.assertContains(unknown, BLOCKED)

    def test_other_usernames_are_not_blocked(self):
        self.fail_times(5, username="ana")
        make_login("ben")
        response = self.attempt("ben", PASSWORD)
        self.assertRedirects(response, reverse("dealership:home"), fetch_redirect_response=False)

    def test_upper_and_lower_case_share_one_count(self):
        self.fail_times(3, username="Ana")
        self.fail_times(2, username="ANA")
        self.assertContains(self.attempt("ana", PASSWORD), BLOCKED)

    def test_old_rows_are_removed_when_a_new_one_is_written(self):
        FailedLogin.objects.create(
            username="old-name", failed_at=timezone.now() - timedelta(hours=2)
        )
        self.fail_times(1)
        self.assertFalse(FailedLogin.objects.filter(username="old-name").exists())
        self.assertEqual(FailedLogin.objects.count(), 1)

    def test_failed_logins_store_the_name_but_never_the_password(self):
        self.fail_times(1)
        row = FailedLogin.objects.get()
        self.assertEqual(row.username, "ana")
        stored = " ".join(str(value) for value in (row.username, row.failed_at))
        self.assertNotIn(WRONG, stored)
        self.assertNotIn(PASSWORD, stored)

    def test_record_keeps_every_write(self):
        for _ in range(10):
            record_failed_login("ana")
        self.assertEqual(FailedLogin.objects.filter(username="ana").count(), 10)


class BlockLengthTests(LoginLimitMixin, TestCase):
    """A block lasts 15 minutes from the 5th wrong try made within 15 minutes."""

    def setUp(self):
        super().setUp()
        make_login("ana", manager=True)
        self.now = timezone.now()

    def at(self, minutes):
        return mock.patch(
            "dealership.access.timezone.now",
            return_value=self.now + timedelta(minutes=minutes),
        )

    def test_one_old_try_and_four_now_block_for_a_full_fifteen_minutes(self):
        FailedLogin.objects.create(username="ana", failed_at=self.now - timedelta(minutes=14))
        with self.at(0):
            for _ in range(4):
                self.attempt("ana")
            self.assertContains(self.attempt("ana", PASSWORD), BLOCKED)
        for minutes in (2, 14):
            with self.subTest(minutes=minutes), self.at(minutes):
                self.assertContains(self.attempt("ana", PASSWORD), BLOCKED)
        with self.at(15):
            response = self.attempt("ana", PASSWORD)
        self.assertRedirects(response, reverse("dealership:home"), fetch_redirect_response=False)

    def test_tries_made_while_blocked_do_not_extend_the_block(self):
        with self.at(0):
            self.fail_times(5)
        with self.at(10):
            self.fail_times(3)
        with self.at(15):
            response = self.attempt("ana", PASSWORD)
        self.assertRedirects(response, reverse("dealership:home"), fetch_redirect_response=False)


class BlankPasswordTests(LoginLimitMixin, TestCase):
    """A blank password is neither a wrong try nor a right one: it must not clear the count."""

    def setUp(self):
        super().setUp()
        self.admin_user = get_user_model().objects.create_superuser(
            "root", "root@example.com", PASSWORD
        )
        make_login("ana", manager=True)

    def test_site_login_blank_password_does_not_clear_the_count(self):
        self.fail_times(4)
        self.attempt("ana", "")
        self.assertEqual(FailedLogin.objects.filter(username="ana").count(), 4)
        self.attempt("ana")
        self.assertContains(self.attempt("ana", PASSWORD), BLOCKED)

    def test_admin_login_blank_password_does_not_clear_the_count(self):
        for _ in range(4):
            self.client.post(reverse("admin:login"), {"username": "root", "password": WRONG})
        self.client.post(reverse("admin:login"), {"username": "root", "password": ""})
        self.client.post(reverse("admin:login"), {"username": "root", "password": WRONG})
        response = self.client.post(
            reverse("admin:login"), {"username": "root", "password": PASSWORD}
        )
        self.assertContains(response, BLOCKED)
        self.assertNotIn("_auth_user_id", self.client.session)


class LongUsernameTests(LoginLimitMixin, TestCase):
    def test_a_username_that_grows_when_lowercased_is_cut_to_the_column_length(self):
        name = "\u0130" * 150  # lowercases to two characters each, which would overflow 150
        response = self.attempt(name)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(FailedLogin.objects.exists())
        for row in FailedLogin.objects.all():
            self.assertLessEqual(len(row.username), 150)


class AdminLoginLimitTests(LoginLimitMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.admin_user = get_user_model().objects.create_superuser(
            "root", "root@example.com", PASSWORD
        )

    def admin_attempt(self, password):
        return self.client.post(reverse("admin:login"), {"username": "root", "password": password})

    def test_admin_login_refuses_the_sixth_try(self):
        for _ in range(5):
            self.admin_attempt(WRONG)
        response = self.admin_attempt(PASSWORD)
        self.assertContains(response, BLOCKED)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_admin_tries_and_site_tries_share_one_count(self):
        self.fail_times(5, username="root")
        response = self.admin_attempt(PASSWORD)
        self.assertContains(response, BLOCKED)

    def test_admin_login_works_after_fifteen_minutes(self):
        for _ in range(5):
            self.admin_attempt(WRONG)
        self.age_every_row(16)
        response = self.admin_attempt(PASSWORD)
        self.assertEqual(response.status_code, 302)
        self.assertIn("_auth_user_id", self.client.session)

    def test_a_correct_admin_login_clears_the_count(self):
        for _ in range(4):
            self.admin_attempt(WRONG)
        self.assertEqual(self.admin_attempt(PASSWORD).status_code, 302)
        self.assertEqual(FailedLogin.objects.count(), 0)

    def test_admin_login_page_offers_no_reset_link(self):
        response = self.client.get(reverse("admin:login"))
        self.assertNotContains(response, "Forgotten")
        self.assertNotContains(response, "password_reset")

    def test_superuser_clears_a_block_in_the_admin(self):
        make_login("ana", manager=True)
        self.fail_times(5)
        self.assertContains(self.attempt("ana", PASSWORD), BLOCKED)
        self.client.force_login(self.admin_user)
        ids = list(FailedLogin.objects.values_list("pk", flat=True))
        response = self.client.post(
            reverse("admin:dealership_failedlogin_changelist"),
            {"action": "delete_selected", "_selected_action": ids, "post": "yes"},
        )
        self.assertEqual(response.status_code, 302)
        self.client.logout()
        response = self.attempt("ana", PASSWORD)
        self.assertRedirects(response, reverse("dealership:home"), fetch_redirect_response=False)

    def test_failed_login_rows_cannot_be_added_or_edited_in_the_admin(self):
        self.client.force_login(self.admin_user)
        self.assertEqual(
            self.client.get(reverse("admin:dealership_failedlogin_add")).status_code, 403
        )


class PasswordPagesTests(TestCase):
    def test_forgot_password_pages_are_gone(self):
        for path in (
            "/accounts/password_reset/",
            "/accounts/password_reset/done/",
            "/accounts/reset/MQ/set-password/",
            "/accounts/reset/done/",
        ):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 404)

    def test_login_page_has_no_forgot_password_link(self):
        response = self.client.get(reverse("login"))
        self.assertNotContains(response, "Forgot")
        self.assertNotContains(response, "password_reset")

    def test_login_and_logout_still_work(self):
        make_login("ana", manager=True)
        response = self.client.post(reverse("login"), {"username": "ana", "password": PASSWORD})
        self.assertEqual(response.status_code, 302)
        response = self.client.post(reverse("logout"))
        self.assertRedirects(response, reverse("login"), fetch_redirect_response=False)

    def test_a_manager_can_change_their_password(self):
        user = make_login("maria", manager=True)
        self.client.force_login(user)
        response = self.client.post(
            reverse("password_change"),
            {
                "old_password": PASSWORD,
                "new_password1": "a-new-pass-987",
                "new_password2": "a-new-pass-987",
            },
        )
        self.assertRedirects(
            response, reverse("password_change_done"), fetch_redirect_response=False
        )
        self.client.logout()
        response = self.client.post(
            reverse("login"), {"username": "maria", "password": "a-new-pass-987"}
        )
        self.assertEqual(response.status_code, 302)

    def test_an_agent_can_change_their_password(self):
        user = make_login("ana")
        Agent.objects.create(manager=Manager.objects.create(name="Maria"), name="Ana", user=user)
        self.client.force_login(user)
        response = self.client.post(
            reverse("password_change"),
            {
                "old_password": PASSWORD,
                "new_password1": "a-new-pass-987",
                "new_password2": "a-new-pass-987",
            },
        )
        self.assertEqual(response.status_code, 302)
