from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.db.models import Count, Q, Sum
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import dateformat

from .access import (
    agent_is_blocked_from_car,
    can_extend,
    can_release,
    can_see_holder,
    can_see_sale,
    customer_link_check,
    customers_for,
    is_manager,
    manager_required,
    recording_agent,
    releasable_reservations_for,
    sales_for,
)
from .forms import (
    CancelSaleForm,
    CarForm,
    CarPhotoFormSet,
    CustomerForm,
    ExtendReservationForm,
    ReserveForm,
    SaleForm,
)
from .models import Car, Customer, Reservation, Sale
from .search import clean_query, paginate, search_cars, search_customers, search_sales
from .services import cancel_sale, create_sale, extend_reservation, release_reservation, reserve_car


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
    shown = Car.objects.with_reservation()
    for row in shown.values("shown_status").annotate(total=Count("id")).order_by():
        counts[row["shown_status"]] = row["total"]
    stock_value = (
        shown.filter(shown_status=Car.Status.AVAILABLE).aggregate(total=Sum("price"))["total"] or 0
    )
    recent_sales = list(
        sales_for(request.user).active().select_related("car", "customer", "agent")[:5]
    )
    _mark_customer_links(request.user, recent_sales)
    return render(
        request,
        "dealership/home.html",
        {"counts": counts, "stock_value": stock_value, "recent_sales": recent_sales},
    )


def _mark_customer_links(user, sales):
    """Sets sale.customer_link: whether the customer's page can be opened from this sale."""
    opens = customer_link_check(user)
    for sale in sales:
        sale.customer_link = opens(sale.customer)


@login_required
def car_list(request):
    cars = Car.objects.with_reservation().prefetch_related("agents", "photos")
    query = clean_query(request.GET.get("q", ""))
    status = request.GET.get("status", "").strip()
    if status not in Car.Status.values:
        status = ""
    if query:
        cars = search_cars(cars, query)
    if status:
        # Filtered on the status people see, so an old Reserved label is not listed as Reserved.
        cars = cars.filter(shown_status=status)
    # The id breaks ties, so cars with the same time keep one order from page to page.
    paging = paginate(
        cars.order_by("-created_at", "-id"), request.GET.get("page"), {"q": query, "status": status}
    )
    return render(
        request,
        "dealership/car_list.html",
        {
            **paging,
            "cars": list(paging["page"]),
            "query": query,
            "status": status,
            "status_choices": Car.Status.choices,
        },
    )


@login_required
def car_detail(request, pk):
    car = get_object_or_404(
        Car.objects.with_reservation().prefetch_related("photos", "agents"), pk=pk
    )
    photos = list(car.photos.all())
    # Only the sale that counts. A cancelled sale is not shown on the car page.
    sale = car.sales.active().select_related("customer", "agent").first()
    # An agent sees that the car is sold, but the buyer, price and link only for its own sale.
    if sale is not None and not can_see_sale(request.user, sale):
        sale = None
    agent = recording_agent(request.user)
    assigned = agent is not None and car.agents.filter(pk=agent.pk).exists()
    # The same rule as the sale form: an agent may not sell a car held for someone else's customer.
    can_record_sale = car.shown_status != Car.Status.SOLD and (
        is_manager(request.user) or (assigned and not agent_is_blocked_from_car(agent, car))
    )
    held = car.reservations.current().select_related("customer", "agent").first()
    # The holder is shown only where the rules allow it; the dates and the status are for all.
    holder_visible = held is not None and can_see_holder(request.user, held)
    return render(
        request,
        "dealership/car_detail.html",
        {
            "car": car,
            "photos": photos,
            "primary_photo": photos[0] if photos else None,
            "sale": sale,
            "can_record_sale": can_record_sale,
            "held": held,
            "holder_visible": holder_visible,
            "can_reserve_car": held is None
            and car.shown_status != Car.Status.SOLD
            and (is_manager(request.user) or assigned),
            "can_extend": held is not None and can_extend(request.user),
            "can_release": held is not None and can_release(request.user, held),
        },
    )


@login_required
def car_reserve(request, pk):
    car = get_object_or_404(Car, pk=pk)
    form = ReserveForm(request.POST or None, car=car, user=request.user)
    if request.method == "POST" and form.is_valid():
        try:
            reservation = reserve_car(
                car=car,
                customer=form.cleaned_data["customer"],
                agent=form.cleaned_data["agent"],
                user=request.user,
            )
        except PermissionDenied as refusal:
            form.add_error(None, str(refusal))
        except ValidationError as failure:
            # Checked again on the locked car, so a hold made since the form was shown is caught.
            _add_model_errors(form, failure)
        else:
            messages.success(
                request,
                f"Car reserved until {dateformat.format(reservation.end_date, 'M j, Y')}.",
            )
            return redirect("dealership:car_detail", pk=car.pk)
    return render(request, "dealership/car_reserve.html", {"car": car, "form": form})


@login_required
@manager_required
def reservation_extend(request, pk):
    reservation = get_object_or_404(
        Reservation.objects.select_related("car", "customer", "agent"), pk=pk
    )
    form = ExtendReservationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            extend_reservation(
                reservation=reservation,
                end_date=form.cleaned_data["end_date"],
                user=request.user,
            )
        except ValidationError as failure:
            _add_model_errors(form, failure)
        else:
            messages.success(request, "Reservation extended.")
            return redirect("dealership:car_detail", pk=reservation.car_id)
    return render(
        request,
        "dealership/reservation_extend.html",
        {"reservation": reservation, "form": form, "current": reservation.is_current},
    )


@login_required
def reservation_release(request, pk):
    # An agent sees only its own reservations here; another agent's is "not found".
    reservation = get_object_or_404(
        releasable_reservations_for(request.user).select_related("car", "customer", "agent"),
        pk=pk,
    )
    error = ""
    if request.method == "POST":
        try:
            release_reservation(reservation=reservation, user=request.user)
        except PermissionDenied as refusal:
            raise Http404 from refusal
        except ValidationError as failure:
            error = " ".join(failure.messages)
            reservation.refresh_from_db()
        else:
            messages.success(request, "Reservation released. The car is Available again.")
            return redirect("dealership:car_detail", pk=reservation.car_id)
    return render(
        request,
        "dealership/reservation_release.html",
        {"reservation": reservation, "error": error, "current": reservation.is_current},
    )


@login_required
@manager_required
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
@manager_required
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
    query = clean_query(request.GET.get("q", ""))
    sales = sales_for(request.user).select_related("car", "customer", "agent")
    if query:
        sales = search_sales(sales, query)
    paging = paginate(sales.order_by("-sold_at", "-id"), request.GET.get("page"), {"q": query})
    # Only the page on screen is checked for customer links, not every sale.
    page_sales = list(paging["page"])
    _mark_customer_links(request.user, page_sales)
    return render(
        request,
        "dealership/sale_list.html",
        {**paging, "sales": page_sales, "query": query},
    )


@login_required
def sale_create(request):
    initial = {}
    car_id = request.GET.get("car", "")
    if car_id.isdigit():
        initial["car"] = car_id
    # An agent records under its own name: the agent comes from the login, not the form.
    own_agent = recording_agent(request.user)
    if request.method == "POST":
        form = SaleForm(request.POST, user=request.user)
        if form.is_valid():
            agent = own_agent or form.cleaned_data["agent"]
            try:
                sale = create_sale(
                    car=form.cleaned_data["car"],
                    customer=form.cleaned_data["customer"],
                    agent=agent,
                    sale_price=form.cleaned_data["sale_price"],
                    sold_at=form.cleaned_data["sold_at"],
                    user=request.user,
                )
            except ValidationError as failure:
                # Checked again on the locked car, so a sale made since the form was validated
                # is caught here. Shown on the form with the typed values kept.
                _add_model_errors(form, failure)
            else:
                messages.success(request, "Sale recorded.")
                return redirect("dealership:sale_detail", pk=sale.pk)
    else:
        form = SaleForm(initial=initial, user=request.user)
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
    # Another agent's sale is "not found", so its existence is not revealed.
    sale = get_object_or_404(
        sales_for(request.user).select_related("car", "customer", "agent", "cancelled_by"), pk=pk
    )
    return render(
        request,
        "dealership/sale_detail.html",
        {
            "sale": sale,
            "primary_photo": sale.car.photos.first(),
            "can_cancel": not sale.is_cancelled and is_manager(request.user),
            "customer_link": customer_link_check(request.user)(sale.customer),
        },
    )


@login_required
@manager_required
def sale_cancel(request, pk):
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
    query = clean_query(request.GET.get("q", ""))
    customers = customers_for(request.user)
    if query:
        # Searched before the sale count is added, so the count is not changed by a search.
        customers = search_customers(customers, query)
    customers = (
        customers.select_related("agent")
        # Only the sales this login may see, so an agent never counts another agent's sales.
        .annotate(sale_count=Count("sales", filter=Q(sales__in=sales_for(request.user).active())))
        .order_by("name", "id")
    )
    paging = paginate(customers, request.GET.get("page"), {"q": query})
    return render(
        request,
        "dealership/customer_list.html",
        {**paging, "customers": list(paging["page"]), "query": query},
    )


@login_required
def customer_create(request):
    return _customer_form(request, Customer())


@login_required
def customer_edit(request, pk):
    return _customer_form(request, get_object_or_404(customers_for(request.user), pk=pk))


def _customer_form(request, customer):
    is_new = customer.pk is None
    form = CustomerForm(request.POST or None, instance=customer, user=request.user)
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
    customer = get_object_or_404(customers_for(request.user).select_related("agent"), pk=pk)
    # An agent sees only the sales it made to this customer.
    sales = sales_for(request.user).filter(customer=customer).select_related("car", "agent")
    # The holds this customer has now. Only the customer's own page shows them.
    reservations = (
        Reservation.objects.current()
        .filter(customer=customer)
        .select_related("car")
        .order_by("end_date")
    )
    return render(
        request,
        "dealership/customer_detail.html",
        {"customer": customer, "sales": sales, "reservations": reservations},
    )
