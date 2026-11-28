from celery import shared_task
from apps.agent_core.meal_agent import execute_meal_plan_run


@shared_task(name="agent_core.plan_meal_task")
def plan_meal_task(run_id: str) -> dict:
    run = execute_meal_plan_run(run_id=run_id)
    return {
        "agent_run_id": str(run.id),
        "state": run.current_state,
        "attempt_count": run.attempt_count,
        "final_output": run.final_output,
    }
