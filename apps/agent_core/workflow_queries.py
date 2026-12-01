from uuid import UUID

from django.db.models import Prefetch, QuerySet

from apps.agent_core.models import AgentRun, AgentState
from apps.pantry.models import MealSuggestion, User


class WorkflowRunNotFoundError(ValueError):
    """No workflow with this ID is visible to the user."""


def classify_workflow_status(current_state: str) -> str:
    if current_state in {AgentState.COMMITTED, AgentState.NEEDS_GROCERIES}:
        return "completed"
    if current_state == AgentState.FAILED:
        return "failed"
    return "running"


def _user_workflows(user: User) -> QuerySet[AgentRun]:
    return AgentRun.objects.filter(user=user).prefetch_related(
        "transitions",
        Prefetch("meal_suggestions", queryset=MealSuggestion.objects.order_by("pk")),
    )


def list_user_workflow_runs(user: User, *, limit: int, offset: int) -> QuerySet[AgentRun]:
    return _user_workflows(user).order_by("-created_at")[offset : offset + limit]


def get_user_workflow_run(user: User, run_id: str) -> AgentRun:
    try:
        run = _user_workflows(user).filter(id=UUID(run_id)).first()
    except ValueError as exc:
        raise WorkflowRunNotFoundError(f"Workflow run '{run_id}' not found.") from exc
    if run is None:
        raise WorkflowRunNotFoundError(f"Workflow run '{run_id}' not found.")
    return run
