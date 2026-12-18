from __future__ import annotations

from typing import Any

from browser_agent.page.models import Element, Observation

MAX_ELEMENTS = 60
MAX_PAGE_TEXT = 4000
MAX_OPTIONS = 12

_SNAPSHOT_JS = r"""
([maxElements, maxOptions, maxText]) => {
  document.querySelectorAll("[data-browser-id]").forEach((node) => node.removeAttribute("data-browser-id"));
  const selector = [
    "a", "button", "input", "textarea", "select", "summary",
    "[role='button']", "[role='link']", "[role='textbox']",
    "[role='searchbox']", "[role='combobox']", "[contenteditable='true']"
  ].join(",");
  const visible = (el) => {
    const style = window.getComputedStyle(el);
    if (style.visibility === "hidden" || style.display === "none") return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };
  const nameOf = (el, secret) => {
    const bits = [
      el.getAttribute("aria-label"), el.getAttribute("placeholder"), el.innerText,
      el.getAttribute("name"), el.getAttribute("alt"), el.getAttribute("title"),
    ];
    for (const bit of bits) {
      if (bit && bit.trim()) return bit.trim().replace(/\s+/g, " ").slice(0, 120);
    }
    return ((!secret && el.getAttribute("value")) || el.tagName || "").trim().slice(0, 120);
  };
  const out = [];
  for (const el of document.querySelectorAll(selector)) {
    if (!visible(el)) continue;
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute("type") || "").toLowerCase();
    if (tag === "input" && ["hidden", "checkbox", "radio", "file"].includes(type)) continue;
    if (out.length >= maxElements) break;
    const clickOnly = tag === "input" && ["submit", "button", "image"].includes(type);
    const editable = !clickOnly && (
      tag === "textarea" || tag === "input" || el.isContentEditable ||
      ["textbox", "searchbox"].includes(el.getAttribute("role"))
    );
    const autocomplete = (el.getAttribute("autocomplete") || "").toLowerCase();
    const secret = type === "password" || /current-password|new-password|one-time-code|cc-/.test(autocomplete);
    const index = out.length + 1;
    el.setAttribute("data-browser-id", String(index));
    const role = el.getAttribute("role") || tag;
    const item = { index, role, name: nameOf(el, secret), value: "", kind: "click", options: [], secret };
    if (editable) {
      item.kind = "type";
      item.value = String(el.value || el.innerText || "").slice(0, 200);
    } else if (tag === "select") {
      item.kind = "select";
      item.value = String(el.value || "");
      item.options = Array.from(el.options || []).map((option) => option.label || option.text).slice(0, maxOptions);
    }
    if (secret) item.value = item.value ? "***" : "";
    out.push(item);
  }
  const text = (document.body ? document.body.innerText : "").replace(/\s+/g, " ").trim().slice(0, maxText);
  return { url: location.href, title: document.title || "", elements: out, text };
}
"""


def observation_from_payload(payload: dict[str, Any]) -> Observation:
    return Observation(
        url=str(payload.get("url") or ""),
        title=str(payload.get("title") or ""),
        elements=[Element.model_validate(item) for item in payload.get("elements") or []],
        text=str(payload.get("text") or ""),
    )
