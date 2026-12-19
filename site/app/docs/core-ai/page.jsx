import Snippet from '../snippet';
import DocsShell from '../docs-shell';
import { groups } from '../navigation';

const toc = [
  { href: '#install-and-select', label: 'Install and select a model' },
  { href: '#building-blocks', label: 'Building blocks' },
  { href: '#next-steps', label: 'Next steps' },
];

const repo = 'https://github.com/Sarthakischauhan/symphony';

export default function CoreAiPage() {
  return (
    <DocsShell groups={groups} currentPath="/docs/core-ai" toc={toc}>
      <article>
        <h1>Provider integrations: core_ai</h1>
        <p><code>symphony-core</code> supplies provider adapters and model-neutral message and streaming types. Its Python import is <code>core_ai</code>; it does not run an agent loop.</p>
        <h2 id="install-and-select">Install and select a model</h2>
        <Snippet language="sh">{`pip install symphony-core`}</Snippet>
        <Snippet language="python">{`from core_ai import build_default_registry, default_model_id

registry = build_default_registry()
model_id = default_model_id(registry)
print(model_id)  # provider:model`}</Snippet>
        <p>Configure a provider before running the example. The default registry discovers configured cloud providers; Ollama and generic local OpenAI-compatible endpoints are opt-in. If no provider is registered and no model is selected, default selection raises <code>RuntimeError</code>.</p>
        <h2 id="building-blocks">Building blocks</h2>
        <ul>
          <li><code>ModelRegistry</code> selects adapters using provider-prefixed model IDs.</li>
          <li><code>Message</code> and <code>StreamEvent</code> provide shared conversation and streaming contracts, including tool calls.</li>
          <li><code>ModelCatalog</code>, <code>ModelInfo</code>, <code>list_models()</code>, and <code>get_model()</code> expose the model catalog.</li>
        </ul>
        <p>The checked-in catalog is a snapshot, not a live provider query. Normal builds do not refresh it. Provider support includes OpenAI, Anthropic, Gemini, Grok, OpenRouter, Vercel AI Gateway, Ollama, and compatible local endpoints.</p>
        <h2 id="next-steps">Next steps</h2>
        <ul>
          <li><a href={`${repo}/blob/main/docs/reference.md#environment-variables`}>Provider credentials and environment reference</a></li>
          <li><a href={`${repo}/blob/main/docs/developer-guide.md#symphony-core`}>Core guide and continuation behavior</a></li>
          <li><a href={`${repo}/blob/main/core_ai/README.md#maintainer-refresh-the-checked-in-catalog`}>Refresh the catalog as a maintainer</a></li>
        </ul>
      </article>
    </DocsShell>
  );
}
