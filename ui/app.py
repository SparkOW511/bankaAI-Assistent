"""Streamlit chat UI with human-in-the-loop payment approval.

    uv run streamlit run ui/app.py

Approval works exactly as in the CLI: the card shows the draft as read from the database,
and only a click on Approve sends `Command(resume=ApprovalDecision)` for that exact draft
id and version. While a card is open, the chat input is disabled.

On the public demo a password gate and message limits apply (ui/limits.py).
"""

import time
import uuid

import streamlit as st
from langgraph.types import Command

from agents.assistant.state import ApprovalDecision
from shared.config import get_settings
from shared.llm import describe_provider_error
from ui import host as host_module
from ui import limits
from ui.render import CARD_CSS, card_html, plain_markdown, safe_markdown

st.set_page_config(page_title="banka asistent", layout="centered")

AVATARS = {"user": ":material/person:", "assistant": ":material/account_balance:"}


@st.cache_resource(show_spinner="Zaganjam asistenta ...")
def get_host() -> host_module.RuntimeHost:
    return host_module.RuntimeHost()


@st.cache_resource
def get_hourly_limiter(limit: int) -> limits.SlidingWindowLimiter:
    return limits.SlidingWindowLimiter(limit)


def _login_gate() -> None:
    """Stop the script here until the session has entered the demo password."""
    password = get_settings().ui_password
    ss = st.session_state
    if password is None or ss.get("authenticated"):
        return
    st.subheader("banka asistent", anchor=False)
    with st.form("login", border=False, enter_to_submit=True):
        supplied = st.text_input("Geslo", type="password")
        submitted = st.form_submit_button("Prijava", type="primary")
    if submitted:
        if time.monotonic() < ss.get("login_locked_until", 0.0):
            st.error("Preveč napačnih poskusov. Poskusite znova čez nekaj minut.")
        elif limits.password_matches(supplied, password.get_secret_value()):
            ss.authenticated = True
            ss.pop("login_failures", None)
            st.rerun()
        else:
            time.sleep(limits.LOGIN_FAILURE_DELAY_SECONDS)
            ss.login_failures = ss.get("login_failures", 0) + 1
            if ss.login_failures >= limits.LOGIN_MAX_FAILURES:
                ss.login_locked_until = time.monotonic() + limits.LOGIN_LOCKOUT_SECONDS
                ss.login_failures = 0
            st.error("Napačno geslo.")
    st.stop()


def _session_limit_reached() -> bool:
    limit = get_settings().ui_max_messages_per_session
    return limit is not None and st.session_state.get("sent", 0) >= limit


def _within_hourly_limit() -> bool:
    limit = get_settings().ui_max_messages_per_hour
    return limit is None or get_hourly_limiter(limit).try_acquire()


def _state() -> dict:
    ss = st.session_state
    if "thread_id" not in ss:
        ss.thread_id = str(uuid.uuid4())
        ss.messages = []  # [{"role": "user"|"assistant", "content": str}]
        ss.approval = None  # interrupt payload while a card is open
    return ss


def _run_turn(payload: dict | Command) -> None:
    ss = _state()
    try:
        result = host_module.describe(get_host().invoke(payload, ss.thread_id))
    except Exception as exc:
        reason = describe_provider_error(exc)
        if reason is None:
            raise
        ss.messages.append({"role": "assistant", "content": f"Napaka pri modelu: {reason}."})
        return
    if "approval" in result:
        ss.approval = result["approval"]
    else:
        ss.approval = None
        ss.messages.append({"role": "assistant", "content": result["answer"]})


def _decide(action: str) -> None:
    ss = _state()
    draft = ss.approval["draft"]
    decision = ApprovalDecision(action=action, draft_id=draft["id"], version=draft["version"])
    _run_turn(Command(resume=decision.model_dump(mode="json")))


def _new_conversation() -> None:
    for key in ("thread_id", "messages", "approval"):
        st.session_state.pop(key, None)


# ----------------------------------------------------------------------------- layout
_login_gate()
ss = _state()
st.markdown(CARD_CSS, unsafe_allow_html=True)  # static CSS only, no data

header = st.container(
    horizontal=True, vertical_alignment="center", horizontal_alignment="distribute"
)
with header:
    st.subheader("banka asistent", anchor=False)
    st.button("Nov pogovor", type="tertiary", on_click=_new_conversation)

if not ss.messages and ss.approval is None:
    st.caption(
        "Vprašajte o računih, porabi, preteklih prejemnikih, tečajih ECB ali cenah goriva, "
        "ali pa naj pripravim plačilo. Vsako plačilo potrdite sami."
    )

for msg in ss.messages:
    with st.chat_message(msg["role"], avatar=AVATARS[msg["role"]]):
        render = plain_markdown if msg["role"] == "user" else safe_markdown
        st.markdown(render(msg["content"]))

if ss.approval is not None:
    with st.chat_message("assistant", avatar=AVATARS["assistant"]):
        st.html(card_html(ss.approval["draft"], ss.approval.get("note")))
        with st.container(horizontal=True):
            st.button("Odobri", type="primary", on_click=_decide, args=("approve",))
            st.button("Zavrni", type="secondary", on_click=_decide, args=("reject",))

limit_reached = _session_limit_reached()
if limit_reached:
    st.caption("Doseženo je največje število sporočil v tej seji demo različice.")
if ss.approval:
    placeholder = "Najprej odobrite ali zavrnite plačilo"
elif limit_reached:
    placeholder = "Ni več sporočil v tej seji"
else:
    placeholder = "Sporočilo"
prompt = st.chat_input(placeholder, disabled=ss.approval is not None or limit_reached)
if prompt:
    # Counted per browser session, not per conversation: "Nov pogovor" does not reset it.
    ss.sent = ss.get("sent", 0) + 1
    ss.messages.append({"role": "user", "content": prompt})
    if not _within_hourly_limit():
        ss.messages.append(
            {
                "role": "assistant",
                "content": "Demo je ta trenutek preobremenjen. Poskusite znova čez eno uro.",
            }
        )
        st.rerun()
    with st.chat_message("user", avatar=AVATARS["user"]):
        st.markdown(plain_markdown(prompt))
    with st.chat_message("assistant", avatar=AVATARS["assistant"]), st.spinner("Delam ..."):
        _run_turn({"user_input": prompt})
    st.rerun()
