from django.utils import dateformat


def peso(value):
    """Format an amount of money, for example ₱1,350,000.00."""
    sign = "-" if value < 0 else ""
    return f"{sign}₱{abs(value):,.2f}"


def km(value):
    """Format a mileage, for example 45,000 km."""
    return f"{value:,} km"


def when(value):
    """Format a date and time, for example Dec 28, 2026, 2:10 PM."""
    return dateformat.format(value, "M j, Y, g:i A")
