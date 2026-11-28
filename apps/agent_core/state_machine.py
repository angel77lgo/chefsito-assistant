from typing import Any, Optional
from django.db import transaction
from apps.agent_core.models import AgentRun, AgentState, AgentStateTransition


class InvalidTransitionError(Exception):
    """Raised when an agent attempts an illegal state transition."""


ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    AgentState.IDLE: {AgentState.PERCEIVING, AgentState.FAILED},
    AgentState.PERCEIVING: {AgentState.PLANNING, AgentState.NEEDS_GROCERIES, AgentState.FAILED},
    AgentState.PLANNING: {AgentState.VERIFYING, AgentState.FAILED},
    AgentState.VERIFYING: {
        AgentState.COMMITTED,
        AgentState.REPLANNING,
        AgentState.NEEDS_GROCERIES,
        AgentState.FAILED,
    },
    AgentState.REPLANNING: {AgentState.PLANNING, AgentState.NEEDS_GROCERIES, AgentState.FAILED},
    AgentState.COMMITTED: set(),
    AgentState.NEEDS_GROCERIES: set(),
    AgentState.FAILED: set(),
}


@transaction.atomic
def transition_run(
    run: AgentRun,
    to_state: str,
    *,
    reasoning_summary: str = "",
    metadata: Optional[dict[str, Any]] = None,
) -> AgentStateTransition:
    from_state = run.current_state
    allowed = ALLOWED_TRANSITIONS.get(from_state, set())
    if to_state not in allowed:
        raise InvalidTransitionError(
            f"Illegal transition from {from_state} to {to_state} for AgentRun {run.id}."
        )

    run.current_state = to_state
    run.save(update_fields=["current_state", "updated_at"])

    return AgentStateTransition.objects.create(
        run=run,
        from_state=from_state,
        to_state=to_state,
        reasoning_summary=reasoning_summary or f"Transitioned to {to_state}.",
        metadata=metadata or {},
    )
