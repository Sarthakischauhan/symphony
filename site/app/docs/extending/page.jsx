import Snippet from '../snippet';
import DocsShell from '../docs-shell';
import { groups } from '../navigation';

const toc = [
  { href: '#extension-points', label: 'Choose an extension point' },
  { href: '#harness-addons', label: 'Harness add-ons' },
  { href: '#verify', label: 'Verify a change' },
  { href: '#references', label: 'References' },
];

const repo = 'https://github.com/Sarthakischauhan/symphony';

export default function ExtendingPage() {
  return (
    <DocsShell groups={groups} currentPath="/docs/extending" toc={toc}>
      <article>
        <h1>Extend and develop Symphony</h1>
        <p>Symphony separates provider integrations (<code>core_ai</code>), the reusable agent loop (<code>core_harness</code>), and products (<code>coding_agent</code> and <code>core_server</code>). Keep filesystem, terminal, HTTP, and product session behavior outside the generic harness.</p>
        <h2 id="extension-points">Choose an extension point</h2>
        <ul>
          <li>Register a <code>Tool</code> to give a harness an explicit callable capability.</li>
          <li>Use an <code>Addon</code> to observe or influence run, turn, tool, and compaction boundaries.</li>
          <li>Use coding-agent user addons or plugins for product-specific behavior rather than adding it to the harness.</li>
        </ul>
        <h2 id="harness-addons">Harness add-ons</h2>
        <p>Subclass <code>core_harness.Addon</code> and override the hooks you need. <code>before_run</code> and <code>after_run</code> surround a run; <code>before_turn</code> and <code>after_turn</code> surround a turn. <code>before_tool</code> can return a denial reason; <code>on_tool</code> and <code>on_compact</code> observe outcomes.</p>
        <p><code>fork_for_child</code> decides what a child receives; its default returns <code>None</code>. Products choose which add-ons to install. Review the <a href={`${repo}/blob/main/core_harness/src/core_harness/addons.py`}>source signatures</a> and existing product add-ons before depending on hook payloads. Approvals are product behavior, not a sandbox provided by the generic harness.</p>
        <h2 id="verify">Verify a change</h2>
        <ol>
          <li>Test the hook directly, including denial and exceptions where relevant.</li>
          <li>Test child inheritance or omission explicitly when spawning agents.</li>
          <li>Keep dependency direction from core to products; update the event catalog if the public event contract changes.</li>
          <li>Run relevant tests without live provider calls and check repository lint.</li>
        </ol>
        <Snippet language="sh">{`uv sync --all-packages
uv run pytest -n auto
uv run ruff check .`}</Snippet>
        <h2 id="references">References</h2>
        <ul>
          <li><a href={`${repo}/blob/main/docs/developer-guide.md#extend-the-harness`}>Harness extension guide</a></li>
          <li><a href={`${repo}/blob/main/docs/developer-guide.md#user-addons`}>User addons</a> and <a href={`${repo}/blob/main/docs/developer-guide.md#skills-and-plugins`}>skills and plugins</a></li>
          <li><a href={`${repo}/blob/main/docs/developer-guide.md#harness-events`}>Event catalog</a></li>
          <li><a href={`${repo}/blob/main/AGENTS.md`}>Contributor instructions</a> and <a href={`${repo}/blob/main/SECURITY.md`}>security policy</a></li>
        </ul>
      </article>
    </DocsShell>
  );
}
