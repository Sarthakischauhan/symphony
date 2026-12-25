# Symphony Site Design System

This document defines the shared uniform design system for the Symphony landing page (`site/`), aligned 1:1 with Osmo's landing page tokens and following a Grok Build / Linear top-nav vertical editorial flow.

## 1. Shared Uniform Color Tokens

Theme defaults to the operating system (`prefers-color-scheme`) and can be overridden via the topbar toggle (`localStorage['symphony.site.theme']`).

### Light (`:root`)
- `--bg`: `#f7f7f4`
- `--bg-elevated`: `#ffffff`
- `--bg-subtle`: `#efeee9`
- `--fg`: `#141413`
- `--fg-secondary`: `#575652`
- `--fg-tertiary`: `#787771`
- `--border`: `rgba(20, 20, 19, 0.09)`
- `--border-strong`: `rgba(20, 20, 19, 0.16)`
- `--accent`: `#141413`
- `--accent-fg`: `#f7f7f4`
- `--accent-hover`: `#2c2c2a`
- Syntax: `--syn-kw: #9b2c2c`, `--syn-str: #1f5c3a`, `--syn-fn: #2b4c7e`, `--syn-num: #8a4b08`, `--syn-com: #787771`, `--syn-op: #575652`

### Dark (`:root[data-theme="dark"]`)
- `--bg`: `#09090b`
- `--bg-elevated`: `#111114`
- `--bg-subtle`: `#18181c`
- `--fg`: `#f4f4f2`
- `--fg-secondary`: `#9c9b96`
- `--fg-tertiary`: `#6e6d68`
- `--border`: `rgba(244, 244, 242, 0.09)`
- `--border-strong`: `rgba(244, 244, 242, 0.16)`
- `--accent`: `#f4f4f2`
- `--accent-fg`: `#09090b`
- `--accent-hover`: `#e2e2de`
- Syntax: `--syn-kw: #f08a8a`, `--syn-str: #7fd1a0`, `--syn-fn: #8ab4f8`, `--syn-num: #e8b068`, `--syn-com: #6e6d68`, `--syn-op: #9c9b96`

## 2. Typography

Preserve `origin/main`'s exact system font stacks with zero custom web fonts:
- Sans: `ui-sans-serif, -apple-system, "SF Pro Text", "Inter", "Segoe UI", sans-serif`
- Mono: `ui-monospace, "SF Mono", "JetBrains Mono", Menlo, monospace`
- Weights: `400`, `500`, `600` only.
- Editorial tracking: `-0.035em` on `h1` (`clamp(38px, 5.2vw, 60px)`, line-height `1.04`), `-0.025em` on `h2` (`clamp(28px, 3.6vw, 40px)`, line-height `1.1`).
- Tabular numerals (`font-variant-numeric: tabular-nums`) on benchmark tables and slide counters.

## 3. Radii, Spacing & Shadows

- Radii: `--radius-sm: 4px` (buttons, inputs, code tags), `--radius-md: 8px` (floating windows, code panels), `--radius-lg: 12px` (scenic stages).
- Spacing: 4px scale. Content width `1120px` (`.wrap`), scenic stages up to `1200px` (`.stage-wrap`).
- Section rhythm: `104px` vertical padding on desktop, `64px` on mobile, separated by 1px `--border` hairlines.
- Shadows: None on flat sections, grids, or tables. Elevation shadow only on floating product windows inside scenic stages (`0 24px 64px rgba(0,0,0,0.28)` dark, `0 20px 50px rgba(20,20,19,0.14)` light).

## 4. Layout Grammar & Anti-Slop Rules

- **Topbar**: 56px sticky translucent (`backdrop-filter: blur(12px)`, 1px bottom hairline). No sidebar navigation on the landing page. Zero overflow at `390px`.
- **Hero**: Quiet inline release link (no heavy bordered pill), 2-line `h1`, 1-sentence subtitle, single clean action row (copyable install command + Docs button). Scenic backdrop (`stage-day.webp` / `stage-night.webp`) directly below, with step controls integrated as a minimal underline bar beneath the stage.
- **Process timeline**: Continuous 1px horizontal hairline rail on desktop (vertical left rail on mobile) with 28px monochrome icon nodes directly on the rail. No `01`/`02` numbering and no card boxes around steps.
- **Parallax carousel**: Minimal underline tabs + ghost prev/next controls, full-width `1200px` scenic backdrop translating horizontally at `0.25x` parallax, clean 1-line caption below the stage.
- **Architecture & Benchmarks**: Monochrome SVG dependency diagram + hairline-divided 4-column index (no repetitive rounded cards). Hairline-divided benchmark table with verified `bench/codemode.py` figures only.
- **No decorative slop**: No novelty gradients, glows, purple accents, random borders, or pill-box grids.
