# Chefsito Assistant

Asistente inteligente de cocina y gestión de despensa construido con Django, Django Ninja, Celery y agentes autónomos. Permite registrar ingredientes (por texto o imágenes/tickets), generar sugerencias de comidas basadas en el inventario real, prevenir el desperdicio de alimentos próximos a caducar y recibir notificaciones por panel web o Telegram.

## Capacidades principales

- **Gestión de despensa:** Alta y actualización de ingredientes mediante texto libre procesado por LLM (`INGESTION`), control de cantidades, unidades y fechas de caducidad.
- **Planificación de comidas (`MEAL_PLAN`):** Generación de recetas ajustadas a los ingredientes disponibles y preferencias del usuario mediante un ciclo autónomo de _Plan → Verify → Self-Correct_.
- **Agente anti-desperdicio (`FOOD_WASTE`):** Ejecución autónoma y acotada que detecta ingredientes próximos a caducar, propone recetas para aprovecharlos y notifica al usuario evitando ejecuciones duplicadas.
- **Observabilidad de flujos:** Trazabilidad completa de cada ejecución en `agent_runs` y sus transiciones en `agent_state_transitions`, consultable desde la API para visualizar el grafo de estados, tokens y latencia.
- **Integración con Telegram:** Soporte para _long-polling_ en desarrollo o _webhooks_ (`POST /api/v1/telegram/webhook/`) en producción, con registro de envíos en `communication_logs`.

## Stack principal

- **Backend / API:** Python 3.11, Django 5, Django Ninja (`/api/v1/...`)
- **Tareas asíncronas:** Celery + Redis + `django-celery-beat`
- **Base de datos:** PostgreSQL (`psycopg[binary]`, `dj-database-url`)
- **Almacenamiento:** MinIO
- **LLM:** `google-genai`, `openai` o modo `mock`
- **Notificaciones / Bot:** Telegram

## Estructura del proyecto

- `apps/api/`: Routers y esquemas de la API:
  - `/api/v1/users`: Registro, autenticación JWT y perfil/preferencias.
  - `/api/v1/pantry`: Inventario de despensa e ingesta de ingredientes.
  - `/api/v1/meals`: Generación y consulta de sugerencias de comidas.
  - `/api/v1/images`: Carga y gestión de imágenes en MinIO.
  - `/api/v1/workflows`: Listado y detalle en grafo de `agent_runs`.
  - `/api/v1/telegram`: Webhook para recibir actualizaciones del bot.
- `apps/agent_core/`: Modelos (`AgentRun`, `AgentStateTransition`, `CommunicationLog`), máquina de estados, `WorkflowTracer`, agentes (`meal_agent.py`, `food_waste_agent.py`), tareas de Celery y cliente de Telegram.
- `apps/pantry/`: Modelos de dominio (`User`, `PantryItem`, `MealSuggestion`, `UserPreference`) y servicios de negocio.
- `config/`: Configuración de Django, URLs y Celery.

## Configuración

1. Copia el archivo de ejemplo y ajusta tus variables:

   ```bash
   cp .env.example .env
   ```

2. Variables principales en `.env`:
   - **Django / DB:** `DJANGO_SECRET_KEY`, `DJANGO_DEBUG`, `DATABASE_URL`
   - **Celery / Redis:** `CELERY_BROKER_URL`, `CELERY_RESULT_BACKEND`
   - **LLM:** `LLM_PROVIDER` (`mock`, `openai`, `gemini`), `LLM_API_KEY`, `LLM_MODEL`
   - **MinIO:** `MINIO_ENDPOINT`, `MINIO_ACCESS_KEY`, `MINIO_SECRET_KEY`, `MINIO_BUCKET`, `MINIO_SECURE`
   - **Telegram:** `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `TELEGRAM_USE_WEBHOOK`, `TELEGRAM_WEBHOOK_SECRET`. Para usar el webhook, configura el mismo secreto en Telegram y en `TELEGRAM_WEBHOOK_SECRET`; sin él, el endpoint rechaza las solicitudes.

## Ejecución local

```bash
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt

python manage.py migrate
python manage.py runserver 0.0.0.0:8000
```

Para procesar tareas en segundo plano (Celery):

```bash
celery -A config worker -l info
```

## Docker

```bash
docker build -t chefsito-assistant .
docker run --env-file .env -p 8000:8000 chefsito-assistant
```

## Pruebas

```bash
DJANGO_SETTINGS_MODULE=config.settings pytest
```
