import time
from typing import Any, Optional
from uuid import UUID
from apps.agent_core.models import AgentRun, AgentRunType, AgentState, AgentStateTransition
from apps.pantry.models import User


class WorkflowTracer:
    """
    Decoupled helper for tracking workflows and recording their state transitions.
    Can be used across any service, task, tool, or endpoint.
    """

    def __init__(self, run: AgentRun):
        self.run = run

    @classmethod
    def start(
        cls,
        *,
        user: User,
        run_type: AgentRunType | str,
        initial_state: AgentState | str = AgentState.PERCEIVING,
        trigger_context: Optional[dict[str, Any]] = None,
    ) -> "WorkflowTracer":
        run = AgentRun.objects.create(
            user=user,
            run_type=run_type,
            trigger_context=trigger_context or {},
            current_state=initial_state,
        )
        return cls(run)

    @classmethod
    def for_run(cls, run: AgentRun) -> "WorkflowTracer":
        return cls(run)

    def transition(
        self,
        *,
        to_state: AgentState | str,
        reasoning_summary: str,
        from_state: Optional[AgentState | str] = None,
        metadata: Optional[dict[str, Any]] = None,
        tokens_used: int = 0,
        latency_ms: int = 0,
    ) -> AgentStateTransition:
        origin_state = from_state or self.run.current_state
        trans = AgentStateTransition.objects.create(
            run=self.run,
            from_state=origin_state,
            to_state=to_state,
            reasoning_summary=reasoning_summary,
            metadata=metadata or {},
            tokens_used=max(0, tokens_used),
            latency_ms=max(0, latency_ms),
        )
        self.run.current_state = to_state
        self.run.save(update_fields=["current_state", "updated_at"])
        return trans

    def complete(
        self,
        *,
        reasoning_summary: str = "Workflow completado exitosamente.",
        final_output: Optional[dict[str, Any]] = None,
        metadata: Optional[dict[str, Any]] = None,
        latency_ms: int = 0,
    ) -> AgentRun:
        if self.run.current_state != AgentState.COMMITTED:
            self.transition(
                to_state=AgentState.COMMITTED,
                reasoning_summary=reasoning_summary,
                metadata=metadata,
                latency_ms=latency_ms,
            )
        if final_output is not None:
            self.run.final_output = final_output
            self.run.save(update_fields=["final_output", "updated_at"])
        return self.run

    def fail(
        self,
        *,
        error_reason: str,
        metadata: Optional[dict[str, Any]] = None,
    ) -> AgentRun:
        self.transition(
            to_state=AgentState.FAILED,
            reasoning_summary=f"Fallo en workflow: {error_reason}",
            metadata=metadata,
        )
        self.run.error_reason = error_reason
        self.run.save(update_fields=["error_reason", "updated_at"])
        return self.run
