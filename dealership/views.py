from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.db.models import Count, Q, Sum
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render

from .forms import CancelSaleForm, CarForm, CarPhotoFormSet, CustomerForm, SaleForm
from .models import Car, Customer, Sale
from .services import cancel_sale, create_sale, is_manager


def healthz(request):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
    except DatabaseError:
        return JsonResponse({"status": "error"}, status=503)
    return JsonResponse({"status": "ok"})


@login_required
def dashboard(request):
    counts = {status: 0 for status in Car.Status.values}
    for row in Car.objects.values("status").annotate(total=Count("id")):
        counts[row["status"]] = row["total"]
    stock_value = (
        Car.objects.filter(status=Car.Status.AVAILABLE).aggregate(total=Sum("price"))["total"] or 0
    )
    recent_sales = Sale.objects.active().select_related("car", "customer", "agent")[:5]
    return render(
        request,
        "dealership/home.html",
        {"counts": counts, "stock_value": stock_value, "recent_sales": recent_sales},
    )


@login_required
def car_list(request):
    cars = Car.objects.prefetch_related("agents", "photos")
    query = request.GET.get("q", "").strip()
    status = request.GET.get("status", "").strip()
    if query:
        cars = cars.filter(
            Q(make__icontains=query)
            | Q(model__icontains=query)
            | Q(vin__icontains=query)
            | Q(color__icontains=query)
        )
    if status in Car.Status.values:
        cars = cars.filter(status=status)
    return render(
        request,
        "dealership/car_list.html",
        {
            "cars": cars,
            "query": query,
            "status": status,
            "status_choices": Car.Status.choices,
        },
    )


@login_required
def car_detail(request, pk):
    car = get_object_or_404(Car.objects.prefetch_related("photos", "agents"), pk=pk)
    photos = list(car.photos.all())
    # Only the sale that counts. A cancelled sale is not shown on the car page.
    sale = car.sales.active().select_related("customer", "agent").first()
    return render(
        request,
        "dealership/car_detail.html",
        {
            "car": car,
            "photos": photos,
            "primary_photo": photos[0] if photos else None,
            "sale": sale,
        },
    )


@login_required
def car_create(request):
    car = Car()
    if request.method == "POST":
        form = CarForm(request.POST, instance=car)
        formset = CarPhotoFormSet(request.POST, request.FILES, instance=car)
        if form.is_valid() and formset.is_valid():
            car = form.save()
            formset.instance = car
            formset.save()
            messages.success(request, "Car saved.")
            return redirect("dealership:car_detail", pk=car.pk)
    else:
        form = CarForm(instance=car)
        formset = CarPhotoFormSet(instance=car)
    return render(
        request,
        "dealership/car_form.html",
        {"form": form, "formset": formset, "car": None},
    )


@login_required
def car_edit(request, pk):
    if request.method == "POST":
        # Lock the car before validating, and hold the lock until the save commits.
        # A sale recorded in between then waits, so the full-row save can't undo it.
        with transaction.atomic():
            car = get_object_or_404(Car.objects.select_for_update(), pk=pk)
            form = CarForm(request.POST, instance=car)
            formset = CarPhotoFormSet(request.POST, request.FILES, instance=car)
            if form.is_valid() and formset.is_valid():
                form.save()
                formset.save()
                messages.success(request, "Car updated.")
                return redirect("dealership:car_detail", pk=car.pk)
    else:
        car = get_object_or_404(Car, pk=pk)
        form = CarForm(instance=car)
        formset = CarPhotoFormSet(instance=car)
    return render(
        request,
        "dealership/car_form.html",
        {"form": form, "formset": formset, "car": car},
    )


@login_required
def sale_list(request):
    sales = Sale.objects.select_related("car", "customer", "agent")
    return render(request, "dealership/sale_list.html", {"sales": sales})


@login_required
def sale_create(request):
    initial = {}
    car_id = request.GET.get("car", "")
    if car_id.isdigit():
        initial["car"] = car_id
    if request.method == "POST":
        form = SaleForm(request.POST)
        if form.is_valid():
            try:
                sale = create_sale(
                    car=form.cleaned_data["car"],
                    customer=form.cleaned_data["customer"],
                    agent=form.cleaned_data["agent"],
                    sale_price=form.cleaned_data["sale_price"],
                    sold_at=form.cleaned_data["sold_at"],
                )
            except ValidationError as failure:
                # Checked again on the locked car, so a sale made since the form was validated
                # is caught here. Shown on the form with the typed values kept.
                _add_model_errors(form, failure)
            else:
                messages.success(request, "Sale recorded.")
                return redirect("dealership:sale_detail", pk=sale.pk)
    else:
        form = SaleForm(initial=initial)
    return render(request, "dealership/sale_form.html", {"form": form})


def _add_model_errors(form, failure):
    """Show a ValidationError from the service on the matching form field, or at the top."""
    if hasattr(failure, "error_dict"):
        for field, errors in failure.error_dict.items():
            target = field if field in form.fields else None
            for error in errors:
                form.add_error(target, error)
    else:
        form.add_error(None, failure)


@login_required
def sale_detail(request, pk):
    sale = get_object_or_404(
        Sale.objects.select_related("car", "customer", "agent", "cancelled_by"), pk=pk
    )
    return render(
        request,
        "dealership/sale_detail.html",
        {
            "sale": sale,
            "primary_photo": sale.car.photos.first(),
            "can_cancel": not sale.is_cancelled and is_manager(request.user),
        },
    )


@login_required
def sale_cancel(request, pk):
    if not is_manager(request.user):
        raise PermissionDenied
    sale = get_object_or_404(Sale.objects.select_related("car", "customer", "agent"), pk=pk)
    error = ""
    if request.method == "POST":
        form = CancelSaleForm(request.POST)
        if form.is_valid():
            try:
                cancel_sale(sale=sale, user=request.user, reason=form.cleaned_data["reason"])
            except ValidationError as failure:
                error = " ".join(failure.messages)
                sale.refresh_from_db()
            else:
                messages.success(request, "Sale cancelled. The car is Available again.")
                return redirect("dealership:sale_detail", pk=sale.pk)
    else:
        form = CancelSaleForm()
    # The same rule cancel_sale applies, previewed here on the customer as it is now.
    outcome = None if sale.is_cancelled else sale.customer_agent_outcome(sale.customer)
    return render(
        request,
        "dealership/sale_cancel.html",
        {"sale": sale, "form": form, "error": error, "outcome": outcome},
    )


@login_required
def customer_list(request):
    customers = Customer.objects.select_related("agent").annotate(
        sale_count=Count("sales", filter=Q(sales__in=Sale.objects.active()))
    )
    return render(request, "dealership/customer_list.html", {"customers": customers})


@login_required
def customer_create(request):
    return _customer_form(request, Customer())


@login_required
def customer_edit(request, pk):
    return _customer_form(request, get_object_or_404(Customer, pk=pk))


def _customer_form(request, customer):
    is_new = customer.pk is None
    form = CustomerForm(request.POST or None, instance=customer)
    if request.method == "POST" and form.is_valid():
        customer = form.save()
        messages.success(request, "Customer saved.")
        return redirect("dealership:customer_detail", pk=customer.pk)
    return render(
        request,
        "dealership/customer_form.html",
        {"form": form, "customer": None if is_new else customer},
    )


@login_required
def customer_detail(request, pk):
    customer = get_object_or_404(Customer.objects.select_related("agent"), pk=pk)
    sales = customer.sales.select_related("car", "agent")
    return render(
        request,
        "dealership/customer_detail.html",
        {"customer": customer, "sales": sales},
    )
