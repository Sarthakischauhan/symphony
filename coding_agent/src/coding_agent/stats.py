from __future__ import annotations

import fcntl
import json
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

from coding_agent.addons.persistence.files import publish
from coding_agent.config.paths import stats_path, symphony_dir

STATS_VERSION = 1


@dataclass(frozen=True)
class DayStats:
    day: date
    tokens: int
    sessions: tuple[str, ...]
    models: tuple[tuple[str, int], ...] = ()


@dataclass(frozen=True)
class ModelUsage:
    model_id: str
    tokens: int
    share: float


@dataclass(frozen=True)
class YearStats:
    year: int
    total_tokens: int
    daily_tokens: dict[date, int]
    active_days: int
    best_streak: int
    sessions: int
    available_years: tuple[int, ...]
    top_models: tuple[ModelUsage, ...] = ()


def format_compact_tokens(tokens: int) -> str:
    value = max(0, int(tokens))
    if value < 1_000:
        return str(value)
    units: tuple[tuple[int, str], ...] = (
        (1_000, "K"),
        (1_000_000, "M"),
        (1_000_000_000, "B"),
        (1_000_000_000_000, "T"),
    )
    for index, (scale, suffix) in enumerate(units):
        scaled = round(value / scale, 1)
        if scaled < 1_000.0 or index == len(units) - 1:
            rendered = f"{scaled:.1f}".rstrip("0").rstrip(".")
            return f"{rendered}{suffix}"
    return str(value)


def default_session_roots() -> tuple[Path, ...]:
    root = symphony_dir()
    return (
        root / "tui" / "sessions" / "v2",
        root / "sessions" / "v2",
    )


def load_stats_days(path: Path | None = None) -> dict[date, DayStats]:
    target = stats_path() if path is None else path
    raw = _read_raw(target)
    return _parse_days(raw)


def record_usage(
    path: Path | None = None,
    *,
    tokens: int = 0,
    session_id: str = "",
    model_id: str = "",
    day: date | None = None,
    ts: float | int | None = None,
    event_session_id: str = "",
    event_key: tuple[str, int] | None = None,
    journal_path: Path | None = None,
    session_roots: Sequence[Path] | None = None,
    reconcile: bool = False,
) -> None:
    clean_tokens = max(0, int(tokens))
    clean_session = session_id.strip()
    clean_model = model_id.strip()
    if clean_tokens == 0 and not clean_session:
        return
    target = stats_path() if path is None else path
    resolved_day = day if day is not None else _day_from_ts(ts)
    dedupe_session = event_session_id.strip() or clean_session
    roots = (
        default_session_roots()
        if session_roots is None and path is None
        else tuple(session_roots or ())
    )
    with _locked(target):
        existed = target.is_file()
        if existed:
            raw = _read_raw(target)
            if reconcile and roots:
                for root in roots:
                    _scan_session_root(raw, root)
        else:
            raw = _empty_payload()
            for root in roots:
                _scan_session_root(raw, root)
        if dedupe_session and event_key is not None and _already_recorded(raw, dedupe_session, event_key):
            if journal_path is not None:
                _record_journal_size(raw, dedupe_session, journal_path)
            if not existed or reconcile:
                _write_raw(target, raw)
            return
        _merge_entry(raw, resolved_day.isoformat(), clean_tokens, clean_session, clean_model)
        if dedupe_session and event_key is not None:
            _set_last_key(raw, dedupe_session, event_key)
        if dedupe_session and journal_path is not None:
            _record_journal_size(raw, dedupe_session, journal_path)
        _write_raw(target, raw)


def ensure_stats(
    path: Path | None = None,
    *,
    session_roots: Sequence[Path] | None = None,
) -> dict[date, DayStats]:
    target = stats_path() if path is None else path
    roots = default_session_roots() if session_roots is None else tuple(session_roots)
    try:
        with _locked(target):
            return _ensure_stats_unlocked(target, roots, persist=True)
    except (OSError, ValueError):
        return _ensure_stats_unlocked(target, roots, persist=False)


def compute_year_stats(
    days: Mapping[date, DayStats],
    *,
    year: int | None = None,
    today: date | None = None,
) -> YearStats:
    current_day = date.today() if today is None else today
    years = {entry_day.year for entry_day in days}
    years.add(current_day.year)
    if year is not None:
        years.add(year)
    selected_year = current_day.year if year is None else year

    daily_tokens: dict[date, int] = {}
    active_dates: list[date] = []
    session_ids: set[str] = set()
    model_totals: dict[str, int] = {}
    total_tokens = 0

    for entry_day, entry in days.items():
        if entry_day.year != selected_year:
            continue
        if entry.tokens > 0:
            daily_tokens[entry_day] = entry.tokens
            total_tokens += entry.tokens
        if entry.tokens > 0 or entry.sessions:
            active_dates.append(entry_day)
        session_ids.update(entry.sessions)
        for model_id, model_tokens in entry.models:
            if model_id and model_tokens > 0:
                model_totals[model_id] = model_totals.get(model_id, 0) + model_tokens

    active_dates.sort()
    model_denominator = sum(model_totals.values())
    top_models = tuple(
        ModelUsage(
            model_id=model_id,
            tokens=model_tokens,
            share=(model_tokens / model_denominator) if model_denominator > 0 else 0.0,
        )
        for model_id, model_tokens in sorted(
            model_totals.items(),
            key=lambda item: (-item[1], item[0]),
        )
    )
    return YearStats(
        year=selected_year,
        total_tokens=total_tokens,
        daily_tokens=daily_tokens,
        active_days=len(active_dates),
        best_streak=_longest_streak(active_dates),
        sessions=len(session_ids),
        available_years=tuple(sorted(years)),
        top_models=top_models,
    )


def _ensure_stats_unlocked(
    target: Path,
    roots: Sequence[Path],
    *,
    persist: bool,
) -> dict[date, DayStats]:
    existed = target.is_file()
    raw = _read_raw(target) if existed else _empty_payload()
    changed = False
    for root in roots:
        if _scan_session_root(raw, root):
            changed = True
    if persist and (changed or (not existed and raw["days"])):
        try:
            _write_raw(target, raw)
        except (OSError, ValueError):
            pass
    return _parse_days(raw)


def _empty_payload() -> dict[str, Any]:
    return {"version": STATS_VERSION, "days": {}, "last_keys": {}, "journal_offsets": {}}


def _journal_offset(payload: Mapping[str, Any], session_id: str) -> int:
    offsets = payload.get("journal_offsets")
    if not isinstance(offsets, Mapping):
        return 0
    raw_value = offsets.get(session_id)
    return max(0, int(raw_value)) if isinstance(raw_value, int) else 0


def _set_journal_offset(payload: dict[str, Any], session_id: str, offset: int) -> None:
    offsets = payload.setdefault("journal_offsets", {})
    if isinstance(offsets, dict):
        offsets[session_id] = max(0, int(offset))


def _record_journal_size(payload: dict[str, Any], session_id: str, journal_path: Path) -> None:
    try:
        size = journal_path.stat().st_size
    except OSError:
        return
    if size > _journal_offset(payload, session_id):
        _set_journal_offset(payload, session_id, size)


def _stored_last_key(payload: Mapping[str, Any], session_id: str) -> tuple[str, int] | None:
    last_keys = payload.get("last_keys")
    if not isinstance(last_keys, Mapping):
        return None
    stored = last_keys.get(session_id)
    if isinstance(stored, list) and len(stored) == 2 and isinstance(stored[0], str) and isinstance(stored[1], int):
        return (stored[0], stored[1])
    return None


def _already_recorded(payload: Mapping[str, Any], session_id: str, key: tuple[str, int]) -> bool:
    return _stored_last_key(payload, session_id) == key


def _set_last_key(payload: dict[str, Any], session_id: str, key: tuple[str, int]) -> None:
    last_keys = payload.setdefault("last_keys", {})
    if isinstance(last_keys, dict):
        last_keys[session_id] = [key[0], key[1]]


def _day_from_ts(ts: float | int | None) -> date:
    if isinstance(ts, (int, float)) and ts > 0:
        try:
            return datetime.fromtimestamp(float(ts)).date()
        except (OSError, OverflowError, ValueError):
            pass
    return date.today()


def _lock_path(path: Path) -> Path:
    return path.parent / f".{path.name}.lock"


@contextmanager
def _locked(path: Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with _lock_path(path).open("a+", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _read_raw(path: Path) -> dict[str, Any]:
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _empty_payload()
    if not isinstance(loaded, dict):
        return _empty_payload()
    days = loaded.get("days")
    if not isinstance(days, dict):
        return _empty_payload()
    raw_keys = loaded.get("last_keys")
    last_keys = dict(raw_keys) if isinstance(raw_keys, dict) else {}
    raw_offsets = loaded.get("journal_offsets")
    journal_offsets = (
        {str(k): max(0, int(v)) for k, v in raw_offsets.items() if isinstance(k, str) and isinstance(v, int)}
        if isinstance(raw_offsets, dict)
        else {}
    )
    return {
        "version": STATS_VERSION,
        "days": dict(days),
        "last_keys": last_keys,
        "journal_offsets": journal_offsets,
    }


def _write_raw(path: Path, payload: Mapping[str, Any]) -> None:
    days = payload.get("days")
    ordered_days = (
        {key: days[key] for key in sorted(days)}
        if isinstance(days, Mapping)
        else {}
    )
    out: dict[str, Any] = {"version": STATS_VERSION, "days": ordered_days}
    last_keys = payload.get("last_keys")
    if isinstance(last_keys, Mapping) and last_keys:
        out["last_keys"] = {key: last_keys[key] for key in sorted(last_keys)}
    journal_offsets = payload.get("journal_offsets")
    if isinstance(journal_offsets, Mapping) and journal_offsets:
        out["journal_offsets"] = {key: journal_offsets[key] for key in sorted(journal_offsets)}
    body = json.dumps(out, indent=2, ensure_ascii=False) + "\n"
    publish(path, body.encode("utf-8"))


def _merge_entry(
    payload: dict[str, Any],
    day_key: str,
    tokens: int,
    session_id: str,
    model_id: str = "",
) -> None:
    days = payload.setdefault("days", {})
    existing = days.get(day_key)
    if not isinstance(existing, dict):
        existing = {"tokens": 0, "sessions": [], "models": {}}
        days[day_key] = existing
    current_tokens = existing.get("tokens")
    existing["tokens"] = (int(current_tokens) if isinstance(current_tokens, (int, float)) else 0) + tokens
    raw_sessions = existing.get("sessions")
    sessions = [item for item in raw_sessions if isinstance(item, str)] if isinstance(raw_sessions, list) else []
    if session_id and session_id not in sessions:
        sessions.append(session_id)
    existing["sessions"] = sessions
    raw_models = existing.get("models")
    models: dict[str, int] = (
        {
            str(name): max(0, int(amount))
            for name, amount in raw_models.items()
            if isinstance(name, str) and name and isinstance(amount, (int, float)) and amount > 0
        }
        if isinstance(raw_models, Mapping)
        else {}
    )
    if model_id and tokens > 0:
        models[model_id] = models.get(model_id, 0) + tokens
    if models:
        existing["models"] = models


def _parse_days(payload: Mapping[str, Any]) -> dict[date, DayStats]:
    raw_days = payload.get("days")
    if not isinstance(raw_days, Mapping):
        return {}
    parsed: dict[date, DayStats] = {}
    for key, value in raw_days.items():
        if not isinstance(key, str) or not isinstance(value, Mapping):
            continue
        try:
            parsed_day = date.fromisoformat(key)
        except ValueError:
            continue
        raw_tokens = value.get("tokens")
        tokens = max(0, int(raw_tokens)) if isinstance(raw_tokens, (int, float)) else 0
        raw_sessions = value.get("sessions")
        sessions = (
            tuple(dict.fromkeys(item for item in raw_sessions if isinstance(item, str) and item))
            if isinstance(raw_sessions, list)
            else ()
        )
        raw_models = value.get("models")
        models = (
            tuple(
                sorted(
                    (
                        (name, max(0, int(amount)))
                        for name, amount in raw_models.items()
                        if isinstance(name, str) and name and isinstance(amount, (int, float)) and amount > 0
                    ),
                    key=lambda item: (-item[1], item[0]),
                )
            )
            if isinstance(raw_models, Mapping)
            else ()
        )
        if tokens > 0 or sessions:
            parsed[parsed_day] = DayStats(day=parsed_day, tokens=tokens, sessions=sessions, models=models)
    return parsed


def _longest_streak(sorted_days: Sequence[date]) -> int:
    if not sorted_days:
        return 0
    best = 1
    current = 1
    for previous, current_day in zip(sorted_days, sorted_days[1:]):
        if current_day - previous == timedelta(days=1):
            current += 1
            if current > best:
                best = current
        else:
            current = 1
    return best


def _scan_session_root(payload: dict[str, Any], root: Path) -> bool:
    if not root.is_dir():
        return False
    try:
        entries = list(root.iterdir())
    except OSError:
        return False
    changed = False
    for entry in entries:
        events_file = entry / "events.jsonl"
        if not events_file.is_file():
            continue
        if _scan_events_file(payload, events_file, entry.name):
            changed = True
    return changed


def _scan_events_file(payload: dict[str, Any], path: Path, fallback_session_id: str) -> bool:
    try:
        file_size = path.stat().st_size
    except OSError:
        return False
    saved_offset = _journal_offset(payload, fallback_session_id)
    if saved_offset > 0 and file_size <= saved_offset:
        return False
    start_offset = saved_offset if 0 < saved_offset < file_size else 0
    seen_keys: set[tuple[str, int]] = set()
    markers: dict[str, tuple[str, int] | None] = {}
    past_marker: dict[str, bool] = {}
    changed = False
    end_offset = start_offset
    try:
        with path.open("rb") as handle:
            if start_offset:
                handle.seek(start_offset)
            while True:
                raw_line = handle.readline()
                if not raw_line:
                    break
                if not raw_line.endswith(b"\n"):
                    break
                end_offset = handle.tell()
                line = raw_line.decode("utf-8", errors="replace")
                if not line.strip():
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(record, dict) or record.get("type") != "usage":
                    continue
                event_payload = record.get("payload")
                if not isinstance(event_payload, Mapping):
                    continue
                run_id = event_payload.get("run_id")
                seq = event_payload.get("seq")
                dedupe_key: tuple[str, int] | None = None
                if isinstance(run_id, str) and run_id and isinstance(seq, int):
                    dedupe_key = (run_id, seq)
                    if dedupe_key in seen_keys:
                        continue
                    seen_keys.add(dedupe_key)
                raw_tokens = event_payload.get("total_tokens")
                tokens = max(0, int(raw_tokens)) if isinstance(raw_tokens, (int, float)) else 0
                is_child = bool(event_payload.get("parent_id"))
                raw_session = event_payload.get("session_id")
                event_session = raw_session if isinstance(raw_session, str) and raw_session else fallback_session_id
                session_id = "" if is_child else event_session
                if tokens == 0 and not session_id:
                    continue
                if start_offset == 0:
                    if event_session not in markers:
                        stored = _stored_last_key(payload, event_session)
                        markers[event_session] = stored
                        past_marker[event_session] = stored is None
                    if not past_marker[event_session]:
                        if dedupe_key is not None and dedupe_key == markers[event_session]:
                            past_marker[event_session] = True
                        continue
                elif dedupe_key is not None and _already_recorded(payload, event_session, dedupe_key):
                    continue
                raw_model = event_payload.get("model_id")
                model_id = raw_model.strip() if isinstance(raw_model, str) else ""
                ts = event_payload.get("ts")
                day_key = _day_from_ts(ts if isinstance(ts, (int, float)) else None).isoformat()
                _merge_entry(payload, day_key, tokens, session_id, model_id)
                if event_session and dedupe_key is not None:
                    _set_last_key(payload, event_session, dedupe_key)
                changed = True
    except OSError:
        return changed
    if end_offset > saved_offset:
        _set_journal_offset(payload, fallback_session_id, end_offset)
        changed = True
    return changed
