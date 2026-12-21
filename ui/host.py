"""Keep the async assistant runtime alive across Streamlit reruns.

Streamlit re-executes the script on every interaction, synchronously. The assistant needs a
long-lived MCP stdio session and database connections, which are async and must be opened
and closed in the same task (anyio task groups). So the runtime lives in one lifecycle task
on a dedicated event-loop thread, and each turn is submitted to that loop.
"""

import asyncio
import threading
from concurrent.futures import Future
from typing import Any

from langgraph.types import Command, GraphOutput

from agents.assistant.runtime import AssistantRuntime, assistant_runtime
from shared.config import Settings

TURN_TIMEOUT_SECONDS = 180
STARTUP_TIMEOUT_SECONDS = 60


class RuntimeHost:
    def __init__(self, settings: Settings | None = None) -> None:
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(
            target=self._loop.run_forever, name="assistant-runtime", daemon=True
        )
        self._thread.start()
        self._ready: Future[AssistantRuntime] = Future()
        self._stop: asyncio.Event | None = None
        self._lifecycle = asyncio.run_coroutine_threadsafe(self._serve(settings), self._loop)
        self.runtime = self._ready.result(timeout=STARTUP_TIMEOUT_SECONDS)

    async def _serve(self, settings: Settings | None) -> None:
        self._stop = asyncio.Event()
        try:
            async with assistant_runtime(settings) as rt:
                self._ready.set_result(rt)
                await self._stop.wait()
        except BaseException as exc:
            if not self._ready.done():
                self._ready.set_exception(exc)
            raise

    def invoke(self, payload: dict | Command, thread_id: str) -> GraphOutput:
        """Run one turn on the runtime's loop and wait for it (blocking)."""
        future = asyncio.run_coroutine_threadsafe(
            self.runtime.invoke(payload, thread_id), self._loop
        )
        return future.result(timeout=TURN_TIMEOUT_SECONDS)

    def close(self) -> None:
        if self._stop is not None:
            self._loop.call_soon_threadsafe(self._stop.set)
        try:
            self._lifecycle.result(timeout=10)
        finally:
            self._loop.call_soon_threadsafe(self._loop.stop)


def describe(out: GraphOutput) -> dict[str, Any]:
    """Normalize a graph result for the UI: an approval request or a final answer."""
    if out.interrupts:
        return {"approval": out.interrupts[0].value}
    return {"answer": out.value.get("final_answer") or ""}
