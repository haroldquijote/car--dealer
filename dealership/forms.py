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


class SaleForm(forms.ModelForm):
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
