from django.db import models


class PipelineRun(models.Model):
    """One run of the reporting pipeline, kept so failures are visible later."""

    started_at = models.DateTimeField()
    finished_at = models.DateTimeField()
    succeeded = models.BooleanField(default=False)
    demo = models.BooleanField("failure demo", default=False)
    sales_count = models.PositiveIntegerField(null=True, blank=True)
    agent_count = models.PositiveIntegerField(null=True, blank=True)
    car_count = models.PositiveIntegerField(null=True, blank=True)
    message = models.TextField(blank=True)

    class Meta:
        ordering = ["-started_at"]

    def __str__(self):
        outcome = "succeeded" if self.succeeded else "failed"
        return f"{self.started_at:%Y-%m-%d %H:%M} {outcome}"
