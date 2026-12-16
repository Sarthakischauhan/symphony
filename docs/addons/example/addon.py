"""Example Symphony user addon: one tool, one command, one event handler, one interface component.

Copy this folder to ~/.symphony/addons/example/ and run /reload.
"""

from core_harness import Tool
from core_harness import CommandSpec, ExtensionAPI

turns_seen = 0


def word_count(text: str) -> str:
    """Count the words in a piece of text."""
    return str(len(text.split()))


def _count_turn(event: str, payload: dict) -> None:
    global turns_seen
    turns_seen += 1


def _hello(argument: str) -> str:
    who = argument or "there"
    return f"Hello, {who}! The example addon has seen {turns_seen} turns."


# A generate_ui component: a service's health as a badge beside its uptime. The agent uses it as
# {"type": "ServiceHealth", "props": {"name": "api", "status": "success", "uptime": "99.98%"}}.
SERVICE_HEALTH = {
    "root": "row",
    "elements": {
        "row": {"type": "Stack", "props": {"direction": "horizontal", "gap": 2}, "children": ["name", "badge", "uptime"]},
        "name": {"type": "Text", "props": {"content": {"$prop": "name"}, "bold": True}},
        "badge": {"type": "Badge", "props": {"label": {"$prop": "status"}, "tone": {"$prop": "status"}}},
        "uptime": {"type": "Text", "props": {"content": {"$prop": "uptime", "default": ""}, "tone": "muted"}},
    },
}

_unsubscribe = None


def setup(api: ExtensionAPI) -> None:
    global _unsubscribe
    api.register_tool(Tool(word_count, name="example_word_count"))
    api.register_command(CommandSpec("hello", "Say hello from the example addon", _hello, "[name]"))
    _unsubscribe = api.on("turn_completed", _count_turn)
    api.register_ui_component("ServiceHealth", SERVICE_HEALTH, description="A service's name, health badge and uptime",
                              props={"name": "", "status": "success, warn or danger", "uptime": ""})


def dispose() -> None:
    if _unsubscribe is not None:
        _unsubscribe()
