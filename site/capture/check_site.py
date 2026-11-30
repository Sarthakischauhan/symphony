"""Browser smoke test for the built landing page (requires Playwright + Chromium).

Serve the export, then run: uv run python site/capture/check_site.py [url]
Optional: CHROME=/path/to/chrome
"""

import os
import sys

from playwright.sync_api import expect, sync_playwright


def main(url: str) -> None:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.getenv("CHROME"))
        page = browser.new_page(reduced_motion="reduce")
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(url)
        expect(page.locator(".eyebrow")).to_have_count(0)
        demo = page.get_by_role("region", name="Symphony terminal session")
        window = demo.locator(".demo-window")
        output = demo.locator(".demo-terminal")
        expect(window.locator("input, textarea, button, [contenteditable=true]")).to_have_count(0)
        expect(page.get_by_role("button", name="Copy prompt")).to_have_count(0)
        expected_steps = {
            "Ask": "The rate limiter breaks when the system clock jumps backwards.",
            "Approve": "Run this command?",
            "Result": "1 passed",
            "Diff": "esc  close",
        }
        assert demo.get_by_role("button").all_text_contents() == list(expected_steps)
        initial_size = window.bounding_box()
        for name, text in expected_steps.items():
            demo.get_by_role("button", name=name, exact=True).click()
            expect(output).to_contain_text(text)
            current_size = window.bounding_box()
            assert (current_size["width"], current_size["height"]) == (
                initial_size["width"], initial_size["height"]
            ), (name, initial_size, current_size)
            footer = output.locator(".demo-line").last.bounding_box()
            bottom_gap = current_size["y"] + current_size["height"] - footer["y"] - footer["height"]
            assert 0 <= bottom_gap <= 20, (name, bottom_gap)
        expect(output).to_contain_text("time.monotonic()")
        demo.get_by_role("button", name="Ask", exact=True).click()
        output.click()
        page.keyboard.type("should not be entered")
        expect(output).not_to_contain_text("should not be entered")
        logo = page.get_by_role("img", name="Symphony", exact=True)
        assert logo.evaluate("img => img.complete && img.naturalWidth > 0")
        starting = page.locator("html").get_attribute("data-theme")
        page.locator(".theme").click()
        opposite = "dark" if starting == "light" else "light"
        expect(page.locator("html")).to_have_attribute("data-theme", opposite)
        page.reload()
        expect(page.locator("html")).to_have_attribute("data-theme", opposite)
        if opposite == "dark":
            page.locator(".theme").click()
        expect(page.locator("html")).to_have_attribute("data-theme", "light")
        demo.get_by_role("button", name="Diff", exact=True).click()
        expect(output).to_contain_text("esc  close")
        expect(output.locator('span[style*="rgb(244, 241, 237)"]').first).to_be_visible()
        expect(output.locator('span[style*="rgb(10, 10, 10)"]')).to_have_count(0)
        expect(window.locator(".chrome")).to_have_css("background-color", "rgb(243, 241, 236)")
        if screenshot := os.getenv("SITE_SCREENSHOT"):
            demo.screenshot(path=screenshot)
        hero = page.locator(".hero")
        expect(hero.get_by_role("link", name="Changelog")).to_be_visible()
        page.set_viewport_size({"width": 390, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        expect(demo).to_be_visible()
        mobile_size = window.bounding_box()
        assert (mobile_size["width"], mobile_size["height"]) == (
            initial_size["width"], initial_size["height"]
        ), (initial_size, mobile_size)
        stage_box = demo.locator(".demo-stage").bounding_box()
        assert stage_box["x"] < mobile_size["x"] < stage_box["x"] + stage_box["width"]
        assert mobile_size["x"] + mobile_size["width"] > stage_box["x"] + stage_box["width"]
        demo.get_by_role("button", name="Approve", exact=True).click()
        expect(output).to_contain_text("Run this command?")
        expect(hero.get_by_role("link", name="Changelog")).to_have_count(0)
        expect(hero.get_by_role("button", name="Copy install command")).to_be_visible()
        nav = page.get_by_role("navigation", name="Main")
        github = nav.get_by_role("link", name="GitHub")
        expect(github.locator("svg")).to_be_visible()
        expect(github).to_have_text("")
        stages = page.locator(".feature .stage")
        for stage in stages.all():
            stage.scroll_into_view_if_needed()
            light = stage.locator(".shot-light")
            expect(light).to_be_visible()
            assert light.evaluate("img => img.decode().then(() => img.naturalWidth > 0)")
            expect(stage.locator(".shot-dark")).to_be_hidden()
            assert stage.locator(".window").bounding_box()["width"] > stage.bounding_box()["width"]
        nav.locator(".theme").click()
        for stage in stages.all():
            stage.scroll_into_view_if_needed()
            dark = stage.locator(".shot-dark")
            expect(dark).to_be_visible()
            assert dark.evaluate("img => img.decode().then(() => img.naturalWidth > 0)")
            expect(stage.locator(".shot-light")).to_be_hidden()
        assert not errors, errors
        browser.close()
    print("Landing smoke test passed: terminal-only window, both themes, logo and mobile layout")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000")
