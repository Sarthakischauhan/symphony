---
name: create-profile
description: Create or update a Symphony agent profile, a named YAML file of model, instructions, and tool and plugin allowlists.
invocation: manual
---

# Create a Symphony agent profile

Use this skill only when the user invoked `/create-profile` or asked to create or change a named agent profile. A profile is selected explicitly. It is not a personality and it is not saved with a session.

## Where a profile lives

- Project profile: `.symphony/agents/NAME.yaml` in the workspace. This wins when both exist.
- User profile: `~/.symphony/agents/NAME.yaml`, or `$SYMPHONY_HOME/agents/NAME.yaml` when `SYMPHONY_HOME` is set.
- `NAME` matches `[A-Za-z0-9][A-Za-z0-9_-]*`. The filename is `NAME.yaml` (`.yml` also loads). If `name` is present inside the file, it must equal `NAME`.
- Ask whether the profile is for this project or for every project when the user did not say. Default to the project file.

## File shape

Only these fields are valid. Any other field makes the profile fail to load.

```yaml
name: reviewer
model: anthropic:claude-sonnet-4-6
instructions: |
  Review changes for correctness and missing tests.
tools:
  - read_file
  - search
```

- Every field is optional. `model` and `instructions` are strings. `tools` is a list of tool-name strings, or omit the key.
- `model` is `provider:model`. It is a default. `--model` and an explicit child `model_id` override it. Leave it empty when the user wants the parent model.
- `instructions` are added to the base system prompt. State the job, the checks, and when to stop. Do not copy standing rules that already live in the system prompt.
- `tools` is an exact allowlist of tools the parent already has, including addon tools, `spawn_agent`, and `message_agent`. Omit `tools` to keep the normal tool set. An unknown tool is a load error. A child profile cannot add a tool the parent does not have.
- `plugins` is a list of plugins whose tools the profile gets on top of `tools`, for example `[coding-tools]` for `read_file`, `write_file`, `patch`, `bash`, `search`, `web_search` and `codemode`. Omit it to leave plugin tools to the `tools` rule. `[]` means no plugin tools. A plugin that is off or not installed is a load error.
- A tool allowlist is not a sandbox. `bash` can do anything the user can do. Profiles do not change approval rules. Do not add a permissions, sandbox, or hooks field.
- Keep the file under 64 KiB.

## Workflow

1. Read the user request and any existing `.symphony/agents/NAME.yaml` or user profile with the same name before writing.
2. Pick the smallest tool list that can do the job. A review profile usually needs `read_file` and `search`, not `bash` or `write_file`.
3. Write the YAML with `write_file`. Do not overwrite an existing profile unless the user asked to change that profile.
4. Tell the user how to select it: `symphony --profile NAME`, `symphony run --unattended --profile NAME "task"`, or, for a child, ask the parent to spawn with that profile. Profiles are not restored on resume; the same `--profile` must be passed again.
5. Stop. Do not launch the profile, spawn a child, or edit Symphony source unless the user asks.
