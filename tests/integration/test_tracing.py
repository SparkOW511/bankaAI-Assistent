"""Langfuse tracing: exactly what would be exported, captured in memory (no network).

Checks the two layers of PII protection on traces:
  1. graph state is never traced (only LLM calls and one span per turn);
  2. the Langfuse mask catches what the graph-level masking does not cover: the user's raw
     message and the unmasked final answer.
"""

import json
import uuid

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from mcp.shared.memory import create_connected_server_and_client_session
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import SecretStr

from agents.assistant.runtime import assistant_runtime
from mcp_server.server import build_server
from shared.observability import TURN_OBSERVATION, build_tracing
from tests.fakes import ScriptedChatModel
from tests.integration.helpers import assert_no_pii, decision, start_payment

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("fresh_db")]

GRAPH_NODES = {"mask_pii", "router", "analyst", "payment_planner", "human_approval", "execute",
               "respond", "LangGraph"}  # fmt: skip


@pytest.fixture
def exporter():
    return InMemorySpanExporter()


@pytest.fixture
def tracing(test_settings, exporter):
    # A unique public key gives a fresh Langfuse resource set (with this exporter).
    settings = test_settings.model_copy(
        update={
            "langfuse_public_key": f"pk-lf-test-{uuid.uuid4().hex}",
            "langfuse_secret_key": SecretStr("sk-lf-test"),
            "langfuse_host": "http://127.0.0.1:9",
            "langfuse_environment": "test",
        }
    )
    t = build_tracing(settings, tracer_provider=TracerProvider(), span_exporter=exporter)
    yield t
    t.client.shutdown()


@pytest.fixture
def llm():
    return ScriptedChatModel()


@pytest.fixture
async def rt(test_settings, llm, tracing, seeded_db):
    async with (
        create_connected_server_and_client_session(build_server(test_settings)) as session,
        assistant_runtime(
            test_settings, llm=llm, mcp_session=session, checkpointer=InMemorySaver(),
            tracing=tracing,
        ) as runtime,
    ):  # fmt: skip
        yield runtime


def exported(tracing, exporter) -> list:
    tracing.flush()
    return list(exporter.get_finished_spans())


def span_text(span) -> str:
    return json.dumps(dict(span.attributes or {}), ensure_ascii=False, default=str)


async def run_payment(rt, llm, landlord) -> tuple[str, str]:
    """Payment to the landlord, named in the user's message; returns (thread, answer)."""
    thread = str(uuid.uuid4())
    out = await start_payment(rt, llm, {"configurable": {"thread_id": thread}}, landlord)
    out = await rt.invoke(decision(out.interrupts[0].value["draft"], "approve"), thread)
    return thread, out.value["final_answer"]


async def test_traces_contain_no_real_pii_even_in_final_answer(
    rt, llm, tracing, exporter, landlord, real_pii
):
    _, answer = await run_payment(rt, llm, landlord)
    # The answer shown to the customer does contain real PII ...
    assert landlord["name"] in answer
    spans = exported(tracing, exporter)
    assert spans, "nothing was exported"
    # ... but no exported attribute does.
    for span in spans:
        assert_no_pii(span_text(span), real_pii)

    turns = [s for s in spans if s.name == TURN_OBSERVATION]
    assert len(turns) == 2  # user message + approval
    final = turns[-1].attributes["langfuse.observation.output"]
    assert "<PERSON_" in final, "the final answer must be masked, not dropped"
    first_input = turns[0].attributes["langfuse.observation.input"]
    assert "<PERSON_" in first_input


async def test_only_llm_calls_and_turns_are_traced_not_graph_state(
    rt, llm, tracing, exporter, landlord
):
    thread, _ = await run_payment(rt, llm, landlord)
    spans = exported(tracing, exporter)
    names = {s.name for s in spans}
    assert not names & GRAPH_NODES, f"graph nodes were traced: {names & GRAPH_NODES}"
    assert all("masked_entities" not in span_text(s) for s in spans), "PII vault leaked"

    turns = {s.context.trace_id for s in spans if s.name == TURN_OBSERVATION}
    llm_spans = [s for s in spans if s.name != TURN_OBSERVATION]
    assert len(llm_spans) == len(llm.calls), "every LLM call is traced exactly once"
    assert all(s.context.trace_id in turns for s in llm_spans), "LLM calls nest under a turn"
    sessions = {s.attributes.get("session.id") or s.attributes.get("langfuse.session.id")
                for s in spans}  # fmt: skip
    assert sessions == {thread}, "one Langfuse session per conversation thread"


async def test_resume_with_edited_iban_is_masked(rt, llm, tracing, exporter, landlord, real_pii):
    """An edit decision carries a raw IBAN typed by the customer into the trace input."""
    thread = str(uuid.uuid4())
    config = {"configurable": {"thread_id": thread}}
    out = await start_payment(rt, llm, config, landlord)
    other_iban = next(i for i in real_pii["ibans"] if i != landlord["iban"])
    await rt.invoke(decision(out.interrupts[0].value["draft"], "edit", to_iban=other_iban), thread)
    for span in exported(tracing, exporter):
        assert_no_pii(span_text(span), real_pii)
