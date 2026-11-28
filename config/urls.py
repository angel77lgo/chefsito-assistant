from django.urls import path
from apps.api.routers import api

urlpatterns = [
    path("api/v1/", api.urls),
]
