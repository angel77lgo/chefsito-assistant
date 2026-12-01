import jwt
import pytest
from apps.agent_core.models import AgentRun, AgentRunType, AgentState, AgentStateTransition
from apps.api.workflow_presenter import list_user_workflows, get_workflow_graph_detail
from apps.pantry.models import User, MealSuggestion, MealType, MealStatus


@pytest.mark.django_db
def test_workflow_runs_and_graph_detail(client, settings):
    user = User.objects.create(email="workflow_user@example.com", name="Workflow User", password="pw")
    
    # Create an AgentRun
    run = AgentRun.objects.create(
        user=user,
        run_type=AgentRunType.MEAL_PLAN,
        trigger_context={"source": "whatsapp", "meal_type": "LUNCH"},
        current_state=AgentState.COMMITTED,
    )
    
    # Add state transitions
    AgentStateTransition.objects.create(
        run=run,
        from_state=AgentState.IDLE,
        to_state=AgentState.PERCEIVING,
        reasoning_summary="Revisando despensa",
        metadata={"pantry_count": 5},
        tokens_used=10,
        latency_ms=120,
    )
    AgentStateTransition.objects.create(
        run=run,
        from_state=AgentState.PERCEIVING,
        to_state=AgentState.PLANNING,
        reasoning_summary="Diseñando receta con LLM",
        metadata={"model": "gemini-flash"},
        tokens_used=350,
        latency_ms=800,
    )
    
    # Associated meal
    MealSuggestion.objects.create(
        user=user,
        run=run,
        meal_type=MealType.LUNCH,
        title="Ensalada Fresca",
        ingredients=[{"name": "Lechuga", "quantity": 1, "unit": "pcs"}],
        status=MealStatus.SUGGESTED,
    )

    # 1. Test listing
    summaries = list_user_workflows(user=user)
    assert len(summaries) == 1
    assert summaries[0].id == str(run.id)
    assert summaries[0].run_type == AgentRunType.MEAL_PLAN
    assert summaries[0].total_tokens == 360
    assert summaries[0].meal_title == "Ensalada Fresca"

    # 2. Test detailed graph
    detail = get_workflow_graph_detail(user=user, run_id=str(run.id))
    assert detail.id == str(run.id)
    assert len(detail.nodes) == 4  # Trigger + 2 Transitions + Meal Action
    assert len(detail.edges) == 3
    assert detail.nodes[0].type == "trigger"
    assert detail.nodes[1].type == "perception"
    assert detail.nodes[2].type == "planning"
    assert detail.nodes[3].type == "action"

    url = f"/api/v1/workflows/{run.id}/"
    token = jwt.encode({"sub": str(user.id), "type": "access"}, settings.SECRET_KEY, algorithm="HS256")
    auth = {"HTTP_AUTHORIZATION": f"Bearer {token}"}
    response = client.get(url, **auth)
    assert response.status_code == 200
    assert response.json() == detail.model_dump(mode="json")
    assert client.get("/api/v1/workflows/invalid-id/", **auth).status_code == 404

    other_user = User.objects.create(email="other_workflow@example.com", name="Other", password="pw")
    other_token = jwt.encode(
        {"sub": str(other_user.id), "type": "access"}, settings.SECRET_KEY, algorithm="HS256",
    )
    assert client.get(url, HTTP_AUTHORIZATION=f"Bearer {other_token}").status_code == 404
