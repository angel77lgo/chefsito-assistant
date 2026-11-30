import uuid
from django.db import models
from django.db.models import F, Q


class AgentRunType(models.TextChoices):
    CONVERSATION = "CONVERSATION", "Conversation"
    MEAL_PLAN = "MEAL_PLAN", "Meal Plan"
    PANTRY_AUDIT = "PANTRY_AUDIT", "Pantry Audit"
    INGESTION = "INGESTION", "Ingestion"
    INTENT_ROUTER = "INTENT_ROUTER", "Intent Router"
    FOOD_WASTE = "FOOD_WASTE", "Food Waste Prevention"


class AgentState(models.TextChoices):
    IDLE = "IDLE", "Idle"
    PERCEIVING = "PERCEIVING", "Perceiving"
    PLANNING = "PLANNING", "Planning"
    VERIFYING = "VERIFYING", "Verifying"
    REPLANNING = "REPLANNING", "Replanning"
    COMMITTED = "COMMITTED", "Committed"
    NEEDS_GROCERIES = "NEEDS_GROCERIES", "Needs Groceries"
    FAILED = "FAILED", "Failed"


class CommunicationChannel(models.TextChoices):
    WEB_PANEL = "WEB_PANEL", "Web Panel"
    WEBHOOK = "WEBHOOK", "Webhook"
    TELEGRAM = "TELEGRAM", "Telegram"
    WHATSAPP = "WHATSAPP", "WhatsApp"
    PUSH = "PUSH", "Push"
    EMAIL = "EMAIL", "Email"


class CommunicationDirection(models.TextChoices):
    INBOUND = "INBOUND", "Inbound"
    OUTBOUND_PROACTIVE = "OUTBOUND_PROACTIVE", "Outbound Proactive"
    OUTBOUND_REPLY = "OUTBOUND_REPLY", "Outbound Reply"


class DeliveryStatus(models.TextChoices):
    PENDING = "PENDING", "Pending"
    DELIVERED = "DELIVERED", "Delivered"
    ACKNOWLEDGED = "ACKNOWLEDGED", "Acknowledged"
    FAILED = "FAILED", "Failed"


class AgentRun(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        "pantry.User",
        on_delete=models.CASCADE,
        db_column="user_id",
        related_name="agent_runs",
    )
    run_type = models.CharField(max_length=24, choices=AgentRunType.choices)
    trigger_context = models.JSONField(default=dict)
    current_state = models.CharField(
        max_length=24,
        choices=AgentState.choices,
        default=AgentState.IDLE,
    )
    attempt_count = models.IntegerField(default=0)
    max_attempts = models.IntegerField(default=3)
    final_output = models.JSONField(null=True, blank=True)
    error_reason = models.TextField(null=True, blank=True)
    execution_token = models.UUIDField(null=True, blank=True)
    execution_lease_until = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "agent_runs"
        indexes = [
            models.Index(fields=["user", "-created_at"], name="idx_agent_runs_user_created"),
            models.Index(fields=["run_type"], name="idx_agent_runs_run_type"),
            models.Index(fields=["current_state"], name="idx_agent_runs_current_state"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(attempt_count__gte=0) & Q(attempt_count__lte=F("max_attempts")),
                name="agent_runs_attempt_bounds",
            )
        ]

    def __str__(self) -> str:
        return f"AgentRun({self.id}, {self.run_type}, {self.current_state})"


class AgentStateTransition(models.Model):
    id = models.BigAutoField(primary_key=True)
    run = models.ForeignKey(
        AgentRun,
        on_delete=models.CASCADE,
        db_column="run_id",
        related_name="transitions",
    )
    from_state = models.CharField(max_length=24, choices=AgentState.choices)
    to_state = models.CharField(max_length=24, choices=AgentState.choices)
    reasoning_summary = models.TextField()
    metadata = models.JSONField(default=dict)
    tokens_used = models.IntegerField(default=0)
    latency_ms = models.IntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "agent_state_transitions"
        ordering = ["id"]
        indexes = [
            models.Index(fields=["run", "id"], name="idx_agent_transitions_run_id"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(tokens_used__gte=0) & Q(latency_ms__gte=0),
                name="transitions_metrics_non_negative",
            )
        ]

    def __str__(self) -> str:
        return f"{self.run_id}: {self.from_state} -> {self.to_state}"


class ChannelCommunication(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        "pantry.User",
        on_delete=models.CASCADE,
        db_column="user_id",
        related_name="communications",
    )
    channel = models.CharField(
        max_length=24,
        choices=CommunicationChannel.choices,
        default=CommunicationChannel.WEB_PANEL,
    )
    direction = models.CharField(max_length=24, choices=CommunicationDirection.choices)
    delivery_status = models.CharField(
        max_length=24,
        choices=DeliveryStatus.choices,
        default=DeliveryStatus.DELIVERED,
    )
    content = models.TextField()
    related_run = models.ForeignKey(
        AgentRun,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        db_column="related_run_id",
        related_name="communications",
    )
    related_meal = models.ForeignKey(
        "pantry.MealSuggestion",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        db_column="related_meal_id",
        related_name="communications",
    )
    metadata = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "channel_communications"
        indexes = [
            models.Index(fields=["user", "-created_at"], name="idx_ch_comms_user_created"),
            models.Index(fields=["channel", "-created_at"], name="idx_ch_comms_chan_created"),
            models.Index(fields=["direction"], name="idx_channel_comms_direction"),
            models.Index(fields=["delivery_status"], name="idx_ch_comms_deliv_status"),
        ]

    def __str__(self) -> str:
        return f"{self.channel} [{self.direction}]"
