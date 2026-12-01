from ninja import Router
from ninja.errors import HttpError

from apps.agent_core.workflow_queries import WorkflowRunNotFoundError
from apps.api.auth import JWTAuth
from apps.api.schemas.workflows import WorkflowRunDetailOut, WorkflowRunSummaryOut
from apps.api.workflow_presenter import get_workflow_graph_detail, list_user_workflows

router = Router(tags=["workflows"])


@router.get("/", auth=JWTAuth(), response=list[WorkflowRunSummaryOut])
def list_workflows_endpoint(request, limit: int = 50, offset: int = 0):
    return list_user_workflows(user=request.auth, limit=limit, offset=offset)


@router.get("/{run_id}/", auth=JWTAuth(), response=WorkflowRunDetailOut)
def get_workflow_detail_endpoint(request, run_id: str):
    try:
        return get_workflow_graph_detail(user=request.auth, run_id=run_id)
    except WorkflowRunNotFoundError as exc:
        raise HttpError(404, str(exc)) from exc
