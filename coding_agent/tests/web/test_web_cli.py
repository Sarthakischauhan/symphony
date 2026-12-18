"""The `symphony web` command, its frontend, signals, and the compiled UI in a real browser."""

import http.client
import json
import os
import signal
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from coding_agent.addons.persistence.active import active_session_ids
from coding_agent.addons.persistence.jsonl import sessions_dir
from coding_agent.web.assets import resolve_static


@pytest.mark.slow
def test_browser_refresh_streaming_and_approval(web):
    """Run with the CI-installed Chromium or the system browser."""
    import shutil

    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as playwright:
        # CI installs Playwright's own Chromium cache, not necessarily a
        # chromium binary on PATH. Prefer it so the integration test actually runs.
        if Path(playwright.chromium.executable_path).is_file():
            browser = playwright.chromium.launch(chromium_sandbox=True)
        else:
            chromium = shutil.which("chromium") or shutil.which("chromium-browser")
            if chromium is None:
                chrome = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
                chromium = str(chrome) if chrome.is_file() else None
            if chromium is None:
                if os.environ.get("CI"):
                    pytest.fail("CI must install Playwright Chromium")
                pytest.skip("chromium or Google Chrome is required for the browser test")
            browser = playwright.chromium.launch(executable_path=chromium, chromium_sandbox=True)
        # Catalog logos follow the theme: inverted in dark, untouched in light.
        logo = '.chat-model-row img.chat-provider-logo'

        def stub_logos(page):
            page.route(
                "https://models.dev/logos/**",
                lambda route: route.fulfill(
                    content_type="image/svg+xml",
                    body='<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16"/>',
                ),
            )

        light = browser.new_page(color_scheme="light")
        stub_logos(light)
        light.goto(f"{web.origin}/#{web.token}")
        light.get_by_label("Coding task").fill("write a file")
        light.locator(".chat-model-trigger").click()
        expect(light.locator(logo).first).to_have_css("filter", "none")
        light.close()
        # Dark exercises the SDK's dark-only invert rule and the rest of the flow.
        page = browser.new_page(color_scheme="dark")
        failures = []
        page.on("pageerror", lambda error: failures.append(str(error)))
        stub_logos(page)
        page.goto(f"{web.origin}/#{web.token}")
        # Catalog logos must be loadable under the app's real Content Security Policy.
        assert page.evaluate("""async () => {
            const response = await fetch('/api/models', {
                headers: { 'X-Symphony-Token': sessionStorage.getItem('symphony-token') },
            });
            const { providers } = await response.json();
            const image = new Image();
            image.src = providers.find(provider => provider.logo).logo;
            await image.decode();
            return image.naturalWidth;
        }""") == 16
        # SDK layout tokens must not stack the main panel below the sidebar.
        sidebar_box = page.locator('[data-slot="sidebar-container"]').bounding_box()
        main_box = page.locator("main").bounding_box()
        assert sidebar_box and main_box
        assert main_box["y"] == sidebar_box["y"] == 0
        assert main_box["x"] >= sidebar_box["x"] + sidebar_box["width"] - 1
        (web.workspace / "web-result.txt").write_text("Original content\n")
        # The chat SDK composer starts a session with its first prompt.
        page.get_by_label("Coding task").fill("write a file")
        page.locator(".chat-model-trigger").click()
        picker_logo = page.locator('.chat-model-row img.chat-provider-logo').first
        expect(picker_logo).to_have_css("filter", "invert(1) contrast(1.05)")
        page.keyboard.press("Escape")
        page.get_by_role("button", name="Send message", exact=True).click()
        # A live session shows its model in the header and no reconnecting badge.
        expect(page.locator(".topbar .model")).to_have_attribute("title", "local:web-test")
        expect(page.get_by_text("reconnecting…", exact=True)).to_have_count(0)
        # Overwriting the pre-existing file asks for confirmation when the
        # approval policy does; answer it with the card's first choice.
        card = page.get_by_role("region", name="Approval required")
        reply = page.get_by_text("Web task completed", exact=True)
        expect(card.or_(reply).first).to_be_visible(timeout=15000)
        if card.is_visible():
            card.get_by_role("button").first.click()
        expect(reply).to_be_visible(timeout=15000)
        assert (web.workspace / "web-result.txt").read_text() == "Web works\n"
        # A refresh replays the held session's runs from core_server.
        page.reload()
        expect(page.get_by_text("Web task completed", exact=True)).to_have_count(1)
        expect(page.locator(".topbar .model")).to_have_attribute("title", "local:web-test")
        expect(page.get_by_text("reconnecting…", exact=True)).to_have_count(0)
        page.get_by_label("Coding task").fill("second turn")
        page.get_by_role("button", name="Send message", exact=True).click()
        expect(page.get_by_text("Web task completed", exact=True)).to_have_count(2, timeout=15000)
        expect(page.get_by_role("button", name="Send message", exact=True)).to_be_visible()
        page.get_by_role("button", name="Refresh sessions", exact=True).click()
        search = page.get_by_label("Search sessions")
        search.fill("no matching session")
        expect(page.get_by_text("No matching sessions", exact=True)).to_be_visible()
        page.get_by_role("button", name="Clear search", exact=True).click()
        page.get_by_role("button", name="Pin write a file", exact=True).click()
        expect(page.get_by_role("region", name="Pinned")).to_be_visible()
        page.set_viewport_size({"width": 390, "height": 844})
        menu = page.get_by_role("button", name="Open session navigation", exact=True)
        menu.click()
        drawer = page.get_by_role("dialog")
        expect(drawer.get_by_label("Search sessions")).to_be_visible()
        page.keyboard.press("Escape")
        expect(drawer).to_have_count(0)
        expect(menu).to_be_focused()
        assert not failures
        browser.close()


def test_cli_web_dispatch(monkeypatch):
    from coding_agent.cli import main

    calls = []
    monkeypatch.setattr(sys, "argv", ["symphony", "web", "--no-browser"])
    monkeypatch.setattr("coding_agent.web.server.main", lambda args: calls.append(args) or 0)
    with pytest.raises(SystemExit) as exit:
        main()
    assert exit.value.code == 0 and calls == [["--no-browser"]]


def test_persistence_honors_configured_symphony_home(tmp_path, monkeypatch):
    from coding_agent.addons.persistence.active import active_dir

    monkeypatch.setenv("SYMPHONY_HOME", str(tmp_path / "custom"))
    assert sessions_dir(client="tui") == tmp_path / "custom" / "tui" / "sessions" / "v2"
    assert active_dir() == tmp_path / "custom" / "active"


def test_cli_opens_browser(monkeypatch, tmp_path, model, static):
    from types import SimpleNamespace

    from coding_agent.web import server

    opened = []
    monkeypatch.setattr(server, "open_url", opened.append)
    monkeypatch.setattr(
        server.threading, "Timer", lambda delay, callback, args: SimpleNamespace(start=lambda: callback(*args), cancel=lambda: None)
    )
    monkeypatch.setattr(server.uvicorn.Server, "run", lambda self, sockets=None: None)
    monkeypatch.setattr(server, "resolve_static", lambda: static)
    assert server.main(["--workspace", str(tmp_path)]) == 0
    assert len(opened) == 1 and opened[0].startswith("http://127.0.0.1:")
    assert len(opened[0].split("#")[1]) >= 32


def test_cli_reports_a_missing_frontend(monkeypatch, tmp_path, capsys):
    from coding_agent.web import server
    from coding_agent.web.assets import AssetsError

    def missing():
        raise AssetsError("no frontend")

    monkeypatch.setattr(server, "resolve_static", missing)
    assert server.main(["--workspace", str(tmp_path)]) == 1
    assert "symphony web: error: no frontend" in capsys.readouterr().err


def test_packaged_frontend_wins_over_the_source_checkout(tmp_path):
    packaged, source = tmp_path / "dist", tmp_path / "web-ui"
    (source / "dist").mkdir(parents=True)
    (source / "package.json").write_text("{}")
    (source / "dist" / "index.html").write_text("source")
    assert resolve_static(packaged, source) == source / "dist"
    packaged.mkdir()
    (packaged / "index.html").write_text("wheel")
    assert resolve_static(packaged, source) == packaged
    from coding_agent.web.assets import AssetsError

    with pytest.raises(AssetsError, match="reinstall symphony-code"):
        resolve_static(tmp_path / "none", tmp_path / "nothing")


def test_frontend_build_output_is_captured_and_shown_on_failure(monkeypatch, tmp_path):
    from subprocess import CompletedProcess

    from coding_agent.web import assets

    source = tmp_path / "web-ui"
    (source / "node_modules").mkdir(parents=True)
    (source / "package.json").write_text("{}")
    runs = []

    def build(step, **kwargs):
        runs.append(kwargs)
        return CompletedProcess(step, 1, "", "tsc: cannot find module")

    monkeypatch.setattr(assets.shutil, "which", lambda name: "/usr/bin/npm")
    monkeypatch.setattr(assets.subprocess, "run", build)
    with pytest.raises(assets.AssetsError, match="run build.*failed.*\n.*tsc: cannot find module"):
        resolve_static(tmp_path / "none", source)
    assert runs and runs[0]["capture_output"] is True


@pytest.mark.slow
@pytest.mark.skipif(os.name == "nt", reason="POSIX terminal process-group signals")
@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_cli_shutdown_closes_sessions_without_tracebacks(tmp_path, model, signum):
    # Run the actual CLI with a held session, then simulate Ctrl-C (the whole
    # terminal group) or a process manager's SIGTERM.
    process = subprocess.Popen(
        [sys.executable, "-m", "coding_agent.cli", "web", "--no-browser", "--workspace", str(tmp_path),
         "--model", "local:web-test"],
        start_new_session=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        found: dict[str, str] = {}

        def read_startup():
            for line in process.stdout:
                if line.startswith("Open "):
                    found["url"] = line.split()[1]
                    return

        reader = threading.Thread(target=read_startup, daemon=True)
        reader.start()
        reader.join(timeout=30)
        assert "url" in found, "symphony web did not start"
        origin, token = found["url"].split("/#")
        conn = http.client.HTTPConnection(origin.removeprefix("http://"), timeout=30)
        conn.request("POST", "/api/sessions", "{}", {"X-Symphony-Token": token, "Content-Type": "application/json"})
        response = conn.getresponse()
        assert response.status == 200, response.read()
        sid = json.loads(response.read())["session_id"]
        conn.close()
        assert sid in active_session_ids()
        if signum == signal.SIGINT:
            os.killpg(process.pid, signum)
        else:
            process.send_signal(signum)
        stdout, stderr = process.communicate(timeout=30)
        assert process.returncode == 0, stderr
        assert stdout.splitlines().count("Goodbye!") == 1
        assert "Traceback" not in stderr
        assert sid not in active_session_ids()
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate(timeout=10)
