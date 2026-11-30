"""Capture real Symphony TUI screens for the landing page.

Runs the unmodified ``CodingAgentApp`` under Textual's Pilot with a scripted,
offline provider (no API keys, no network inference) in a throwaway HOME and
demo workspace, then saves Textual's own SVG export of each scene.

    uv run python site/capture/capture.py            # writes site/capture/out/*.svg
    uv run python site/capture/render.py             # rasterizes to site/public/shots/*.png
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = Path(__file__).resolve().parent / "out"
MODEL = "anthropic:claude-opus-4-8"
CHILD_MODEL = "openai:gpt-5.5"
SIZE = (124, 38)

# Isolate everything before importing Symphony.
HOME = Path(tempfile.mkdtemp(prefix="symphony-site-"))
os.environ["HOME"] = str(HOME)
os.environ["SYMPHONY_HOME"] = str(HOME / ".symphony")
for key in list(os.environ):
    if key.endswith(("_API_KEY", "_TOKEN")) or key.startswith(("LANGFUSE_", "OPENAI_", "ANTHROPIC_")):
        del os.environ[key]

sys.path.insert(0, str(ROOT / "coding_agent" / "tests"))

from core_ai.models import list_models  # noqa: E402
from core_ai.types import StreamEvent  # noqa: E402
from scripted_registry import first_user_text  # noqa: E402

from coding_agent import CodingAgent  # noqa: E402
from coding_agent.addons.plugins.themes import _read_theme  # noqa: E402
from coding_agent.tui import app as tui_app  # noqa: E402
from coding_agent.tui.theme.plugin_palette import palette_for  # noqa: E402

LIGHT_THEME = Path("/Users/sarthak/.symphony/plugins/marketplaces/symphony-themes/plugins/symphony/themes/symphony-daylight.toml")
LIGHT_SHOTS = os.getenv("SYMPHONY_LIGHT_SHOTS") == "1"


# ---------------------------------------------------------------- demo repo
def make_workspace() -> Path:
    ws = HOME / "acme-api"
    (ws / "src" / "acme").mkdir(parents=True)
    (ws / "tests").mkdir()
    (ws / "README.md").write_text("# acme-api\n\nBilling and auth service.\n")
    (ws / "AGENTS.md").write_text("Run `pytest -q` before you finish. Keep handlers thin.\n")
    (ws / "pyproject.toml").write_text(
        '[project]\nname = "acme-api"\nversion = "0.4.0"\n\n[tool.pytest.ini_options]\npythonpath = ["src"]\n'
    )
    (ws / "src" / "acme" / "__init__.py").write_text("")
    (ws / "src" / "acme" / "ratelimit.py").write_text(
        '"""Token-bucket rate limiting for the public API."""\n\n'
        "import time\n\n\n"
        "class TokenBucket:\n"
        "    def __init__(self, rate: float, burst: int) -> None:\n"
        "        self.rate = rate\n"
        "        self.burst = burst\n"
        "        self.tokens = burst\n"
        "        self.updated = time.time()\n\n"
        "    def allow(self) -> bool:\n"
        "        now = time.time()\n"
        "        self.tokens = min(self.burst, self.tokens + (now - self.updated) * self.rate)\n"
        "        self.updated = now\n"
        "        if self.tokens >= 1:\n"
        "            self.tokens -= 1\n"
        "            return True\n"
        "        return False\n"
    )
    (ws / "tests" / "test_ratelimit.py").write_text(
        "from acme.ratelimit import TokenBucket\n\n\n"
        "def test_burst_then_block():\n"
        "    bucket = TokenBucket(rate=1, burst=2)\n"
        "    assert bucket.allow() and bucket.allow()\n"
        "    assert not bucket.allow()\n"
    )
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=ws, check=True)
    subprocess.run(["git", "add", "."], cwd=ws, check=True)
    subprocess.run(
        ["git", "-c", "user.name=demo", "-c", "user.email=demo@example.com", "commit", "-qm", "init"],
        cwd=ws, check=True,
    )
    return ws


# ---------------------------------------------------------------- scripts
# A turn is a list of steps: ("think", text) | ("say", text) | ("tool", name, args)
FIX = "The rate limiter breaks when the system clock jumps backwards. Fix it and run the tests."
ASK = "Add a /healthz endpoint."
PLAN = "Audit the auth and billing modules in parallel and report risks."
APPROVE = "Clean up the build artifacts."

OLD = "        now = time.time()\n"
NEW = "        now = time.monotonic()\n"

SCRIPTS: dict[str, list[list[tuple]]] = {
    FIX: [
        [
            ("think", "The bucket refills from wall-clock deltas. If time.time() goes backwards, "
                      "the delta is negative and tokens drain. Use a monotonic clock."),
            ("tool", "search", {"query": "time.time()", "path": "src"}),
            ("tool", "read_file", {"path": "src/acme/ratelimit.py"}),
        ],
        [
            ("say", "`TokenBucket` uses `time.time()`, which can move backwards after an NTP sync. "
                    "Switching both reads to `time.monotonic()`."),
            ("tool", "patch", {"path": "src/acme/ratelimit.py", "old_str": OLD, "new_str": NEW}),
            ("tool", "patch", {"path": "src/acme/ratelimit.py",
                               "old_str": "        self.updated = time.time()\n",
                               "new_str": "        self.updated = time.monotonic()\n"}),
        ],
        [
            ("tool", "bash", {"command": "python -m pytest -q", "timeout": 60}),
        ],
        [
            ("say", "Fixed. `TokenBucket` now measures elapsed time with `time.monotonic()`, so a "
                    "backwards clock jump can no longer drain the bucket.\n\n"
                    "- `src/acme/ratelimit.py`: two reads switched to the monotonic clock\n"
                    "- `pytest -q`: **1 passed**\n\n"
                    "Want me to add a regression test that fakes a clock jump?"),
        ],
    ],
    ASK: [
        [
            ("think", "Unclear which framework and whether the check should touch the database."),
            ("tool", "ask_user", {"questions": [{
                "id": "depth", "header": "Health check",
                "question": "How deep should /healthz check?",
                "options": [
                    {"label": "Liveness only", "description": "Return 200 if the process is up"},
                    {"label": "Readiness", "description": "Also ping Postgres and Redis"},
                    {"label": "Both", "description": "/healthz for liveness, /readyz for readiness"},
                ],
            }]}),
        ],
    ],
    PLAN: [
        [
            ("say", "Splitting this into two independent audits."),
            ("tool", "spawn_agent", {"prompt": "Audit src/acme/auth for token handling risks.",
                                     "label": "Auth audit", "model_id": CHILD_MODEL, "background": True}),
            ("tool", "spawn_agent", {"prompt": "Audit src/acme/billing for rounding and idempotency risks.",
                                     "label": "Billing audit", "model_id": CHILD_MODEL, "background": True}),
        ],
        [("say", "Both audits are running in the background. I'll merge their findings when they report back.")],
    ],
    "Audit src/acme/auth for token handling risks.": [
        [("think", "Look for token comparison and expiry handling."),
         ("tool", "search", {"query": "token", "path": "src"})],
        [("say", "No constant-time comparison on refresh tokens.")],
    ],
    "Audit src/acme/billing for rounding and idempotency risks.": [
        [("tool", "search", {"query": "round(", "path": "src"})],
        [("say", "Invoice totals use float rounding.")],
    ],
    APPROVE: [
        [("say", "Removing the generated build output."),
         ("tool", "bash", {"command": "rm -rf build/ dist/ *.egg-info", "timeout": 30})],
    ],
}


ACTIVITY = {
    "search": {"verb": "Investigating", "reason": "Find where the limiter reads the clock", "group": "investigate"},
    "read_file": {"verb": "Investigating", "reason": "Read the token bucket", "group": "investigate"},
    "patch": {"verb": "Editing", "reason": "Switch to a monotonic clock", "group": "edit"},
    "bash": {"verb": "Testing", "reason": "Run the test suite"},
}


class Registry:
    """Offline registry: replays SCRIPTS keyed by the first user prompt."""

    def __init__(self, delay: float = 0.0) -> None:
        self.steps: dict[str, int] = {}
        self.delay = delay

    async def aclose(self) -> None:
        return None

    def namespaces(self):
        return ("anthropic", "openai")

    def models(self, provider=None):
        return list_models(provider)

    async def stream(self, model_id, messages, tools=None, **kwargs):
        del model_id, tools, kwargs
        key = first_user_text(messages)
        turns = SCRIPTS.get(key, [])
        step = self.steps[key] = self.steps.get(key, -1) + 1
        if self.delay:
            await asyncio.sleep(self.delay)
        if step >= len(turns):
            yield StreamEvent(type="text_delta", delta="Done.")
            yield StreamEvent(type="done")
            return
        index = 0
        for item in turns[step]:
            if item[0] == "think":
                yield StreamEvent(type="reasoning_delta", delta=item[1])
            elif item[0] == "say":
                yield StreamEvent(type="text_delta", delta=item[1])
            else:
                _, name, args = item
                payload = dict(args)
                payload.setdefault("activity", ACTIVITY.get(name, {"verb": "Working", "reason": "Make the change"}))
                call_id = f"call-{key[:6]}-{step}-{index}"
                yield StreamEvent(type="toolcall_start", content_index=index, tool_call_id=call_id, tool_name=name)
                yield StreamEvent(type="toolcall_delta", content_index=index, delta=json.dumps(payload))
                index += 1
        yield StreamEvent(type="usage", prompt_tokens=18_400 + step * 2_100, completion_tokens=320,
                          cache_read_tokens=15_000)
        yield StreamEvent(type="done")


# ---------------------------------------------------------------- driving
def write_config(always_allow: bool) -> None:
    path = HOME / ".symphony" / "config.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.loads(path.read_text()) if path.exists() else {}
    data.setdefault("approvals", {})["mode"] = "always_allow" if always_allow else "ask"
    data.setdefault("approvals", {})["require_for_bash"] = not always_allow
    path.write_text(json.dumps(data))


def install(ws: Path, delay: float = 0.0) -> None:
    registry = Registry(delay=delay)

    def build_agent(**kwargs):
        return CodingAgent(registry=registry, model_id=MODEL, workspace=ws,
                           sink=kwargs["sink"], config=kwargs["config"])

    tui_app.build_agent = build_agent


async def type_and_send(pilot, text: str) -> None:
    await pilot.press(*text)
    await pilot.press("enter")


async def wait_idle(app, pilot, timeout: float = 20.0) -> None:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    await pilot.pause(0.3)
    while app._busy and loop.time() < end:
        await pilot.pause(0.2)
    await pilot.pause(0.6)


def shot(app, name: str) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    if LIGHT_SHOTS:
        name += "-light"
    path = Path(app.save_screenshot(f"{name}.svg", path=str(OUT)))
    if name in {"diff-light", "subagent-child-light"}:
        if name == "diff-light":
            backgrounds, foregrounds = DAYLIGHT_DIFF_BACKGROUNDS, DAYLIGHT_DIFF_FOREGROUNDS
        else:
            # The child transcript overlay still paints some cells with the default dark palette.
            backgrounds = {"#0a0a0a": "#faf8f5", "#1e1e1e": "#ebe7e2", "#191919": "#f0ece7"}
            foregrounds = {
                "#c5c8c6": "#575162", "#ededed": "#302d39",
                "#a2adb8": "#676171", "#8ab4cf": "#245fa5", "#858585": "#696570",
            }
        svg = path.read_text()
        for old, new in backgrounds.items():
            svg = svg.replace(f'fill="{old}"', f'fill="{new}"')
        for old, new in foregrounds.items():
            svg = svg.replace(f"fill: {old}", f"fill: {new}")
        path.write_text(svg)
    print("saved", path)


def new_app(ws: Path):
    return tui_app.CodingAgentApp(workspace=ws, model_id=MODEL, enable_learning=False)


async def apply_shot_theme(app, pilot) -> None:
    if LIGHT_SHOTS:
        app.show_theme(palette_for(_read_theme("symphony", LIGHT_THEME)))
        await pilot.pause()


async def scene_welcome(ws: Path) -> None:
    install(ws)
    app = new_app(ws)
    async with app.run_test(size=SIZE) as pilot:
        await apply_shot_theme(app, pilot)
        await pilot.pause(1.2)
        shot(app, "welcome")
        await pilot.press("/")
        await pilot.pause(0.6)
        shot(app, "slash")
        await pilot.press("backspace")
        await pilot.press(*"/model ")
        await pilot.pause(0.6)
        shot(app, "model")


async def scene_fix(ws: Path) -> None:
    write_config(always_allow=True)
    install(ws)
    app = new_app(ws)
    async with app.run_test(size=SIZE) as pilot:
        await apply_shot_theme(app, pilot)
        await pilot.pause(1.0)
        await type_and_send(pilot, FIX)
        await wait_idle(app, pilot)
        shot(app, "fix")
        await pilot.press(*"/diff")
        await pilot.press("enter")
        await pilot.pause(1.0)
        shot(app, "diff")
    write_config(always_allow=False)
    subprocess.run(["git", "checkout", "-q", "."], cwd=ws, check=True)


async def scene_approve(ws: Path) -> None:
    # Same task as scene_fix, but approvals on: the run pauses at the test command
    # with the search/read/patch calls visible above it.
    write_config(always_allow=False)
    install(ws)
    app = new_app(ws)
    async with app.run_test(size=SIZE) as pilot:
        await apply_shot_theme(app, pilot)
        await pilot.pause(1.0)
        await type_and_send(pilot, FIX)
        await pilot.pause(3.0)
        shot(app, "approve")
        await pilot.press("escape", "escape")
        await pilot.pause(0.3)
    subprocess.run(["git", "checkout", "-q", "."], cwd=ws, check=True)


# /diff still uses literal dark colors for its chrome. Adapt those runs for the
# Daylight replay; the patch's theme-aware syntax and add/remove colors stay intact.
DAYLIGHT_DIFF_BACKGROUNDS = {
    "#0a0a0a": "#faf8f5",  # Drawer and header.
    "#080a0b": "#f4f1ed",  # Code body.
    "#171717": "#ebe7e2",  # File header.
    "#171b1c": "#efe6d4",  # Focused close button.
    "#787775": "#e7e3de",  # Dimmed main terminal behind the drawer.
}
DAYLIGHT_DIFF_FOREGROUNDS = {
    "#262626": "#b9b1aa",
    "#d9dde0": "#302d39",
    "#aeb8bc": "#595360",
    "#d0d0d0": "#302d39",
    "#858d91": "#655e68",
    "#737b7f": "#655e68",
    "#f2d675": "#80570f",
    "#8fc49a": "#377747",
    "#df8b91": "#b73350",
}


def demo_frame(app, *, daylight_diff: bool = False) -> list:
    """Keep the compositor's color runs, not screenshots, for selectable text."""
    update = app.screen._compositor.render_update(
        full=True, screen_stack=app._background_screens, simplify=True
    )
    rows = []
    for strips in update.strips:
        row = []
        for strip in strips:
            for text, style, control in strip:
                if control or not text:
                    continue
                fg = style.color.get_truecolor().hex if style and style.color else None
                bg = style.bgcolor.get_truecolor().hex if style and style.bgcolor else None
                if daylight_diff:
                    fg = DAYLIGHT_DIFF_FOREGROUNDS.get(fg, fg)
                    bg = DAYLIGHT_DIFF_BACKGROUNDS.get(bg, bg)
                row.append([text, fg, bg, bool(style and style.bold)])
        rows.append(row)
    return rows


async def capture_session(ws: Path, theme: str) -> dict:
    install(ws, delay=0.35)
    app = new_app(ws)
    frames = {}
    async with app.run_test(size=(100, 28)) as pilot:
        if theme == "light":
            app.show_theme(palette_for(_read_theme("symphony", LIGHT_THEME)))
        await pilot.pause(0.8)
        await pilot.press(*FIX)
        await pilot.pause()
        frames["welcome"] = demo_frame(app)
        await pilot.press("enter")
        for _ in range(50):
            await pilot.pause(0.1)
            if app._pending_question_id:
                break
        assert app._pending_question_id, "The walkthrough never received a shell approval prompt"
        frames["approval"] = demo_frame(app)
        await pilot.press("enter")
        await wait_idle(app, pilot)
        assert not app._busy and not app._pending_question_id
        frames["result"] = demo_frame(app)
        await type_and_send(pilot, "/diff")
        await pilot.pause(0.5)
        frames["diff"] = demo_frame(app, daylight_diff=theme == "light")
    return frames


async def scene_demo(ws: Path) -> None:
    write_config(always_allow=False)
    themes = {"dark": await capture_session(ws, "dark")}
    subprocess.run(["git", "checkout", "-q", "."], cwd=ws, check=True)
    themes["light"] = await capture_session(ws, "light")

    # Verify the demo patch and result rather than relying on the scripted reply alone.
    assert (ws / "src/acme/ratelimit.py").read_text().count("time.monotonic()") == 2
    result = subprocess.run([sys.executable, "-m", "pytest", "-q"], cwd=ws, check=True, capture_output=True, text=True)
    assert "1 passed" in result.stdout
    diff = subprocess.check_output(["git", "diff", "--", "src/acme/ratelimit.py"], cwd=ws, text=True)
    assert "-        self.updated = time.time()" in diff and "+        self.updated = time.monotonic()" in diff
    dest = ROOT / "site/app/demo-frames.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps({"themes": themes}, ensure_ascii=False, separators=(",", ":")) + "\n")
    print("saved", dest)
    subprocess.run(["git", "checkout", "-q", "."], cwd=ws, check=True)


async def scene_ask(ws: Path) -> None:
    install(ws)
    app = new_app(ws)
    async with app.run_test(size=SIZE) as pilot:
        await apply_shot_theme(app, pilot)
        await pilot.pause(1.0)
        await type_and_send(pilot, ASK)
        await pilot.pause(2.0)
        shot(app, "ask")
        await pilot.press("escape", "escape")
        await pilot.pause(0.3)


async def scene_subagents(ws: Path) -> None:
    install(ws, delay=0.4)
    app = new_app(ws)
    async with app.run_test(size=SIZE) as pilot:
        await apply_shot_theme(app, pilot)
        await pilot.pause(1.0)
        await type_and_send(pilot, PLAN)
        await wait_idle(app, pilot, timeout=25)
        await pilot.pause(2.5)
        shot(app, "subagents")
        await pilot.press("ctrl+g")
        await pilot.pause(1.0)
        shot(app, "subagent-tasks")
        await pilot.press("enter")
        await pilot.pause(1.2)
        shot(app, "subagent-child")
        await pilot.press("escape")
        await pilot.pause(0.5)
        await pilot.press("ctrl+b")
        await pilot.pause(1.5)
        shot(app, "dashboard")


async def main(selected: list[str]) -> None:
    ws = make_workspace()
    scenes = {
        "welcome": scene_welcome, "fix": scene_fix, "approve": scene_approve,
        "ask": scene_ask, "subagents": scene_subagents, "demo": scene_demo,
    }
    try:
        for name in selected or scenes:
            await scenes[name](ws)
    finally:
        shutil.rmtree(HOME, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
