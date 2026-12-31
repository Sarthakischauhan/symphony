# Build an agent with the Python SDK

Use the Symphony Python SDK to add a model-powered agent to your application. This guide shows you how to connect a provider, define tools, and manage runs and conversation history. It also includes an optional offline test. For the coding-agent CLI, see the [user guide](user-guide.md). For API and lifecycle details, see the [developer guide](developer-guide.md).

## Install the SDK

Use Python 3.11 or later. Install the harness to run an agent loop with tools:

```sh
pip install symphony-harness
```

The harness depends on `symphony-core`, which provides model and provider access. Install `symphony-core` alone if you don't need the agent loop. Distribution names differ from import names:

| Distribution | Import | Purpose |
| --- | --- | --- |
| `symphony-core` | `core_ai` | Provider access and normalized model streams |
| `symphony-harness` | `core_harness` | Agent loop, tool dispatch, and run control |
| `symphony-code` | `coding_agent` | Coding agent with workspace tools and product policies |
| `symphony-server` | `core_server` | HTTP server for runs |

The harness doesn't provide filesystem tools, a UI, approvals, or a sandbox. See [architecture](developer-guide.md#architecture) for package boundaries.

## Connect a provider

To use a real model, set credentials for at least one provider, such as `OPENAI_API_KEY` or `ANTHROPIC_API_KEY`. See the [environment reference](reference.md#environment-variables) for provider settings. Local providers require opt-in configuration.

Save the following as `agent.py`, then run `python agent.py`. It sends a **live, potentially billable** request. `build_default_registry()` configures providers from the environment, and `default_model_id(registry)` chooses a default model. Close the registry when you're done:

```python
import asyncio
from core_ai import build_default_registry, default_model_id
from core_harness import CoreHarness, HarnessConfig


async def main():
    registry = build_default_registry()
    harness = CoreHarness(
        registry=registry,
        model_id=default_model_id(registry),
        system_prompt="Answer concisely.",
        config=HarnessConfig(max_turns=4, max_runtime_seconds=60),
    )
    try:
        result = await harness.run("Explain what a Python context manager does.")
        print(result.output_text)
    finally:
        await registry.aclose()


if __name__ == "__main__":
    asyncio.run(main())
```

The harness runs model turns and dispatches requested tools until it gets a final answer. `result.output_text` contains the answer; `result.messages`, `result.tool_calls`, and `result.usage` contain the conversation, recorded calls, and token totals.

Next, [define a tool](#define-a-tool) to let the model request an operation. You can instead pass an explicit model ID in `provider:model` format. Available models depend on your credentials and provider configuration. The checked-in catalog (`list_models`, `get_model`, `ModelCatalog`, and `ModelInfo`) is a snapshot; it doesn't guarantee account access or credentials. See [symphony-core](developer-guide.md#symphony-core).

### Stream from a model without the agent loop

Use `ModelRegistry.stream(model_id, messages, tools=...)` to consume provider events directly. Pass messages such as `Message(role="user", content="...")` and iterate over `StreamEvent` objects, including `text_delta`, `usage`, and `done`. Tool requests arrive as `toolcall_start` and argument events. At this layer, you must call tools and send their results back yourself.

A `Message` can contain a string or structured content parts. `core_ai` exports helpers including `image_part_from_bytes` and `text_from_content`. To implement a custom adapter, use the [`BaseProvider.stream` interface](../core_ai/src/core_ai/providers/base.py). See [`core_ai` types](../core_ai/src/core_ai/types.py) for message and event fields.

## Define a tool

Wrap a callable in `Tool` and pass it to `CoreHarness`. For example, add `Tool` to the imports in the [provider example](#connect-a-provider), then define this function outside `main`:

```python
from core_harness import Tool


def repeat(text: str, count: int = 1) -> str:
    """Repeat text a specified number of times."""
    return text * count
```

Add `tools=[Tool(repeat)]` to the `CoreHarness` constructor. Then replace the prompt passed to `harness.run` with `"Use repeat to repeat hello three times."` Running it sends another **live, potentially billable** request. The model can request the tool; the harness executes it and sends the result back to the model. The model decides whether to call the tool, so the final answer can vary.

The harness supports synchronous and asynchronous callables. By default, `Tool` derives the name and description from the function and docstring, and infers a JSON schema from its parameters. Inspect the schema before using a tool:

```python
# Using repeat from above:
tool = Tool(repeat)
schema = tool.get_schema()
assert schema["parameters"]["properties"]["count"]["type"] == "integer"
assert schema["parameters"]["required"] == ["text"]
```

Parameters without defaults are required. Inference maps `str`, `int`, `float`, `bool`, `dict`, and `list` to JSON types; unrecognized annotations map to string. Avoid postponed or string annotations when relying on inference. For nested or complex schemas, pass `parameters=` and inspect `tool.get_schema()`. Use `name=` and `description=` to override the defaults.

A parameter named `sink` is injected by the harness and omitted from the model schema. The harness filters unknown arguments unless the function accepts `**kwargs`. Duplicate tool names raise `ValueError`. Set `parallel=True` only for operations safe to run concurrently; `max_parallel_tool_calls` bounds parallelism. Set `replay_safe=True` when repeating a call is harmless, so a [recovered run](developer-guide.md#recover-a-run-after-a-crash) runs it again instead of reporting it as interrupted. A tool can return a `ToolResult` to report a failure without raising.

**Protect tool access:** Tools run with the host process's permissions. Reads can disclose data, and shell, network, or write operations can have irreversible effects. Validate inputs, enforce authorization, isolate untrusted workloads, and implement approvals where needed. Prompts and schemas aren't security boundaries. Tool outputs and errors return to the model, so avoid exposing secrets or unnecessarily large results. See [SECURITY.md](../SECURITY.md).

## Stream events and control a run

Pass an `EventSink` to `CoreHarness` to receive output and lifecycle events. `sink.subscribe(callback)` accepts a synchronous `(event_type, payload)` listener and returns an unsubscribe function, as shown in the [offline example](#run-an-agent-offline). `sink.events` retains `ControlPlaneEvent` objects in memory, so plan retention for long-lived processes. Keep listeners fast: they run synchronously, and listener exceptions are logged rather than propagated.

Use `text_delta` for streamed output. A run can have multiple model turns, so deltas aren't necessarily a complete final answer. Watch for terminal events to track the run's lifecycle: `run_completed`, `run_failed`, `run_cancelled`, or `run_limit_exceeded`. Harness payloads include `run_id`, `session_id`, per-run `seq`, `ts`, `schema_version`, `agent_id`, and `parent_id`. See the [event catalog](developer-guide.md#harness-events) for event-specific fields.

A harness handles one active run at a time. Use `harness.submit(...)` to send control messages; it returns whether the operation was accepted:

- `Interrupt(reason="...")` requests interruption of an active run
- `Answer(request_id=..., value=...)` answers a pending interaction

Use `await harness.send(content)` to add a user message to the active run, or `await harness.send(content, delivery="queue")` to give it a run of its own once the session is idle. Both go through the [session inbox](developer-guide.md#session-inbox). Serve the inbox with a run host so that waiting messages start runs by themselves; without one, a pending steer joins the next run you start, and `harness.run()` with no input opens the next waiting message.

The default `InteractionPort` returns the request's default instead of prompting a person. Integrate a human interaction mechanism when explicit answers are required. A default interaction isn't an approval policy.

## Continue a conversation

Pass the previous result's messages to continue a conversation in memory:

```python
# Inside an async function, using an already configured harness:
first = await harness.run("My name is Ada.")
second = await harness.run("What is my name?", conversation=first.messages)
print(second.output_text)
```

A `session_id` identifies a session; it doesn't persist or resume history by itself. The default `NullPersistence` saves nothing. The harness removes prior system messages from the supplied conversation and uses its current system prompt for each run. Keep assistant tool calls and their matching results together instead of flattening history into text.

For durable history, implement the `Persistence` protocol and register `PersistenceAddon(store)`. It covers conversation, checkpoints, resume, and event writes. Choose a session ID and storage and locking policy for your application. For coding-agent behavior, see [sessions](user-guide.md#sessions) and [durable workflows](developer-guide.md#durable-coding-workflows).

## Set limits and handle failures

Pass a `HarnessConfig` when constructing `CoreHarness`. You can also load JSON with `load_harness_config`; it accepts a top-level object or an object with a `harness` section. Unknown keys are generally rejected. Defaults are:

| Setting | Default |
| --- | --- |
| `max_turns` | `8` |
| `max_tool_calls` | `None` |
| `max_runtime_seconds` | `None` |
| `max_tokens` | `None` |
| `tool_result_max_chars` | `32000` |
| `max_parallel_tool_calls` | `3` |
| `max_background_children` | `6` |
| `max_restarts` | `3` |

`None` disables the corresponding optional limit. Set explicit budgets appropriate to your application.

Handle `HarnessLimitExceeded` alongside provider and tool failures. The exception exposes `limit`, `value`, and `maximum`. An interrupt can raise `HarnessCancelled`. Check terminal events as well as handling exceptions. Cancellation and failure don't undo tool side effects; a run isn't a transaction.

Model context is finite. The harness tracks context and can emit warnings. It compacts at 80% of the window by default: the model summarizes the conversation and the summary replaces the older turns. Change the point with `context_compact_ratio` or `harness.set_compact_ratio(ratio)`, or pass your own `CompactionAddon`; see [compaction](developer-guide.md#compaction). Compaction changes what the model sees and may lose details; it doesn't change the external world. Result length limits, token estimates, and context budgets don't replace provider-specific context limits. See [compaction events](developer-guide.md#compaction_started-conditional) and the [implementation](../core_harness/src/core_harness/compaction.py).

## Extend the harness

Pass `addons=[...]` at construction or call `register_addon` to register `Addon` instances. Add-on names must be unique. Hooks run in registration order and include `before_run`, `check_input`, `before_turn`, `before_model`, `before_tool`, `after_tool`, `on_tool`, `after_turn`, `check_output`, `after_run`, and `on_compact`. `before_tool`, `check_input`, and `check_output` can return a denial reason.

Install `SubagentAddon` before calling `await harness.spawn(...)`; spawning without it raises an error. A child doesn't automatically inherit an add-on: the add-on's `fork_for_child` determines inheritance. See [extend the harness](developer-guide.md#extend-the-harness), [background children](developer-guide.md#background-children), and [session inbox](developer-guide.md#session-inbox) for lifecycle details.

For a coding agent with workspace capabilities, see [symphony-code](developer-guide.md#symphony-code). To serve runs over HTTP and Server-Sent Events (SSE), see [core-server](developer-guide.md#core-server). The server has no built-in authentication. Add an authentication and authorization boundary before exposing it beyond a trusted host.

## Test your integration

Use deterministic fake streams, like the [offline example](#run-an-agent-offline), or mock provider HTTP responses. Test tool requests, model continuation, failures, cancellation, and event ordering without live calls. Test your tool validation and permissions separately.

Run repository tests with `uv run pytest`; they must not call live providers. Treat a live smoke test as a separate, explicit operation: it can incur costs and send prompts and tool results to a provider.

## Run an agent offline

This optional testing example runs a tool and returns its result without credentials or network access. The fake registry requests a tool on the first model turn and returns an answer on the next. It tests your integration, not a real model's judgment.

Save the following as `offline_agent.py`, then run `python offline_agent.py`:

```python
import asyncio

from core_ai import StreamEvent
from core_harness import CoreHarness, EventSink, HarnessConfig, Tool


def get_weather(city: str) -> str:
    """Look up example weather for a city."""
    return f"Sunny in {city}"


class DemoRegistry:
    async def stream(self, model_id, messages, tools):
        if not any(message.role == "tool" for message in messages):
            yield StreamEvent(
                type="toolcall_start", tool_call_id="weather-1",
                tool_name="get_weather", content_index=0,
            )
            yield StreamEvent(type="toolcall_delta", delta='{"city":"Paris"}')
        else:
            yield StreamEvent(type="text_delta", delta=messages[-1].content)
        yield StreamEvent(type="done")


async def main():
    sink = EventSink()
    unsubscribe = sink.subscribe(
        lambda event_type, payload: print(payload["delta"], end="")
        if event_type == "text_delta" else None
    )
    harness = CoreHarness(
        registry=DemoRegistry(), model_id="demo:weather",
        system_prompt="Use the weather tool.", config=HarnessConfig(max_turns=4),
        tools=[Tool(get_weather)], sink=sink,
    )
    result = await harness.run("How is the weather in Paris?", session_id="demo")
    unsubscribe()
    print()
    assert result.output_text == "Sunny in Paris"
    assert result.tool_calls[0].name == "get_weather"
    assert any(event.event_type == "run_completed" for event in sink.events)


if __name__ == "__main__":
    asyncio.run(main())
```

The output is `Sunny in Paris`. The harness runs model turns and dispatches requested tools until it gets a final answer. The result contains:

- `output_text`: final answer
- `messages`: resulting conversation, including tool calls and results
- `tool_calls`: recorded tool calls
- `usage`: token totals

The registry emits provider `StreamEvent` objects. The harness consumes those events and emits its own control-plane events through the sink.

The output is `Sunny in Paris`. The registry emits provider `StreamEvent` objects. The harness consumes those events and emits its own control-plane events through the sink.
