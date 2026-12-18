"""Provider-native Codex history remains append-only across tool calls."""
import asyncio
import json

import httpx
from core_ai.providers.openai import OpenAIProvider
from core_ai.registry import ModelRegistry
from core_ai.types import Message, StreamEvent
from core_harness.harness import StreamedTurn, dispatch_stream_event

from core_harness import CoreHarness, HarnessConfig, Tool, UsageTotals


def test_codex_replays_exact_output_and_rejects_stale_prefix():
    requests = []
    reasoning = {"id": "rs_1", "type": "reasoning", "encrypted_content": "opaque", "summary": []}
    commentary = {"id": "msg_1", "type": "message", "role": "assistant", "phase": "commentary",
                  "content": [{"type": "output_text", "text": "Checking", "annotations": []}]}
    call = {"id": "fc_1", "type": "function_call", "call_id": "call_1", "name": "ping", "arguments": "{}"}
    output = [reasoning, commentary, call]
    final = {"id": "msg_2", "type": "message", "role": "assistant", "phase": "final_answer",
             "content": [{"type": "output_text", "text": "done", "annotations": []}]}

    def handler(request):
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            events = [{"type": "response.output_text.delta", "delta": "Checking"},
                      {"type": "response.output_item.done", "output_index": 2, "item": call}]
            items = output
        else:
            events = [{"type": "response.output_text.delta", "delta": "done"}]
            items = [final]
        events.append({"type": "response.completed", "response": {"output": items, "usage": {
            "input_tokens": 10, "output_tokens": 7, "total_tokens": 17}}})
        return httpx.Response(200, text="\n\n".join("data: " + json.dumps(event) for event in events) + "\n\n")

    def ping() -> str:
        return "pong"

    async def run():
        provider = OpenAIProvider("test", base_url="https://chatgpt.com/backend-api/codex",
                                  extra_headers={"ChatGPT-Account-Id": "acct"},
                                  transport=httpx.MockTransport(handler))
        registry = ModelRegistry()
        registry.register("openai", provider)
        harness = CoreHarness(registry=registry, model_id="openai:gpt-6.2-sol", system_prompt="stable",
                              config=HarnessConfig(max_turns=4), tools=[Tool(ping)])
        result = await harness.run("inspect")
        assert result.output_text == "done"
        # Round-trip through the serialized canonical history as on resume.
        history = [Message.model_validate_json(message.model_dump_json()) for message in result.messages]
        await harness.run("next", conversation=history)
        # Changed input, changed assistant text, and changed model invalidate replay.
        for changed, model in (([history[0], Message(role="user", content="summary"), *history[2:]], "gpt-6.2-sol"),
                               ([*history[:2], history[2].model_copy(update={"content": "shortened"}), *history[3:]], "gpt-6.2-sol"),
                               (history, "gpt-6.1-sol")):
            async for _ in provider.stream(model, changed, tools=harness.tool_schemas()):
                pass
        await registry.aclose()

    asyncio.run(run())
    first, second, resumed, *invalidated = requests
    assert first["prompt_cache_key"] == second["prompt_cache_key"] == resumed["prompt_cache_key"]
    assert second["input"][:len(first["input"])] == first["input"]
    assert second["input"][len(first["input"]):-1] == output
    assert second["input"][-1]["type"] == "function_call_output"
    assert "pong" in second["input"][-1]["output"]
    assert resumed["input"][:-1] == [*second["input"], final]
    for request in invalidated:
        assert not any(item.get("type") == "reasoning" for item in request["input"])
        assert any(item.get("type") == "function_call" for item in request["input"])


def test_stream_retry_discards_provider_state():
    async def run():
        async def emit(*args):
            pass
        streamed = StreamedTurn()
        usage = UsageTotals()
        for event in (StreamEvent(type="provider_state", provider_state={"items": []}),
                      StreamEvent(type="retry", retry_resets_stream=True)):
            await dispatch_stream_event(event, turn=0, usage=usage, streamed=streamed, emit=emit)
        assert streamed.provider_state is None
    asyncio.run(run())
