from django import forms
from django.contrib import admin, messages
from django.db import transaction
from django.shortcuts import redirect

from .access import ThrottledAdminLoginForm
from .forms import vin_form_field
from .models import Agent, Car, CarPhoto, Customer, FailedLogin, Manager, Reservation, Sale

# The admin login counts wrong tries the same way as the site login.
admin.site.login_form = ThrottledAdminLoginForm


class CarPhotoInline(admin.TabularInline):
    model = CarPhoto
    extra = 0
    fields = ("image", "is_primary", "position", "caption")


@admin.register(Manager)
class ManagerAdmin(admin.ModelAdmin):
    list_display = ("name", "email", "phone", "is_active", "date_joined")
    list_filter = ("is_active",)
    search_fields = ("name", "email", "phone")


@admin.register(Agent)
class AgentAdmin(admin.ModelAdmin):
    list_display = ("name", "manager", "email", "phone", "is_active", "user")
    list_filter = ("manager", "is_active")
    search_fields = ("name", "email", "phone")
    list_select_related = ("manager", "user")

    def get_readonly_fields(self, request, obj=None):
        # Which login an agent uses decides what that person can see, so only a superuser sets it.
        if request.user.is_superuser:
            return ()
        return ("user",)


@admin.register(Customer)
class CustomerAdmin(admin.ModelAdmin):
    list_display = ("name", "agent", "phone", "email", "created_at")
    list_filter = ("agent",)
    search_fields = ("name", "email", "phone")
    list_select_related = ("agent",)


class CarAdminForm(forms.ModelForm):
    """Reserved is not offered. A car with an old Reserved label opens as Available."""

    vin = vin_form_field()

    class Meta:
        model = Car
        fields = "__all__"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["status"].choices = [
            (Car.Status.AVAILABLE, Car.Status.AVAILABLE.label),
            (Car.Status.SOLD, Car.Status.SOLD.label),
        ]
        if self.instance.status == Car.Status.RESERVED:
            self.initial["status"] = Car.Status.AVAILABLE


class ShownStatusFilter(admin.SimpleListFilter):
    """Filters on the status people see: a current reservation is Reserved, an old label is not."""

    title = "status"
    parameter_name = "shown_status"

    def lookups(self, request, model_admin):
        return Car.Status.choices

    def queryset(self, request, queryset):
        if self.value() in Car.Status.values:
            shown = Car.objects.with_reservation().filter(shown_status=self.value())
            return queryset.filter(pk__in=shown.values("pk"))
        return queryset


@admin.register(Car)
class CarAdmin(admin.ModelAdmin):
    form = CarAdminForm
    list_display = ("vin", "make", "model", "year", "price", "shown_status_label", "color")
    list_filter = (ShownStatusFilter, "make", "agents")
    search_fields = ("vin", "make", "model")
    filter_horizontal = ("agents",)
    inlines = (CarPhotoInline,)

    def get_queryset(self, request):
        return super().get_queryset(request).with_reservation()

    @admin.display(description="Status")
    def shown_status_label(self, obj):
        return Car.Status(obj.shown_status).label

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        # Lock the car for the whole edit, as the car form does, so a sale recorded
        # between validation and save can't be overwritten.
        with transaction.atomic():
            if object_id is not None and str(object_id).isdecimal():
                Car.objects.select_for_update().filter(pk=object_id).first()
            return super().changeform_view(request, object_id, form_url, extra_context)


@admin.register(CarPhoto)
class CarPhotoAdmin(admin.ModelAdmin):
    list_display = ("car", "is_primary", "position", "caption", "uploaded_at")
    list_filter = ("is_primary",)
    search_fields = ("car__vin", "car__make", "car__model", "caption")


@admin.register(Sale)
class SaleAdmin(admin.ModelAdmin):
    list_display = ("car", "customer", "agent", "sale_price", "sold_at", "is_cancelled")
    list_filter = ("agent", "sold_at")
    search_fields = ("car__vin", "car__make", "car__model", "customer__name", "agent__name")
    list_select_related = ("car", "customer", "agent")
    date_hierarchy = "sold_at"
    cancellation_fields = ("cancelled_at", "cancelled_by", "cancel_reason")
    # Remembered when a sale is recorded. Staff never edit these.
    remembered_agent_fields = ("previous_agent", "previous_agent_recorded", "given_agent")

    def get_readonly_fields(self, request, obj=None):
        # A sale can't move to another car once recorded. Cancellation and the remembered agent
        # are set only by the service, so those fields are read-only here.
        system_fields = (*self.cancellation_fields, *self.remembered_agent_fields)
        if obj is not None:
            return ("car", *system_fields)
        return system_fields

    def has_delete_permission(self, request, obj=None):
        # Sales are never deleted: they are cancelled instead, which keeps the history.
        return False

    def has_change_permission(self, request, obj=None):
        # A cancelled sale can be viewed but not changed, superusers included.
        if obj is not None and obj.is_cancelled:
            return False
        return super().has_change_permission(request, obj)

    @admin.display(boolean=True, description="Cancelled")
    def is_cancelled(self, obj):
        return obj.is_cancelled

    def save_model(self, request, obj, form, change):
        # The admin login that records a new sale; it is recorded on a hold the sale ends.
        if not change:
            obj.recorded_by = request.user
        super().save_model(request, obj, form, change)

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        # Lock order as in cancel_sale: the car row, then the sale row, held until the save
        # commits. The form is validated under these locks, so a sale or cancel that committed
        # first is seen. Cancellation is checked here, after the locks.
        with transaction.atomic():
            if object_id is not None and _is_pk(str(object_id)):
                car_id = Sale.objects.filter(pk=object_id).values_list("car_id", flat=True).first()
                if car_id is not None:
                    Car.objects.select_for_update().filter(pk=car_id).first()
                    locked = Sale.objects.select_for_update().filter(pk=object_id).first()
                    if locked is not None and locked.is_cancelled and request.method == "POST":
                        messages.error(
                            request,
                            "This sale was cancelled, so it cannot be changed. Nothing was saved.",
                        )
                        return redirect(request.path)
            elif object_id is None and request.method == "POST":
                # The car is locked before the form is validated, so a sale made meanwhile is seen.
                posted_car = request.POST.get("car", "")
                if _is_pk(posted_car):
                    Car.objects.select_for_update().filter(pk=posted_car).first()
            return super().changeform_view(request, object_id, form_url, extra_context)


def _is_pk(value):
    # Digits only, and few enough to fit the database integer. Anything else is left for the
    # form to reject, rather than failing in the database.
    return value.isdecimal() and len(value) <= 18


@admin.register(Reservation)
class ReservationAdmin(admin.ModelAdmin):
    """Reservations are shown for the record. They are made, extended and released on the site."""

    list_display = ("car", "customer", "agent", "end_date", "ended_how", "reserved_at")
    list_filter = ("ended_how", "agent")
    search_fields = ("car__vin", "car__make", "car__model", "customer__name")
    list_select_related = ("car", "customer", "agent")
    ordering = ("-reserved_at",)

    def get_readonly_fields(self, request, obj=None):
        return [field.name for field in self.model._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(FailedLogin)
class FailedLoginAdmin(admin.ModelAdmin):
    # A login blocked after wrong tries is cleared by deleting its rows here.
    list_display = ("username", "failed_at", "blocked_until")
    search_fields = ("username",)
    ordering = ("-failed_at",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
