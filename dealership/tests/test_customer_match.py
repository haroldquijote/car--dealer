"""Customers already in the system: phone and email matching, and the agent and manager flows."""

from django import forms
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from dealership.access import DUPLICATE_AGENT_MESSAGE, DUPLICATE_MANAGER_MESSAGE
from dealership.forms import CustomerForm
from dealership.models import Agent, Customer, Manager, normalize_phone

from .helpers import make_login


class NormalizePhoneTests(SimpleTestCase):
    def test_every_way_of_typing_a_philippine_mobile_matches(self):
        for typed in (
            "0917 123 4567",
            "0917-123-4567",
            "(0917) 123 4567",
            "0917.123.4567",
            "+63 917 123 4567",
            "+63-917-123-4567",
            "+63 (917) 123-4567",
            "63917 123 4567",
            "917 123 4567",
            "09171234567",
        ):
            with self.subTest(typed=typed):
                self.assertEqual(normalize_phone(typed), "09171234567")

    def test_landline_in_international_form_matches_the_local_form(self):
        self.assertEqual(normalize_phone("+63 2 8123 4567"), "0281234567")
        self.assertEqual(normalize_phone("(02) 8123-4567"), "0281234567")

    def test_more_typed_forms_of_a_philippine_number_match(self):
        for typed in (
            "+63 0917 123 4567",
            "+63 (0) 917 123 4567",
            "0063 917 123 4567",
            "\uff10\uff19\uff11\uff17 \uff11\uff12\uff13 \uff14\uff15\uff16\uff17",
            "+63 \uff10\uff19\uff11\uff17-123-4567",
        ):
            with self.subTest(typed=typed):
                self.assertEqual(normalize_phone(typed), "09171234567")

    def test_blank_gives_blank(self):
        self.assertEqual(normalize_phone(""), "")
        self.assertEqual(normalize_phone("   "), "")
        self.assertEqual(normalize_phone(None), "")


class DuplicateLookupTests(TestCase):
    def setUp(self):
        super().setUp()
        self.maria = Manager.objects.create(name="Maria Santos")
        self.ben = Agent.objects.create(manager=self.maria, name="Ben Cruz")
        self.existing = Customer.objects.create(
            name="Carlo Ramos",
            agent=self.ben,
            phone="0917-123-4567",
            email="Carlo@Example.com",
        )

    def matches(self, **kwargs):
        return Customer.objects.duplicates_of(**kwargs).exists()

    def test_phone_matches_however_it_is_typed(self):
        self.assertTrue(self.matches(phone="+63 917 123 4567"))
        self.assertTrue(self.matches(phone="(0917) 123 4567"))
        self.assertTrue(self.matches(phone="63917-123-4567"))

    def test_a_different_number_does_not_match(self):
        self.assertFalse(self.matches(phone="0917 123 4568"))

    def test_email_matches_ignoring_case_and_spaces(self):
        self.assertTrue(self.matches(email="carlo@example.com"))
        self.assertTrue(self.matches(email=" CARLO@EXAMPLE.COM "))

    def test_blank_phone_or_email_matches_nothing(self):
        Customer.objects.create(name="No Contact")
        self.assertFalse(self.matches(phone="", email=""))
        self.assertFalse(self.matches(phone="   ", email=""))

    def test_a_customer_never_matches_itself(self):
        self.assertFalse(
            Customer.objects.duplicates_of(
                phone="0917 123 4567",
                email="carlo@example.com",
                exclude_pk=self.existing.pk,
            ).exists()
        )


class CustomerMatchFlowTests(TestCase):
    def setUp(self):
        super().setUp()
        self.maria = Manager.objects.create(name="Maria Santos")
        self.ben = Agent.objects.create(manager=self.maria, name="Ben Cruz", user=make_login("ben"))
        self.ana = Agent.objects.create(
            manager=self.maria, name="Ana Reyes", user=make_login("ana")
        )
        self.manager_user = make_login("maria", manager=True)
        self.existing = Customer.objects.create(
            name="Liza Mercado",
            agent=self.ben,
            phone="0917 123 4567",
            email="liza@example.com",
        )
        self.add_url = reverse("dealership:customer_create")

    def fields(self, **overrides):
        data = {
            "name": "Nina Cruz",
            "email": "",
            "phone": "0917 999 0000",
            "address": "Quezon City",
            "notes": "",
            "agent": "",
        }
        data.update(overrides)
        return data

    def test_agent_is_refused_a_customer_with_the_same_phone_and_learns_nothing(self):
        self.client.force_login(self.ana.user)
        response = self.client.post(self.add_url, self.fields(phone="+63 917-123-4567", agent=""))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, DUPLICATE_AGENT_MESSAGE)
        self.assertNotContains(response, "Liza")
        self.assertNotContains(response, "Ben Cruz")
        self.assertFalse(Customer.objects.filter(name="Nina Cruz").exists())

    def test_agent_is_refused_the_same_email_in_capitals(self):
        self.client.force_login(self.ana.user)
        response = self.client.post(self.add_url, self.fields(phone="", email="LIZA@EXAMPLE.COM"))
        self.assertContains(response, DUPLICATE_AGENT_MESSAGE)
        self.assertFalse(Customer.objects.filter(name="Nina Cruz").exists())

    def test_agent_cannot_override_the_check(self):
        self.client.force_login(self.ana.user)
        response = self.client.post(
            self.add_url,
            self.fields(phone="0917 123 4567", allow_duplicate="1"),
        )
        self.assertContains(response, DUPLICATE_AGENT_MESSAGE)
        self.assertNotContains(response, 'name="allow_duplicate"')
        self.assertFalse(Customer.objects.filter(name="Nina Cruz").exists())

    def test_manager_is_warned_and_the_typed_values_are_kept(self):
        self.client.force_login(self.manager_user)
        response = self.client.post(
            self.add_url,
            self.fields(phone="0917 123 4567", address="Pasig", agent=str(self.ana.pk)),
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, DUPLICATE_MANAGER_MESSAGE)
        self.assertContains(response, 'name="allow_duplicate"')
        self.assertContains(response, 'value="Nina Cruz"')
        self.assertContains(response, 'value="0917 123 4567"')
        self.assertContains(response, "Pasig")
        self.assertFalse(Customer.objects.filter(name="Nina Cruz").exists())

    def test_manager_can_save_anyway_from_the_same_form(self):
        self.client.force_login(self.manager_user)
        response = self.client.post(
            self.add_url,
            self.fields(phone="0917 123 4567", agent=str(self.ana.pk), allow_duplicate="1"),
        )
        customer = Customer.objects.get(name="Nina Cruz")
        self.assertRedirects(response, reverse("dealership:customer_detail", args=[customer.pk]))
        self.assertEqual(customer.agent, self.ana)

    def test_manager_warning_is_not_skipped_without_the_button(self):
        self.client.force_login(self.manager_user)
        self.client.post(self.add_url, self.fields(phone="0917 123 4567", agent=""))
        self.assertFalse(Customer.objects.filter(name="Nina Cruz").exists())

    def test_a_new_number_is_accepted(self):
        self.client.force_login(self.ana.user)
        response = self.client.post(self.add_url, self.fields())
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Customer.objects.get(name="Nina Cruz").agent, self.ana)

    def test_saving_an_unchanged_customer_does_not_match_itself(self):
        self.client.force_login(self.ben.user)
        response = self.client.post(
            reverse("dealership:customer_edit", args=[self.existing.pk]),
            {
                "name": "Liza Mercado",
                "email": "liza@example.com",
                "phone": "0917 123 4567",
                "address": "",
                "notes": "",
            },
        )
        self.assertEqual(response.status_code, 302)

    def test_agent_cannot_move_a_number_onto_another_customer(self):
        mine = Customer.objects.create(name="Pedro Santos", agent=self.ben, phone="0918 000 1111")
        self.client.force_login(self.ben.user)
        response = self.client.post(
            reverse("dealership:customer_edit", args=[mine.pk]),
            {"name": "Pedro Santos", "phone": "+63 917 123 4567", "email": ""},
        )
        self.assertContains(response, DUPLICATE_AGENT_MESSAGE)
        mine.refresh_from_db()
        self.assertEqual(mine.phone, "0918 000 1111")

    def test_agent_edit_needs_a_phone_or_an_email(self):
        self.client.force_login(self.ben.user)
        response = self.client.post(
            reverse("dealership:customer_edit", args=[self.existing.pk]),
            {"name": "Liza Mercado", "phone": "", "email": ""},
        )
        self.assertContains(response, "Enter a phone number or an email address.")

    def test_form_is_built_for_the_agent_with_only_its_own_agent(self):
        form = CustomerForm(user=self.ana.user)
        self.assertIsInstance(form.fields["agent"].widget, forms.HiddenInput)
        self.assertEqual(list(form.fields["agent"].queryset), [self.ana])
        self.assertEqual(form.instance.agent, self.ana)


class TypedPhoneThroughTheAgentFormTests(TestCase):
    """The same number, typed in other forms, is still refused for an agent."""

    def setUp(self):
        super().setUp()
        self.maria = Manager.objects.create(name="Maria Santos")
        self.ben = Agent.objects.create(manager=self.maria, name="Ben Cruz")
        self.ana = Agent.objects.create(
            manager=self.maria, name="Ana Reyes", user=make_login("ana")
        )
        Customer.objects.create(name="Liza Mercado", agent=self.ben, phone="0917 123 4567")
        self.client.force_login(self.ana.user)

    def test_every_typed_form_is_refused_and_nothing_is_saved(self):
        typed_forms = (
            "+63 0917 123 4567",
            "+63 (0) 917 123 4567",
            "0063 917 123 4567",
            "\uff10\uff19\uff11\uff17 \uff11\uff12\uff13 \uff14\uff15\uff16\uff17",
            "+63 917-123-4567",
        )
        for index, typed in enumerate(typed_forms):
            with self.subTest(typed=typed):
                name = f"Typed Form {index}"
                response = self.client.post(
                    reverse("dealership:customer_create"),
                    {"name": name, "phone": typed, "agent": str(self.ana.pk)},
                )
                self.assertContains(response, DUPLICATE_AGENT_MESSAGE)
                self.assertFalse(Customer.objects.filter(name=name).exists())
