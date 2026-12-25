import HeroDemo from './hero-demo';
import ShotCarousel from './shot-carousel';
import { CopyCodeButton, CopyInstall, GitHubLink, ThemeToggle } from './site-controls';

const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';
const repo = 'https://github.com/Sarthakischauhan/symphony';
const security = `${repo}/blob/main/SECURITY.md`;
const benchDoc = `${repo}/blob/main/bench/README.md`;

const timelineSteps = [
  {
    icon: 'prompt',
    title: 'Prompt & context',
    desc: 'Load project rules, reference prior threads, or invoke a skill.',
    meta: 'AGENTS.md · #threads · /<skill>',
  },
  {
    icon: 'cpu',
    title: 'Plan & tool calls',
    desc: 'Batch parallel reads in Monty Code Mode and query MCP servers.',
    meta: 'Monty 64 MiB · /mcp',
  },
  {
    icon: 'shield',
    title: 'Diff & human approval',
    desc: 'Pause before shell commands, file writes, or MCP mutations.',
    meta: 'shell · write · mcp gate',
  },
  {
    icon: 'check',
    title: 'Tests & browser verify',
    desc: 'Run pytest or exercise local web flows in headless Chromium.',
    meta: 'pytest · Chromium',
  },
];

const packages = [
  {
    name: 'core_ai',
    role: 'layer 1 · providers',
    desc: 'Streaming providers, connection pooling, cache accounting, and OAuth.',
    href: `${basePath}/docs/core-ai/`,
  },
  {
    name: 'core_harness',
    role: 'layer 2 · runtime',
    desc: 'Tool runner, checkpointed runs, subagents, compaction, and hooks.',
    href: `${basePath}/docs/core-harness/`,
  },
  {
    name: 'coding_agent',
    role: 'layer 3 · surfaces',
    desc: 'Terminal TUI, Symphony Web, MCP gateway, Monty worker, and ACP.',
    href: `${basePath}/docs/user-guide/`,
  },
  {
    name: 'core_server',
    role: 'layer 3 · transport',
    desc: 'Harness sessions and typed event streams over HTTP and SSE.',
    href: `${basePath}/docs/core-server/`,
  },
];

const capabilities = [
  ['7+ providers', 'layers'],
  ['ChatGPT · Claude · Grok', 'key'],
  ['MCP gateway', 'plug'],
  ['Monty Code Mode', 'cpu'],
  ['Headless Chromium', 'globe'],
  ['Background subagents', 'git'],
  ['Checkpointed runs', 'shield'],
  ['ACP & headless CI', 'term'],
];

const sdkSnippet = `import asyncio
from core_ai import build_default_registry, default_model_id
from core_harness import CoreHarness, HarnessConfig, Tool


def read_text(path: str) -> str:
    """Read a UTF-8 text file."""
    with open(path, encoding="utf-8") as f:
        return f.read()


async def main() -> None:
    registry = build_default_registry()
    harness = CoreHarness(
        registry=registry,
        model_id=default_model_id(registry),
        config=HarnessConfig(),
        tools=[Tool(read_text)],
    )
    result = await harness.run("Summarize README.md")
    print(result.output_text)


asyncio.run(main())`;

const cliPkgSnippet = `pip install symphony-code
uv tool install symphony-code`;

const cliInteractiveSnippet = `symphony --workspace .
symphony web --workspace .`;

const cliCiSnippet = `symphony run --unattended
symphony acp`;

function Icon({ kind }) {
  switch (kind) {
    case 'prompt':
      return <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true"><path d="M2.5 4.5 6 8l-3.5 3.5M7.5 11.5h6" /></svg>;
    case 'check':
      return <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true"><circle cx="8" cy="8" r="6" /><path d="m5.5 8.2 1.7 1.7 3.3-3.6" /></svg>;
    case 'layers':
      return <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true"><path d="M8 2 14 5.5 8 9 2 5.5 8 2ZM2 8.5 8 12l6-3.5M2 11.5 8 15l6-3.5" /></svg>;
    case 'key':
      return <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true"><circle cx="5.5" cy="8" r="3" /><path d="M8.5 8H14M12 8v2.5M14 8v2" /></svg>;
    case 'plug':
      return <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true"><path d="M6 2.5v3M10 2.5v3M4.5 5.5h7v2.5a3.5 3.5 0 0 1-7 0V5.5ZM8 11.5v2.5" /></svg>;
    case 'cpu':
      return <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true"><rect x="4.5" y="4.5" width="7" height="7" rx="1" /><path d="M6.5 2v2.5M9.5 2v2.5M6.5 11.5V14M9.5 11.5V14M2 6.5h2.5M2 9.5h2.5M11.5 6.5H14M11.5 9.5H14" /></svg>;
    case 'globe':
      return <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true"><circle cx="8" cy="8" r="6" /><path d="M2.5 8h11M8 2a9 9 0 0 1 0 12M8 2a9 9 0 0 0 0 12" /></svg>;
    case 'git':
      return <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true"><circle cx="4.5" cy="4" r="1.5" /><circle cx="11.5" cy="4" r="1.5" /><circle cx="4.5" cy="12" r="1.5" /><path d="M4.5 5.5v5M11.5 5.5c0 3-7 1.5-7 5" /></svg>;
    case 'shield':
      return <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true"><path d="M8 2 13 4v4c0 3-2.2 5-5 6-2.8-1-5-3-5-6V4l5-2Z" /></svg>;
    default:
      return <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true"><rect x="2" y="3" width="12" height="10" rx="1.5" /><path d="m5 6.5 2 1.75L5 10M8.5 10H11" /></svg>;
  }
}

function ArchitectureDiagram() {
  return (
    <div className="arch-diagram-wrap">
      <svg
        className="arch-svg"
        viewBox="0 0 1040 168"
        fill="none"
        xmlns="http://www.w3.org/2000/svg"
        role="img"
        aria-label="One-way package dependency diagram: core_ai flows into core_harness, which flows into coding_agent and core_server"
      >
        <defs>
          <marker
            id="arch-arrow"
            viewBox="0 0 8 8"
            refX="7"
            refY="4"
            markerWidth="6"
            markerHeight="6"
            orient="auto"
          >
            <path d="M1 1.5 6.5 4 1 6.5" fill="none" stroke="currentColor" strokeOpacity="0.45" strokeWidth="1.2" />
          </marker>
        </defs>

        {/* Layer 1: core_ai */}
        <rect x="1" y="44" width="218" height="80" rx="6" stroke="currentColor" strokeOpacity="0.2" strokeWidth="1" fill="var(--bg-elevated)" />
        <text x="20" y="74" fill="currentColor" fontFamily="var(--mono)" fontSize="13" fontWeight="600">core_ai</text>
        <text x="20" y="96" fill="currentColor" fillOpacity="0.58" fontFamily="var(--sans)" fontSize="12">Providers · OAuth · cache</text>
        <text x="20" y="112" fill="currentColor" fillOpacity="0.42" fontFamily="var(--mono)" fontSize="10.5">streaming &amp; pooling</text>

        {/* Connector 1 -> 2 */}
        <line x1="219" y1="84" x2="314" y2="84" stroke="currentColor" strokeOpacity="0.35" strokeWidth="1" markerEnd="url(#arch-arrow)" />
        <text x="266" y="74" textAnchor="middle" fill="currentColor" fillOpacity="0.45" fontFamily="var(--mono)" fontSize="10">types</text>

        {/* Layer 2: core_harness */}
        <rect x="318" y="44" width="244" height="80" rx="6" stroke="currentColor" strokeOpacity="0.28" strokeWidth="1" fill="var(--bg-elevated)" />
        <text x="338" y="74" fill="currentColor" fontFamily="var(--mono)" fontSize="13" fontWeight="600">core_harness</text>
        <text x="338" y="96" fill="currentColor" fillOpacity="0.58" fontFamily="var(--sans)" fontSize="12">Loop · tools · subagents</text>
        <text x="338" y="112" fill="currentColor" fillOpacity="0.42" fontFamily="var(--mono)" fontSize="10.5">checkpoints &amp; compaction</text>

        {/* Connector 2 -> 3 (branching orthogonally) */}
        <path d="M562 84 H622 V42 H676" stroke="currentColor" strokeOpacity="0.35" strokeWidth="1" markerEnd="url(#arch-arrow)" />
        <path d="M622 84 V126 H676" stroke="currentColor" strokeOpacity="0.35" strokeWidth="1" markerEnd="url(#arch-arrow)" />
        <circle cx="622" cy="84" r="2.5" fill="currentColor" fillOpacity="0.45" />

        {/* Layer 3a: coding_agent */}
        <rect x="680" y="8" width="359" height="68" rx="6" stroke="currentColor" strokeOpacity="0.2" strokeWidth="1" fill="var(--bg-elevated)" />
        <text x="700" y="36" fill="currentColor" fontFamily="var(--mono)" fontSize="13" fontWeight="600">coding_agent</text>
        <text x="700" y="57" fill="currentColor" fillOpacity="0.58" fontFamily="var(--sans)" fontSize="12">Terminal TUI · Symphony Web · MCP · Monty · ACP</text>

        {/* Layer 3b: core_server */}
        <rect x="680" y="92" width="359" height="68" rx="6" stroke="currentColor" strokeOpacity="0.2" strokeWidth="1" fill="var(--bg-elevated)" />
        <text x="700" y="120" fill="currentColor" fontFamily="var(--mono)" fontSize="13" fontWeight="600">core_server</text>
        <text x="700" y="141" fill="currentColor" fillOpacity="0.58" fontFamily="var(--sans)" fontSize="12">HTTP / SSE runtime · shared sessions · event streams</text>
      </svg>
    </div>
  );
}

export default function Page() {
  return (
    <>
      <a className="skip-link" href="#main-content">Skip to content</a>

      <header className="site-header">
        <div className="wrap site-header-inner">
          <a className="brand" href="#top">
            <img src={`${basePath}/symphony-logo.svg`} width="1686" height="268" alt="Symphony" />
          </a>
          <nav className="navlinks" aria-label="Main">
            <a className="nav-anchor" href="#workflow">Workflow</a>
            <a className="nav-anchor" href="#showcase">Showcase</a>
            <a className="nav-anchor" href="#architecture">Architecture</a>
            <a className="nav-anchor" href="#benchmarks">Benchmarks</a>
            <a href={`${basePath}/docs/`}>Docs</a>
          </nav>
          <div className="nav-actions">
            <GitHubLink href={repo} />
            <ThemeToggle />
            <a className="nav-cta" href="#install">Install</a>
          </div>
        </div>
      </header>

      <main id="main-content">
        <section className="hero" id="top">
          <div className="wrap">
            <div className="hero-copy">
            <a className="release-line" href={`${basePath}/changelog/`}>
              <span className="release-ver">v0.0.18</span>
              <span className="release-sep" aria-hidden="true">·</span>
              <span>Symphony Web, MCP gateway, Monty Code Mode &amp; effort slider</span>
              <span className="release-arrow" aria-hidden="true">→</span>
            </a>
            <h1>
              An open-source<br />
              Python coding agent.
            </h1>
            <p className="hero-lede">
              Terminal, browser, or CI. Any model or subscription. You approve every action.
            </p>
            <div className="hero-actions">
              <CopyInstall />
              <a className="btn-secondary" href={`${basePath}/docs/`}>Read docs</a>
            </div>
            </div>
          </div>

          <div className="stage-wrap">
            <HeroDemo />
          </div>
        </section>

        <section className="band" id="workflow">
          <div className="wrap">
            <div className="band-head">
              <p className="band-kicker">Workflow</p>
              <h2>Controlled from prompt to green tests.</h2>
              <p className="band-sub">
                Every run follows a checkpointed, human-approved loop across TUI, Web, and CI.
              </p>
            </div>

            <ol className="timeline" aria-label="Symphony execution timeline">
              {timelineSteps.map((step) => (
                <li className="tl-step" key={step.title}>
                  <div className="tl-node"><Icon kind={step.icon} /></div>
                  <div className="tl-body">
                    <strong>{step.title}</strong>
                    <p>{step.desc}</p>
                    <span className="tl-meta">{step.meta}</span>
                  </div>
                </li>
              ))}
            </ol>
          </div>
        </section>

        <section className="band" id="showcase">
          <div className="wrap">
            <div className="band-head">
              <p className="band-kicker">Showcase</p>
              <h2>Terminal TUI and local browser cockpit.</h2>
              <p className="band-sub">
                Shared sessions, split diffs, MCP servers, Monty Code Mode, and live effort controls.
              </p>
            </div>
          </div>
          <ShotCarousel />
        </section>

        <section className="band" id="architecture">
          <div className="wrap">
            <div className="band-head">
              <p className="band-kicker">Architecture</p>
              <h2>Four decoupled Python packages.</h2>
              <p className="band-sub">
                Strict one-way dependency flow enforced in CI across providers, runtime, and surfaces.
              </p>
            </div>

            <ArchitectureDiagram />

            <div className="arch-grid">
              {packages.map((pkg) => (
                <a className="arch-col" href={pkg.href} key={pkg.name}>
                  <div className="arch-col-head">
                    <span className="arch-col-name">{pkg.name}</span>
                    <span className="arch-col-arrow" aria-hidden="true">→</span>
                  </div>
                  <p>{pkg.desc}</p>
                  <span className="arch-col-role">{pkg.role}</span>
                </a>
              ))}
            </div>

            <div className="code-panel">
              <div className="code-header">
                <div className="code-header-left">
                  <span>minimal_agent.py</span>
                  <span className="code-header-meta">Python · symphony-harness</span>
                </div>
                <CopyCodeButton text={sdkSnippet} label="Copy minimal_agent.py" />
              </div>
              <pre><code>
                <span className="syn-kw">import</span> asyncio{'\n'}
                <span className="syn-kw">from</span> core_ai <span className="syn-kw">import</span> build_default_registry, default_model_id{'\n'}
                <span className="syn-kw">from</span> core_harness <span className="syn-kw">import</span> CoreHarness, HarnessConfig, Tool{'\n\n'}
                <span className="syn-kw">def</span> <span className="syn-fn">read_text</span>(path<span className="syn-op">:</span> <span className="syn-num">str</span>) <span className="syn-op">-&gt;</span> <span className="syn-num">str</span><span className="syn-op">:</span>{'\n'}
                {'    '}<span className="syn-com">&quot;&quot;&quot;Read a UTF-8 text file.&quot;&quot;&quot;</span>{'\n'}
                {'    '}<span className="syn-kw">with</span> <span className="syn-fn">open</span>(path, encoding<span className="syn-op">=</span><span className="syn-str">&quot;utf-8&quot;</span>) <span className="syn-kw">as</span> f<span className="syn-op">:</span>{'\n'}
                {'        '}<span className="syn-kw">return</span> f.<span className="syn-fn">read</span>(){'\n\n'}
                <span className="syn-kw">async def</span> <span className="syn-fn">main</span>() <span className="syn-op">-&gt;</span> <span className="syn-num">None</span><span className="syn-op">:</span>{'\n'}
                {'    '}registry <span className="syn-op">=</span> <span className="syn-fn">build_default_registry</span>(){'\n'}
                {'    '}harness <span className="syn-op">=</span> <span className="syn-fn">CoreHarness</span>({'\n'}
                {'        '}registry<span className="syn-op">=</span>registry,{'\n'}
                {'        '}model_id<span className="syn-op">=</span><span className="syn-fn">default_model_id</span>(registry),{'\n'}
                {'        '}config<span className="syn-op">=</span><span className="syn-fn">HarnessConfig</span>(),{'\n'}
                {'        '}tools<span className="syn-op">=</span>[<span className="syn-fn">Tool</span>(read_text)],{'\n'}
                {'    '}){'\n'}
                {'    '}result <span className="syn-op">=</span> <span className="syn-kw">await</span> harness.<span className="syn-fn">run</span>(<span className="syn-str">&quot;Summarize README.md&quot;</span>){'\n'}
                {'    '}<span className="syn-fn">print</span>(result.output_text){'\n\n'}
                asyncio.<span className="syn-fn">run</span>(<span className="syn-fn">main</span>())
              </code></pre>
            </div>
          </div>
        </section>

        <section className="band" id="benchmarks">
          <div className="wrap">
            <div className="band-head">
              <p className="band-kicker">Benchmarks</p>
              <h2>Monty Code Mode vs QuickJS.</h2>
              <p className="band-sub">
                Measured in-repo with <code>bench/codemode.py</code> on Linux (Python&nbsp;3.11.18, 50 timed runs per engine).
              </p>
            </div>

            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Workload</th>
                    <th className="num">Monty p50</th>
                    <th className="num">QuickJS p50</th>
                    <th className="num">Monty p95</th>
                    <th className="num">Speedup</th>
                  </tr>
                </thead>
                <tbody>
                  <tr>
                    <td>Constant expression</td>
                    <td className="num hl">5.04 ms</td>
                    <td className="num">43.76 ms</td>
                    <td className="num">13.99 ms</td>
                    <td className="num hl">8.7×</td>
                  </tr>
                  <tr>
                    <td>Sum 10,000 squares</td>
                    <td className="num hl">7.80 ms</td>
                    <td className="num">43.12 ms</td>
                    <td className="num">20.90 ms</td>
                    <td className="num hl">5.5×</td>
                  </tr>
                  <tr>
                    <td>One 16&nbsp;KB file read</td>
                    <td className="num hl">7.12 ms</td>
                    <td className="num">45.84 ms</td>
                    <td className="num">17.49 ms</td>
                    <td className="num hl">6.4×</td>
                  </tr>
                  <tr>
                    <td>12 serial file reads</td>
                    <td className="num hl">26.35 ms</td>
                    <td className="num">58.71 ms</td>
                    <td className="num">48.39 ms</td>
                    <td className="num hl">2.2×</td>
                  </tr>
                  <tr>
                    <td>12 parallel file reads</td>
                    <td className="num hl">24.54 ms</td>
                    <td className="num">59.40 ms</td>
                    <td className="num">48.76 ms</td>
                    <td className="num hl">2.4×</td>
                  </tr>
                </tbody>
              </table>
            </div>

            <p className="bench-note">
              Peak sampled child RSS: <strong>13.04&nbsp;MiB</strong> (Monty) vs 14.64&nbsp;MiB (QuickJS).{' '}
              <a href={benchDoc}>Reproduce via bench/README.md</a>.
            </p>
          </div>
        </section>

        <section className="band" id="install">
          <div className="wrap">
            <div className="band-head">
              <p className="band-kicker">Install</p>
              <h2>One command on macOS and Linux.</h2>
              <p className="band-sub">
                Requires Python&nbsp;3.11+. No sudo required.
              </p>
            </div>

            <div className="install-cmd-wrap">
              <CopyInstall full />
            </div>

            <div className="install-strip">
              <div className="install-col">
                <div className="install-col-head">
                  <span>Package managers</span>
                  <CopyCodeButton text={cliPkgSnippet} label="Copy package manager commands" />
                </div>
                <pre><code>
                  <span className="syn-fn">pip</span> <span className="syn-kw">install</span> <span className="syn-str">symphony-code</span>{'\n'}
                  <span className="syn-fn">uv</span> <span className="syn-kw">tool install</span> <span className="syn-str">symphony-code</span>
                </code></pre>
              </div>

              <div className="install-col">
                <div className="install-col-head">
                  <span>Interactive</span>
                  <CopyCodeButton text={cliInteractiveSnippet} label="Copy interactive commands" />
                </div>
                <pre><code>
                  <span className="syn-fn">symphony</span> <span className="syn-op">--workspace</span> <span className="syn-str">.</span>{'\n'}
                  <span className="syn-fn">symphony</span> <span className="syn-kw">web</span> <span className="syn-op">--workspace</span> <span className="syn-str">.</span>
                </code></pre>
              </div>

              <div className="install-col">
                <div className="install-col-head">
                  <span>CI &amp; editors</span>
                  <CopyCodeButton text={cliCiSnippet} label="Copy CI and editor commands" />
                </div>
                <pre><code>
                  <span className="syn-fn">symphony</span> <span className="syn-kw">run</span> <span className="syn-op">--unattended</span>{'\n'}
                  <span className="syn-fn">symphony</span> <span className="syn-kw">acp</span>
                </code></pre>
              </div>
            </div>

            <div className="cap-line" aria-label="Core capabilities">
              {capabilities.map(([label, kind]) => (
                <span key={label}>
                  <Icon kind={kind} />
                  {label}
                </span>
              ))}
            </div>
          </div>
        </section>
      </main>

      <footer className="wrap site-footer">
        <span>MIT License · Symphony</span>
        <div className="site-footer-links">
          <a href={repo}>GitHub</a>
          <a href="https://pypi.org/project/symphony-code/">PyPI</a>
          <a href={`${basePath}/docs/`}>Docs</a>
          <a href={`${basePath}/changelog/`}>Changelog</a>
          <a href={security}>Security</a>
        </div>
      </footer>
    </>
  );
}
