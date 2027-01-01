import re
import unicodedata
from dataclasses import dataclass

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
    # The login this agent signs in with. One login is at most one agent, and one agent at most
    # one login (OneToOne). If the login is deleted, the agent stays and the link is cleared.
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="agent",
    )

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


def normalize_phone(value):
    """Digits only, in the 09XXXXXXXXX form, so 0917..., +63 917..., +63 (0) 917..., 0063 917...
    and full-width digits all match.

    Spaces, dashes and brackets are dropped. A blank value gives "".
    """
    text = unicodedata.normalize("NFKC", value or "")
    digits = re.sub(r"\D", "", text)
    if digits.startswith("0063"):
        # International dialling prefix 00, then the country code.
        digits = digits[2:]
    if digits.startswith("63"):
        national = digits[2:]
        # The trunk 0 is often written after the country code: +63 (0) 917...
        if national.startswith("0"):
            national = national[1:]
        if len(national) in (9, 10):
            digits = "0" + national
    elif len(digits) == 10 and digits.startswith("9"):
        # Mobile number without the leading 0.
        digits = "0" + digits
    return digits


class CustomerQuerySet(models.QuerySet):
    def duplicates_of(self, *, phone="", email="", exclude_pk=None):
        """Customers that share this phone number or this email, ignoring case.

        A blank phone or email matches nothing. `exclude_pk` is the customer being saved, so a
        customer never matches itself.
        """
        phone_digits = normalize_phone(phone)
        email = (email or "").strip()
        if not phone_digits and not email:
            return self.none()
        candidates = self.all()
        if exclude_pk is not None:
            candidates = candidates.exclude(pk=exclude_pk)
        query = Q(pk__in=[])
        if email:
            query |= Q(email__iexact=email)
        if phone_digits:
            same_phone = [
                customer.pk
                for customer in candidates.exclude(phone="").only("pk", "phone")
                if normalize_phone(customer.phone) == phone_digits
            ]
            query |= Q(pk__in=same_phone)
        return candidates.filter(query)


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

    objects = CustomerQuerySet.as_manager()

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


@dataclass(frozen=True)
class CustomerAgentOutcome:
    """What cancelling a sale does to the customer's agent."""

    RETURNS = "returns"  # The customer goes back to `agent`.
    CLEARS = "clears"  # The customer has no agent (`agent` is None).
    STAYS = "stays"  # The customer keeps their current agent, for `reason`.

    kind: str
    agent: "Agent | None"
    reason: str = ""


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
    # The customer's agent from before this sale, read when it was recorded. The flag tells
    # "no agent before" (flag set, field empty) from "not recorded" (flag not set).
    # Staff never edit these.
    previous_agent = models.ForeignKey(
        Agent,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
    )
    previous_agent_recorded = models.BooleanField(default=False, db_default=False)
    # The agent this sale gave the customer, set when it is recorded. Staff can correct `agent`
    # later, but the cancel rule compares with this, so a correction can't change what a
    # cancel does.
    given_agent = models.ForeignKey(
        Agent,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
    )

    objects = SaleQuerySet.as_manager()

    class Meta:
        ordering = ["-sold_at"]
        constraints = [
            models.CheckConstraint(condition=Q(sale_price__gt=0), name="sale_price_positive"),
            # Either nothing is remembered (not recorded), or the given agent is set (recorded).
            models.CheckConstraint(
                condition=(
                    Q(
                        previous_agent_recorded=False,
                        previous_agent__isnull=True,
                        given_agent__isnull=True,
                    )
                    | Q(previous_agent_recorded=True, given_agent__isnull=False)
                ),
                name="sale_previous_agent_only_if_recorded",
            ),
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

    def customer_agent_outcome(self, customer):
        """What cancelling this sale does to `customer`'s agent. The one rule for it.

        The cancel page previews this on the unlocked customer. cancel_sale calls it on the
        customer row it has locked, so the decision uses current data.
        """
        current = customer.agent
        if not self.previous_agent_recorded:
            return CustomerAgentOutcome(
                CustomerAgentOutcome.STAYS,
                current,
                "this sale was recorded before the earlier agent was remembered",
            )
        # Compared with the agent the sale gave, not `agent`, which staff can correct later.
        if customer.agent_id != self.given_agent_id:
            return CustomerAgentOutcome(
                CustomerAgentOutcome.STAYS, current, "their agent was changed after this sale"
            )
        if self.previous_agent_id == self.given_agent_id:
            return CustomerAgentOutcome(
                CustomerAgentOutcome.STAYS, current, "they had the same agent before this sale"
            )
        # Recording order (id), not sold_at, which can be backdated. A later sale that was
        # itself cancelled does not count.
        later = Sale.objects.active().filter(customer_id=customer.pk, pk__gt=self.pk)
        if later.exists():
            return CustomerAgentOutcome(
                CustomerAgentOutcome.STAYS,
                current,
                "they have another sale that still counts, recorded after this one",
            )
        if self.previous_agent_id is None:
            return CustomerAgentOutcome(CustomerAgentOutcome.CLEARS, None)
        previous = self.previous_agent
        if not previous.is_active:
            return CustomerAgentOutcome(
                CustomerAgentOutcome.STAYS, current, "their earlier agent is no longer active"
            )
        return CustomerAgentOutcome(CustomerAgentOutcome.RETURNS, previous)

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
                # Lock order: the car row, then the customer row, then the sale insert. The insert
                # takes a share lock on both rows, so the locks must come first. The car edit and
                # cancel_sale use the same order. The locked rows are the ones checked and written,
                # not the caller's possibly stale copies.
                car = Car.objects.select_for_update().get(pk=self.car_id)
                if car.status == Car.Status.SOLD and not self.is_cancelled:
                    raise ValidationError({"car": "This car is already marked as sold."})
                customer = Customer.objects.select_for_update().get(pk=self.customer_id)
                # Remember the customer's agent from before this sale, including "no agent".
                self.previous_agent_id = customer.agent_id
                self.previous_agent_recorded = True
                self.given_agent_id = self.agent_id
            elif self._customer_changed():
                # The remembered agents belonged to the old customer, so they no longer apply.
                self.previous_agent = None
                self.previous_agent_recorded = False
                self.given_agent = None
                if kwargs.get("update_fields") is not None:
                    kwargs["update_fields"] = {
                        *kwargs["update_fields"],
                        "previous_agent",
                        "previous_agent_recorded",
                        "given_agent",
                    }
            super().save(*args, **kwargs)
            # Only a sale that counts makes the car Sold. A cancelled sale leaves the car alone,
            # even if the car has since been sold to someone else.
            if not self.is_cancelled:
                if car.status != Car.Status.SOLD:
                    car.status = Car.Status.SOLD
                    car.save(update_fields=["status"])
                self.car.status = Car.Status.SOLD
            if is_new:
                self.customer = customer
                if customer.agent_id != self.agent_id:
                    customer.agent = self.agent
                    customer.save(update_fields=["agent"])

    def _customer_changed(self):
        stored = Sale.objects.filter(pk=self.pk).values_list("customer_id", flat=True).first()
        return stored is not None and stored != self.customer_id


class FailedLogin(models.Model):
    """One wrong password try, counted in the database so every server process sees the same
    count. Only the login name is kept, never the password. Rows older than the window are
    deleted when a new one is written, unless a block still needs them. A superuser clears a
    block by deleting its rows.
    """

    username = models.CharField(max_length=150)
    failed_at = models.DateTimeField(default=timezone.now)
    # Set on the fifth try within 15 minutes: the block lasts until this time.
    blocked_until = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-failed_at"]
        indexes = [models.Index(fields=["username", "failed_at"])]
        verbose_name = "failed login"

    def __str__(self):
        return f"{self.username} at {self.failed_at:%Y-%m-%d %H:%M}"
