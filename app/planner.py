"""The local Ollama boundary. Model output is data until validated here."""

import httpx
from pathlib import Path
from pydantic import ValidationError

from app.config import settings
from app.schemas import PlanDraft

PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"


class PlanningError(Exception):
    pass


def model_available() -> bool:
    try:
        response = httpx.get(f"{settings.ollama_base_url}/api/tags", timeout=3)
        response.raise_for_status()
        return any(item.get("name") == settings.ollama_model for item in response.json().get("models", []))
    except (httpx.HTTPError, ValueError):
        return False


def make_plan(goal: str, registry: list) -> PlanDraft:
    if not model_available():
        raise PlanningError(f"Ollama model {settings.ollama_model} is unavailable. Run: ollama pull {settings.ollama_model}")
    catalog = "\n".join(
        f"- {tool.name}: {tool.description} Arguments: {tool.argument_schema}"
        for tool in registry if tool.active
    )
    pre = (PROMPTS_DIR / "planner_pre.md").read_text(encoding="utf-8").replace("{tools}", catalog)
    post = (PROMPTS_DIR / "planner_post.md").read_text(encoding="utf-8")
    try:
        with httpx.Client(timeout=300) as client:
            response = client.post(f"{settings.ollama_base_url}/api/chat", json={
                "model": settings.ollama_model,
                "messages": [{"role": "system", "content": pre},
                             {"role": "user", "content": f"Goal:\n{goal}\n\n{post}"}],
                "format": PlanDraft.model_json_schema(),
                "stream": False,
                "think": False,
                "options": {"temperature": 0, "num_ctx": 4096, "num_predict": 400},
            })
            response.raise_for_status()
        draft = PlanDraft.model_validate_json(response.json()["message"]["content"])
    except (httpx.HTTPError, ValueError, KeyError, ValidationError) as exc:
        raise PlanningError(f"Ollama could not produce a valid plan: {str(exc)[:250]}") from exc

    validate_draft(draft, registry)
    return draft


def validate_draft(draft: PlanDraft, registry: list) -> None:
    if not draft.steps:
        raise PlanningError(f"Goal cannot be completed with the available tools: {draft.summary}")
    allowed = {tool.name: tool for tool in registry if tool.active}
    send_positions = [i for i, step in enumerate(draft.steps) if step.tool == "inbox.send"]
    if len(send_positions) > 1 or (send_positions and send_positions[0] != len(draft.steps) - 1):
        raise PlanningError("A plan may send to the inbox once, as its final step.")
    for step in draft.steps:
        if step.tool not in allowed:
            raise PlanningError(f"Tool {step.tool} is unavailable.")
        required = "text" if step.tool == "text.echo" else "message"
        if set(step.arguments) != {required} or not step.arguments[required].strip() or len(step.arguments[required]) > 2000:
            raise PlanningError(f"Tool {step.tool} needs one nonempty {required} argument (up to 2000 characters).")
