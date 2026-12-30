def peso(value):
    """Format an amount of money, for example ₱1,350,000.00."""
    sign = "-" if value < 0 else ""
    return f"{sign}₱{abs(value):,.2f}"
