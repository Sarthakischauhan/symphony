"""The parts the native client can draw, with the props the model may set on each."""

from __future__ import annotations

# json-render's standard terminal components (@json-render/tui).
STANDARD_PARTS: dict[str, str] = {
    "Stack": "layout: direction vertical|horizontal, gap, padding, border rounded|single|double|heavy, title",
    "Text": "content, tone, bold",
    "Markdown": "content",
    "Table": "columns [{label,width?,align?}], rows [{value,cells}]",
    "Listbox": "items [{value,label}], value, label; a single choice",
    "CheckboxGroup": "items [{value,label}], value, label; several choices",
    "Tabs": "items [{value,label}], value; one child per tab",
    "Input": "value, placeholder, label",
    "Textarea": "value, placeholder, label",
    "Button": "label, tone; its press event runs actions",
    "Meter": "value 0..1, label, tone",
    "Sparkline": "values, label, tone",
    "Chart": "series [{values, tone}], label",
    "ScrollArea": "content or lines, mode plain|markdown|diff",
    "Dialog": "title; a modal box for its children",
    "Canvas": "a drawing surface",
}

# Symphony's own parts, drawn by native-tui/src/ui/parts.
SYMPHONY_PARTS: dict[str, str] = {
    "Slider": "value (bind it), min, max, step, unit, label, tone; ←→ to slide",
    "Rating": "value (bind it), max (default 5), label",
    "Segmented": "items [{value,label}], value (bind it), label, tone; ←→ to pick",
    "Toggle": "value (bind a boolean), label",
    "Stat": "label, value, delta, caption, tone; a big number",
    "Badge": "label, tone; an inline pill",
    "Steps": "items [{label, status done|active|todo|failed}]",
    "Divider": "label",
    "Callout": "content, tone info|success|warn|danger",
}

PARTS: dict[str, str] = {**STANDARD_PARTS, **SYMPHONY_PARTS}

TONES = ("primary", "success", "warn", "danger", "info", "muted", "heading", "code", "link", "highlight")


def describe_parts() -> str:
    return "; ".join(f"{name} ({props})" for name, props in PARTS.items())


__all__ = ["PARTS", "STANDARD_PARTS", "SYMPHONY_PARTS", "TONES", "describe_parts"]
