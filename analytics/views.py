from django.contrib.auth.decorators import login_required
from django.shortcuts import render

from dealership.access import manager_required

from .queries import load_report_data


@login_required
@manager_required
def reports(request):
    data = load_report_data()
    if data is None:
        return render(request, "analytics/reports.html", {"warehouse_ready": False})
    return render(request, "analytics/reports.html", {"warehouse_ready": True, **data})
