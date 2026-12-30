# symphony-harness

A product-agnostic async agent loop for Python: model turns, callable tools, operational limits, and a typed event stream. Import it as `core_harness`.

Install from PyPI with `pip install symphony-harness`. Import name: `core_harness`. Development still uses the repository workspace; see the [installation guide](https://github.com/Sarthakischauhan/symphony/blob/main/docs/user-guide.md#install-symphony).

## Minimal example

```python
import asyncio
from core_ai import build_default_registry, default_model_id
from core_harness import CoreHarness, HarnessConfig, Tool

def read_file(path: str) -> str:
    """Read a UTF-8 file."""
    with open(path, encoding="utf-8") as file:
        return file.read()

async def main() -> None:
    registry = build_default_registry()
    harness = CoreHarness(
        registry=registry,
        model_id=default_model_id(registry),
        system_prompt="Answer concisely and use tools when useful.",
        config=HarnessConfig(),
        tools=[Tool(read_file)],
    )
    result = await harness.run("Summarize README.md", session_id="example")
    print(result.output_text)

asyncio.run(main())
```

`CoreHarness` does not provide a filesystem boundary or default approval policy: attach only tools you intend to expose, and add product-level policy where needed. See [SECURITY.md](https://github.com/Sarthakischauhan/symphony/blob/main/SECURITY.md).

## Build with the harness

- [Harness guide](https://github.com/Sarthakischauhan/symphony/blob/main/docs/developer-guide.md#symphony-harness): tools, runs, subagents, limits, context, and MCP servers.
- [Extend the harness](https://github.com/Sarthakischauhan/symphony/blob/main/docs/developer-guide.md#extend-the-harness): add-on hooks and child behavior.
- [Event overview](https://github.com/Sarthakischauhan/symphony/blob/main/docs/developer-guide.md#control-plane-events-overview) and [detailed event catalog](https://github.com/Sarthakischauhan/symphony/blob/main/docs/developer-guide.md#harness-events).
- [Background child lifecycle](https://github.com/Sarthakischauhan/symphony/blob/main/docs/developer-guide.md#background-children).
- [Session inbox](https://github.com/Sarthakischauhan/symphony/blob/main/docs/developer-guide.md#session-inbox): steering, background results, pluggable storage, and automatic runs.
- [Architecture](https://github.com/Sarthakischauhan/symphony/blob/main/docs/developer-guide.md#architecture).
