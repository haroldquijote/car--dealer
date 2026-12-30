from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import Q
from django.utils import timezone


class Manager(models.Model):
    name = models.CharField(max_length=120)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=30, blank=True)
    date_joined = models.DateTimeField(default=timezone.now)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Agent(models.Model):
    manager = models.ForeignKey(Manager, on_delete=models.PROTECT, related_name="agents")
    name = models.CharField(max_length=120)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=30, blank=True)
    date_joined = models.DateTimeField(default=timezone.now)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Customer(models.Model):
    agent = models.ForeignKey(
        Agent,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="customers",
    )
    name = models.CharField(max_length=120)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=30, blank=True)
    address = models.TextField(blank=True)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Car(models.Model):
    class Status(models.TextChoices):
        AVAILABLE = "available", "Available"
        RESERVED = "reserved", "Reserved"
        SOLD = "sold", "Sold"

    vin = models.CharField(max_length=17, unique=True)
    make = models.CharField(max_length=60)
    model = models.CharField(max_length=60)
    year = models.PositiveSmallIntegerField()
    price = models.DecimalField(max_digits=12, decimal_places=2)
    color = models.CharField(max_length=40, blank=True)
    mileage = models.PositiveIntegerField(default=0)
    status = models.CharField(
        max_length=10,
        choices=Status.choices,
        default=Status.AVAILABLE,
    )
    description = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    agents = models.ManyToManyField(Agent, related_name="cars", blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["status"])]
        constraints = [
            models.CheckConstraint(condition=Q(price__gte=0), name="car_price_non_negative"),
        ]

    def __str__(self):
        return f"{self.year} {self.make} {self.model} ({self.vin})"

    def clean(self):
        # A car is Sold exactly when it has a sale that counts. Check the sales, not the status.
        has_sale = self.pk is not None and Sale.objects.active().filter(car_id=self.pk).exists()
        if has_sale and self.status != Car.Status.SOLD:
            raise ValidationError({"status": "This car has a sale, so its status must stay Sold."})
        if not has_sale and self.status == Car.Status.SOLD:
            raise ValidationError(
                {
                    "status": "Only recording a sale can mark a car as Sold. "
                    "Choose Available or Reserved."
                }
            )


class CarPhoto(models.Model):
    car = models.ForeignKey(Car, on_delete=models.CASCADE, related_name="photos")
    image = models.ImageField(upload_to="cars/%Y/%m/")
    is_primary = models.BooleanField(default=False)
    position = models.PositiveSmallIntegerField(default=0)
    caption = models.CharField(max_length=150, blank=True)
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-is_primary", "position"]
        constraints = [
            models.UniqueConstraint(
                fields=["car"],
                condition=Q(is_primary=True),
                name="one_primary_photo_per_car",
            ),
        ]

    def __str__(self):
        return f"Photo of {self.car}"


class SaleQuerySet(models.QuerySet):
    def active(self):
        """Sales that count: not cancelled. This is the one definition of "has a sale"."""
        return self.filter(cancelled_at__isnull=True)


class Sale(models.Model):
    car = models.ForeignKey(Car, on_delete=models.PROTECT, related_name="sales")
    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name="sales")
    agent = models.ForeignKey(Agent, on_delete=models.PROTECT, related_name="sales")
    sale_price = models.DecimalField(max_digits=12, decimal_places=2)
    sold_at = models.DateTimeField(default=timezone.now)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="cancelled_sales",
    )
    # db_default keeps inserts from code that predates this field working (rolled-back image).
    cancel_reason = models.TextField(blank=True, db_default="")

    objects = SaleQuerySet.as_manager()

    class Meta:
        ordering = ["-sold_at"]
        constraints = [
            models.CheckConstraint(condition=Q(sale_price__gt=0), name="sale_price_positive"),
            models.UniqueConstraint(
                fields=["car"],
                condition=Q(cancelled_at__isnull=True),
                name="one_active_sale_per_car",
            ),
            # Either fully cancelled (who, when and a reason) or not cancelled at all.
            models.CheckConstraint(
                condition=(
                    Q(cancelled_at__isnull=True, cancelled_by__isnull=True, cancel_reason="")
                    | (
                        Q(cancelled_at__isnull=False, cancelled_by__isnull=False)
                        & ~Q(cancel_reason="")
                    )
                ),
                name="sale_cancellation_complete",
            ),
        ]

    def __str__(self):
        return f"{self.car} sold to {self.customer} by {self.agent}"

    @property
    def is_cancelled(self):
        return self.cancelled_at is not None

    def clean(self):
        errors = {}
        # Applies to new and edited sales alike.
        if self.sold_at and self.sold_at > timezone.now():
            errors["sold_at"] = "A sale cannot be dated in the future."
        # Rules for new sales only, so old sales stay editable if assignments change.
        if self._state.adding and self.car_id:
            if self.car.status == Car.Status.SOLD:
                errors["car"] = "This car is already marked as sold."
            if (
                self.agent_id
                and not Agent.objects.filter(pk=self.agent_id, is_active=True).exists()
            ):
                errors["agent"] = "This agent is inactive and cannot record sales."
            elif self.agent_id and not self.car.agents.filter(pk=self.agent_id).exists():
                errors["agent"] = "This agent is not allowed to sell the selected car."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        with transaction.atomic():
            is_new = self._state.adding
            car = self.car
            if is_new:
                # Lock the car row before the sale row is inserted. The car edit takes the
                # same lock first, so the two can't deadlock on PostgreSQL. The locked row is
                # the one checked and written, not the caller's possibly stale copy.
                car = Car.objects.select_for_update().get(pk=self.car_id)
                if car.status == Car.Status.SOLD and not self.is_cancelled:
                    raise ValidationError({"car": "This car is already marked as sold."})
            super().save(*args, **kwargs)
            # Only a sale that counts makes the car Sold. A cancelled sale leaves the car alone,
            # even if the car has since been sold to someone else.
            if not self.is_cancelled:
                if car.status != Car.Status.SOLD:
                    car.status = Car.Status.SOLD
                    car.save(update_fields=["status"])
                self.car.status = Car.Status.SOLD
            if is_new and self.customer.agent_id != self.agent_id:
                self.customer.agent = self.agent
                self.customer.save(update_fields=["agent"])
