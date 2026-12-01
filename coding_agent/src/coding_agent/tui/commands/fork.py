"""``/fork`` and ``f`` on a finished subagent: copy a conversation and switch into it."""

from __future__ import annotations

from typing import TYPE_CHECKING, Awaitable, Callable

from coding_agent.addons.persistence.jsonl import JsonlPersistence
from coding_agent.child_threads import ChildRunning, UnknownChild
from coding_agent.config.credentials import OFFLINE_HINT
from coding_agent.tui.commands.manager import BUSY_SWITCH_NOTICE, resume_session

if TYPE_CHECKING:
    from coding_agent.tui.app import CodingAgentApp

QUEUED_AFTER_FORK_NOTICE = "Your message sent during the fork is waiting · Send now or Edit it above the composer"


async def fork_session(app: CodingAgentApp) -> None:
    """Copy this conversation through its latest completed turn and switch into it.

    An unfinished turn is not included.
    """
    agent = app._agent
    if agent is None:
        app.add_notice(OFFLINE_HINT, "error")
        return
    store = agent.persistence
    if not isinstance(store, JsonlPersistence):
        app.add_notice("This session cannot be forked.", "warning")
        return
    await fork_into(app, lambda: store.fork_session(agent.session_id))


async def _write_fork(app: CodingAgentApp, fork: Callable[[], Awaitable[tuple[str, int]]]) -> str | None:
    """The new session id, or None after telling the user why the fork failed."""
    try:
        new_id, _selected = await fork()
    except (ChildRunning, UnknownChild) as exc:
        app.add_notice(str(exc), "warning")
        return None
    except (OSError, ValueError) as exc:
        missing = "not found" in str(exc)
        app.add_notice("No completed turn to fork from yet." if missing else f"Fork failed · {exc}",
                       "warning" if missing else "error")
        return None
    return new_id


async def fork_into(app: CodingAgentApp, fork: Callable[[], Awaitable[tuple[str, int]]]) -> None:
    """Run ``fork`` (``/fork``, or ``f`` on a finished subagent) and resume the new session.

    Refused while a turn runs. The app stays busy for the whole fork, so a
    message sent meanwhile is queued instead of starting a turn, and the new
    session is always opened once it exists. ``_forking`` tells Esc there is
    no run to cancel. A message queued during the fork is not sent on its
    own: the new conversation's history is still loading, and the user wrote
    it before seeing that conversation, so it waits in the queue row.
    """
    if app._busy:
        app.add_notice(BUSY_SWITCH_NOTICE, "warning")
        return
    queued_before = len(app._queued_turns)
    app._busy = app._forking = True
    try:
        new_id = await _write_fork(app, fork)
    finally:
        app._busy = app._forking = False
    if new_id is not None:
        # No await between releasing busy and resume_session's own busy check.
        await resume_session(app, new_id)
        if app.session_id == new_id:
            app.add_notice(f"Forked · {new_id[:8]}", "success")
    if len(app._queued_turns) > queued_before:
        app.add_notice(QUEUED_AFTER_FORK_NOTICE, "warning")
