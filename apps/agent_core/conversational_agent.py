"""Structured decisions with deterministic, user-scoped tool execution."""
from apps.agent_core.llm_port import get_llm_port
from apps.agent_core.models import ChannelCommunication, CommunicationChannel
from apps.agent_core import tools
from apps.pantry.models import MealSuggestion


def run_conversation(*, user, message_text, channel=CommunicationChannel.TELEGRAM, llm_port=None,
                     tracer=None):
    port = llm_port or get_llm_port()
    recent = list(ChannelCommunication.objects.filter(user=user, channel=channel)
                  .order_by("-created_at")[:10])
    history = [{"direction": entry.direction, "content": entry.content,
                "metadata": entry.metadata} for entry in reversed(recent)]
    snapshot = tools.list_pantry_tool(user)
    turn = port.plan_agent_turn(
        prompt=message_text, system_prompt="Eres Chefsito. Responde brevemente en español.",
        history=history, pantry_snapshot=snapshot,
    )
    metadata = {"intent": turn.intent}
    if tracer:
        tracer.transition(
            to_state=tracer.run.current_state,
            reasoning_summary="Structured conversation action selected.",
            metadata={"stage": "decision", "intent": turn.intent,
                      "item_count": len(turn.items), "pantry_count": len(snapshot)},
        )
    if turn.intent == "list_pantry":
        reply = "\n".join(f"{i['name']}: {i['quantity']} {i['unit']}" for i in snapshot) or "Tu despensa está vacía."
    elif turn.intent == "add_pantry":
        if tracer:
            tracer.transition(
                to_state=tracer.run.current_state,
                reasoning_summary="Pantry add intent and structured items extracted.",
                metadata={"stage": "pantry_intent", "intent": turn.intent,
                          "items": [item.model_dump(mode="json") for item in turn.items]},
            )
        if not turn.items:
            return "¿Qué producto, cantidad y unidad quieres agregar?", metadata
        saved = tools.add_pantry_items_tool(user, turn.items, tracer=tracer)
        reply = "Agregué a tu despensa: " + ", ".join(i.name for i in saved) + "."
    elif turn.intent == "remove_pantry":
        if not turn.items:
            return "¿Qué producto, cantidad y unidad quieres descontar?", metadata
        results = [tools.remove_or_consume_pantry_item_tool(user, i.name, i.quantity, i.unit, tracer=tracer)
                   for i in turn.items]
        metadata["stock_results"] = results
        reply = "Stock actualizado." if any(r["deducted"] for r in results) else "No encontré productos compatibles para descontar."
    elif turn.intent == "suggest_meal":
        run = tools.suggest_meal_tool(user, turn.meal_type, turn.ingredient_names, llm_port=port,
                                      tracer=tracer)
        metadata["run_id"] = str(run.id)
        meal = MealSuggestion.objects.filter(user=user, run=run).first()
        if meal:
            metadata["recipe_id"] = str(meal.id)
            reply = (f"{meal.title} ({meal.prep_time_minutes} min)\n"
                     + "\n".join(f"- {i['name']}: {i['quantity']} {i['unit']}" for i in meal.ingredients)
                     + "\n" + "\n".join(meal.instructions)
                     + "\nCuando lo hayas cocinado, dime «ya lo cociné» para descontar ingredientes.")
        else:
            reply = "No pude crear una receta con el stock disponible. Revisa tu despensa."
    elif turn.intent == "confirm_cooked":
        recipe_id = turn.recipe_id
        if not recipe_id:
            recipe_id = next((c.metadata.get("recipe_id") for c in recent
                              if c.metadata.get("intent") == "suggest_meal"
                              and c.metadata.get("recipe_id")), None)
        if not recipe_id:
            return "¿Qué receta cocinaste? Pídeme una sugerencia primero.", metadata
        result = tools.confirm_dish_cooked_tool(user=user, recipe_id=recipe_id, tracer=tracer)
        metadata.update(recipe_id=recipe_id, stock_result=result)
        meal = MealSuggestion.objects.filter(user=user, id=recipe_id).first()
        recipe_title = meal.title if meal else "tu receta"
        deducted_items = result.get("deducted", [])
        deducted_summary = ", ".join(
            f"{item['name']} ({item['deducted_quantity']} {item['unit']})"
            for item in deducted_items
        )
        stock_message = (
            f" Actualicé tu despensa: {deducted_summary}."
            if deducted_summary
            else " No había ingredientes compatibles para descontar."
        )
        reply = (
            f"¡Excelente trabajo! 🎉 {recipe_title} quedó registrada como cocinada."
            f"{stock_message} ¿Qué te pareció? Cuéntame cómo quedó para tenerlo en cuenta "
            "en tus próximas sugerencias."
        )
    else:
        reply = turn.reply or port.chat(prompt=message_text, system_prompt=(
            f"Eres Chefsito. Responde brevemente en español. Despensa: {snapshot}"
        ))
    return reply, metadata
