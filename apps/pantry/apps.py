from django.apps import AppConfig


class PantryConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.pantry"

    def ready(self):
        from apps.pantry import signals  # noqa: F401
