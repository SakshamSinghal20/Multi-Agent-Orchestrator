"""The shopping research team. Each agent reasons only over facts it was given or fetched."""

from pathlib import Path

from langchain.chat_models import init_chat_model
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel

from app.config import settings
from app.schemas import Requirements

PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"


def prompt(name: str) -> str:
    return (PROMPTS_DIR / f"{name}.md").read_text(encoding="utf-8")


def ask_llm(schema: type[BaseModel], system: str, human: str):
    """One structured LLM call. json_schema makes the provider constrain the output to `schema`.
    reasoning=False turns thinking off and num_ctx/client_kwargs bound memory and time (ChatOllama options)."""
    llm = init_chat_model(settings.llm_model, temperature=0, reasoning=False,
                          num_ctx=8192, client_kwargs={"timeout": 300})
    return llm.with_structured_output(schema, method="json_schema").invoke([SystemMessage(system), HumanMessage(human)])


# --- Requirement agent: runs during planning, so the operator confirms the requirements with the plan ---

def extract_requirements(goal: str) -> Requirements:
    return ask_llm(Requirements, prompt("requirements"), f"Request:\n{goal}")
