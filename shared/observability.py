"""Langfuse tracing with PII masking as the last line of defence.

What is traced, and what deliberately is not:
  * LLM calls only. The Langfuse callback handler is attached to the chat model, never to
    the graph, so graph state (which holds the real-value PII vault) is never serialized
    into a trace. Model inputs are already masked by the graph's `mask_pii` node.
  * One `assistant-turn` observation per graph invocation, with the user's raw message (or
    the approval decision) as input and the unmasked final answer as output. Those two are
    exactly what the graph-level masking does NOT cover, so they rely on the mask below.
  * Every turn of a conversation shares `session_id = thread_id`, so a conversation is one
    Langfuse session.

The mask function runs inside the Langfuse SDK on every input, output and metadata value of
every observation before it is exported. It applies the same masker as the graph (IBAN
regex, e-mail, phone, known person names); if it ever raises, Langfuse replaces the value
with a fixed "fully masked" string, so it fails closed.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from langchain_core.language_models import BaseChatModel

from shared.config import Settings
from shared.pii import PiiMasker

TURN_OBSERVATION = "assistant-turn"


class TraceMask:
    """Langfuse `mask` callable. Placeholders are per value and not reversible.

    Langfuse keeps one client resource set per public key and fixes the mask at first
    construction, so this object is shared and the runtime swaps in the current masker.
    """

    def __init__(self, masker: PiiMasker | None = None) -> None:
        self.masker = masker or PiiMasker()

    def __call__(self, *, data: Any, **_: Any) -> Any:
        # One vault per value, so distinct IBANs in one payload stay distinguishable.
        return self._mask(data, {})

    def _mask(self, value: Any, vault: dict[str, str]) -> Any:
        if value is None or isinstance(value, bool | int | float):
            return value
        if isinstance(value, str):
            return self.masker.mask(value, vault)
        if isinstance(value, dict):
            return {str(k): self._mask(v, vault) for k, v in value.items()}
        if isinstance(value, list | tuple | set):
            return [self._mask(v, vault) for v in value]
        if hasattr(value, "model_dump"):  # pydantic models, LangChain messages
            return self._mask(value.model_dump(mode="json"), vault)
        return self.masker.mask(str(value), vault)


TRACE_MASK = TraceMask()


def set_trace_masker(masker: PiiMasker) -> None:
    """Use the runtime's masker (with person names from the database) for all traces."""
    TRACE_MASK.masker = masker


@dataclass
class Tracing:
    """Thin wrapper so the rest of the code does not care whether Langfuse is configured."""

    client: Any = None  # langfuse.Langfuse | None
    handler: Any = None  # langfuse.langchain.CallbackHandler | None

    @property
    def enabled(self) -> bool:
        return self.client is not None

    def instrument(self, llm: BaseChatModel) -> BaseChatModel:
        """Attach the callback handler to the model itself, not to the graph run, so only
        LLM calls are traced. Mutates `llm` (the runtime owns it) and returns it."""
        if self.enabled and self.handler not in (llm.callbacks or []):
            llm.callbacks = [*(llm.callbacks or []), self.handler]
        return llm

    @contextmanager
    def turn(self, thread_id: str, payload: Any, *, user_id: str | None = None) -> Iterator[Any]:
        """Wrap one graph invocation. Yields an object with `.update(output=...)`."""
        if not self.enabled:
            yield _NoopObservation()
            return
        from langfuse import propagate_attributes

        with (
            propagate_attributes(
                session_id=thread_id, user_id=user_id, trace_name=TURN_OBSERVATION
            ),
            self.client.start_as_current_observation(
                name=TURN_OBSERVATION, as_type="agent", input=payload
            ) as observation,
        ):
            yield observation

    def flush(self) -> None:
        if self.enabled:
            self.client.flush()


class _NoopObservation:
    trace_id = None

    def update(self, **_: Any) -> None:
        return None


def build_tracing(
    settings: Settings,
    *,
    tracer_provider: Any = None,
    span_exporter: Any = None,
) -> Tracing:
    """Langfuse client + LLM callback handler, or a no-op when keys are not configured."""
    if not (settings.langfuse_public_key and settings.langfuse_secret_key):
        return Tracing()
    from langfuse import Langfuse
    from langfuse.langchain import CallbackHandler

    client = Langfuse(
        public_key=settings.langfuse_public_key,
        secret_key=settings.langfuse_secret_key.get_secret_value(),
        base_url=settings.langfuse_host,
        environment=settings.langfuse_environment,
        mask=TRACE_MASK,
        tracer_provider=tracer_provider,
        span_exporter=span_exporter,
    )
    return Tracing(client, CallbackHandler(public_key=settings.langfuse_public_key))
