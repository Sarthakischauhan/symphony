from __future__ import annotations

import asyncio
import json
import re
import subprocess
from pathlib import Path
from typing import Any

import httpx
from core_ai.oauth.store import load_token
from core_ai.providers.credentials import (
    configured_provider_ids,
    get_provider,
    provider_api_key,
    provider_auth_preference,
)
from core_ai.quota import QuotaResult, quota_service
from fastapi import APIRouter, HTTPException, Query, Response

from coding_agent.protocols.requests import git_branch
from coding_agent.web.backend import CodingAgentBackend
from core_harness import estimate_text_tokens

IGNORED_DIRS = frozenset({
    ".git",
    ".hg",
    ".svn",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    "dist",
    "build",
    ".next",
})
MAX_TREE_ENTRIES = 600
MAX_FILE_BYTES = 256 * 1024
MAX_DIFF_BYTES = 512 * 1024
LOGO_SLUG_RE = re.compile(r"^[a-z0-9_-]{1,40}$")
_LOGO_CACHE: dict[str, bytes] = {}


def _logo_cache_dir() -> Path:
    return Path.home() / ".symphony" / "cache" / "logos"


async def _fetch_cached_logo(slug: str) -> bytes | None:
    if slug in _LOGO_CACHE:
        return _LOGO_CACHE[slug]
    cache_path = _logo_cache_dir() / f"{slug}.svg"
    try:
        if cache_path.is_file():
            data = cache_path.read_bytes()
            if data:
                _LOGO_CACHE[slug] = data
                return data
    except OSError:
        pass
    try:
        async with httpx.AsyncClient(timeout=6.0, follow_redirects=True) as client:
            resp = await client.get(f"https://models.dev/logos/{slug}.svg")
        if resp.status_code != 200 or not resp.content:
            return None
        data = resp.content
        _LOGO_CACHE[slug] = data
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_bytes(data)
        except OSError:
            pass
        return data
    except Exception:
        return None


def _run_git(workspace: Path, args: list[str]) -> str | None:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=workspace,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout


def _status_map(workspace: Path) -> dict[str, str]:
    raw = _run_git(workspace, ["status", "--porcelain=v1", "-uall"])
    if not raw:
        return {}
    statuses: dict[str, str] = {}
    for line in raw.splitlines():
        if len(line) < 4:
            continue
        code = line[:2]
        path = line[3:].split(" -> ")[-1].strip().strip('"')
        if not path or path.endswith("/"):
            continue
        if code == "??" or "A" in code:
            statuses[path] = "added"
        elif "D" in code:
            statuses[path] = "deleted"
        elif "R" in code:
            statuses[path] = "renamed"
        else:
            statuses[path] = "modified"
    return statuses


def _numstat_map(workspace: Path) -> dict[str, tuple[int, int]]:
    counts: dict[str, tuple[int, int]] = {}
    for args in (["diff", "--numstat"], ["diff", "--cached", "--numstat"]):
        raw = _run_git(workspace, args)
        if not raw:
            continue
        for line in raw.splitlines():
            parts = line.split("\t", 2)
            if len(parts) != 3:
                continue
            added = int(parts[0]) if parts[0].isdigit() else 0
            removed = int(parts[1]) if parts[1].isdigit() else 0
            path = parts[2].strip()
            prev_add, prev_rem = counts.get(path, (0, 0))
            counts[path] = (prev_add + added, prev_rem + removed)
    return counts


def _diff_by_file(workspace: Path) -> dict[str, str]:
    raw = _run_git(workspace, ["diff", "HEAD"])
    if raw is None:
        raw = _run_git(workspace, ["diff"])
    if not raw:
        return {}
    if len(raw) > MAX_DIFF_BYTES:
        raw = raw[:MAX_DIFF_BYTES]
    chunks: dict[str, str] = {}
    current_path = ""
    current_lines: list[str] = []
    for line in raw.splitlines(keepends=True):
        if line.startswith("diff --git "):
            if current_path and current_lines:
                chunks[current_path] = "".join(current_lines)
            parts = line.strip().split(" b/", 1)
            current_path = parts[1] if len(parts) == 2 else ""
            current_lines = [line]
        elif current_path:
            current_lines.append(line)
    if current_path and current_lines:
        chunks[current_path] = "".join(current_lines)
    return chunks


def _synthetic_added_diff(path: str, text: str) -> str:
    lines = text.splitlines()
    if not lines:
        return ""
    header = f"diff --git a/{path} b/{path}\nnew file mode 100644\n--- /dev/null\n+++ b/{path}\n@@ -0,0 +1,{len(lines)} @@\n"
    body = "\n".join(f"+{line}" for line in lines) + "\n"
    return header + body


def _collect_changes(workspace: Path) -> dict[str, Any]:
    statuses = _status_map(workspace)
    numstats = _numstat_map(workspace)
    diffs = _diff_by_file(workspace)
    paths = sorted(set(statuses) | set(numstats))
    files: list[dict[str, Any]] = []
    total_added = 0
    total_removed = 0
    for path in paths:
        added, removed = numstats.get(path, (0, 0))
        status = statuses.get(path, "modified")
        diff_text = diffs.get(path, "")
        candidate = workspace / path
        if status == "added" and not candidate.is_file():
            continue
        if status == "added" and not diff_text and candidate.is_file():
            try:
                size = candidate.stat().st_size
                if size <= MAX_FILE_BYTES:
                    raw = candidate.read_bytes()
                    if b"\x00" not in raw[:8192]:
                        text = raw.decode("utf-8", errors="replace")
                        if added == 0 and removed == 0:
                            added = len(text.splitlines())
                        diff_text = _synthetic_added_diff(path, text)
            except OSError:
                pass
        total_added += added
        total_removed += removed
        files.append({
            "path": path,
            "status": status,
            "added": added,
            "removed": removed,
            "diff": diff_text,
        })
    return {
        "branch": git_branch(workspace),
        "total_added": total_added,
        "total_removed": total_removed,
        "files": files,
    }


def _build_tree(
    root: Path,
    current: Path,
    statuses: dict[str, str],
    budget: list[int],
) -> list[dict[str, Any]]:
    if budget[0] <= 0:
        return []
    try:
        entries = sorted(current.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
    except OSError:
        return []
    nodes: list[dict[str, Any]] = []
    for entry in entries:
        if budget[0] <= 0:
            break
        if entry.name in IGNORED_DIRS:
            continue
        rel = entry.relative_to(root).as_posix()
        budget[0] -= 1
        if entry.is_dir():
            children = _build_tree(root, entry, statuses, budget)
            nodes.append({
                "name": entry.name,
                "path": rel,
                "kind": "directory",
                "children": children,
            })
        elif entry.is_file():
            node: dict[str, Any] = {
                "name": entry.name,
                "path": rel,
                "kind": "file",
            }
            if rel in statuses:
                node["status"] = statuses[rel]
            nodes.append(node)
    return nodes


def _serialize_provider_usage(provider: str, result: QuotaResult) -> dict[str, Any]:
    oauth_token = load_token(provider)
    has_oauth = oauth_token is not None
    has_key = bool(provider_api_key(provider))
    pref = provider_auth_preference(provider)
    auth_mode = (
        "oauth"
        if (has_oauth and (pref == "oauth" or not has_key))
        else "api_key"
        if has_key
        else "none"
    )
    label = "ChatGPT" if provider == "openai" else get_provider(provider).label
    plan = ""
    email = ""
    if result.details is not None:
        plan = str(getattr(result.details, "plan", "") or "")
        email = str(getattr(result.details, "email", "") or "")
    windows = [
        {
            "label": w.label,
            "used_percent": w.used_percent,
            "unit": w.unit,
            "resets_at": w.resets_at.isoformat() if w.resets_at else None,
            "reached": w.reached,
        }
        for w in result.windows
    ]
    return {
        "provider": provider,
        "label": label,
        "auth_mode": auth_mode,
        "oauth_connected": has_oauth,
        "api_key_configured": has_key,
        "plan": plan,
        "email": email,
        "message": result.message,
        "windows": windows,
        "fetched_at": result.fetched_at.isoformat() if result.fetched_at else None,
    }


def create_workspace_router(backend: CodingAgentBackend) -> APIRouter:
    router = APIRouter()

    @router.get("/api/providers/usage")
    async def providers_usage(refresh: bool = Query(default=False)) -> dict[str, Any]:
        try:
            providers = list(configured_provider_ids())
        except Exception:
            providers = []

        async def fetch_one(provider: str) -> dict[str, Any]:
            try:
                result = await quota_service.get(provider, refresh=refresh)
            except Exception:
                result = QuotaResult(provider, message="Unable to load provider usage.")
            return _serialize_provider_usage(provider, result)

        items = await asyncio.gather(*(fetch_one(p) for p in providers))
        return {"providers": list(items)}

    @router.get("/api/workspace/changes")
    def workspace_changes() -> dict[str, Any]:
        return _collect_changes(backend.workspace)

    @router.get("/api/workspace/files")
    def workspace_files() -> dict[str, Any]:
        root = backend.workspace
        statuses = _status_map(root)
        nodes = _build_tree(root, root, statuses, [MAX_TREE_ENTRIES])
        return {"root": root.name, "nodes": nodes}

    @router.get("/api/workspace/file")
    def workspace_file(path: str = Query(..., min_length=1, max_length=1000)) -> dict[str, Any]:
        root = backend.workspace.resolve()
        candidate = (root / path).resolve()
        if not candidate.is_relative_to(root) or candidate == root:
            raise HTTPException(status_code=400, detail="Invalid file path")
        if not candidate.is_file():
            raise HTTPException(status_code=404, detail="File not found")
        size = candidate.stat().st_size
        if size > MAX_FILE_BYTES:
            raise HTTPException(status_code=413, detail="File too large to preview")
        raw = candidate.read_bytes()
        if b"\x00" in raw[:8192]:
            raise HTTPException(status_code=415, detail="Binary file cannot be previewed")
        return {
            "path": candidate.relative_to(root).as_posix(),
            "size": size,
            "content": raw.decode("utf-8", errors="replace"),
        }

    @router.get("/api/sessions/{session_id}/context")
    async def session_context(session_id: str) -> dict[str, Any]:
        live = backend.sessions.get(session_id)
        if live is None:
            return {"available": False}
        agent = live.agent
        report = await agent.context_report()
        catalog = agent.skills.catalog
        skills_enabled = agent.config.skills.enabled
        skills = [entry.skill.name for entry in catalog.entries if entry.line] if skills_enabled else []
        skill_tokens = catalog.tokens if skills_enabled else 0
        plugins = [plugin.name for plugin in agent.plugins.plugins if plugin.enabled]
        schemas = agent.harness.tool_schemas()
        tool_tokens = estimate_text_tokens(json.dumps(schemas, ensure_ascii=False)) if schemas else 0
        system_tokens = next((bucket.tokens for bucket in report.buckets if bucket.role == "system"), 0)
        clamped_skills = min(skill_tokens, system_tokens)
        categories = [
            {
                "role": bucket.role,
                "label": bucket.label,
                "tokens": bucket.tokens - clamped_skills if bucket.role == "system" else bucket.tokens,
            }
            for bucket in report.buckets
        ]
        categories.append({"role": "skills", "label": "Skills", "tokens": clamped_skills})
        categories.append({"role": "schemas", "label": "Tool schemas", "tokens": tool_tokens})
        used = report.stored_tokens + tool_tokens
        return {
            "available": True,
            "used": used,
            "limit": report.context_limit,
            "categories": categories,
            "skills": skills,
            "plugins": plugins,
            "tool_count": len(schemas),
        }

    @router.get("/api/logos/{provider}.svg")
    async def provider_logo(provider: str) -> Response:
        slug = provider.lower()
        if not LOGO_SLUG_RE.match(slug):
            raise HTTPException(status_code=400, detail="Invalid logo name")
        data = await _fetch_cached_logo(slug)
        if not data:
            raise HTTPException(status_code=404, detail="Logo not found")
        return Response(
            content=data,
            media_type="image/svg+xml",
            headers={"Cache-Control": "public, max-age=86400, immutable"},
        )

    return router
