import Snippet from '../snippet';
import DocsShell from '../docs-shell';
import { groups } from '../navigation';

const toc = [
  { href: '#run-an-agent', label: 'Run an agent' },
  { href: '#concepts', label: 'Concepts' },
  { href: '#further-reading', label: 'Further reading' },
];

const repo = 'https://github.com/Sarthakischauhan/symphony';

export default function CoreHarnessPage() {
  return (
    <DocsShell groups={groups} currentPath="/docs/core-harness" toc={toc}>
      <article>
        <h1>Agent loop: core_harness</h1>
        <p><code>symphony-harness</code> is a product-agnostic async agent loop. It sends model turns, executes registered tools, and emits typed events. The Python import is <code>core_harness</code>.</p>
        <h2 id="run-an-agent">Run an agent</h2>
        <Snippet language="sh">{`pip install symphony-harness`}</Snippet>
        <p>Configure a provider first, then wrap a callable as a tool:</p>
        <Snippet language="python">{`import asyncio
from core_ai import build_default_registry, default_model_id
from core_harness import CoreHarness, HarnessConfig, Tool

def read_text(path: str) -> str:
    """Read a UTF-8 text file."""
    with open(path, encoding="utf-8") as file:
        return file.read()

async def main() -> None:
    registry = build_default_registry()
    harness = CoreHarness(
        registry=registry,
        model_id=default_model_id(registry),
        system_prompt="Answer concisely. Use tools when useful.",
        config=HarnessConfig(),
        tools=[Tool(read_text)],
    )
    result = await harness.run("Summarize README.md")
    print(result.output_text)

asyncio.run(main())`}</Snippet>
        <p><strong>Trust boundary:</strong> this tool can read files accessible to the process. The harness does not sandbox tools or supply a default approval policy. Register only capabilities your application intends to expose.</p>
        <h2 id="concepts">Concepts</h2>
        <ul>
          <li><strong>Tools:</strong> <code>Tool</code> wraps sync or async callables; annotations and docstrings describe model-facing inputs.</li>
          <li><strong>Runs:</strong> <code>await harness.run(...)</code> returns a <code>HarnessResult</code>; applications can supply conversation and session state for continuing work.</li>
          <li><strong>Events:</strong> an <code>EventSink</code> receives lifecycle, model, tool, and context events. Consumers decide how to present or persist them.</li>
          <li><strong>Control:</strong> configuration, run limits, cancellation, and add-ons control behavior without introducing product-specific tools into the loop.</li>
        </ul>
        <h2 id="further-reading">Further reading</h2>
        <ul>
          <li><a href={`${repo}/blob/main/docs/developer-guide.md#symphony-harness`}>Harness guide</a></li>
          <li><a href={`${repo}/blob/main/docs/developer-guide.md#control-plane-events-overview`}>Events overview and catalog</a></li>
          <li><a href={`${repo}/blob/main/docs/developer-guide.md#background-children`}>Background children</a> and <a href={`${repo}/blob/main/docs/developer-guide.md#session-inbox`}>session inbox</a></li>
          <li><a href={`${repo}/blob/main/SECURITY.md`}>Security and trust model</a></li>
        </ul>
      </article>
    </DocsShell>
  );
}
