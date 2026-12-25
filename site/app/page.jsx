import HeroDemo from './hero-demo';
import ShotCarousel from './shot-carousel';
import { CopyInstall, GitHubLink, ThemeToggle } from './site-controls';

const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';
const repo = 'https://github.com/Sarthakischauhan/symphony';
const security = `${repo}/blob/main/SECURITY.md`;
const benchDoc = `${repo}/blob/main/bench/README.md`;

const navItems = [
  ['01', 'Demo', '#demo'],
  ['02', 'Showcase', '#showcase'],
  ['03', 'Architecture', '#architecture'],
  ['04', 'Benchmarks', '#benchmarks'],
  ['05', 'Install', '#install'],
];

const badges = [
  ['7+ Providers', 'layers'],
  ['ChatGPT · Claude · Grok', 'key'],
  ['MCP Gateway', 'plug'],
  ['Monty Code Mode', 'cpu'],
  ['Headless Chromium', 'globe'],
  ['Background Subagents', 'git'],
  ['Checkpointed Runs', 'shield'],
  ['ACP & Headless CI', 'term'],
];

function CapIcon({ kind }) {
  switch (kind) {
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

export default function Page() {
  return (
    <>
      <a className="skip-link" href="#main-content">Skip to content</a>

      <div className="shell">
        <aside className="rail" aria-label="Section index">
          <div>
            <a className="rail-brand" href="#top">
              <img src={`${basePath}/symphony-logo.svg`} width="1686" height="268" alt="Symphony" />
            </a>
            <nav className="rail-nav" aria-label="On this page">
              {navItems.map(([idx, label, href]) => (
                <a key={href} href={href}>
                  <span className="idx">{idx}</span>
                  <span>{label}</span>
                </a>
              ))}
            </nav>
          </div>
          <div className="rail-foot">
            <div className="rail-links">
              <a href={`${basePath}/docs/`}>Docs</a>
              <a href={`${basePath}/changelog/`}>Changelog</a>
              <a href={security}>Security</a>
            </div>
            <div className="rail-actions">
              <GitHubLink href={repo} />
              <ThemeToggle />
            </div>
          </div>
        </aside>

        <div className="content" id="top">
          <header className="mobile-bar">
            <a className="rail-brand" href="#top">
              <img src={`${basePath}/symphony-logo.svg`} width="1686" height="268" alt="Symphony" />
            </a>
            <div className="mobile-actions">
              <a className="nav-text" href={`${basePath}/docs/`}>Docs</a>
              <a className="nav-text" href={`${basePath}/changelog/`}>Changelog</a>
              <GitHubLink href={repo} />
              <ThemeToggle />
            </div>
          </header>

          <div className="topbar">
            <a className="release-banner" href={`${basePath}/changelog/`}>
              <span className="release-tag">v0.0.18</span>
              <span>Symphony Web, MCP servers, Monty Code Mode &amp; effort slider</span>
            </a>
            <div className="topbar-actions">
              <a className="pill ghost" href={`${basePath}/docs/`}>Docs</a>
              <GitHubLink href={repo} />
              <ThemeToggle />
            </div>
          </div>

          <main id="main-content">
            <section className="hero" id="demo">
              <h1>An open-source Python coding agent.</h1>
              <p className="hero-lede">
                Terminal, browser, or CI. Any model or subscription. You approve every action.
              </p>
              <div className="hero-actions">
                <CopyInstall />
                <a className="pill" href="#install">Install</a>
                <a className="pill ghost" href={`${basePath}/docs/`}>Docs</a>
              </div>
              <HeroDemo />
            </section>

            <section className="band" id="showcase">
              <p className="band-kicker">
                <CapIcon kind="globe" />
                <span>Real v0.0.18 Screenshots</span>
              </p>
              <h2>Terminal TUI and local browser cockpit.</h2>
              <p className="band-sub">
                Shared sessions, split diffs, MCP servers, Monty Code Mode, and live effort controls.
              </p>
              <ShotCarousel />
            </section>

            <section className="band" id="architecture">
              <p className="band-kicker">
                <CapIcon kind="layers" />
                <span>Architecture &amp; SDK</span>
              </p>
              <h2>Four decoupled Python packages.</h2>
              <p className="band-sub">
                Strict one-way dependency flow enforced in CI: <code>core_ai</code> → <code>core_harness</code> → products.
              </p>

              <div className="arch-flow">
                <a className="arch-node" href={`${basePath}/docs/core-ai/`}>
                  <div className="arch-node-top"><CapIcon kind="key" /><span className="arch-step">01</span></div>
                  <strong>core_ai</strong>
                  <span>Streaming providers, pooling, cache accounting, OAuth.</span>
                </a>
                <a className="arch-node" href={`${basePath}/docs/core-harness/`}>
                  <div className="arch-node-top"><CapIcon kind="cpu" /><span className="arch-step">02</span></div>
                  <strong>core_harness</strong>
                  <span>Tool runner, subagents, compaction, hooks, events.</span>
                </a>
                <a className="arch-node" href={`${basePath}/docs/user-guide/`}>
                  <div className="arch-node-top"><CapIcon kind="term" /><span className="arch-step">03</span></div>
                  <strong>coding_agent</strong>
                  <span>TUI, Symphony Web, MCP client, Monty, ACP.</span>
                </a>
                <a className="arch-node" href={`${basePath}/docs/core-server/`}>
                  <div className="arch-node-top"><CapIcon kind="globe" /><span className="arch-step">04</span></div>
                  <strong>core_server</strong>
                  <span>Harness runs and typed event streams over HTTP/SSE.</span>
                </a>
              </div>

              <div className="code-panel">
                <div className="code-header">
                  <span>minimal_agent.py</span>
                  <span>Python · symphony-harness</span>
                </div>
                <pre><code>
                  <span className="tok-kw">import</span> asyncio{'\n'}
                  <span className="tok-kw">from</span> core_ai <span className="tok-kw">import</span> build_default_registry, default_model_id{'\n'}
                  <span className="tok-kw">from</span> core_harness <span className="tok-kw">import</span> CoreHarness, HarnessConfig, Tool{'\n\n'}
                  <span className="tok-kw">def</span> <span className="tok-fn">read_text</span>(path: <span className="tok-val">str</span>) -&gt; <span className="tok-val">str</span>:{'\n'}
                  {'    '}<span className="tok-str">&quot;&quot;&quot;Read a UTF-8 text file.&quot;&quot;&quot;</span>{'\n'}
                  {'    '}<span className="tok-kw">with</span> <span className="tok-fn">open</span>(path, encoding=<span className="tok-str">&quot;utf-8&quot;</span>) <span className="tok-kw">as</span> f:{'\n'}
                  {'        '}<span className="tok-kw">return</span> f.<span className="tok-fn">read</span>(){'\n\n'}
                  <span className="tok-kw">async def</span> <span className="tok-fn">main</span>() -&gt; <span className="tok-val">None</span>:{'\n'}
                  {'    '}registry = <span className="tok-fn">build_default_registry</span>(){'\n'}
                  {'    '}harness = <span className="tok-fn">CoreHarness</span>({'\n'}
                  {'        '}registry=registry,{'\n'}
                  {'        '}model_id=<span className="tok-fn">default_model_id</span>(registry),{'\n'}
                  {'        '}config=<span className="tok-fn">HarnessConfig</span>(),{'\n'}
                  {'        '}tools=[<span className="tok-fn">Tool</span>(read_text)],{'\n'}
                  {'    '}){'\n'}
                  {'    '}result = <span className="tok-kw">await</span> harness.<span className="tok-fn">run</span>(<span className="tok-str">&quot;Summarize README.md&quot;</span>){'\n'}
                  {'    '}<span className="tok-fn">print</span>(result.output_text){'\n\n'}
                  asyncio.<span className="tok-fn">run</span>(<span className="tok-fn">main</span>())
                </code></pre>
              </div>
            </section>

            <section className="band" id="benchmarks">
              <p className="band-kicker">
                <CapIcon kind="cpu" />
                <span>Verified Benchmarks</span>
              </p>
              <h2>Monty Code Mode vs QuickJS.</h2>
              <p className="band-sub">
                <code>bench/codemode.py</code> · Linux · Python&nbsp;3.11.18 · 50 timed runs per engine.
              </p>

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
                Peak sampled child RSS: <strong>13.04&nbsp;MiB</strong> (Monty) vs 14.64&nbsp;MiB (QuickJS). <a href={benchDoc}>Reproduce via bench/README.md</a>.
              </p>
            </section>

            <section className="band" id="install">
              <p className="band-kicker">
                <CapIcon kind="term" />
                <span>Install &amp; Run</span>
              </p>
              <h2>One command on macOS and Linux.</h2>
              <p className="band-sub">
                Python&nbsp;3.11+. No sudo required.
              </p>

              <div style={{ marginTop: 18 }}>
                <CopyInstall full />
              </div>

              <div className="install-grid">
                <div className="install-box">
                  <div className="install-box-head"><CapIcon kind="layers" /><span>Package Managers</span></div>
                  <pre><code>
                    <span className="tok-fn">pip</span> <span className="tok-kw">install</span> <span className="tok-str">symphony-code</span>{'\n'}
                    <span className="tok-fn">uv</span> <span className="tok-kw">tool install</span> <span className="tok-str">symphony-code</span>
                  </code></pre>
                </div>
                <div className="install-box">
                  <div className="install-box-head"><CapIcon kind="term" /><span>Interactive</span></div>
                  <pre><code>
                    <span className="tok-fn">symphony</span> <span className="tok-val">--workspace</span> <span className="tok-str">.</span>{'\n'}
                    <span className="tok-fn">symphony</span> <span className="tok-kw">web</span> <span className="tok-val">--workspace</span> <span className="tok-str">.</span>
                  </code></pre>
                </div>
                <div className="install-box">
                  <div className="install-box-head"><CapIcon kind="shield" /><span>CI &amp; Editors</span></div>
                  <pre><code>
                    <span className="tok-fn">symphony</span> <span className="tok-kw">run</span> <span className="tok-val">--unattended</span>{'\n'}
                    <span className="tok-fn">symphony</span> <span className="tok-kw">acp</span>
                  </code></pre>
                </div>
              </div>

              <div className="badge-strip" aria-label="Core capabilities">
                {badges.map(([label, kind]) => (
                  <div className="cap-badge" key={label}>
                    <CapIcon kind={kind} />
                    <span>{label}</span>
                  </div>
                ))}
              </div>
            </section>
          </main>

          <footer className="site-footer">
            <span>MIT License · Symphony</span>
            <span>
              <a href={repo}>GitHub</a> ·{' '}
              <a href="https://pypi.org/project/symphony-code/">PyPI</a> ·{' '}
              <a href={`${basePath}/docs/`}>Docs</a> ·{' '}
              <a href={`${basePath}/changelog/`}>Changelog</a> ·{' '}
              <a href={security}>Security</a>
            </span>
          </footer>
        </div>
      </div>
    </>
  );
}
