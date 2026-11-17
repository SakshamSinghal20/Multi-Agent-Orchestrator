"""The Chat agent: answers from the model's own knowledge, with the conversation so far as context."""
from langchain_core.messages import HumanMessage, SystemMessage

from app.assistant.base import today
from app.llm import prompt, stream_chain


def reply(history, content, chat_id=None):
    system = prompt("chat").replace("{today}", today())
    yield from stream_chain([SystemMessage(system), *history, HumanMessage(content)])
