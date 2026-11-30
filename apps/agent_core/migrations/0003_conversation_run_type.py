from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("agent_core", "0002_initial")]

    operations = [
        migrations.AlterField(
            model_name="agentrun",
            name="run_type",
            field=models.CharField(
                max_length=24,
                choices=[
                    ("CONVERSATION", "Conversation"),
                    ("MEAL_PLAN", "Meal Plan"),
                    ("PANTRY_AUDIT", "Pantry Audit"),
                    ("INGESTION", "Ingestion"),
                    ("INTENT_ROUTER", "Intent Router"),
                ],
            ),
        ),
    ]
