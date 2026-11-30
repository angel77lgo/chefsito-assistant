from ninja import Router
from ninja.errors import HttpError
from django.http import StreamingHttpResponse
from apps.pantry.services.manual_meal_events import stream_manual_meal_result
from apps.api.auth import JWTAuth
from apps.api.schemas.meals import (
    ManualMealIn,
    ManualMealQueuedOut,
    ManualMealStatusOut,
    MealSuggestionOut,
)
from apps.pantry.services.meal_service import (
    EmptyPantryError,
    InvalidMealStatusError,
    InvalidMealTypeError,
    MissingRequestedIngredientsError,
    enqueue_manual_meal,
    get_manual_meal_status,
    list_user_meal_history,
)
from apps.pantry.services.stock_service import (
    InvalidIngredientsPayloadError,
    MealAlreadyCookedError,
    MealNotFoundError,
    deduct_ingredients_for_recipe,
)

router = Router(tags=["meals"])


@router.get("/", auth=JWTAuth(), response=list[MealSuggestionOut])
def list_meal_history_endpoint(
    request,
    meal_type: str | None = None,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
):
    try:
        return list_user_meal_history(
            user=request.auth,
            meal_type=meal_type,
            status=status,
            limit=limit,
            offset=offset,
        )
    except (InvalidMealTypeError, InvalidMealStatusError) as exc:
        raise HttpError(400, str(exc))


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


@router.get("/manual/{run_id}/", auth=JWTAuth(), response=ManualMealStatusOut)
def get_manual_meal_status_endpoint(request, run_id: str):
    result = get_manual_meal_status(user=request.auth, run_id=run_id)
    if result is None:
        raise HttpError(404, "Solicitud de platillo no encontrada.")
    return result


@router.get("/manual/{run_id}/events/", auth=JWTAuth())
def stream_manual_meal_endpoint(request, run_id: str):
    if get_manual_meal_status(user=request.auth, run_id=run_id) is None:
        raise HttpError(404, "Solicitud de platillo no encontrada.")
    response = StreamingHttpResponse(
        stream_manual_meal_result(user=request.auth, run_id=run_id),
        content_type="text/event-stream",
    )
    response["Cache-Control"] = "no-cache"
    response["X-Accel-Buffering"] = "no"
    return response


@router.post("/{meal_id}/confirm-cooked/", auth=JWTAuth())
def confirm_dish_cooked_endpoint(request, meal_id: str):
    try:
        return deduct_ingredients_for_recipe(
            user=request.auth,
            recipe_id=meal_id,
        )
    except MealNotFoundError as exc:
        raise HttpError(404, str(exc))
    except (MealAlreadyCookedError, InvalidIngredientsPayloadError) as exc:
        raise HttpError(400, str(exc))
