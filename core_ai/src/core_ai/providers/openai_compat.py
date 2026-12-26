from __future__ import annotations


def openai_compat_base_url(value: str, *, default: str = "") -> str:
    raw = (value or "").strip() or (default or "").strip()
    if not raw:
        return ""
    if "://" not in raw:
        raw = f"http://{raw}"
    raw = raw.rstrip("/")
    if raw.endswith("/v1"):
        return raw
    return f"{raw}/v1"


def gateway_effort(requested: str | None) -> str | None:
    return "none" if requested == "off" else requested
