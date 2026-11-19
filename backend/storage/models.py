import uuid

from django.db import models
from django.db.models import Q


class Session(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user_id = models.CharField(max_length=128)
    # Pi owns the contents. This is an immutable mapping to its official JSONL file.
    pi_session_file = models.TextField(blank=True)
    pi_session_id = models.CharField(max_length=128, blank=True)
    auto_compaction = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["user_id"], name="session_user_idx")]


class Run(models.Model):
    TERMINAL = {"succeeded", "failed", "cancelled", "timed_out", "interrupted"}
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    session = models.ForeignKey(Session, on_delete=models.PROTECT, related_name="runs")
    kind = models.CharField(max_length=16)  # message | compact
    status = models.CharField(max_length=16, default="queued")
    error = models.JSONField(null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["session"],
                condition=Q(status__in=["queued", "running", "cancelling"]),
                name="one_active_run_per_session",
            )
        ]


class RunEvent(models.Model):
    run = models.ForeignKey(Run, on_delete=models.CASCADE, related_name="events")
    name = models.CharField(max_length=64)
    data = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)


class ToolCall(models.Model):
    run = models.ForeignKey(Run, on_delete=models.PROTECT, related_name="tool_calls")
    call_id = models.CharField(max_length=256)
    name = models.CharField(max_length=64)
    status = models.CharField(max_length=16, default="running")
    result = models.JSONField(null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["run", "call_id"], name="unique_tool_call_per_run")]
