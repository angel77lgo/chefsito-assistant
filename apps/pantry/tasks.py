from celery import shared_task
from django.utils import timezone
from apps.agent_core.llm_port import get_llm_port
from apps.pantry.models import MealSuggestion, MealType, PantryItem, UserPreference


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
