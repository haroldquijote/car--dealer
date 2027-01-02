import json
import random
import re
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from dealership.models import (
    Agent,
    Car,
    CarPhoto,
    Customer,
    Manager,
    Reservation,
    Sale,
    new_reservation_end_date,
)
from dealership.services import create_sale

FIRST_NAMES = [
    "Juan",
    "Maria",
    "Jose",
    "Ana",
    "Mark",
    "Jenny",
    "Paolo",
    "Liza",
    "Ramon",
    "Grace",
    "Miguel",
    "Sofia",
    "Carlo",
    "Dante",
    "Rosa",
    "Leo",
]

LAST_NAMES = [
    "Dela Cruz",
    "Reyes",
    "Santos",
    "Garcia",
    "Mendoza",
    "Torres",
    "Ramos",
    "Aquino",
    "Bautista",
    "Villanueva",
    "Castro",
    "Domingo",
]

MANAGER_NAMES = ["Maria Santos", "Jose Reyes"]

# Color and years match the demo photo of each model, so the picture is never wrong.
CAR_MODELS = [
    ("Toyota", "Vios", Decimal("850000"), "Red", (2020, 2023)),
    ("Toyota", "Corolla Altis", Decimal("1350000"), "White", (2019, 2022)),
    ("Toyota", "Fortuner", Decimal("2450000"), "Black", (2021, 2023)),
    ("Toyota", "Wigo", Decimal("650000"), "Silver", (2023, 2025)),
    ("Mitsubishi", "Mirage G4", Decimal("760000"), "Silver", (2021, 2024)),
    ("Mitsubishi", "Montero Sport", Decimal("2600000"), "White", (2020, 2023)),
    ("Mitsubishi", "Xpander", Decimal("1250000"), "Silver", (2022, 2024)),
    ("Honda", "City", Decimal("1050000"), "Red", (2021, 2022)),
    ("Honda", "Civic", Decimal("1650000"), "White", (2022, 2023)),
    ("Honda", "CR-V", Decimal("2300000"), "Blue", (2020, 2022)),
    ("Nissan", "Almera", Decimal("980000"), "Red", (2022, 2023)),
    ("Nissan", "Navara", Decimal("1750000"), "Silver", (2019, 2020)),
    ("Suzuki", "Ertiga", Decimal("1050000"), "Gray", (2019, 2021)),
    ("Hyundai", "Stargazer", Decimal("1150000"), "Gray", (2022, 2024)),
    ("Ford", "Ranger", Decimal("1800000"), "Blue", (2023, 2025)),
    ("Ford", "Territory", Decimal("1500000"), "White", (2023, 2024)),
    ("Kia", "Seltos", Decimal("1400000"), "Blue", (2020, 2022)),
    ("Isuzu", "mu-X", Decimal("2100000"), "Black", (2023, 2024)),
]

DEMO_PHOTOS = Path(__file__).resolve().parents[2] / "demo_photos"

STREETS = [
    "Rizal Street",
    "Mabini Street",
    "Bonifacio Avenue",
    "Quezon Boulevard",
    "Ayala Avenue",
    "Session Road",
    "Osmena Boulevard",
]

CITIES = ["Quezon City", "Makati", "Cebu City", "Davao City", "Iloilo City", "Baguio"]


def _email(text):
    slug = re.sub(r"[^a-z0-9]+", ".", text.lower()).strip(".")
    return f"{slug}@example.com"


def _phone(rng):
    return f"09{rng.randint(100000000, 999999999)}"


def _demo_photos():
    """Photo credits by car name. See demo_photos/credits.json."""
    credits = json.loads((DEMO_PHOTOS / "credits.json").read_text(encoding="utf-8"))
    return {credit["car"]: credit for credit in credits}


class Command(BaseCommand):
    help = "Seed demo dealership data for local development and demos."

    def add_arguments(self, parser):
        parser.add_argument(
            "--reset",
            action="store_true",
            help="Delete existing dealership data before seeding.",
        )
        parser.add_argument(
            "--seed",
            type=int,
            default=42,
            help="Random seed for deterministic demo data.",
        )

    def handle(self, *args, **options):
        if Manager.objects.exists() or Car.objects.exists() or Sale.objects.exists():
            if not options["reset"]:
                self.stdout.write("Demo data already exists; skipping (pass --reset to recreate).")
                return
            self._reset()

        with transaction.atomic():
            self._seed(options["seed"])

        self.stdout.write(
            self.style.SUCCESS(
                f"Seeded {Manager.objects.count()} managers, {Agent.objects.count()} agents, "
                f"{Customer.objects.count()} customers, {Car.objects.count()} cars, "
                f"{Sale.objects.count()} sales, {CarPhoto.objects.count()} photos."
            )
        )

    def _reset(self):
        # Reservations point at cars, customers and sales, so they go first.
        Reservation.objects.all().delete()
        Sale.objects.all().delete()
        for photo in CarPhoto.objects.all():
            photo.image.delete(save=False)
        CarPhoto.objects.all().delete()
        Car.objects.all().delete()
        Customer.objects.all().delete()
        Agent.objects.all().delete()
        Manager.objects.all().delete()

    def _seed(self, seed):
        rng = random.Random(seed)
        now = timezone.now()

        managers = [
            Manager.objects.create(
                name=name,
                email=_email(name),
                phone=_phone(rng),
                date_joined=now - timedelta(days=rng.randint(365, 1500)),
            )
            for name in MANAGER_NAMES
        ]

        agents = []
        for i in range(6):
            name = f"{rng.choice(FIRST_NAMES)} {rng.choice(LAST_NAMES)}"
            agents.append(
                Agent.objects.create(
                    manager=managers[i % len(managers)],
                    name=name,
                    email=_email(f"{name} {i}"),
                    phone=_phone(rng),
                    date_joined=now - timedelta(days=rng.randint(90, 900)),
                )
            )

        combos = [(first, last) for first in FIRST_NAMES for last in LAST_NAMES]
        rng.shuffle(combos)
        customers = []
        for i, (first, last) in enumerate(combos[:24]):
            name = f"{first} {last}"
            customers.append(
                Customer.objects.create(
                    agent=agents[i % len(agents)],
                    name=name,
                    email=_email(f"{name} {i}"),
                    phone=_phone(rng),
                    address=(
                        f"{rng.randint(1, 999)} {rng.choice(STREETS)}, "
                        f"{rng.choice(CITIES)}, Philippines"
                    ),
                )
            )

        photos = _demo_photos()
        models = CAR_MODELS * 2
        rng.shuffle(models)
        cars = []
        for i, (make, model, base_price, color, years) in enumerate(models):
            year = rng.randint(*years)
            price = (base_price * Decimal(f"{rng.uniform(0.88, 1.05):.2f}")).quantize(
                Decimal("1000")
            )
            mileage = max(0, (now.year - year) * rng.randint(6000, 14000) + rng.randint(0, 4000))
            # 17 characters with no I, O or Q: the letter O is a zero.
            vin = f"DEM0{i:013d}"
            car = Car.objects.create(
                vin=vin,
                make=make,
                model=model,
                year=year,
                price=price,
                color=color,
                mileage=mileage,
                description=f"Demo unit: {year} {make} {model} in {color}.",
            )
            car.agents.set(rng.sample(agents, rng.randint(1, 3)))
            credit = photos[f"{make} {model}"]
            CarPhoto.objects.create(
                car=car,
                image=ContentFile(
                    (DEMO_PHOTOS / credit["file"]).read_bytes(), name=f"{vin}-{credit['file']}"
                ),
                is_primary=True,
                position=0,
                caption=f"Photo: {credit['author']}, {credit['licence']} ({credit['edits']})",
            )
            cars.append(car)

        rng.shuffle(cars)
        for car, customer in zip(cars[:24], customers, strict=True):
            agent = customer.agent
            if not car.agents.filter(pk=agent.pk).exists():
                car.agents.add(agent)
            discount = Decimal(f"{rng.uniform(0.92, 1.0):.2f}")
            create_sale(
                car=car,
                customer=customer,
                agent=agent,
                sale_price=(car.price * discount).quantize(Decimal("1000")),
                sold_at=now
                - timedelta(
                    days=rng.randint(1, 180),
                    hours=rng.randint(0, 23),
                    minutes=rng.randint(0, 59),
                ),
            )

        # Six cars held by a real reservation each, for a customer of an agent assigned to the car.
        # These have no maker login: seed_demo creates no logins.
        for car, customer in zip(cars[24:30], customers[:6], strict=True):
            agent = customer.agent
            if not car.agents.filter(pk=agent.pk).exists():
                car.agents.add(agent)
            Reservation.objects.create(
                car=car,
                customer=customer,
                agent=agent,
                reserved_at=now,
                end_date=new_reservation_end_date(),
            )
