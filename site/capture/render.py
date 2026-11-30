"""Rasterize Textual SVG screenshots to PNG, cropping Textual's own window frame.

    uv run python site/capture/render.py [names...]

Needs Playwright with a local Chrome (set CHROME=/path/to/chrome to override).
"""

from __future__ import annotations

import asyncio
import os
import re
import sys
from pathlib import Path

from playwright.async_api import async_playwright

HERE = Path(__file__).resolve().parent
SRC = HERE / "out"
DEST = HERE.parent / "public" / "shots"
CHROME = os.environ.get("CHROME", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")


def terminal_only(svg: str) -> str:
    """Drop Rich's macOS-style frame so only the terminal cells remain.

    The page draws its own window chrome around the image.
    """
    match = re.search(r'<clipPath id="([\w-]+)-clip-terminal">\s*<rect x="0" y="0" width="([\d.]+)" height="([\d.]+)"', svg)
    if not match:
        raise ValueError("unexpected SVG layout")
    width, height = float(match.group(2)), float(match.group(3))
    # Frame rect, title text and the three dots are drawn before the terminal group.
    svg = re.sub(r'<rect fill="#292929"[^>]*/>', "", svg, count=1)
    svg = re.sub(r'<g transform="translate\(26,22\)">.*?</g>', "", svg, count=1, flags=re.S)
    svg = re.sub(r'<text class="[\w-]+-title"[^>]*>.*?</text>', "", svg, count=1, flags=re.S)
    # Terminal group sits at translate(9, 41); shift the viewBox onto it.
    return re.sub(r'viewBox="[^"]*"', f'viewBox="9 41 {width} {height}"', svg, count=1)


async def main(names: list[str]) -> None:
    DEST.mkdir(parents=True, exist_ok=True)
    files = [SRC / f"{n}.svg" for n in names] if names else sorted(SRC.glob("*.svg"))
    async with async_playwright() as p:
        browser = await p.chromium.launch(executable_path=CHROME)
        page = await browser.new_page(device_scale_factor=2)
        for svg_path in files:
            svg = terminal_only(svg_path.read_text())
            bg = re.search(r'<rect fill="(#[0-9a-fA-F]{6})" x="0" y="1.5"', svg)
            fill = bg.group(1) if bg else "#0a0a0a"
            html = f"<html><body style='margin:0;background:{fill}'>{svg}</body></html>"
            await page.set_content(html)
            await page.wait_for_timeout(150)
            el = await page.query_selector("svg")
            png = DEST / f"{svg_path.stem}.png"
            await el.screenshot(path=str(png))
            print("wrote", png)
        await browser.close()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
