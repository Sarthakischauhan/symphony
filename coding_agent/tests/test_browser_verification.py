from __future__ import annotations

import asyncio
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock

import pytest
from coding_agent.addons.approvals import ApprovalPolicy, matching_rule
from coding_agent.addons.plugins.install import set_enabled
from coding_agent.browser_runtime import BrowserRuntime, allowed_url, local_origin
from coding_agent.config.config import ApprovalConfig, CodingAgentConfig
from coding_agent.tools.browser import BrowserTool
from playwright.sync_api import Error, sync_playwright
from scripted_registry import ScriptedRegistry

from coding_agent import CodingAgent

BROWSER_EXECUTABLE = os.environ.get("SYMPHONY_BROWSER_EXECUTABLE", "")
HTML = b"""<!doctype html><html><head><title>Verification fixture</title></head><body>
<h1>Checkout</h1><label>Email <input type=email></label><button id=submit>Continue</button>
<div id=result role=status></div><script>
document.querySelector('#submit').onclick = () => {
  document.querySelector('#result').textContent = 'Order ready';
  console.error('fixture diagnostic'); fetch('/failure');
};
</script></body></html>"""


class FixtureHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        status, body = (503, b"unavailable") if self.path == "/failure" else (200, HTML)
        self.send_response(status)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def application():
    server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_plugin_is_bundled_lazy_and_disableable(tmp_path):
    agent = CodingAgent(registry=ScriptedRegistry({}), model_id="fake:test", workspace=tmp_path)
    plugin = agent.plugins.find("build-verify")
    tool = agent.harness.tools["browser"]
    assert plugin.key == "bundled:build-verify" and plugin.scope == "bundled" and plugin.runs_addon
    assert isinstance(tool, BrowserTool) and tool.worker is None and tool.runtime.browser is None
    assert "build-verify:build-verify" in agent.harness.system_prompt
    set_enabled("build-verify", False, tmp_path)
    agent.reload_extensions()
    assert "browser" not in agent.harness.tools
    assert "build-verify:build-verify" not in agent.harness.system_prompt
    assert tool.disposed
    set_enabled("build-verify", True, tmp_path)
    agent.reload_extensions()
    assert isinstance(agent.harness.tools["browser"], BrowserTool)
    assert agent.harness.tools["browser"] is not tool
    asyncio.run(agent.shutdown())


@pytest.mark.parametrize("url", ["https://example.com", "file:///etc/passwd", "http://localhost", "http://127.0.0.1:3000@evil.com", "http://user:pass@localhost:3000", "http://192.168.0.1:3000", "http://localhost:99999"])
def test_browser_rejects_nonlocal_urls_before_launch(url):
    tool = BrowserTool()
    with pytest.raises(ValueError):
        asyncio.run(tool.run(action="open", url=url))
    assert tool.worker is None
    tool.dispose()


def test_origin_and_approval_policy(tmp_path):
    origin = local_origin("http://localhost:3000/checkout")
    assert origin == "http://localhost:3000"
    assert allowed_url("http://localhost:3000/styles.css", origin)
    assert not allowed_url("http://localhost:3001/api", origin)
    assert not allowed_url("https://example.com/font.woff2", origin)
    assert allowed_url("http://localhost/", local_origin("http://localhost:80/"))
    policy = ApprovalPolicy(tmp_path)
    args = {"action": "open", "url": origin}
    assert origin in policy.prompt_for(ApprovalConfig(), "browser", args)
    assert not policy.prompt_for(ApprovalConfig(), "browser", {"action": "click", "role": "button"})
    assert not policy.prompt_for(ApprovalConfig(require_for_browser=False), "browser", args)
    assert matching_rule(["browser:open:http://localhost:3000*"], "browser", args, tmp_path)
    assert matching_rule(["browser:*"], "browser", {"action": "screenshot"}, tmp_path)


def test_launch_installs_only_on_missing_executable(monkeypatch):
    import coding_agent.browser_runtime as runtime_module

    browser = Mock()
    driver = Mock()
    driver.chromium.launch.side_effect = [Error("Executable doesn't exist at /missing"), browser]
    monkeypatch.setattr("playwright.sync_api.sync_playwright", lambda: Mock(start=lambda: driver))
    installer = Mock()
    monkeypatch.setattr(runtime_module, "install_headless_shell", installer)
    runtime = BrowserRuntime()
    assert runtime.start() is browser
    installer.assert_called_once_with(runtime.install_abort)
    assert driver.chromium.launch.call_count == 2
    assert all(call.kwargs["headless"] and call.kwargs["chromium_sandbox"] for call in driver.chromium.launch.call_args_list)
    runtime.close_all()
    browser.close.assert_called_once()
    driver.stop.assert_called_once()


def test_headless_install_command(monkeypatch):
    import coding_agent.browser_runtime as runtime_module

    process = Mock(returncode=0)
    process.communicate.return_value = ("installed", None)
    command = Mock()
    from unittest.mock import MagicMock

    context = MagicMock()
    context.__enter__.return_value = process
    command.return_value = context
    monkeypatch.setattr(runtime_module.subprocess, "Popen", command)
    runtime_module.install_headless_shell(threading.Event())
    assert command.call_args.args[0][1:] == ["-m", "playwright", "install", "chromium", "--only-shell"]


def test_agent_run_uses_one_browser_run_and_cleans_up(tmp_path, monkeypatch):
    registry = ScriptedRegistry({"verify": [[("browser", {"action": "open", "url": "http://localhost:3000"})],
                                             [("browser", {"action": "snapshot"})]]})
    agent = CodingAgent(registry=registry, model_id="fake:test", workspace=tmp_path,
                        config=CodingAgentConfig(approvals=ApprovalConfig(mode="always_allow")))
    tool = agent.harness.tools["browser"]
    observed = []
    finished = []
    monkeypatch.setattr(tool, "perform", lambda run_id, action, *args: observed.append((run_id, action)) or "ok")
    monkeypatch.setattr(tool.runtime, "finish", lambda run_id: finished.append(run_id))

    async def run():
        result = await agent.run("verify")
        assert result.output_text == "all done"
        assert all(call.result_status == "success" for call in result.tool_calls)
        await agent.shutdown()

    asyncio.run(run())
    events = [e.payload for e in agent.sink.events if e.event_type == "plugin_event"]
    assert events[0]["data"]["widget"]["title"] == "Browser"
    assert [(e["topic"], e["data"]["status"]) for e in events] == [
        ("browser.open", "started"), ("browser.open", "completed"),
        ("browser.snapshot", "started"), ("browser.snapshot", "completed"),
    ]
    assert all(e["plugin"] == "build-verify" and e["run_id"] == observed[0][0] and e["tool_call_id"] for e in events)
    assert len(observed) == 2 and observed[0][0] == observed[1][0] != "direct"
    assert [action for _, action in observed] == ["open", "snapshot"]
    assert observed[0][0] in finished and tool.disposed and tool.worker is None


@pytest.mark.browser
def test_real_browser_verification_flow(application, monkeypatch, tmp_path):
    if BROWSER_EXECUTABLE:
        monkeypatch.setenv("SYMPHONY_BROWSER_EXECUTABLE", BROWSER_EXECUTABLE)
    else:
        with sync_playwright() as pw:
            installed = Path(pw.chromium.executable_path).exists()
        if not installed:
            pytest.skip("Install Chromium for the browser verification integration test")
    agent = CodingAgent(registry=ScriptedRegistry({}), model_id="fake:test", workspace=tmp_path)
    tool = agent.harness.tools["browser"]

    async def run():
        assert "Checkout" in await tool.run(action="open", url=application)
        await tool.run(action="fill", role="textbox", name="Email", text="demo@example.test")
        await tool.run(action="click", role="button", name="Continue")
        assert "PASS" in await tool.run(action="assert_text", text="Order ready")
        assert "Viewport: 390x844" in await tool.run(action="resize", width=390, height=844)
        screenshot = await tool.run(action="screenshot")
        assert screenshot[1]["type"] == "image"
        path = Path(screenshot[0]["text"].splitlines()[0].removeprefix("Screenshot: "))
        assert path.read_bytes().startswith(b"\xff\xd8") and path.stat().st_size > 1000
        artifact = agent.harness.tools["create_artifact"]
        target = agent.workspace / ".symphony/artifacts/checkout/preview.jpg"
        target.parent.mkdir(parents=True)
        target.write_bytes(path.read_bytes())
        assert "created artifact" in await artifact.run(kind="image", path=str(target), title="Verified checkout")
        assert "fixture diagnostic" in await tool.run(action="diagnostics")
        assert "Checkout" in await tool.run(action="reload")
        assert "fixture diagnostic" not in await tool.run(action="diagnostics")
        with pytest.raises(ValueError, match="approved local origin"):
            await tool.run(action="navigate", url="http://localhost:4321/")
        await tool.run(action="close")
        assert not path.exists()
        saved, = agent.artifacts.manifests(agent.session_id)
        assert saved.title == "Verified checkout"
        assert agent.artifacts.file(agent.session_id, saved.id, saved.entry).read_bytes().startswith(b"\xff\xd8")

    try:
        asyncio.run(run())
    finally:
        asyncio.run(agent.shutdown())
    assert tool.runtime.browser is None and not tool.runtime.sessions


def test_plugin_publisher_and_tui():
    from coding_agent.tui.events import EventPresenter, UiRunState
    from core_harness.events import EventSink
    from core_harness.extensions import AddonRecorder

    sink = EventSink()
    view = Mock()
    presenter = EventPresenter(state=UiRunState(), view=view, set_status=Mock())
    sink.subscribe(presenter.handle)
    api = AddonRecorder(("build-verify", sink.emit))
    with pytest.raises(PermissionError):
        asyncio.run(AddonRecorder().emit("browser.click", {}))
    asyncio.run(api.emit("run_completed", {"plugin": "other"}))
    assert sink.events[-1].event_type == "plugin_event"
    assert sink.events[-1].payload["plugin"] == "build-verify"
    for flags, message in [({"busy": True}, "Starting"), ({"warning": True}, "Failed"), ({"notify": True}, "Done")]:
        asyncio.run(api.emit("test.update", {"widget": {"title": "Tests", "message": message, **flags}}))
    view.set_working.assert_called_with("Tests · Starting")
    view.add_notice.assert_any_call("Tests · Failed", "warning")
    view.add_notice.assert_called_with("Tests · Done", "info")


@pytest.mark.parametrize("error,status", [(RuntimeError, "failed"), (asyncio.CancelledError, "cancelled")])
def test_browser_event_terminal_status(monkeypatch, error, status):
    from core_harness.events import EventSink

    sink = EventSink()
    tool = BrowserTool(sink.emit)
    monkeypatch.setattr(tool, "perform", Mock(side_effect=error))
    try:
        with pytest.raises(error):
            asyncio.run(tool.run(action="fill", text="private value"))
        assert [event.payload["status"] for event in sink.events] == ["started", status]
        assert "private value" not in str(sink.events)
    finally:
        tool.dispose()


def test_standalone_browser_install_uses_external_driver(monkeypatch):
    import coding_agent.browser_runtime as runtime
    from playwright._impl._driver import compute_driver_executable

    monkeypatch.setattr(runtime.sys, "frozen", True, raising=False)
    command = Mock()
    command.return_value = Mock()
    command.return_value.__enter__ = Mock(return_value=Mock(communicate=lambda **kwargs: ("", None), returncode=0))
    command.return_value.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(runtime.subprocess, "Popen", command)
    runtime.install_headless_shell(threading.Event())
    assert command.call_args.args[0] == [*compute_driver_executable(), "install", "chromium", "--only-shell"]
