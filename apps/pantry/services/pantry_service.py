from datetime import timedelta
from decimal import Decimal
from django.db import transaction
from django.utils import timezone
from apps.agent_core.llm_port import get_llm_port
from apps.pantry.models import PantryItem, User


@transaction.atomic
def add_pantry_items_from_text(*, user: User, text: str) -> list[PantryItem]:
    """
    Parses free-form pantry text using the configured LLM and stores the extracted items.
    """
    extracted = get_llm_port().extract_ticket_items(raw_text=text)
    default_expiry = timezone.now() + timedelta(days=7)

    created_items: list[PantryItem] = []
    for item in extracted.items:
        pantry_item = PantryItem.objects.create(
            user=user,
            name=item.name.strip()[:120],
            normalized_name=item.name.strip().lower()[:120],
            category=item.category,
            quantity=Decimal(str(item.quantity)),
            unit=item.unit,
            expires_at=default_expiry,
        )
        created_items.append(pantry_item)

    return created_items
