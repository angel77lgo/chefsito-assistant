from celery import shared_task
from apps.agent_core.meal_agent import execute_meal_plan_run
from apps.agent_core.models import AgentRun, AgentState
from apps.pantry.services.manual_meal_events import publish_manual_meal_result
from apps.pantry.models import User


@shared_task(name="agent_core.plan_meal_task")
def plan_meal_task(run_id: str) -> dict:
    try:
        run = execute_meal_plan_run(run_id=run_id)
    except Exception:
        run = AgentRun.objects.get(pk=run_id)
        run.current_state = AgentState.FAILED
        run.save(update_fields=["current_state", "updated_at"])
        publish_manual_meal_result(run)
        raise
    publish_manual_meal_result(run)
    return {
        "agent_run_id": str(run.id),
        "state": run.current_state,
        "attempt_count": run.attempt_count,
        "final_output": run.final_output,
    }


@shared_task(name="agent_core.run_food_waste_task", bind=True, max_retries=2, default_retry_delay=30)
def run_food_waste_task(self, run_id: str) -> dict:
    from apps.agent_core.food_waste_agent import execute_food_waste_run
    try:
        run = execute_food_waste_run(run_id=run_id)
    except Exception as exc:
        run = AgentRun.objects.get(pk=run_id)
        retries = int(run.trigger_context.get("task_retries", 0))
        if retries >= self.max_retries:
            raise
        run.trigger_context = {**run.trigger_context, "task_retries": retries + 1}
        run.current_state = "IDLE"
        run.error_reason = str(exc)
        run.save(update_fields=["trigger_context", "current_state", "error_reason", "updated_at"])
        raise self.retry(exc=exc)
    return {
        "agent_run_id": str(run.id),
        "state": run.current_state,
        "attempt_count": run.attempt_count,
        "final_output": run.final_output,
    }


@shared_task(name="agent_core.run_food_waste_sweep")
def run_food_waste_sweep() -> int:
    """Enqueue one autonomous run per active user; user-level dedupe is in the service."""
    from apps.agent_core.food_waste_agent import enqueue_food_waste_run
    count = 0
    for user in User.objects.filter(is_active=True).iterator():
        run = enqueue_food_waste_run(user=user, source="scheduled")
        if run:
            count += 1
    return count


@shared_task(name="agent_core.run_scheduled_meal_task", bind=True, max_retries=2, default_retry_delay=30)
def run_scheduled_meal_task(self, run_id: str) -> dict:
    from apps.agent_core.scheduled_meal_agent import execute_scheduled_meal_run

    try:
        run = execute_scheduled_meal_run(run_id=run_id)
    except Exception as exc:
        run = AgentRun.objects.get(pk=run_id)
        retries = int(run.trigger_context.get("task_retries", 0))
        if retries >= self.max_retries:
            raise
        run.trigger_context = {**run.trigger_context, "task_retries": retries + 1}
        run.current_state = AgentState.IDLE
        run.error_reason = str(exc)
        run.save(update_fields=["trigger_context", "current_state", "error_reason", "updated_at"])
        raise self.retry(exc=exc)
    return {
        "agent_run_id": str(run.id),
        "state": run.current_state,
        "attempt_count": run.attempt_count,
        "final_output": run.final_output,
    }
