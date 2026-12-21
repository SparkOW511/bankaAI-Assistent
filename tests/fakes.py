"""A scripted chat model: deterministic, offline, and records everything it was shown."""

import json
import re
from collections.abc import Callable, Sequence
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field

Step = AIMessage | Callable[[Sequence[BaseMessage]], AIMessage]


class ScriptedChatModel(BaseChatModel):
    script: list[Any] = Field(default_factory=list)
    calls: list[list[BaseMessage]] = Field(default_factory=list)
    bound: list[list[str]] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools, **kwargs):
        self.bound.append(sorted(getattr(t, "name", None) or t.__name__ for t in tools))
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        self.calls.append(list(messages))
        if not self.script:
            raise AssertionError("ScriptedChatModel ran out of scripted responses")
        step = self.script.pop(0)
        message = step(messages) if callable(step) else step
        return ChatResult(generations=[ChatGeneration(message=message)])

    def seen_text(self) -> str:
        """Everything the model was ever shown, as one string (for PII assertions)."""
        parts = []
        for call in self.calls:
            for m in call:
                parts.append(m.content if isinstance(m.content, str) else json.dumps(m.content))
                parts.extend(json.dumps(tc["args"]) for tc in getattr(m, "tool_calls", []) or [])
        return "\n".join(parts)


_call_counter = iter(range(10**6))


def tool_call(name: str, /, content: str = "", **args) -> AIMessage:
    return AIMessage(
        content=content,
        tool_calls=[{"name": name, "args": args, "id": f"call_{next(_call_counter)}"}],
    )


def tool_calls(*calls: tuple[str, dict], content: str = "") -> AIMessage:
    return AIMessage(
        content=content,
        tool_calls=[{"name": n, "args": a, "id": f"call_{next(_call_counter)}"} for n, a in calls],
    )


def route(intent: str) -> AIMessage:
    return tool_call("RouteDecision", intent=intent)


def last_tool_json(messages: Sequence[BaseMessage]) -> dict:
    msg = next(m for m in reversed(messages) if isinstance(m, ToolMessage))
    return json.loads(msg.content)


def placeholders_in_last_human(messages: Sequence[BaseMessage], kind: str) -> list[str]:
    msg = next(m for m in reversed(messages) if isinstance(m, HumanMessage))
    return re.findall(rf"<{kind}_\d+>", msg.content)
