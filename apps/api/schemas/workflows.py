from typing import Any, Optional
from ninja import Schema


class TransitionOut(Schema):
    id: int
    from_state: str
    to_state: str
    reasoning_summary: str
    metadata: dict[str, Any]
    tokens_used: int
    latency_ms: int
    created_at: str


class WorkflowNodeOut(Schema):
    id: str
    label: str
    type: str  # trigger, perception, planning, verification, action, error
    state: str
    status: str  # success, failed, in_progress, pending
    summary: str
    tokens_used: int
    latency_ms: int
    metadata: dict[str, Any]
    timestamp: str


class WorkflowEdgeOut(Schema):
    source: str
    target: str
    label: Optional[str] = None


class WorkflowRunSummaryOut(Schema):
    id: str
    run_type: str
    current_state: str
    status: str  # completed, failed, running
    meal_title: Optional[str] = None
    trigger_source: Optional[str] = None
    created_at: str
    updated_at: str
    transitions_count: int
    total_tokens: int
    total_latency_ms: int


class WorkflowRunDetailOut(Schema):
    id: str
    run_type: str
    current_state: str
    status: str
    trigger_context: dict[str, Any]
    final_output: Optional[dict[str, Any]] = None
    error_reason: Optional[str] = None
    created_at: str
    updated_at: str
    nodes: list[WorkflowNodeOut]
    edges: list[WorkflowEdgeOut]
    transitions: list[TransitionOut]
