from django import forms, template

from dealership import formatting
from dealership.models import Car

register = template.Library()
register.filter("peso", formatting.peso)
register.filter("km", formatting.km)
# expects_localtime converts to Manila time first, as the built-in date filter does.
register.filter("when", formatting.when, expects_localtime=True)


@register.filter
def car_status(value):
    """The label for a car status value, for example "Reserved"."""
    return Car.Status(value).label


@register.filter
def styled(field):
    """Render a form field's input with the Bootstrap classes for its type."""
    widget = field.field.widget
    if isinstance(widget, forms.CheckboxInput):
        css = "form-check-input"
    elif isinstance(widget, forms.Select):
        css = "form-select"
    else:
        css = "form-control"
    if field.errors:
        css += " is-invalid"
    html = field.as_widget(attrs={"class": css})
    if field.field.show_hidden_initial:
        # Django adds this input itself when a field is printed directly.
        html += field.as_hidden(only_initial=True)
    return html
