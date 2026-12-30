from django.contrib import admin
from django.db import transaction

from .models import Agent, Car, CarPhoto, Customer, Manager, Sale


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
    list_display = ("name", "manager", "email", "phone", "is_active")
    list_filter = ("manager", "is_active")
    search_fields = ("name", "email", "phone")
    list_select_related = ("manager",)


@admin.register(Customer)
class CustomerAdmin(admin.ModelAdmin):
    list_display = ("name", "agent", "phone", "email", "created_at")
    list_filter = ("agent",)
    search_fields = ("name", "email", "phone")
    list_select_related = ("agent",)


@admin.register(Car)
class CarAdmin(admin.ModelAdmin):
    list_display = ("vin", "make", "model", "year", "price", "status", "color")
    list_filter = ("status", "make", "agents")
    search_fields = ("vin", "make", "model")
    filter_horizontal = ("agents",)
    inlines = (CarPhotoInline,)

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
    list_display = ("car", "customer", "agent", "sale_price", "sold_at")
    list_filter = ("agent", "sold_at")
    search_fields = ("car__vin", "car__make", "car__model", "customer__name", "agent__name")
    list_select_related = ("car", "customer", "agent")
    date_hierarchy = "sold_at"
