from django.contrib import admin

from .models import PipelineRun


@admin.register(PipelineRun)
class PipelineRunAdmin(admin.ModelAdmin):
    list_display = ("started_at", "succeeded", "demo", "sales_count", "car_count")
    list_filter = ("succeeded", "demo")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
