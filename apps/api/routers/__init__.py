from ninja import NinjaAPI
from apps.api.routers.images import router as images_router
from apps.api.routers.meals import router as meals_router
from apps.api.routers.pantry import router as pantry_router
from apps.api.routers.telegram import router as telegram_router
from apps.api.routers.users import router as users_router
from apps.api.routers.workflows import router as workflows_router

api = NinjaAPI(title="Chefsito Assistant API", version="1.0.0")
api.add_router("/users", users_router)
api.add_router("/images", images_router)
api.add_router("/pantry", pantry_router)
api.add_router("/meals", meals_router)
api.add_router("/workflows", workflows_router)
api.add_router("/telegram", telegram_router)

