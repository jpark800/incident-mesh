"""The scripted model: a LangChain chat model that plays a scenario's script.

It makes the script's tool calls in order, one per step, then says it is done, and answers the
diagnosis request with the script's diagnosis. It reads its position from the conversation, so it
carries on correctly after a restart. Every test uses it; it never calls a real model.
"""

import json
import re
from collections.abc import Callable, Sequence
from typing import Any

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel, LanguageModelInput
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.messages.ai import UsageMetadata
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import Runnable, RunnableLambda
from langchain_core.tools import BaseTool
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import BaseModel

from incimesh.core.models import Diagnosis
from incimesh.core.scenario import Scenario, ScriptCall
from incimesh.core.tools import model_name

TOP = re.compile(r"\{top:(\w+)\}")
FIRST_ID = re.compile(r'"id": "([^"]+)"')


def usage(messages: Sequence[BaseMessage], output: str) -> UsageMetadata:
    """Roughly four characters a token, so token budgets work as they would with a real model."""
    sent = sum(len(str(m.content)) for m in messages) // 4
    received = len(output) // 4 + 1
    return {"input_tokens": sent, "output_tokens": received, "total_tokens": sent + received}


def top_result(messages: Sequence[BaseMessage], tool: str) -> str:
    """The ID of the first document in the tool's latest result, which a long result's
    truncation leaves intact."""
    for message in reversed(messages):
        if isinstance(message, ToolMessage) and (message.name or "").endswith(tool):
            found = FIRST_ID.search(str(message.content))
            return found.group(1) if found else "none"
    return "none"


class ScriptedModel(BaseChatModel):
    calls: tuple[ScriptCall, ...] = ()
    diagnosis: Diagnosis

    @classmethod
    def for_scenario(cls, scenario: Scenario) -> "ScriptedModel":
        return cls(calls=scenario.script.calls, diagnosis=scenario.scripted_diagnosis())

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(
        self,
        tools: Sequence[dict[str, Any] | type | Callable[..., Any] | BaseTool],
        *,
        tool_choice: str | None = None,
        **kwargs: Any,
    ) -> Runnable[LanguageModelInput, AIMessage]:
        return self.bind(tools=[convert_to_openai_tool(tool) for tool in tools], **kwargs)

    def with_structured_output(
        self, schema: dict[str, Any] | type, *, include_raw: bool = False, **kwargs: Any
    ) -> Runnable[LanguageModelInput, dict[str, Any] | BaseModel]:
        def answer(prompt: LanguageModelInput) -> dict[str, Any] | BaseModel:
            messages = self._convert_input(prompt).to_messages()
            text = self.diagnosis.model_dump_json()
            return Diagnosis.model_validate_json(
                TOP.sub(lambda match: top_result(messages, match.group(1)), text)
            )

        return RunnableLambda(answer)

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        step = sum(isinstance(message, AIMessage) for message in messages)
        if step < len(self.calls):
            call = self.calls[step]
            names: list[str] = [tool["function"]["name"] for tool in kwargs.get("tools", [])]
            name = next(
                (n for n in names if n == call.call or n.endswith(f"__{call.call}")),
                model_name(call.call),
            )
            message = AIMessage(
                content="",
                tool_calls=[{"name": name, "args": call.args, "id": f"call-{step}"}],
                usage_metadata=usage(messages, json.dumps(call.args)),
            )
        else:
            text = "I have enough evidence for a diagnosis."
            message = AIMessage(content=text, usage_metadata=usage(messages, text))
        return ChatResult(generations=[ChatGeneration(message=message)])
