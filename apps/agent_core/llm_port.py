from abc import ABC, abstractmethod
import os
from typing import Any, Optional
from pydantic import BaseModel, Field


class IngredientSpec(BaseModel):
    name: str = Field(..., min_length=1)
    quantity: float = Field(..., gt=0)
    unit: str = Field(..., pattern=r"^(g|ml|pcs)$")


class MealPlanSchema(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    ingredients: list[IngredientSpec] = Field(..., min_length=1)
    instructions: list[str] = Field(..., min_length=1)
    prep_time_minutes: int = Field(default=20, gt=0)


class ExtractedTicketItem(BaseModel):
    name: str = Field(..., min_length=1)
    category: str = Field(default="PANTRY", pattern=r"^(PRODUCE|DAIRY|MEAT|PANTRY)$")
    quantity: float = Field(..., gt=0)
    unit: str = Field(default="pcs", pattern=r"^(g|ml|pcs)$")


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
        return TicketExtractionSchema(items=[])


class GeminiLLMPort(LLMPort):
    """Google GenAI adapter using strict Pydantic structured outputs."""

    def __init__(self, api_key: str, model: str = "gemini-2.5-flash"):
        from google import genai

        self.client = genai.Client(api_key=api_key)
        self.model = model

    def generate_meal_plan(
        self,
        *,
        pantry_snapshot: list[dict[str, Any]],
        preferences: Optional[dict[str, Any]] = None,
        feedback_errors: Optional[list[str]] = None,
    ) -> MealPlanSchema:
        prompt = (
            "You are Chefsito, an anti-waste culinary planner. "
            "Propose ONE meal using ONLY the available pantry items and quantities. "
            "Prioritize items expiring soonest.\n"
            f"Pantry: {pantry_snapshot}\n"
            f"Preferences: {preferences or {}}\n"
        )
        if feedback_errors:
            prompt += f"Previous attempt failed validation: {feedback_errors}. Fix them.\n"

        response = self.client.models.generate_content(
            model=self.model,
            contents=prompt,
            config={
                "response_mime_type": "application/json",
                "response_schema": MealPlanSchema,
            },
        )
        return MealPlanSchema.model_validate_json(response.text)

    def extract_ticket_items(self, *, raw_text: str) -> TicketExtractionSchema:
        prompt = (
            "Extract grocery items from this receipt text into structured pantry items.\n"
            f"Receipt:\n{raw_text}"
        )
        response = self.client.models.generate_content(
            model=self.model,
            contents=prompt,
            config={
                "response_mime_type": "application/json",
                "response_schema": TicketExtractionSchema,
            },
        )
        return TicketExtractionSchema.model_validate_json(response.text)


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
        prompt = (
            "Propose ONE meal using ONLY the available pantry items and quantities. "
            f"Pantry: {pantry_snapshot}\nPreferences: {preferences or {}}\n"
        )
        if feedback_errors:
            prompt += f"Fix these validation errors: {feedback_errors}\n"

        completion = self.client.beta.chat.completions.parse(
            model=self.model,
            messages=[{"role": "user", "content": prompt}],
            response_format=MealPlanSchema,
        )
        return completion.choices[0].message.parsed

    def extract_ticket_items(self, *, raw_text: str) -> TicketExtractionSchema:
        completion = self.client.beta.chat.completions.parse(
            model=self.model,
            messages=[
                {
                    "role": "user",
                    "content": f"Extract grocery items from this receipt:\n{raw_text}",
                }
            ],
            response_format=TicketExtractionSchema,
        )
        return completion.choices[0].message.parsed


def get_llm_port() -> LLMPort:
    """Factory that resolves the configured AI provider from environment variables."""
    provider = os.environ.get("LLM_PROVIDER", "mock").lower()
    if provider == "gemini":
        api_key = os.environ.get("GEMINI_API_KEY", "")
        if api_key:
            return GeminiLLMPort(api_key=api_key)
    elif provider == "openai":
        api_key = os.environ.get("OPENAI_API_KEY", "")
        base_url = os.environ.get("OPENAI_BASE_URL")
        model = os.environ.get("OPENAI_MODEL", "gpt-4o-mini")
        if api_key:
            return OpenAICompatibleLLMPort(api_key=api_key, base_url=base_url, model=model)
    return DeterministicMockLLMPort()
