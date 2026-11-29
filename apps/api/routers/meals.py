from ninja import Router
from ninja.errors import HttpError
from apps.api.auth import JWTAuth
from apps.api.schemas.meals import ManualMealIn, ManualMealQueuedOut
from apps.pantry.services.meal_service import (
    EmptyPantryError,
    InvalidMealTypeError,
    MissingRequestedIngredientsError,
    enqueue_manual_meal,
)

router = Router(tags=["meals"])


@router.post("/manual/", auth=JWTAuth(), response={202: ManualMealQueuedOut})
def create_manual_meal_endpoint(request, payload: ManualMealIn):
    try:
        run = enqueue_manual_meal(
            user=request.auth,
            meal_type=payload.meal_type,
            ingredient_names=payload.ingredient_names,
        )
    except (InvalidMealTypeError, EmptyPantryError, MissingRequestedIngredientsError) as exc:
        raise HttpError(400, str(exc))

    return 202, {
        "run_id": str(run.id),
        "status": run.current_state,
        "meal_type": run.trigger_context["meal_type"],
        "created_at": run.created_at.isoformat(),
    }
