from ninja import Router
from ninja.errors import HttpError
from apps.api.auth import JWTAuth
from apps.api.schemas.pantry import (
    PantryItemOut,
    PantryTextIn,
    StructuredPantryItemOut,
    StructuredPantryOut,
)
from apps.pantry.services.pantry_service import (
    InvalidPantryCategoryError,
    add_pantry_items_from_text,
    get_user_pantry,
    list_user_pantry_items,
)

router = Router(tags=["pantry"])


@router.get("/", auth=JWTAuth(), response=StructuredPantryOut)
def get_pantry_endpoint(
    request,
    include_empty: bool = False,
    category: str | None = None,
):
    try:
        return get_user_pantry(
            user=request.auth,
            include_empty=include_empty,
            category=category,
        )
    except InvalidPantryCategoryError as exc:
        raise HttpError(400, str(exc))


@router.get("/items/", auth=JWTAuth(), response=list[StructuredPantryItemOut])
def list_pantry_items_endpoint(
    request,
    include_empty: bool = False,
    category: str | None = None,
):
    try:
        return list_user_pantry_items(
            user=request.auth,
            include_empty=include_empty,
            category=category,
        )
    except InvalidPantryCategoryError as exc:
        raise HttpError(400, str(exc))


@router.post("/text/", auth=JWTAuth(), response={201: list[PantryItemOut]})
def add_pantry_text_endpoint(request, payload: PantryTextIn):
    items = add_pantry_items_from_text(user=request.auth, text=payload.text)
    return 201, [
        {
            "id": str(item.id),
            "name": item.name,
            "category": item.category,
            "quantity": float(item.quantity),
            "unit": item.unit,
            "expires_at": item.expires_at.isoformat(),
        }
        for item in items
    ]
