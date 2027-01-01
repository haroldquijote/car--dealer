"""Who may see and do what. The one place the role rules live.

Views, forms and templates ask this module. They do not repeat the rules.

Roles:
- Manager: a login in the Managers group, or an active superuser. Sees and does everything.
- Agent: a login linked to one active Agent (Agent.user). Sees only its own customers and sales.
- Neither: the login can sign in but sees only the "not set up yet" page.

The failed-login limit also lives here: 5 wrong tries for one username within 15 minutes block
that username for the window, for the site login and the admin login alike.
"""

from datetime import timedelta
from functools import wraps

from django.contrib.admin.forms import AdminAuthenticationForm
from django.contrib.auth.forms import AuthenticationForm
from django.core.exceptions import ValidationError
from django.shortcuts import render
from django.urls import Resolver404, resolve
from django.utils import timezone

from .models import Agent, Customer, FailedLogin, Reservation, Sale

MANAGERS_GROUP = "Managers"

LOGIN_LIMIT = 5
LOGIN_WINDOW = timedelta(minutes=15)
BLOCKED_MESSAGE = "Too many wrong tries. Wait 15 minutes and try again."

# Pages a login with no role may still open: signing in and out, and the health check.
# Matched by the view name that resolves for the path.
NO_ROLE_VIEWS = {
    "login",
    "logout",
    "admin:login",
    "admin:logout",
    "dealership:healthz",
}


def is_manager(user):
    """True for active superusers and active users in the Managers group."""
    if user is None or not user.is_authenticated or not user.is_active:
        return False
    return user.is_superuser or user.groups.filter(name=MANAGERS_GROUP).exists()


def agent_for(user):
    """The active agent this login is linked to, or None."""
    if user is None or not user.is_authenticated:
        return None
    return Agent.objects.filter(user=user, is_active=True).first()


def has_role(user):
    return is_manager(user) or agent_for(user) is not None


def sales_for(user):
    """The sales this login may see: all for a manager, its own for an agent, none otherwise."""
    if is_manager(user):
        return Sale.objects.all()
    agent = agent_for(user)
    if agent is None:
        return Sale.objects.none()
    return Sale.objects.filter(agent=agent)


def customers_for(user):
    """The customers this login may see: all for a manager, its own for an agent, none otherwise."""
    if is_manager(user):
        return Customer.objects.all()
    agent = agent_for(user)
    if agent is None:
        return Customer.objects.none()
    return Customer.objects.filter(agent=agent)


def customer_link_check(user):
    """A function that says whether a customer's page may be opened from a sale.

    A manager opens any customer. An agent opens only the customers it currently has, so an
    earlier agent sees the customer's name on its sale, with no link. The agent is looked up
    once, here, not once per row.
    """
    if is_manager(user):
        return lambda customer: True
    agent = agent_for(user)
    return lambda customer: agent is not None and customer.agent_id == agent.pk


def can_see_sale(user, sale):
    """A manager sees any sale. An agent sees only the sales it recorded."""
    if is_manager(user):
        return True
    agent = agent_for(user)
    return agent is not None and sale.agent_id == agent.pk


def recording_agent(user):
    """The agent a new sale is recorded under, taken from the login.

    None for a manager, who picks the agent on the form. A login with no role gets None too,
    but the role gate stops it before any sale is saved.
    """
    if is_manager(user):
        return None
    return agent_for(user)


# Reservations. README.md ("Staff logins and roles" and "Reservations") has the rules; each
# function below is one row of it.


def can_reserve(user, car, customer, agent):
    """Whether this login may hold `car` for `customer` under `agent`.

    A manager: any customer, under an active agent assigned to the car. An agent: only under its
    own name, for its own customer, for a car assigned to it. No role: never.
    """
    if is_manager(user):
        return agent.is_active and car.agents.filter(pk=agent.pk).exists()
    own = agent_for(user)
    return (
        own is not None
        and agent.pk == own.pk
        and customer.agent_id == own.pk
        and car.agents.filter(pk=own.pk).exists()
    )


def reservations_blocking_agent(agent):
    """The open reservations that stop `agent` from selling a car: held for a customer that is
    not its own. Used by the sale form, and by the car page to decide whether to offer a sale."""
    return Reservation.objects.current().exclude(customer_id__in=agent.customers.values("pk"))


def agent_is_blocked_from_car(agent, car):
    """Whether `car` is held for someone else's customer, so `agent` may not sell it now."""
    return reservations_blocking_agent(agent).filter(car_id=car.pk).exists()


def can_extend(user):
    """Only a manager extends a reservation."""
    return is_manager(user)


def can_release(user, reservation):
    """A manager releases any reservation. An agent releases only one under its own name."""
    if is_manager(user):
        return True
    own = agent_for(user)
    return own is not None and reservation.agent_id == own.pk


def releasable_reservations_for(user):
    """The reservations this login may open the release page for. Others are "not found"."""
    if is_manager(user):
        return Reservation.objects.all()
    own = agent_for(user)
    if own is None:
        return Reservation.objects.none()
    return Reservation.objects.filter(agent=own)


def can_see_holder(user, reservation):
    """Whether this login may see who a reservation is for, and under whose name.

    A manager always. An agent only when the reservation is under its own name, or the customer
    is its own. Another agent's customer is never shown to an agent.
    """
    if is_manager(user):
        return True
    own = agent_for(user)
    return own is not None and (
        reservation.agent_id == own.pk or reservation.customer.agent_id == own.pk
    )


def staff_context(request):
    """Template values that show or hide links. The server checks the same rules again."""
    user = getattr(request, "user", None)
    agent = agent_for(user)
    manager = is_manager(user)
    return {"is_manager": manager, "current_agent": agent, "has_role": manager or agent is not None}


def managers_only_response(request):
    return render(request, "dealership/managers_only.html", status=403)


def manager_required(view):
    """Use after login_required. Anyone else gets the styled "managers only" page."""

    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not is_manager(request.user):
            return managers_only_response(request)
        return view(request, *args, **kwargs)

    return wrapped


class StaffAccessMiddleware:
    """A signed-in login with no role sees only the "not set up yet" page.

    Checked on every request, so an agent made inactive is stopped on their next page.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated and not has_role(user):
            if not _is_no_role_page(request):
                return render(request, "dealership/not_set_up.html", status=403)
        return self.get_response(request)


def _is_no_role_page(request):
    try:
        return resolve(request.path_info).view_name in NO_ROLE_VIEWS
    except Resolver404:
        return False


# Failed logins

DUPLICATE_AGENT_MESSAGE = (
    "A customer with this phone number or email is already in the system. Please ask a manager."
)
DUPLICATE_MANAGER_MESSAGE = (
    "A customer with this phone number or email is already in the system. "
    "If this is a different person, such as a family member, press Save anyway."
)


def login_key(username):
    """The name a failure is counted under. Case is ignored, so Ana and ana share one count.

    Cut to the column length after lowercasing, which can lengthen a name. Used for reading and
    for writing, so both see the same key.
    """
    return (username or "").strip().lower()[: FailedLogin._meta.get_field("username").max_length]


def login_blocked(username, now=None):
    """True while a block set by a fifth try is still running."""
    now = now or timezone.now()
    return FailedLogin.objects.filter(username=login_key(username), blocked_until__gt=now).exists()


def record_failed_login(username, now=None):
    """Counts one wrong try. The fifth try within 15 minutes starts a block of 15 minutes from now.

    Tries are only recorded while not blocked, so tries made during a block cannot extend it.
    Rows that no block needs and that are older than the window are removed.
    """
    now = now or timezone.now()
    key = login_key(username)
    FailedLogin.objects.filter(failed_at__lt=now - LOGIN_WINDOW).exclude(
        blocked_until__gt=now
    ).delete()
    tries = FailedLogin.objects.filter(username=key, failed_at__gt=now - LOGIN_WINDOW).count() + 1
    blocked_until = now + LOGIN_WINDOW if tries >= LOGIN_LIMIT else None
    FailedLogin.objects.create(username=key, failed_at=now, blocked_until=blocked_until)


def clear_failed_logins(username):
    FailedLogin.objects.filter(username=login_key(username)).delete()


class ThrottledLoginMixin:
    """Refuses a blocked username before the password is checked, and counts wrong tries.

    Only a wrong password is counted, and only a login that was really allowed clears the count.
    A blank password is neither: Django does not check it, so it must change nothing here.
    """

    def clean(self):
        key = login_key(self.cleaned_data.get("username"))
        if key and login_blocked(key):
            raise ValidationError(BLOCKED_MESSAGE, code="blocked")
        try:
            cleaned = super().clean()
        except ValidationError as error:
            if key and error.code == "invalid_login" and self.cleaned_data.get("password"):
                record_failed_login(key)
            raise
        if key and self.user_cache is not None:
            clear_failed_logins(key)
        return cleaned


class ThrottledLoginForm(ThrottledLoginMixin, AuthenticationForm):
    """The site login form."""


class ThrottledAdminLoginForm(ThrottledLoginMixin, AdminAuthenticationForm):
    """The admin login form. Set on the admin site in dealership/admin.py."""
