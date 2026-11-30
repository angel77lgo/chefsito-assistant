from datetime import timedelta
from uuid import uuid4

import jwt
import pytest
from django.utils import timezone

from apps.agent_core.models import AgentRun, AgentRunType, AgentState
from apps.pantry.models import MealSuggestion, MealType, PantryCategory, PantryItem, PantryUnit, User


MANUAL_URL = "/api/v1/meals/manual/"
pytestmark = pytest.mark.django_db


@pytest.fixture
def user():
    return User.objects.create(email="manual@example.com", name="Chef", password="unused")


@pytest.fixture
def other_user():
    return User.objects.create(email="other@example.com", name="Other", password="unused")


@pytest.fixture
def auth(user, settings):
    token = jwt.encode({"sub": str(user.id), "type": "access"}, settings.SECRET_KEY, algorithm="HS256")
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


def create_run(user, **overrides):
    return AgentRun.objects.create(
        **({"user": user, "run_type": AgentRunType.MEAL_PLAN,
            "trigger_context": {"source": "manual"}} | overrides)
    )


def create_recipe(user, run, **overrides):
    return MealSuggestion.objects.create(
        **({"user": user, "run": run, "meal_type": MealType.LUNCH,
            "title": "Arroz cocido", "ingredients": [{"name": "Arroz", "quantity": 100, "unit": "g"}],
            "instructions": ["Hervir."]} | overrides)
    )


def test_manual_meal_post_and_poll_until_ready(client, user, auth, monkeypatch):
    PantryItem.objects.create(
        user=user, name="Arroz", normalized_name="arroz", category=PantryCategory.PANTRY,
        quantity=500, unit=PantryUnit.G, expires_at=timezone.now() + timedelta(days=1),
    )
    dispatched = []
    monkeypatch.setattr("apps.pantry.services.meal_service.plan_meal_task.delay", dispatched.append)

    queued = client.post(MANUAL_URL, {"meal_type": "comida"}, content_type="application/json", **auth)
    assert queued.status_code == 202
    run_id = queued.json()["run_id"]
    run = AgentRun.objects.get(id=run_id)
    assert queued.json() == {
        "run_id": run_id, "status": "IDLE", "meal_type": "LUNCH", "created_at": run.created_at.isoformat(),
    }
    assert dispatched == [run_id]
    url = f"{MANUAL_URL}{run_id}/"
    assert client.get(url).status_code == 401

    suggestion = create_recipe(user, run)
    for state in (AgentState.IDLE, AgentState.PERCEIVING, AgentState.PLANNING,
                  AgentState.VERIFYING, AgentState.REPLANNING):
        AgentRun.objects.filter(id=run_id).update(current_state=state)
        response = client.get(url, **auth)
        assert response.status_code == 200
        assert response.json() == {"run_id": run_id, "status": "pending", "meal": None}

    AgentRun.objects.filter(id=run_id).update(current_state=AgentState.COMMITTED)
    response = client.get(url, **auth)
    assert response.status_code == 200
    history = client.get("/api/v1/meals/", **auth).json()
    assert history[0]["id"] == str(suggestion.id)
    assert response.json() == {"run_id": run_id, "status": "ready", "meal": history[0]}


def test_manual_meal_poll_hides_inaccessible_runs(client, user, other_user, auth):
    for run_id in (
        "invalid-uuid", uuid4(), create_run(other_user).id,
        create_run(user, trigger_context={"source": "auto"}).id,
        create_run(user, run_type=AgentRunType.PANTRY_AUDIT).id,
    ):
        response = client.get(f"{MANUAL_URL}{run_id}/", **auth)
        assert response.status_code == 404
        assert response.json() == {"detail": "Solicitud de platillo no encontrada."}


@pytest.mark.parametrize(
    ("state", "status"), [(AgentState.FAILED, "failed"), (AgentState.NEEDS_GROCERIES, "needs_groceries")]
)
def test_manual_meal_poll_reports_terminal_state_without_internal_details(client, user, auth, state, status):
    run = create_run(user, current_state=state, error_reason="private", final_output={"errors": ["private"]})
    create_recipe(user, run)
    response = client.get(f"{MANUAL_URL}{run.id}/", **auth)
    assert response.status_code == 200
    assert response.json() == {"run_id": str(run.id), "status": status, "meal": None}


def test_manual_meal_poll_requires_complete_recipe_for_same_user_and_run(client, user, other_user, auth):
    run = create_run(user, current_state=AgentState.COMMITTED)
    create_recipe(user, create_run(user))
    create_recipe(other_user, run)
    url = f"{MANUAL_URL}{run.id}/"

    def assert_not_ready():
        response = client.get(url, **auth)
        assert response.status_code == 200
        assert response.json() == {"run_id": str(run.id), "status": "failed", "meal": None}

    assert_not_ready()
    create_recipe(user, run, instructions=[])
    assert_not_ready()
    create_recipe(user, run, ingredients=[{"name": "Arroz"}])
    assert_not_ready()
