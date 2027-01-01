from django.urls import path

from . import views

app_name = "dealership"

urlpatterns = [
    path("healthz/", views.healthz, name="healthz"),
    path("", views.dashboard, name="home"),
    path("cars/", views.car_list, name="car_list"),
    path("cars/new/", views.car_create, name="car_create"),
    path("cars/<int:pk>/", views.car_detail, name="car_detail"),
    path("cars/<int:pk>/edit/", views.car_edit, name="car_edit"),
    path("cars/<int:pk>/reserve/", views.car_reserve, name="car_reserve"),
    path(
        "reservations/<int:pk>/extend/",
        views.reservation_extend,
        name="reservation_extend",
    ),
    path(
        "reservations/<int:pk>/release/",
        views.reservation_release,
        name="reservation_release",
    ),
    path("sales/", views.sale_list, name="sale_list"),
    path("sales/new/", views.sale_create, name="sale_create"),
    path("sales/<int:pk>/", views.sale_detail, name="sale_detail"),
    path("sales/<int:pk>/cancel/", views.sale_cancel, name="sale_cancel"),
    path("customers/", views.customer_list, name="customer_list"),
    path("customers/new/", views.customer_create, name="customer_create"),
    path("customers/<int:pk>/", views.customer_detail, name="customer_detail"),
    path("customers/<int:pk>/edit/", views.customer_edit, name="customer_edit"),
]
