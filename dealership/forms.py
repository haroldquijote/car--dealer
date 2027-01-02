from django import forms
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.forms import inlineformset_factory

from .access import (
    DUPLICATE_AGENT_MESSAGE,
    DUPLICATE_MANAGER_MESSAGE,
    is_manager,
    recording_agent,
    reservations_blocking_agent,
)
from .models import (
    RESERVED_FOR_OTHER_MESSAGE,
    Agent,
    Car,
    CarPhoto,
    Customer,
    Sale,
    normalize_phone,
)


def vin_form_field():
    """The VIN input for the car form and the admin. The rules are in Car.clean_fields.

    No max length here: a browser maxlength would cut a pasted VIN that has spaces at its ends,
    and the model check then gives the clear message. Spaces at the ends are removed.
    """
    return forms.CharField(label="VIN", widget=forms.TextInput(attrs={"autocomplete": "off"}))


class CarForm(forms.ModelForm):
    vin = vin_form_field()

    class Meta:
        model = Car
        fields = [
            "vin",
            "make",
            "model",
            "year",
            "price",
            "color",
            "mileage",
            "status",
            "description",
            "agents",
        ]
        labels = {"vin": "VIN"}
        widgets = {
            "agents": forms.CheckboxSelectMultiple,
            "description": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Active agents, plus any already assigned to this car, so editing keeps them.
        queryset = Agent.objects.filter(is_active=True)
        if self.instance.pk:
            queryset = Agent.objects.filter(
                Q(is_active=True) | Q(pk__in=self.instance.agents.values("pk"))
            )
        self.fields["agents"].queryset = queryset
        self._set_status_choices()

    def _set_status_choices(self):
        status = self.fields["status"]
        has_sale = (
            self.instance.pk is not None
            and Sale.objects.active().filter(car_id=self.instance.pk).exists()
        )
        if has_sale:
            # Locked: the car stays Sold, and the only choice says so.
            status.choices = [(Car.Status.SOLD, Car.Status.SOLD.label)]
            status.help_text = "This car has a sale, so it stays Sold."
            status.error_messages = {
                **status.error_messages,
                "invalid_choice": (
                    "This car has been sold, so its status stays Sold. "
                    "Save again to keep your other changes. Any new photos must be "
                    "chosen again before saving."
                ),
            }
            return
        # Reserved is not offered: a car is Reserved only while a reservation holds it. A car
        # with an old Reserved label shows as Available here, so saving other details is fine.
        # A blank choice means a car marked Sold without a sale must be corrected on save,
        # rather than silently taking the first option.
        status.choices = [
            ("", "---------"),
            (Car.Status.AVAILABLE, Car.Status.AVAILABLE.label),
        ]
        status.error_messages = {
            **status.error_messages,
            "invalid_choice": "Choose Available. Only a sale can mark a car as Sold.",
        }
        if self.instance.status == Car.Status.RESERVED:
            self.initial["status"] = Car.Status.AVAILABLE
        if self.instance.status == Car.Status.SOLD:
            status.help_text = "This car is marked Sold but has no sale. Choose Available."

    def _update_errors(self, errors):
        # When the status field has its own error, the model rule on the same field would
        # add a second message for the same problem, so that repeat is dropped.
        if self.has_error("status") and hasattr(errors, "error_dict"):
            remaining = {
                field: messages
                for field, messages in errors.message_dict.items()
                if field != "status"
            }
            if not remaining:
                return
            errors = forms.ValidationError(remaining)
        super()._update_errors(errors)


class CarPhotoForm(forms.ModelForm):
    def _get_validation_exclusions(self):
        # One main photo per car is checked by the formset, which sees every photo.
        # Checked one photo at a time, replacing the main photo is always rejected.
        return super()._get_validation_exclusions() | {"is_primary"}


class BaseCarPhotoFormSet(forms.BaseInlineFormSet):
    def save(self, commit=True):
        with transaction.atomic():
            if commit:
                self._release_main_photo()
            return super().save(commit)

    def _release_main_photo(self):
        # The database allows one main photo per car at every step, so the old one
        # must give up the flag before another photo is saved with it.
        chosen = next(
            (
                form.instance.pk
                for form in self.forms
                if form.cleaned_data.get("is_primary") and not form.cleaned_data.get("DELETE")
            ),
            None,
        )
        self.instance.photos.filter(is_primary=True).exclude(pk=chosen).update(is_primary=False)

    def clean(self):
        super().clean()
        if any(self.errors):
            return
        primaries = 0
        for form in self.forms:
            if not form.cleaned_data or form.cleaned_data.get("DELETE"):
                continue
            if form.cleaned_data.get("is_primary"):
                primaries += 1
        if primaries > 1:
            raise forms.ValidationError("Only one photo per car can be marked as primary.")


CarPhotoFormSet = inlineformset_factory(
    Car,
    CarPhoto,
    form=CarPhotoForm,
    formset=BaseCarPhotoFormSet,
    fields=("image", "is_primary", "caption", "position"),
    extra=1,
    can_delete=True,
)


class CustomerForm(forms.ModelForm):
    class Meta:
        model = Customer
        fields = ["name", "email", "phone", "address", "notes", "agent"]
        widgets = {
            "address": forms.Textarea(attrs={"rows": 2}),
            "notes": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.is_manager = is_manager(user)
        # Set for an agent login: the customer is always recorded under that agent.
        self.own_agent = recording_agent(user)
        # Set when a manager is warned about a match and may press "Save anyway".
        self.duplicate_warning = False
        if self.own_agent is not None:
            # Fixed to the login. The field stays, hidden and limited to this agent, so that a
            # form naming another agent is refused rather than quietly changed.
            agent_field = self.fields["agent"]
            agent_field.queryset = Agent.objects.filter(pk=self.own_agent.pk)
            agent_field.required = False
            agent_field.widget = forms.HiddenInput()
            self.initial["agent"] = self.own_agent.pk
            if self.instance.pk is None:
                self.instance.agent = self.own_agent
            return
        if not self.is_manager:
            # No role, no choices. The middleware stops this login first; this is a second layer.
            self.fields["agent"].queryset = Agent.objects.none()
            return
        # Active agents, plus the customer's current agent, so editing keeps them.
        self.fields["agent"].queryset = Agent.objects.filter(
            Q(is_active=True) | Q(pk=self.instance.agent_id)
        )

    def clean(self):
        cleaned = super().clean()
        if self.errors:
            return cleaned
        if self.own_agent is not None:
            cleaned["agent"] = self.own_agent
        phone = cleaned.get("phone", "")
        email = (cleaned.get("email") or "").strip()
        if self.own_agent is not None and not (normalize_phone(phone) or email):
            raise ValidationError("Enter a phone number or an email address.")
        self._check_duplicates(phone, email)
        return cleaned

    def _check_duplicates(self, phone, email):
        matches = Customer.objects.duplicates_of(
            phone=phone, email=email, exclude_pk=self.instance.pk
        )
        if not matches.exists():
            return
        # The message never says who the other customer is or whose they are.
        if self.own_agent is not None:
            raise ValidationError(DUPLICATE_AGENT_MESSAGE)
        # Family members can share a number, so a manager may save anyway. Only a manager's
        # "allow_duplicate" is honoured; the view shows that button only to managers.
        if self.is_manager and self.data.get("allow_duplicate") == "1":
            return
        self.duplicate_warning = True
        raise ValidationError(DUPLICATE_MANAGER_MESSAGE)


class CancelSaleForm(forms.Form):
    reason = forms.CharField(
        label="Reason for cancelling",
        widget=forms.Textarea(attrs={"rows": 3}),
    )


SOLD_CAR_MESSAGE = "This car is already marked as sold."


def _is_sold_car_id(value):
    text = "" if value is None else str(value)
    # Digits only and few enough for the database; anything else is not a car.
    if not (text.isdecimal() and len(text) <= 18):
        return False
    return Car.objects.filter(pk=text, status=Car.Status.SOLD).exists()


class SaleCarField(forms.ModelChoiceField):
    """A car is choosable only while it is free, so a car sold after the form was shown
    would read as "not a valid choice". Report that case as sold instead."""

    # Set by SaleForm for an agent login: the agent whose cars this field offers.
    agent = None

    def to_python(self, value):
        try:
            return super().to_python(value)
        except forms.ValidationError:
            if _is_sold_car_id(value):
                raise forms.ValidationError(SOLD_CAR_MESSAGE, code="sold") from None
            # Held for someone else's customer, on a car assigned to this agent: say so. Any other
            # car the agent may not pick keeps the generic refusal.
            if _is_held_car_for_agent(value, self.agent):
                raise forms.ValidationError(RESERVED_FOR_OTHER_MESSAGE, code="reserved") from None
            raise


def _is_held_car_for_agent(value, agent):
    text = "" if value is None else str(value)
    if agent is None or not (text.isdecimal() and len(text) <= 18):
        return False
    return (
        agent.cars.filter(pk=text)
        .exclude(status=Car.Status.SOLD)
        .filter(pk__in=reservations_blocking_agent(agent).values("car_id"))
        .exists()
    )


class ReserveForm(forms.Form):
    """Hold a car for a customer. An agent's form is fixed to itself; a manager picks an agent
    assigned to the car."""

    customer = forms.ModelChoiceField(queryset=Customer.objects.none())
    agent = forms.ModelChoiceField(queryset=Agent.objects.none())

    def __init__(self, *args, car, user, **kwargs):
        super().__init__(*args, **kwargs)
        own_agent = recording_agent(user)
        self.own_agent = own_agent
        if own_agent is not None:
            self.fields["customer"].queryset = own_agent.customers.all()
            agent_field = self.fields["agent"]
            agent_field.queryset = Agent.objects.filter(pk=own_agent.pk)
            agent_field.required = False
            agent_field.widget = forms.HiddenInput()
            self.initial["agent"] = own_agent.pk
        elif is_manager(user):
            self.fields["customer"].queryset = Customer.objects.all()
            self.fields["agent"].queryset = car.agents.filter(is_active=True)

    def clean(self):
        cleaned = super().clean()
        if self.own_agent is not None and not self.errors:
            cleaned["agent"] = self.own_agent
        return cleaned


class ExtendReservationForm(forms.Form):
    end_date = forms.DateField(
        label="New end date",
        widget=forms.DateInput(attrs={"type": "date"}),
    )


def _cars_an_agent_may_sell(agent):
    """The agent's cars that are not sold, and not held for someone who is not its customer."""
    held_for_others = reservations_blocking_agent(agent).filter(car_id=OuterRef("pk"))
    return (
        agent.cars.exclude(status=Car.Status.SOLD)
        .annotate(held_for_other=Exists(held_for_others))
        .filter(held_for_other=False)
    )


class SaleForm(forms.ModelForm):
    # Declared so the sold message applies; the choices are narrowed in __init__.
    car = SaleCarField(queryset=Car.objects.all())

    class Meta:
        model = Sale
        fields = ["car", "customer", "agent", "sale_price", "sold_at"]
        widgets = {
            "sold_at": forms.DateTimeInput(
                attrs={"type": "datetime-local"},
                format="%Y-%m-%dT%H:%M",
            ),
        }

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        # Set for an agent login: the sale is recorded under that agent, for its own customers and
        # cars. The agent field accepts only that agent, so a form naming another is refused.
        own_agent = recording_agent(user)
        self.own_agent = own_agent
        if own_agent is not None:
            # The agent is fixed to the login: hidden, and it accepts only this agent.
            agent_field = self.fields["agent"]
            agent_field.queryset = Agent.objects.filter(pk=own_agent.pk)
            agent_field.required = False
            agent_field.widget = forms.HiddenInput()
            self.initial["agent"] = own_agent.pk
            self.fields["car"].queryset = _cars_an_agent_may_sell(own_agent)
            self.fields["car"].agent = own_agent
            self.fields["customer"].queryset = own_agent.customers.all()
        elif is_manager(user):
            self.fields["car"].queryset = Car.objects.exclude(status=Car.Status.SOLD)
            self.fields["agent"].queryset = Agent.objects.filter(is_active=True)
        else:
            # No role, no choices. The middleware stops this login first; this is a second layer.
            for name in ("car", "customer", "agent"):
                self.fields[name].queryset = self.fields[name].queryset.none()
        self.fields["sold_at"].input_formats = [
            "%Y-%m-%dT%H:%M",
            *self.fields["sold_at"].input_formats,
        ]

    def clean(self):
        cleaned = super().clean()
        if self.own_agent is not None and not self.errors:
            cleaned["agent"] = self.own_agent
        sale_price = cleaned.get("sale_price")
        if sale_price is not None and sale_price <= 0:
            self.add_error("sale_price", "Sale price must be greater than zero.")
        return cleaned
