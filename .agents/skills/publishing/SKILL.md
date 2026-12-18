---
name: publishing
description: Follow Symphony's package release and PyPI publishing rules without duplicating release metadata.
---

# Publishing packages

- Distribution names differ from workspace directory names:
  - `core_ai/` → `symphony-core`
  - `core_harness/` → `symphony-harness`
  - `coding_agent/` → `symphony-code`
  - `core_server/` → `symphony-server`
  - `browser_agent/` → `symphony-browser` (unpublished)
- Do not document a newer PyPI release until it has actually been uploaded.
- Keep each distribution's release status in its own `<package>/README.md` rather than duplicating version numbers across root docs.
- Build wheels and sdists with `uv build --package <dist-name> -o dist`.
- Follow the full release checklist in `docs/developer-guide.md` (Publishing section).
