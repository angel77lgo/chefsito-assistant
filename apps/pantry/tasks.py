from celery import shared_task
from django.utils import timezone
from apps.agent_core.llm_port import get_llm_port
from apps.agent_core.notifications import notify_user
from apps.pantry.models import MealSuggestion, MealType, PantryItem, User, UserPreference
from apps.pantry.services.pantry_service import get_user_pantry


@shared_task
def generate_scheduled_meal_suggestions() -> int:
    """
    Checks active users' configured meal_times and generates 3 meal alternatives
    for any meal_type matching the current HH:MM that hasn't been generated today.
    """
    now = timezone.localtime()
    current_hhmm = now.strftime("%H:%M")
    today = now.date()
    llm = get_llm_port()
    created_count = 0

    preferences_qs = UserPreference.objects.select_related("user").filter(user__is_active=True)
    for pref in preferences_qs:
        meal_times = pref.meal_times or {}
        for meal_type in (MealType.BREAKFAST, MealType.LUNCH, MealType.DINNER):
            if meal_times.get(meal_type) != current_hhmm:
                continue

            already_exists = MealSuggestion.objects.filter(
                user=pref.user,
                meal_type=meal_type,
                created_at__date=today,
            ).exists()
            if already_exists:
                continue

            pantry_snapshot = list(
                PantryItem.objects.filter(user=pref.user, quantity__gt=0)
                .order_by("expires_at")
                .values("name", "category", "quantity", "unit", "expires_at")
            )
            if not pantry_snapshot:
                continue

            for item in pantry_snapshot:
                item["quantity"] = float(item["quantity"])
                item["expires_at"] = item["expires_at"].isoformat()

            user_prefs = {
                "dietary_restrictions": pref.dietary_restrictions,
                "disliked_ingredients": pref.disliked_ingredients,
                "meal_type": meal_type,
            }

            for _ in range(3):
                plan = llm.generate_meal_plan(
                    pantry_snapshot=pantry_snapshot,
                    preferences=user_prefs,
                )
                MealSuggestion.objects.create(
                    user=pref.user,
                    meal_type=meal_type,
                    title=plan.title[:200],
                    ingredients=[ing.model_dump() for ing in plan.ingredients],
                    instructions=plan.instructions,
                    prep_time_minutes=plan.prep_time_minutes,
                )
                created_count += 1

    return created_count


@shared_task(name="apps.pantry.tasks.audit_pantry_stock")
def audit_pantry_stock() -> int:
    """
    Reviews active users' pantry stock every 3 days and sends a notification
    when there are low-stock or expired items.
    """
    notified_count = 0
    for user in User.objects.filter(is_active=True):
        pantry = get_user_pantry(user=user)
        low_stock_count = pantry["low_stock_count"]
        expired_count = pantry["expired_count"]
        if low_stock_count == 0 and expired_count == 0:
            continue

        low_stock_names = [
            item["name"]
            for cat in pantry["categories"]
            for item in cat["items"]
            if item["is_low_stock"]
        ]
        expired_names = [
            item["name"]
            for cat in pantry["categories"]
            for item in cat["items"]
            if item["is_expired"]
        ]

        parts: list[str] = []
        if low_stock_names:
            parts.append(f"stock bajo: {', '.join(low_stock_names)}")
        if expired_names:
            parts.append(f"caducados: {', '.join(expired_names)}")

        notify_user(
            user_id=user.id,
            content=f"Revisión de despensa ({'; '.join(parts)}).",
            metadata={
                "kind": "pantry_audit",
                "low_stock_count": low_stock_count,
                "expired_count": expired_count,
                "low_stock_items": low_stock_names,
                "expired_items": expired_names,
            },
        )
        notified_count += 1

    return notified_count
