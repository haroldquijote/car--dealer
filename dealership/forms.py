from django import forms
from django.db import transaction
from django.db.models import Q
from django.forms import inlineformset_factory

from .models import Agent, Car, CarPhoto, Customer, Sale


class CarForm(forms.ModelForm):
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
        # A blank choice means a car marked Sold without a sale must be corrected on save,
        # rather than silently taking the first option.
        status.choices = [
            ("", "---------"),
            (Car.Status.AVAILABLE, Car.Status.AVAILABLE.label),
            (Car.Status.RESERVED, Car.Status.RESERVED.label),
        ]
        status.error_messages = {
            **status.error_messages,
            "invalid_choice": "Choose Available or Reserved. Only a sale can mark a car as Sold.",
        }
        if self.instance.status == Car.Status.SOLD:
            status.help_text = (
                "This car is marked Sold but has no sale. Choose Available or Reserved."
            )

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

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Active agents, plus the customer's current agent, so editing keeps them.
        self.fields["agent"].queryset = Agent.objects.filter(
            Q(is_active=True) | Q(pk=self.instance.agent_id)
        )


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

    def to_python(self, value):
        try:
            return super().to_python(value)
        except forms.ValidationError:
            if _is_sold_car_id(value):
                raise forms.ValidationError(SOLD_CAR_MESSAGE, code="sold") from None
            raise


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

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["car"].queryset = Car.objects.filter(
            status__in=[Car.Status.AVAILABLE, Car.Status.RESERVED]
        )
        self.fields["agent"].queryset = Agent.objects.filter(is_active=True)
        self.fields["sold_at"].input_formats = [
            "%Y-%m-%dT%H:%M",
            *self.fields["sold_at"].input_formats,
        ]

    def clean(self):
        cleaned = super().clean()
        sale_price = cleaned.get("sale_price")
        if sale_price is not None and sale_price <= 0:
            self.add_error("sale_price", "Sale price must be greater than zero.")
        return cleaned
