from django import forms
from django.forms import inlineformset_factory

from .models import Car, CarPhoto, Customer, Sale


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


class BaseCarPhotoFormSet(forms.BaseInlineFormSet):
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
        self.fields["sold_at"].input_formats = [
            "%Y-%m-%dT%H:%M",
            *self.fields["sold_at"].input_formats,
        ]

    def clean(self):
        cleaned = super().clean()
        car = cleaned.get("car")
        agent = cleaned.get("agent")
        if car and agent and not car.agents.filter(pk=agent.pk).exists():
            self.add_error("agent", "This agent is not allowed to sell the selected car.")
        sale_price = cleaned.get("sale_price")
        if sale_price is not None and sale_price <= 0:
            self.add_error("sale_price", "Sale price must be greater than zero.")
        return cleaned
