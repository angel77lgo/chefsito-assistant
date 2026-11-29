from typing import Any
from django.db.models import Sum
from ninja import Router
from ninja.errors import HttpError
from apps.agent_core.models import AgentRun, AgentRunType, AgentState, AgentStateTransition
from apps.api.auth import JWTAuth
from apps.api.schemas.workflows import (
    TransitionOut,
    WorkflowEdgeOut,
    WorkflowNodeOut,
    WorkflowRunDetailOut,
    WorkflowRunSummaryOut,
)
from apps.pantry.models import User

router = Router(tags=["workflows"])


def _classify_status(current_state: str) -> str:
    if current_state in {AgentState.COMMITTED, AgentState.NEEDS_GROCERIES}:
        return "completed"
    if current_state == AgentState.FAILED:
        return "failed"
    return "running"


def _state_to_node_type(state: str) -> str:
    mapping = {
        AgentState.IDLE: "trigger",
        AgentState.PERCEIVING: "perception",
        AgentState.PLANNING: "planning",
        AgentState.VERIFYING: "verification",
        AgentState.REPLANNING: "planning",
        AgentState.COMMITTED: "action",
        AgentState.NEEDS_GROCERIES: "action",
        AgentState.FAILED: "error",
    }
    return mapping.get(state, "step")


def list_user_workflows(
    user: User,
    limit: int = 50,
    offset: int = 0,
) -> list[WorkflowRunSummaryOut]:
    runs = (
        AgentRun.objects.filter(user=user)
        .prefetch_related("transitions", "meal_suggestions")
        .order_by("-created_at")[offset : offset + limit]
    )

    summaries: list[WorkflowRunSummaryOut] = []
    for run in runs:
        meal = run.meal_suggestions.first()
        transitions = list(run.transitions.all())
        total_tokens = sum(t.tokens_used for t in transitions)
        total_latency = sum(t.latency_ms for t in transitions)

        summaries.append(
            WorkflowRunSummaryOut(
                id=str(run.id),
                run_type=run.run_type,
                current_state=run.current_state,
                status=_classify_status(run.current_state),
                meal_title=meal.title if meal else None,
                trigger_source=run.trigger_context.get("source", "manual"),
                created_at=run.created_at.isoformat(),
                updated_at=run.updated_at.isoformat(),
                transitions_count=len(transitions),
                total_tokens=total_tokens,
                total_latency_ms=total_latency,
            )
        )
    return summaries


def get_workflow_graph_detail(user: User, run_id: str) -> WorkflowRunDetailOut:
    run = (
        AgentRun.objects.filter(user=user, id=run_id)
        .prefetch_related("transitions", "meal_suggestions")
        .first()
    )
    if not run:
        raise ValueError(f"Workflow run '{run_id}' not found.")

    transitions = list(run.transitions.all().order_by("id"))
    nodes: list[WorkflowNodeOut] = []
    edges: list[WorkflowEdgeOut] = []

    # 1. Trigger Node
    source = run.trigger_context.get("source", "manual")
    meal_type = run.trigger_context.get("meal_type", "")
    trigger_node_id = f"node-trigger-{run.id}"
    nodes.append(
        WorkflowNodeOut(
            id=trigger_node_id,
            label=f"Disparador ({source.title()})",
            type="trigger",
            state=AgentState.IDLE,
            status="success",
            summary=f"Inicio de workflow {run.run_type}" + (f" para {meal_type}" if meal_type else ""),
            tokens_used=0,
            latency_ms=0,
            metadata=run.trigger_context,
            timestamp=run.created_at.isoformat(),
        )
    )

    prev_node_id = trigger_node_id

    # 2. Build graph nodes from recorded transitions
    if transitions:
        for idx, trans in enumerate(transitions):
            node_id = f"node-trans-{trans.id}"
            is_last = idx == len(transitions) - 1
            node_status = "success"
            if trans.to_state == AgentState.FAILED:
                node_status = "failed"
            elif is_last and run.current_state not in {AgentState.COMMITTED, AgentState.NEEDS_GROCERIES}:
                node_status = "in_progress"

            label = f"{trans.to_state.replace('_', ' ').title()}"
            nodes.append(
                WorkflowNodeOut(
                    id=node_id,
                    label=label,
                    type=_state_to_node_type(trans.to_state),
                    state=trans.to_state,
                    status=node_status,
                    summary=trans.reasoning_summary,
                    tokens_used=trans.tokens_used,
                    latency_ms=trans.latency_ms,
                    metadata=trans.metadata,
                    timestamp=trans.created_at.isoformat(),
                )
            )
            edges.append(
                WorkflowEdgeOut(
                    source=prev_node_id,
                    target=node_id,
                    label=f"{trans.latency_ms}ms" if trans.latency_ms > 0 else None,
                )
            )
            prev_node_id = node_id
    else:
        # If no transitions recorded yet (e.g. initial state)
        current_node_id = f"node-current-{run.id}"
        nodes.append(
            WorkflowNodeOut(
                id=current_node_id,
                label=f"{run.current_state.title()}",
                type=_state_to_node_type(run.current_state),
                state=run.current_state,
                status="in_progress" if run.current_state != AgentState.FAILED else "failed",
                summary="En proceso...",
                tokens_used=0,
                latency_ms=0,
                metadata={},
                timestamp=run.updated_at.isoformat(),
            )
        )
        edges.append(WorkflowEdgeOut(source=prev_node_id, target=current_node_id))
        prev_node_id = current_node_id

    # 3. If there is a meal generated, add an action/output node
    meal = run.meal_suggestions.first()
    if meal:
        meal_node_id = f"node-meal-{meal.id}"
        nodes.append(
            WorkflowNodeOut(
                id=meal_node_id,
                label=f"Receta: {meal.title}",
                type="action",
                state=meal.status,
                status="success" if meal.status == "COOKED" else "pending",
                summary=f"{len(meal.ingredients)} ingredientes · Estado: {meal.status}",
                tokens_used=0,
                latency_ms=0,
                metadata={
                    "meal_id": str(meal.id),
                    "status": meal.status,
                    "cooked_at": meal.cooked_at.isoformat() if meal.cooked_at else None,
                    "prep_time_minutes": meal.prep_time_minutes,
                },
                timestamp=meal.created_at.isoformat(),
            )
        )
        edges.append(
            WorkflowEdgeOut(
                source=prev_node_id,
                target=meal_node_id,
                label="Persistencia",
            )
        )

    transitions_out = [
        TransitionOut(
            id=t.id,
            from_state=t.from_state,
            to_state=t.to_state,
            reasoning_summary=t.reasoning_summary,
            metadata=t.metadata,
            tokens_used=t.tokens_used,
            latency_ms=t.latency_ms,
            created_at=t.created_at.isoformat(),
        )
        for t in transitions
    ]

    return WorkflowRunDetailOut(
        id=str(run.id),
        run_type=run.run_type,
        current_state=run.current_state,
        status=_classify_status(run.current_state),
        trigger_context=run.trigger_context,
        final_output=run.final_output,
        error_reason=run.error_reason,
        created_at=run.created_at.isoformat(),
        updated_at=run.updated_at.isoformat(),
        nodes=nodes,
        edges=edges,
        transitions=transitions_out,
    )


@router.get("/", auth=JWTAuth(), response=list[WorkflowRunSummaryOut])
def list_workflows_endpoint(
    request,
    limit: int = 50,
    offset: int = 0,
):
    return list_user_workflows(user=request.auth, limit=limit, offset=offset)


@router.get("/{run_id}/", auth=JWTAuth(), response=WorkflowRunDetailOut)
def get_workflow_detail_endpoint(request, run_id: str):
    try:
        return get_workflow_graph_detail(user=request.auth, run_id=run_id)
    except ValueError as exc:
        raise HttpError(404, str(exc))

