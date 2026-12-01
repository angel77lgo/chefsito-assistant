from celery import shared_task
from django.utils import timezone
from apps.agent_core.notifications import notify_user
from apps.agent_core.scheduled_meal_agent import enqueue_scheduled_meal_run
from apps.pantry.models import MealType, User, UserPreference
from apps.pantry.services.pantry_service import get_user_pantry


@shared_task
def generate_scheduled_meal_suggestions() -> int:
    """
    Checks active users' configured meal_times and enqueues an autonomous
    scheduled meal AgentRun for any meal_type matching the current HH:MM
    that hasn't been generated today.
    """
    now = timezone.localtime()
    current_hhmm = now.strftime("%H:%M")
    today_iso = now.date().isoformat()
    enqueued_count = 0

    preferences_qs = UserPreference.objects.select_related("user").filter(user__is_active=True)
    for pref in preferences_qs:
        meal_times = pref.meal_times or {}
        for meal_type in (MealType.BREAKFAST, MealType.LUNCH, MealType.DINNER):
            if meal_times.get(meal_type) != current_hhmm:
                continue

            run = enqueue_scheduled_meal_run(
                user=pref.user,
                meal_type=meal_type,
                scheduled_date=today_iso,
                source="scheduled",
            )
            if run is not None:
                enqueued_count += 1

    return enqueued_count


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
