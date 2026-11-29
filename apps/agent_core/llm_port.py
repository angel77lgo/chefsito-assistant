from abc import ABC, abstractmethod
import logging
import os
import time
from typing import Any, Callable, Literal, Optional, TypeVar
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)
T = TypeVar("T")


def _execute_with_logging(
    *,
    provider: str,
    model: str,
    operation: str,
    fn: Callable[[], T],
) -> T:
    start = time.perf_counter()
    logger.info(
        "LLM request started | provider=%s model=%s operation=%s",
        provider,
        model,
        operation,
    )
    try:
        result = fn()
    except Exception as exc:
        elapsed_ms = (time.perf_counter() - start) * 1000
        logger.exception(
            "LLM request failed | provider=%s model=%s operation=%s duration_ms=%.1f error=%s",
            provider,
            model,
            operation,
            elapsed_ms,
            exc,
        )
        raise

    elapsed_ms = (time.perf_counter() - start) * 1000
    logger.info(
        "LLM request succeeded | provider=%s model=%s operation=%s duration_ms=%.1f",
        provider,
        model,
        operation,
        elapsed_ms,
    )
    return result


class IngredientSpec(BaseModel):
    name: str = Field(..., min_length=1)
    quantity: float = Field(..., ge=0.01)
    unit: Literal["g", "kg", "ml", "l", "pcs"]


class MealPlanSchema(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    ingredients: list[IngredientSpec] = Field(..., min_length=1)
    instructions: list[str] = Field(..., min_length=1)
    prep_time_minutes: int = Field(default=20, ge=1)


class ExtractedTicketItem(BaseModel):
    name: str = Field(..., min_length=1)
    category: Literal["PRODUCE", "DAIRY", "MEAT", "PANTRY"] = Field(
        default="PANTRY",
        description="Categoría de despensa: PRODUCE, DAIRY, MEAT o PANTRY.",
    )
    quantity: float = Field(..., ge=0.01)
    unit: Literal["g", "kg", "ml", "l", "pcs"] = Field(default="pcs")


class TicketExtractionSchema(BaseModel):
    items: list[ExtractedTicketItem] = Field(default_factory=list)


class LLMPort(ABC):
    """Port/Interface decoupling agent_core from any specific AI provider."""

    @abstractmethod
    def generate_meal_plan(
        self,
        *,
        pantry_snapshot: list[dict[str, Any]],
        preferences: Optional[dict[str, Any]] = None,
        feedback_errors: Optional[list[str]] = None,
    ) -> MealPlanSchema:
        """Generates a structured meal plan from the given pantry snapshot."""

    @abstractmethod
    def extract_ticket_items(
        self,
        *,
        raw_text: str,
    ) -> TicketExtractionSchema:
        """Normalizes raw OCR ticket text into structured pantry items."""

    @abstractmethod
    def chat(self, *, prompt: str, system_prompt: str = "") -> str:
        """Generates a conversational text reply."""


class DeterministicMockLLMPort(LLMPort):
    """Zero-cost deterministic mock for tests and offline evaluation."""

    def generate_meal_plan(
        self,
        *,
        pantry_snapshot: list[dict[str, Any]],
        preferences: Optional[dict[str, Any]] = None,
        feedback_errors: Optional[list[str]] = None,
    ) -> MealPlanSchema:
        if not pantry_snapshot:
            return MealPlanSchema(
                title="Empty Pantry Fallback",
                ingredients=[IngredientSpec(name="Water", quantity=1, unit="ml")],
                instructions=["No ingredients available."],
                prep_time_minutes=1,
            )

        sorted_items = sorted(
            pantry_snapshot,
            key=lambda x: (x.get("expires_at") is None, str(x.get("expires_at") or "")),
        )
        first = sorted_items[0]
        qty = min(float(first["quantity"]), 1.0)
        return MealPlanSchema(
            title=f"Quick {first['name']} Dish",
            ingredients=[
                IngredientSpec(
                    name=first["name"],
                    quantity=qty if qty > 0 else 1.0,
                    unit=first.get("unit", "pcs"),
                )
            ],
            instructions=[
                f"Prepare {first['name']} using {qty} {first.get('unit', 'pcs')}."
            ],
            prep_time_minutes=15,
        )

    def extract_ticket_items(self, *, raw_text: str) -> TicketExtractionSchema:
        return _execute_with_logging(
            provider="mock",
            model="deterministic",
            operation="extract_ticket_items",
            fn=lambda: TicketExtractionSchema(items=[]),
        )

    def chat(self, *, prompt: str, system_prompt: str = "") -> str:
        lower = prompt.lower().strip()
        if any(greet in lower for greet in ("hola", "buenos", "buenas", "hey", "hi")):
            return "¡Hola! Soy Chefsito, tu asistente de cocina. Pregúntame qué hay en tu despensa o qué puedes cocinar hoy."
        return f"Recibido: {prompt}. Puedo ayudarte con tu despensa o sugerirte qué cocinar."


def _build_meal_plan_prompt(
    *,
    pantry_snapshot: list[dict[str, Any]],
    preferences: Optional[dict[str, Any]] = None,
    feedback_errors: Optional[list[str]] = None,
) -> str:
    prompt = (
        "Eres Chefsito, un planificador culinario antidesperdicio. "
        "Propón UNA comida usando ÚNICAMENTE los ingredientes y cantidades disponibles en la despensa. "
        "Usa exactamente los mismos nombres de ingredientes que aparecen en la despensa y unidades compatibles (`g`, `kg`, `ml`, `l`, `pcs`). "
        "Prioriza los productos que caducan más pronto.\n"
        f"Despensa: {pantry_snapshot}\n"
        f"Preferencias: {preferences or {}}\n"
    )
    if feedback_errors:
        prompt += f"El intento anterior falló la validación: {feedback_errors}. Corrígelos.\n"
    return prompt


def _build_ticket_extraction_prompt(*, raw_text: str) -> str:
    return (
        "Extrae los productos de abarrotes de este ticket de compra o texto en artículos estructurados de despensa. "
        "Asigna a cada producto su `category` exacta según estas reglas:\n"
        "- `PRODUCE`: Frutas, verduras, hierbas frescas y huevo (ej. jitomate, cebolla, naranja, huevo).\n"
        "- `DAIRY`: Lácteos y refrigerados (ej. leche, queso, yogurt, crema, mantequilla).\n"
        "- `MEAT`: Carnes, aves, pescados, mariscos, embutidos y proteínas frescas (ej. pollo, res, jamón de pavo).\n"
        "- `PANTRY`: Abarrotes, secos, harinas, granos, enlatados, condimentos y otros no perecederos (ej. harina para hotcakes, arroz, aceite).\n"
        "Usa unidades `g`, `kg`, `ml`, `l` o `pcs`. "
        "Interpreta medidas comunes en México: "
        "`1/4` o `un cuarto` = 250 `g` (o 250 `ml` en líquidos), "
        "`medio cuarto` = 125 `g` (o 125 `ml`), "
        "`1/2` o `medio` = 500 `g` (o 500 `ml`), "
        "`3/4` = 750 `g` (o 750 `ml`), "
        "`kilo`/`kg` = `kg`, `litro`/`L` = `l`, "
        "`docena` = 12 `pcs`, `media docena` = 6 `pcs`.\n"
        f"Ticket:\n{raw_text}"
    )


class GeminiLLMPort(LLMPort):
    """Google GenAI adapter using strict Pydantic structured outputs."""

    def __init__(self, api_key: str, model: str = "gemini-2.5-flash"):
        from google import genai
        from google.genai import types

        self.client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(api_version="v1beta"),
        )
        self.model = model

    def generate_meal_plan(
        self,
        *,
        pantry_snapshot: list[dict[str, Any]],
        preferences: Optional[dict[str, Any]] = None,
        feedback_errors: Optional[list[str]] = None,
    ) -> MealPlanSchema:
        prompt = _build_meal_plan_prompt(
            pantry_snapshot=pantry_snapshot,
            preferences=preferences,
            feedback_errors=feedback_errors,
        )

        def _call() -> MealPlanSchema:
            response = self.client.models.generate_content(
                model=self.model,
                contents=prompt,
                config={
                    "response_mime_type": "application/json",
                    "response_schema": MealPlanSchema,
                },
            )
            return MealPlanSchema.model_validate_json(response.text)

        return _execute_with_logging(
            provider="gemini",
            model=self.model,
            operation="generate_meal_plan",
            fn=_call,
        )

    def extract_ticket_items(self, *, raw_text: str) -> TicketExtractionSchema:
        prompt = _build_ticket_extraction_prompt(raw_text=raw_text)

        def _call() -> TicketExtractionSchema:
            response = self.client.models.generate_content(
                model=self.model,
                contents=prompt,
                config={
                    "response_mime_type": "application/json",
                    "response_schema": TicketExtractionSchema,
                },
            )
            return TicketExtractionSchema.model_validate_json(response.text)

        return _execute_with_logging(
            provider="gemini",
            model=self.model,
            operation="extract_ticket_items",
            fn=_call,
        )

    def chat(self, *, prompt: str, system_prompt: str = "") -> str:
        def _call() -> str:
            full_prompt = f"{system_prompt}\n\nUsuario: {prompt}".strip() if system_prompt else prompt
            response = self.client.models.generate_content(
                model=self.model,
                contents=full_prompt,
            )
            return (response.text or "").strip()

        return _execute_with_logging(
            provider="gemini",
            model=self.model,
            operation="chat",
            fn=_call,
        )


class OpenAICompatibleLLMPort(LLMPort):
    """Adapter for OpenAI, Ollama, Groq, vLLM, or any OpenAI-compatible endpoint."""

    def __init__(self, api_key: str, base_url: Optional[str] = None, model: str = "gpt-4o-mini"):
        from openai import OpenAI

        self.client = OpenAI(api_key=api_key, base_url=base_url)
        self.model = model

    def generate_meal_plan(
        self,
        *,
        pantry_snapshot: list[dict[str, Any]],
        preferences: Optional[dict[str, Any]] = None,
        feedback_errors: Optional[list[str]] = None,
    ) -> MealPlanSchema:
        prompt = _build_meal_plan_prompt(
            pantry_snapshot=pantry_snapshot,
            preferences=preferences,
            feedback_errors=feedback_errors,
        )

        def _call() -> MealPlanSchema:
            completion = self.client.beta.chat.completions.parse(
                model=self.model,
                messages=[{"role": "user", "content": prompt}],
                response_format=MealPlanSchema,
            )
            return completion.choices[0].message.parsed

        return _execute_with_logging(
            provider="openai",
            model=self.model,
            operation="generate_meal_plan",
            fn=_call,
        )

    def extract_ticket_items(self, *, raw_text: str) -> TicketExtractionSchema:
        prompt = _build_ticket_extraction_prompt(raw_text=raw_text)

        def _call() -> TicketExtractionSchema:
            completion = self.client.beta.chat.completions.parse(
                model=self.model,
                messages=[
                    {
                        "role": "user",
                        "content": prompt,
                    }
                ],
                response_format=TicketExtractionSchema,
            )
            return completion.choices[0].message.parsed

        return _execute_with_logging(
            provider="openai",
            model=self.model,
            operation="extract_ticket_items",
            fn=_call,
        )

    def chat(self, *, prompt: str, system_prompt: str = "") -> str:
        def _call() -> str:
            messages = []
            if system_prompt:
                messages.append({"role": "system", "content": system_prompt})
            messages.append({"role": "user", "content": prompt})
            completion = self.client.chat.completions.create(
                model=self.model,
                messages=messages,
            )
            return (completion.choices[0].message.content or "").strip()

        return _execute_with_logging(
            provider="openai",
            model=self.model,
            operation="chat",
            fn=_call,
        )


def get_llm_port() -> LLMPort:
    """Factory that resolves the configured AI provider from environment variables."""
    provider = os.environ.get("LLM_PROVIDER", "mock").lower()
    shared_api_key = os.environ.get("LLM_API_KEY", "").strip()

    if provider == "gemini":
        api_key = shared_api_key or os.environ.get("GEMINI_API_KEY", "").strip()
        model = os.environ.get("LLM_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"
        if api_key:
            return GeminiLLMPort(api_key=api_key, model=model)
        logger.warning(
            "LLM_PROVIDER=gemini configured without LLM_API_KEY/GEMINI_API_KEY; falling back to mock."
        )
    elif provider == "openai":
        api_key = shared_api_key or os.environ.get("OPENAI_API_KEY", "").strip()
        base_url = os.environ.get("LLM_BASE_URL") or os.environ.get("OPENAI_BASE_URL")
        model = os.environ.get("LLM_MODEL") or os.environ.get("OPENAI_MODEL", "gpt-4o-mini")
        if api_key:
            return OpenAICompatibleLLMPort(api_key=api_key, base_url=base_url, model=model)
        logger.warning(
            "LLM_PROVIDER=openai configured without LLM_API_KEY/OPENAI_API_KEY; falling back to mock."
        )
    return DeterministicMockLLMPort()
