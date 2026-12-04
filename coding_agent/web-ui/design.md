# Symphony Web visual language

This is the visual-language source for Symphony Web (`coding_agent/web-ui`). Values live in `src/theme/tokens.css` and are applied in `src/styles/`. The page follows the OS through `prefers-color-scheme`. There is no theme switcher.

The language comes from Vercel's public design.md (foundation colors, type, spacing, anti-slop) and Geist product-UI docs (step names, radii). Symphony branding only: the wordmark is `public/symphony-logo.svg`, unrecolored. The UI never uses the Vercel mark or the name "Vercel".

## Font

The UI keeps the Geist Sans and Geist Mono files already bundled with the app (static weights 400–700 via `src/fonts/`: 400, 500 and 600 from the CSS, 700 for the browser's own bold; the unused 100–300 and 800–900 files are left out of the bundle). No new font package is added, and the font files are not renamed or modified.

Geist is licensed under the SIL Open Font License 1.1 (https://github.com/vercel/geist-font/blob/main/LICENSE.txt). The official OFL text ships in `public/THIRD_PARTY_NOTICES.txt`, which Vite emits at the dist root (and in the wheel as `coding_agent/web/dist/THIRD_PARTY_NOTICES.txt`).

Family strings, with the system stack as fallback:

- Sans: `"Geist Sans", "Geist", ui-sans-serif, system-ui, sans-serif`
- Mono: `"Geist Mono", ui-monospace, SFMono-Regular, Menlo, monospace`

Code blocks set `--code-font: var(--font-mono)` on `.chat-code-markdown` so `@sarchauhan/code-markdown` uses Geist Mono. Without that token the component's default `font` prop applies JetBrains Mono as an inline custom property.

## Tokens

All color, type, space and radius values below are the only ones the UI invents no further hexes from. Light and dark bases are the design.md foundation values. Step names follow the Geist color scale (100 default fill, 200 hover or selected fill, 400 border, 600 active border, 900 secondary text, 1000 primary text). With only the foundation hexes, some steps share a value.

### Color, light

| Token | Value | Role |
|---|---|---|
| `--bg-1` | `#ffffff` | Page background |
| `--bg-2`, `--gray-100` | `#fafafa` | Secondary background, default / hover fill |
| `--gray-200`, `--gray-400` | `#eaeaea` | Selected fill, hairline / default border |
| `--gray-600`, `--gray-900` | `#4d4d4d` | Active / focus border, secondary text, placeholders, status text |
| `--gray-1000` | `#171717` | Primary text, primary button fill |
| `--red-900` | `#b42318` | Error text and icons (chat SDK `--chat-danger`, always next to text or an icon) |
| `--amber-700` | `#d97706` | Warning icons and the context ring only, never text |

### Color, dark (`prefers-color-scheme: dark`)

| Token | Value | Role |
|---|---|---|
| `--bg-1` | `#000000` | Page background |
| `--bg-2`, `--gray-100` | `#171717` | Raised fill (design.md contrast surface) |
| `--gray-200`, `--gray-400` | `#2e2e2e` | Selected fill, hairline / default border |
| `--gray-600`, `--gray-900` | `#a1a1a1` | Active / focus border, secondary text, placeholders, status text |
| `--gray-1000` | `#ededed` | Primary text, primary button fill |
| `--red-900` | `#f97066` | Error text and icons |
| `--amber-700` | `#fbbf24` | Warning icons and the context ring only |

`--frame-bg` is `#ffffff` in both themes so HTML artifact iframes stay on a white page. `--chat-warning`, `--chat-success`, `--chat-info` and `--chat-accent` map to `--gray-1000`.

### Type roles

Weights: 400 body, 500 labels and headings. Tracking follows design.md: −0.04em at 24px, −0.02em at 16px.

| Role | Size | Line-height | Tracking | Weight | Use |
|---|---|---|---|---|---|
| heading-24 | 24px (`--text-heading-24`) | 32px (`--leading-heading-24`) | −0.04em | 500 | Welcome heading |
| heading-16 | 16px | 24px | −0.02em | 500 | Settings section titles, dialog titles |
| copy-16 | 16px | 24px (1.5) | — | 400 | Message body |
| copy-14 | 14px | 20px (`--leading-copy-14`) | — | 400 | Compact chrome, code-block leading |
| label-14 | 14px | 20px | — | 500 | Session titles, buttons, most chrome |
| label-13 | 13px | 18px | — | 400 / 500 | Status text, place, tool state |
| label-12 | 12px | 16px | — | 400 / 500 | Group labels, model id, timers, the code language tag |

Mono is only for code, paths, tool targets, the model id, timers and token counts.

### Radii

| Token | Value | Use |
|---|---|---|
| `--radius-control` | 6px | Buttons, inputs, tool-widget summary, tool Copy, inline code, code-block language and copy controls |
| `--radius-surface` | 8px | Message bubbles, composer shell, code blocks, tool-widget body, approval card, banners |
| `--radius-menu` | 12px | Settings, palette, context popover, detail panel |

Status dots and the context-meter track stay fully round: those are indicators, not controls or surfaces.

### Spacing

4px base, as in design.md: 4, 8, 12, 16, 20, 24, 32, 40 (`--space-1` … `--space-10`). Hairline is 1px.

Menus and dialogs may use one translucent shadow, Tailwind's `shadow-lg`: `0 10px 15px -3px rgb(0 0 0 / 0.1), 0 4px 6px -4px rgb(0 0 0 / 0.1)`. Nothing else casts a shadow.

## Anti-slop

- Monochrome first. Color only for state, always paired with text or an icon. No color on ordinary metadata.
- One continuous canvas. Borders only for grouping, interaction, warning or contrast that spacing cannot express. No card around every block.
- No decorative gradients, gradient text, glows, blobs, stripes, textures, grid backgrounds, glass, colored side rails, or ornamental shadows.
- No all-caps or tracked labels, no badge/pill/capsule for ordinary metadata (status is plain text).
- No em dashes in UI copy we author. Sentence-case headings.
- Motion only to explain a state change. Honour `prefers-reduced-motion`.
- Visible focus. Never color alone. `min-width: 0` on flex/grid children. Code blocks scroll inside their own box.
- No visible theme switcher.

## Removed from the previous UI

These were Symphony-branded or SDK defaults that conflict with the rules above, and they stay gone:

- The eight-colour pixel loading grid (`.chat-pixel-grid` is hidden).
- Blinking status dots (`sy-blink` and the waiting-badge pulse).
- The sidebar active-row left rail (a 2px inset shadow).
- Uppercase, tracked, mono group labels and status capsules.
- The image-viewer transparency checkerboard (`repeating-conic-gradient`); the viewer uses a flat `--gray-100` fill.
- The composer fade: the SDK paints a `linear-gradient` on `.chat-composer`. Symphony sets `background: var(--bg-1)` instead, keeping the bottom safe-area padding.

## Hairline contrast (deliberate trade-off)

The light hairline `--gray-400` `#eaeaea` on the page `--bg-1` `#ffffff` is **1.20:1**. That includes the default input and composer-shell border (`--input` is the same `--gray-400`), the sidebar edge, the topbar rule, and every other hairline on white.

This is a deliberate choice, taken from the design.md foundation hairline. It is a boundary, not text, and it is below WCAG 1.4.11's 3:1 non-text contrast requirement. Focus and hover raise the border to `--gray-600` `#4d4d4d`, which is 8.45:1 on white. The same trade-off exists in dark: `#2e2e2e` on `#000000` is 1.55:1, and focus uses `#a1a1a1` at 8.13:1.

## Contrast (WCAG AA)

Computed from the token values above. Text needs 4.5:1. Non-text UI components (WCAG 1.4.11) need 3:1. The input / hairline border is listed even though it fails that bar, because the failure is deliberate.

| Theme | Pair | FG | BG | Ratio | Needs |
|---|---|---|---|---|---|
| Light | primary text | `#171717` | `#ffffff` | 17.93:1 ✓ | 4.5:1 |
| Light | primary text on selected row | `#171717` | `#eaeaea` | 14.90:1 ✓ | 4.5:1 |
| Light | secondary text / placeholder / status | `#4d4d4d` | `#ffffff` | 8.45:1 ✓ | 4.5:1 |
| Light | secondary text on fill | `#4d4d4d` | `#fafafa` | 8.10:1 ✓ | 4.5:1 |
| Light | secondary text on selected row | `#4d4d4d` | `#eaeaea` | 7.03:1 ✓ | 4.5:1 |
| Light | error text (red) | `#b42318` | `#ffffff` | 6.57:1 ✓ | 4.5:1 |
| Light | focus ring / active border | `#4d4d4d` | `#ffffff` | 8.45:1 ✓ | 3:1 |
| Light | amber icon / ring (non-text) | `#d97706` | `#ffffff` | 3.19:1 ✓ | 3:1 |
| Light | input / hairline border (`--input`, `--gray-400`) | `#eaeaea` | `#ffffff` | 1.20:1 — below 1.4.11, deliberate | 3:1 |
| Light | primary button text | `#ffffff` | `#171717` | 17.93:1 ✓ | 4.5:1 |
| Dark | primary text | `#ededed` | `#000000` | 17.94:1 ✓ | 4.5:1 |
| Dark | primary text on selected row | `#ededed` | `#2e2e2e` | 11.60:1 ✓ | 4.5:1 |
| Dark | secondary text / placeholder / status | `#a1a1a1` | `#000000` | 8.13:1 ✓ | 4.5:1 |
| Dark | secondary text on fill | `#a1a1a1` | `#171717` | 6.94:1 ✓ | 4.5:1 |
| Dark | secondary text on selected row | `#a1a1a1` | `#2e2e2e` | 5.26:1 ✓ | 4.5:1 |
| Dark | error text (red) | `#f97066` | `#000000` | 7.54:1 ✓ | 4.5:1 |
| Dark | focus ring / active border | `#a1a1a1` | `#000000` | 8.13:1 ✓ | 3:1 |
| Dark | amber icon / ring (non-text) | `#fbbf24` | `#000000` | 12.58:1 ✓ | 3:1 |
| Dark | input / hairline border (`--input`, `--gray-400`) | `#2e2e2e` | `#000000` | 1.55:1 — below 1.4.11, deliberate | 3:1 |
| Dark | primary button text | `#000000` | `#ededed` | 17.94:1 ✓ | 4.5:1 |
