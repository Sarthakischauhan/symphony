from __future__ import annotations

import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit
from uuid import uuid4

from coding_agent.browser_setup import load_driver, runtime_dir

if TYPE_CHECKING:
    from playwright.sync_api import Browser, BrowserContext, Page, Playwright, Route, WebSocketRoute

TIMEOUT_MS = 8000
MAX_DIAGNOSTICS = 60
MAX_SNAPSHOT = 16000


def local_origin(url: str, *, require_port: bool = True) -> str:
    parsed = urlsplit(url)
    if (parsed.scheme not in {"http", "https"} or parsed.hostname not in {"localhost", "127.0.0.1", "::1"}
            or parsed.username is not None or parsed.password is not None
            or (require_port and not parsed.port) or "\\" in url):
        raise ValueError("Use an HTTP(S) URL on localhost, 127.0.0.1 or [::1] with an explicit port")
    host = f"[{parsed.hostname}]" if parsed.hostname == "::1" else parsed.hostname
    return f"{parsed.scheme}://{host}:{parsed.port or (443 if parsed.scheme == 'https' else 80)}"


def safe_url(url: str) -> str:
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https", "ws", "wss"}:
        return parsed.scheme + ":"
    host = parsed.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    return f"{parsed.scheme}://{host}{':' + str(parsed.port) if parsed.port else ''}{parsed.path}"[:500]


def allowed_url(url: str, origin: str) -> bool:
    if url.startswith(("data:", "blob:")):
        return True
    try:
        return local_origin(url, require_port=False) == origin
    except ValueError:
        return False


def install_headless_shell(abort: threading.Event) -> None:
    command = [sys.executable, "-m", "playwright", "install", "chromium", "--only-shell"]
    if sys.__dict__.get("frozen", False) or str(runtime_dir()) in sys.path:
        from playwright._impl._driver import compute_driver_executable

        command = [*compute_driver_executable(), "install", "chromium", "--only-shell"]
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                          start_new_session=True) as process:
        deadline = time.monotonic() + 240
        try:
            while not abort.is_set() and time.monotonic() < deadline:
                try:
                    output, _ = process.communicate(timeout=0.25)
                    break
                except subprocess.TimeoutExpired:
                    continue
            else:
                raise RuntimeError("Chromium headless shell installation cancelled or timed out")
        except BaseException:
            if process.poll() is None:
                if os.name == "posix":
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                else:
                    process.kill()
            process.communicate()
            raise
        if process.returncode:
            raise RuntimeError(f"Chromium headless shell installation failed:\n{output[-4000:]}")


class BrowserRuntime:
    def __init__(self) -> None:
        self.playwright: Playwright | None = None
        self.browser: Browser | None = None
        self.sessions: dict[str, VerificationPage] = {}
        self.install_abort = threading.Event()

    def start(self) -> Browser:
        load_driver()
        from playwright.sync_api import Error, sync_playwright

        if self.browser is not None and self.browser.is_connected():
            return self.browser
        self.close_all()
        self.playwright = sync_playwright().start()
        executable = os.environ.get("SYMPHONY_BROWSER_EXECUTABLE", "").strip() or None
        try:
            try:
                self.browser = self.playwright.chromium.launch(
                    headless=True, chromium_sandbox=True, executable_path=executable, timeout=15000,
                )
            except Error as exc:
                if executable is not None or "Executable doesn't exist" not in str(exc):
                    raise
                install_headless_shell(self.install_abort)
                self.browser = self.playwright.chromium.launch(
                    headless=True, chromium_sandbox=True, timeout=15000,
                )
            return self.browser
        except BaseException:
            self.close_all()
            raise

    def open(self, run_id: str, url: str) -> str:
        origin = local_origin(url)
        self.install_abort.clear()
        self.close(run_id)
        browser = self.start()
        context = browser.new_context(viewport={"width": 1280, "height": 900}, service_workers="block", accept_downloads=False)
        try:
            session = VerificationPage(context, origin)
        except BaseException:
            context.close()
            raise
        self.sessions[run_id] = session
        return session.navigate(url)

    def session(self, run_id: str) -> VerificationPage:
        if run_id not in self.sessions:
            raise ValueError("No browser is open for this run. Use browser(action='open', url='http://localhost:PORT') first.")
        return self.sessions[run_id]

    def close(self, run_id: str) -> None:
        session = self.sessions.pop(run_id, None)
        if session is not None:
            session.close()

    def finish(self, run_id: str) -> None:
        self.close(run_id)
        if not self.sessions:
            self.close_all()

    def close_all(self) -> None:
        try:
            for run_id in tuple(self.sessions):
                self.close(run_id)
        finally:
            try:
                if self.browser is not None:
                    self.browser.close()
            finally:
                self.browser = None
                if self.playwright is not None:
                    self.playwright.stop()
                    self.playwright = None


class VerificationPage:
    def __init__(self, context: BrowserContext, origin: str) -> None:
        self.context = context
        self.origin = origin
        self.log: deque[str] = deque(maxlen=MAX_DIAGNOSTICS)
        self.evidence = tempfile.TemporaryDirectory(prefix="symphony-verification-")
        self.context.route("**/*", self.route)
        self.context.route_web_socket("**/*", self.route_socket)
        self.page = context.new_page()
        self.page.set_default_timeout(TIMEOUT_MS)
        self.page.on("pageerror", lambda error: self.add_log(f"pageerror: {error}"))
        self.page.on("console", lambda message: self.add_log(f"console {message.type}: {message.text}")
                     if message.type in {"error", "warning"} else None)
        self.page.on("requestfailed", lambda request: self.add_log(f"request failed: {request.method} {safe_url(request.url)} {request.failure}"))
        self.page.on("response", lambda response: self.add_log(f"HTTP {response.status}: {safe_url(response.url)}")
                     if response.status >= 400 else None)
        self.context.on("page", self.close_popup)

    def add_log(self, message: str) -> None:
        self.log.append(message[:1000])

    def close_popup(self, page: Page) -> None:
        if page != self.page:
            self.add_log("Popup closed; use navigate for another local route.")
            page.close()

    def route(self, route: Route) -> None:
        if allowed_url(route.request.url, self.origin):
            route.continue_()
        else:
            self.add_log(f"Blocked cross-origin request: {safe_url(route.request.url)}")
            route.abort()

    def route_socket(self, route: WebSocketRoute) -> None:
        url = route.url.replace("wss:", "https:", 1) if route.url.startswith("wss:") else route.url.replace("ws:", "http:", 1)
        if allowed_url(url, self.origin):
            route.connect_to_server()
        else:
            self.add_log(f"Blocked cross-origin WebSocket: {safe_url(route.url)}")
            route.close()

    def check_origin(self) -> None:
        if not allowed_url(self.page.url, self.origin) or not self.page.url.startswith(("http://", "https://")):
            raise RuntimeError("Page left the approved local origin. Open the intended app again.")

    def navigate(self, url: str) -> str:
        if local_origin(url) != self.origin:
            raise ValueError("Navigation must stay on the approved local origin. Use open for a new origin.")
        self.log.clear()
        response = self.page.goto(url, wait_until="domcontentloaded", timeout=15000)
        return self.navigation_result(response.status if response else None)

    def reload(self) -> str:
        self.check_origin()
        self.log.clear()
        response = self.page.reload(wait_until="domcontentloaded", timeout=15000)
        return self.navigation_result(response.status if response else None)

    def navigation_result(self, status: int | None) -> str:
        self.check_origin()
        if status is not None and status >= 400:
            raise RuntimeError(f"Navigation returned HTTP {status}: {safe_url(self.page.url)}")
        return f"Opened {safe_url(self.page.url)} (HTTP {status if status is not None else 'unknown'}).\n{self.snapshot()}"

    def snapshot(self) -> str:
        self.check_origin()
        tree = self.page.locator("body").aria_snapshot(timeout=TIMEOUT_MS)
        if len(tree) > MAX_SNAPSHOT:
            tree = tree[:MAX_SNAPSHOT] + "\n[Snapshot truncated]"
        return f"URL: {safe_url(self.page.url)}\nTitle: {self.page.title()[:300]}\n{tree}"

    def screenshot(self) -> tuple[bytes, Path]:
        self.check_origin()
        path = Path(self.evidence.name) / f"verification-{uuid4().hex[:10]}.jpg"
        return self.page.screenshot(path=path, type="jpeg", quality=82, timeout=TIMEOUT_MS), path

    def diagnostics(self) -> str:
        self.page.title()
        return "\n".join(self.log) or "No warnings, page errors, failed requests or HTTP errors observed."

    def close(self) -> None:
        try:
            self.context.close()
        finally:
            self.evidence.cleanup()
