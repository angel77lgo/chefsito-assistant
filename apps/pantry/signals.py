"""Relevant pantry changes trigger an idempotent asynchronous waste run."""
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver
from apps.pantry.models import PantryItem


def _schedule_agent(user_id):
    from apps.agent_core.food_waste_agent import enqueue_food_waste_run
    from apps.pantry.models import User

    user = User.objects.filter(pk=user_id, is_active=True).first()
    if user:
        enqueue_food_waste_run(user=user, source="pantry_changed")


@receiver(post_save, sender=PantryItem)
@receiver(post_delete, sender=PantryItem)
def pantry_change_triggers_waste_agent(sender, instance, **kwargs):
    if not instance.user_id:
        return
    from django.db import transaction
    transaction.on_commit(lambda user_id=instance.user_id: _schedule_agent(user_id))
