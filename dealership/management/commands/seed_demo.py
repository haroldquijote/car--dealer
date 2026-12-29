import random
import re
from datetime import timedelta
from decimal import Decimal
from io import BytesIO

from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone
from PIL import Image, ImageDraw

from dealership.models import Agent, Car, CarPhoto, Customer, Manager, Sale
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

CAR_MODELS = [
    ("Toyota", "Vios", Decimal("850000")),
    ("Toyota", "Corolla Altis", Decimal("1350000")),
    ("Toyota", "Fortuner", Decimal("2450000")),
    ("Toyota", "Wigo", Decimal("650000")),
    ("Mitsubishi", "Mirage", Decimal("760000")),
    ("Mitsubishi", "Montero Sport", Decimal("2600000")),
    ("Mitsubishi", "Xpander", Decimal("1250000")),
    ("Honda", "City", Decimal("1050000")),
    ("Honda", "Civic", Decimal("1650000")),
    ("Honda", "CR-V", Decimal("2300000")),
    ("Nissan", "Almera", Decimal("980000")),
    ("Nissan", "Navara", Decimal("1750000")),
    ("Suzuki", "Ertiga", Decimal("1050000")),
    ("Hyundai", "Stargazer", Decimal("1150000")),
    ("Ford", "Ranger", Decimal("1800000")),
    ("Ford", "Territory", Decimal("1500000")),
    ("Kia", "Seltos", Decimal("1400000")),
    ("Isuzu", "mu-X", Decimal("2100000")),
]

COLOR_RGB = {
    "White": (245, 245, 245),
    "Silver": (192, 192, 192),
    "Black": (40, 40, 40),
    "Gray": (128, 128, 128),
    "Red": (200, 30, 30),
    "Blue": (30, 80, 200),
}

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


def _placeholder_image(make, model, year, color, vin):
    background = COLOR_RGB[color]
    image = Image.new("RGB", (800, 500), background)
    text_color = (255, 255, 255) if color in {"Black", "Blue", "Red"} else (20, 20, 20)
    ImageDraw.Draw(image).text((30, 30), f"{year} {make} {model}", fill=text_color)
    buffer = BytesIO()
    image.save(buffer, format="JPEG", quality=80)
    filename = re.sub(r"[^a-z0-9]+", "-", f"{make} {model} {year}".lower()).strip("-")
    return ContentFile(buffer.getvalue(), name=f"{filename}-{vin}.jpg")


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

        cars = []
        for i in range(36):
            make, model, base_price = rng.choice(CAR_MODELS)
            year = rng.randint(2019, 2025)
            price = (base_price * Decimal(f"{rng.uniform(0.88, 1.05):.2f}")).quantize(
                Decimal("1000")
            )
            color = rng.choice(list(COLOR_RGB))
            mileage = max(0, (now.year - year) * rng.randint(6000, 14000) + rng.randint(0, 4000))
            vin = f"DEMO{i:013d}"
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
            CarPhoto.objects.create(
                car=car,
                image=_placeholder_image(make, model, year, color, vin),
                is_primary=True,
                position=0,
                caption=f"{year} {make} {model}",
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

        for car in cars[24:30]:
            car.status = Car.Status.RESERVED
            car.save(update_fields=["status"])
