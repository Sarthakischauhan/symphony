---
name: create-artifact
description: Create, revise, verify and present standalone deliverables such as reports, dashboards, interactive pages, visualizations, images, CSV and JSON files.
---

# Create an artifact

Use this workflow for a deliverable the user wants to open. Keep ordinary edits to an existing application in that project.

## Choose a location before writing

**Never create artifact files or project folders directly in the workspace root.** Use only the workspace-relative directory `.symphony/artifacts/<name>/`, including for scratch files, build outputs, assets, package manifests and dependencies. Never scaffold in the current directory or change the host project's configuration for an artifact.

- Inspect existing names first. Pick a short descriptive slug for a new deliverable. Avoid collisions with unrelated work. For revisions, inspect and reuse the original directory and entry path. Preserve user edits.
- Create the dedicated directory first. Run generators, installs, builds and local servers inside it. Avoid symlinks. Keep secrets, private inputs and unrelated files out of the preview directory.
- Read [the design reference](references/design.md) before designing a visual deliverable. Resolve it relative to this skill. Follow the user's visual direction first.

## Build and check

Prefer a portable index.html with relative local assets for interactive work. For a compiled project, present the built index.html and keep its assets below that directory. The Web preview blocks network requests via connect-src. Embed required data safely and avoid server dependencies. Use native CSV, JSON or image files when those are the requested output.

Inspect the final output. For a page, use the browser and build-verify skill when available. Check narrow and wide layouts, keyboard access, key interactions and diagnostics. For data, parse the result and check representative values against the inputs. Open images and verify framing. Fix issues and repeat the relevant check. Disclose any checks you could not perform.

## Present and maintain

Call `create_artifact` explicitly with the finished entry file, a short title and the matching kind (html, csv, json or image). Example:

```json
{"kind":"html","title":"Quarterly sales","path":".symphony/artifacts/quarterly-sales/index.html"}
```

After edits, verify again and call the same tool with the same path to refresh the preview. The preview reads live files. Keep them in place. Give the user a direct link to the entry file and a short description of what they can do with it. If presentation fails, report the failure and provide the verified file path. Never claim remote deployment from a local preview.
