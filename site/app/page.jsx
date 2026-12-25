import HeroDemo from './hero-demo';
import { CopyInstall, GitHubLink, ThemeToggle } from './site-controls';

const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';
const repo = 'https://github.com/Sarthakischauhan/symphony';
const security = `${repo}/blob/main/SECURITY.md`;
const benchDoc = `${repo}/blob/main/bench/README.md`;

function ShotFrame({ title, meta, shot, alt, width = 2560, height = 1570 }) {
  return (
    <div className="frame">
      <div className="frame-bar">
        <span className="frame-title">{title}</span>
        {meta ? <span className="frame-meta">{meta}</span> : null}
      </div>
      <div className="frame-screen">
        <img
          className="shot-light"
          src={`${basePath}/shots/${shot}-light.webp`}
          width={width}
          height={height}
          alt={alt}
          loading="lazy"
        />
        <img
          className="shot-dark"
          src={`${basePath}/shots/${shot}.webp`}
          width={width}
          height={height}
          alt={alt}
          loading="lazy"
        />
      </div>
    </div>
  );
}

const navItems = [
  ['[1]', 'Surfaces', '#surfaces'],
  ['[2]', 'Terminal', '#terminal'],
  ['[3]', 'Web UI', '#web-ui'],
  ['[4]', 'Runtime', '#runtime'],
  ['[5]', 'Architecture', '#architecture'],
  ['[6]', 'Benchmarks', '#benchmarks'],
  ['[7]', 'Install', '#install'],
];

const sdkExample = `import asyncio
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
        system_prompt="Answer concisely. Use tools when useful.",
        config=HarnessConfig(),
        tools=[Tool(read_text)],
    )
    result = await harness.run("Summarize README.md")
    print(result.output_text)

asyncio.run(main())`;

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
              <span className="release-text">Reasoning effort slider, Monty Code Mode, MCP servers, and Symphony Web</span>
            </a>
            <div className="topbar-actions">
              <a className="pill ghost" href={`${basePath}/docs/`}>Docs</a>
              <GitHubLink href={repo} />
              <ThemeToggle />
            </div>
          </div>

          <main id="main-content">
            <section className="hero">
              <h1>The open-source Python coding agent</h1>
              <p className="hero-lede">
                Run in your terminal, local browser cockpit, or CI. Bring any API key, ChatGPT, Claude, or Grok subscription, or local model. You approve every shell command, file overwrite, and MCP tool call.
              </p>
              <div className="hero-actions">
                <CopyInstall />
                <a className="pill" href="#install">Get started</a>
                <a className="pill ghost" href={`${basePath}/docs/`}>Read docs</a>
              </div>
            </section>

            <section className="surfaces" id="surfaces" aria-label="Product surfaces">
              <div className="surface-grid">
                <article className="surface-card">
                  <div className="surface-media">
                    <img className="shot-dark" src={`${basePath}/shots/effort.webp`} width="3200" height="1962" alt="Symphony terminal UI with reasoning effort slider" />
                    <img className="shot-light" src={`${basePath}/shots/effort-light.webp`} width="3200" height="1962" alt="Symphony terminal UI in light mode with reasoning effort slider" />
                  </div>
                  <div className="surface-body">
                    <h2>Terminal TUI</h2>
                    <p>Native terminal workflow with <code>/diff</code>, <code>Ctrl+T</code> effort slider, <code>#</code> thread links, and background subagents.</p>
                    <a className="pill" href="#terminal">Inspect TUI</a>
                  </div>
                </article>

                <article className="surface-card">
                  <div className="surface-media">
                    <img className="shot-dark" src={`${basePath}/shots/web-cockpit.webp`} width="2560" height="1570" alt="Symphony Web local browser cockpit" />
                    <img className="shot-light" src={`${basePath}/shots/web-cockpit-light.webp`} width="2560" height="1570" alt="Symphony Web local browser cockpit in light mode" />
                  </div>
                  <div className="surface-body">
                    <h2>Symphony Web</h2>
                    <p>Local FastAPI + React workspace cockpit sharing the exact same sessions, approvals, and split diff review.</p>
                    <a className="pill" href="#web-ui">Inspect Web UI</a>
                  </div>
                </article>

                <article className="surface-card">
                  <div className="surface-media">
                    <img className="shot-dark" src={`${basePath}/shots/mcp.webp`} width="3200" height="1962" alt="Symphony MCP server status panel" />
                    <img className="shot-light" src={`${basePath}/shots/mcp-light.webp`} width="3200" height="1962" alt="Symphony MCP server status panel in light mode" />
                  </div>
                  <div className="surface-body">
                    <h2>MCP &amp; Code Mode</h2>
                    <p>Connect stdio, HTTP, or SSE MCP servers and batch workspace calls inside a 64&nbsp;MiB Monty Python worker.</p>
                    <a className="pill" href="#runtime">Inspect Runtime</a>
                  </div>
                </article>

                <article className="surface-card">
                  <div className="surface-media">
                    <pre className="surface-code" aria-label="CoreHarness Python snippet">
                      <code>
                        <span className="kw">from</span> core_harness <span className="kw">import</span> CoreHarness{'\n'}
                        <span className="kw">from</span> core_ai <span className="kw">import</span> build_default_registry{'\n\n'}
                        harness = <span className="fn">CoreHarness</span>({'\n'}
                        {'  '}registry=<span className="fn">build_default_registry</span>(),{'\n'}
                        {'  '}tools=[<span className="fn">Tool</span>(read_text)],{'\n'}
                        ){'\n'}
                        <span className="kw">await</span> harness.<span className="fn">run</span>(<span className="str">&quot;Summarize README&quot;</span>)
                      </code>
                    </pre>
                  </div>
                  <div className="surface-body">
                    <h2>Python Runtime</h2>
                    <p>Build custom agents on <code>symphony-core</code> and <code>symphony-harness</code> with typed streaming events.</p>
                    <a className="pill ghost" href="#architecture">View SDK</a>
                  </div>
                </article>
              </div>
            </section>

            <section className="band" id="terminal">
              <div className="band-head">
                <div>
                  <p className="band-kicker">[2] Terminal TUI</p>
                  <h2>Real terminal control, zero guesswork.</h2>
                </div>
                <p className="band-desc">
                  Every shell command, file overwrite, web search, and MCP tool call pauses for approval. Inspect workspace diffs inline, steer reasoning effort mid-run, and link prior threads without leaving your shell.
                </p>
              </div>

              <HeroDemo />

              <div className="shot-grid">
                <div className="shot-card">
                  <ShotFrame
                    title="Ctrl+T · /effort"
                    meta="mid-run slider"
                    shot="effort"
                    width={3200}
                    height={1962}
                    alt="Symphony TUI reasoning effort slider showing low, medium, high, and max levels for claude-opus-4-6"
                  />
                  <div className="shot-caption">
                    <h3>Reasoning effort slider</h3>
                    <p>Press <kbd>Ctrl</kbd>+<kbd>T</kbd>, run <code>/effort</code>, or click the top-bar level beside the model name. Persists per session across Anthropic, OpenAI, Gemini, and Grok.</p>
                  </div>
                </div>

                <div className="shot-card">
                  <ShotFrame
                    title="/diff"
                    meta="workspace diff modal"
                    shot="diff"
                    alt="Symphony /diff modal showing time.time() replaced with time.monotonic() in ratelimit.py"
                  />
                  <div className="shot-caption">
                    <h3>Explicit approvals &amp; /diff</h3>
                    <p>Allow once, allow for the session, or deny. Deny rules in config always win, even in <code>--unattended</code> runs. <a href={security}>Read SECURITY.md</a>.</p>
                  </div>
                </div>

                <div className="shot-card">
                  <ShotFrame
                    title="# thread picker"
                    meta="read_thread tool"
                    shot="threads-skills"
                    width={3200}
                    height={1962}
                    alt="Symphony TUI composer showing # thread picker listing recent workspace sessions"
                  />
                  <div className="shot-caption">
                    <h3>Thread links &amp; composer skills</h3>
                    <p>Type <code>#</code> to link another session for the agent to read via <code>read_thread</code>, or invoke loaded workflows directly with <code>/&lt;skill&gt;</code> and <code>/&lt;plugin&gt;:&lt;skill&gt;</code>.</p>
                  </div>
                </div>

                <div className="shot-card">
                  <ShotFrame
                    title="/model"
                    meta="7 providers + subscriptions"
                    shot="model"
                    alt="Symphony /model picker listing Anthropic Claude models"
                  />
                  <div className="shot-caption">
                    <h3>Any model or subscription</h3>
                    <p>Switch mid-session across Anthropic, OpenAI, Gemini, Grok, OpenRouter, Vercel AI Gateway, Ollama, or any OpenAI-compatible server. Use <code>/login</code> for ChatGPT, Claude, or Grok plans.</p>
                  </div>
                </div>

                <div className="shot-card">
                  <ShotFrame
                    title="Ctrl+G · subagent transcript"
                    meta="background children"
                    shot="subagent-child"
                    alt="Child subagent transcript running Auth audit on openai:gpt-5.5 with reply box"
                  />
                  <div className="shot-caption">
                    <h3>Bounded subagents</h3>
                    <p>Delegate parallel subtasks to child agents with isolated context and separate models. Inspect or steer with <kbd>Ctrl</kbd>+<kbd>G</kbd>; monitor live CPU, RAM, and disk with <kbd>Ctrl</kbd>+<kbd>B</kbd>.</p>
                  </div>
                </div>

                <div className="shot-card">
                  <ShotFrame
                    title="ask_user"
                    meta="structured clarification"
                    shot="ask"
                    alt="Symphony structured question prompt asking how deep a /healthz endpoint check should go"
                  />
                  <div className="shot-caption">
                    <h3>Structured Q&amp;A</h3>
                    <p>When requirements are ambiguous, Symphony asks up to four multiple-choice questions with descriptions instead of guessing, then injects your choice directly into the run.</p>
                  </div>
                </div>
              </div>
            </section>

            <section className="band" id="web-ui">
              <div className="band-head">
                <div>
                  <p className="band-kicker">[3] Symphony Web</p>
                  <h2>Local browser cockpit on the same sessions.</h2>
                </div>
                <p className="band-desc">
                  Run <code>symphony web --workspace .</code> to launch a local FastAPI + React interface on <code>127.0.0.1</code> with file browsing, split/unified diff review, context breakdown, and pluggable themes.
                </p>
              </div>

              <div className="stack">
                <ShotFrame
                  title="symphony web · workspace cockpit"
                  meta="127.0.0.1 · Files & Changes"
                  shot="web-cockpit"
                  alt="Symphony Web local browser cockpit showing workspace file tree, composer, and +2 -2 changes badge"
                />
                <ShotFrame
                  title="symphony web · split diff review"
                  meta="src/acme/ratelimit.py (+2 -2)"
                  shot="web-diff-context"
                  alt="Symphony Web split diff modal comparing time.time() and time.monotonic() in src/acme/ratelimit.py"
                />
              </div>

              <dl className="spec-row">
                <div className="spec-item">
                  <dt>Shared JsonlPersistence</dt>
                  <dd>Open historical TUI sessions in the browser or resume them seamlessly. Exclusive <code>claim_session</code> leases prevent concurrent writers from colliding.</dd>
                </div>
                <div className="spec-item">
                  <dt>Split &amp; Unified Diff Review</dt>
                  <dd>Inspect workspace changes, copy patches, view generated artifacts, and check exact token/context usage without leaving the session.</dd>
                </div>
                <div className="spec-item">
                  <dt>Pluggable Token Themes</dt>
                  <dd>Ships built-in dark, light, and warm editorial themes driven by CSS <code>--sym-*</code> tokens. Same approval policy and deny rules as the TUI.</dd>
                </div>
              </dl>
            </section>

            <section className="band" id="runtime">
              <div className="band-head">
                <div>
                  <p className="band-kicker">[4] Runtime Capabilities</p>
                  <h2>MCP servers, Monty Code Mode, and headless verification.</h2>
                </div>
                <p className="band-desc">
                  Connect external tools through one audited gateway, collapse multi-step file reads into a single Python script, and verify local web apps in headless Chromium.
                </p>
              </div>

              <div className="stack">
                <ShotFrame
                  title="/mcp · 2/2 connected"
                  meta="stdio · streamable HTTP · SSE · OAuth"
                  shot="mcp"
                  width={3200}
                  height={1962}
                  alt="Symphony /mcp modal showing connected github and postgres-staging stdio MCP servers and their discovered tools"
                />
                <ShotFrame
                  title="codemode · Monty Python worker"
                  meta="64 MiB heap · 60 s · 64 calls"
                  shot="codemode"
                  width={3200}
                  height={1962}
                  alt="Symphony TUI transcript executing a Monty Python Code Mode pass across src/ in one tool call"
                />
              </div>

              <dl className="spec-row">
                <div className="spec-item">
                  <dt>Unified MCP Gateway</dt>
                  <dd>Configure <code>mcp.servers</code> in <code>config.json</code> (compatible with <code>.mcp.json</code>), manage with <code>symphony mcp add|login|list</code>, and approve calls as <code>mcp:&lt;server&gt;/&lt;tool&gt;</code>.</dd>
                </div>
                <div className="spec-item">
                  <dt>Python Code Mode (Monty)</dt>
                  <dd>On by default. Models send one Python script with top-level <code>await</code> against workspace and MCP tools. Every nested call routes through the standard approval and event pipeline.</dd>
                </div>
                <div className="spec-item">
                  <dt>Build &amp; Verify + Workflows</dt>
                  <dd>Bundled <code>build-verify</code> launches headless Chromium to exercise UI flows and capture screenshots. Named Python workflows checkpoint steps and resume cleanly after interruption.</dd>
                </div>
              </dl>
            </section>

            <section className="band" id="architecture">
              <div className="band-head">
                <div>
                  <p className="band-kicker">[5] Architecture &amp; SDK</p>
                  <h2>Four decoupled Python packages.</h2>
                </div>
                <p className="band-desc">
                  Dependency direction is strictly enforced in CI (<code>core_ai → core_harness → products</code>). Files, shells, TUIs, and HTTP stay out of the harness so you can build non-coding agents on the exact same loop.
                </p>
              </div>

              <div className="table-wrap">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>Package</th>
                      <th>Import</th>
                      <th>Responsibility</th>
                      <th>Guide</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr>
                      <td className="mono hl">symphony-core</td>
                      <td><code>core_ai</code></td>
                      <td>Model-neutral streaming adapters, connection pooling, prompt-cache accounting, OAuth.</td>
                      <td><a href={`${basePath}/docs/core-ai/`}>core-ai</a></td>
                    </tr>
                    <tr>
                      <td className="mono hl">symphony-harness</td>
                      <td><code>core_harness</code></td>
                      <td>Product-agnostic agent loop: tool runner, subagents, compaction, checkpoints, hooks, typed events.</td>
                      <td><a href={`${basePath}/docs/core-harness/`}>core-harness</a></td>
                    </tr>
                    <tr>
                      <td className="mono hl">symphony-code</td>
                      <td><code>coding_agent</code></td>
                      <td>Workspace tools, MCP client, Monty Code Mode, TUI, Symphony Web, ACP, and CLI.</td>
                      <td><a href={`${basePath}/docs/user-guide/`}>user-guide</a></td>
                    </tr>
                    <tr>
                      <td className="mono hl">core-server</td>
                      <td><code>core_server</code></td>
                      <td>Harness runs and typed event streams over HTTP/SSE.</td>
                      <td><a href={`${basePath}/docs/core-server/`}>core-server</a></td>
                    </tr>
                  </tbody>
                </table>
              </div>

              <div className="code-panel">
                <div className="frame-bar">
                  <span className="frame-title">minimal_agent.py</span>
                  <span className="frame-meta">symphony-core + symphony-harness</span>
                </div>
                <pre><code>{sdkExample}</code></pre>
              </div>
            </section>

            <section className="band" id="benchmarks">
              <div className="band-head">
                <div>
                  <p className="band-kicker">[6] Verified Benchmarks</p>
                  <h2>Measured in-repo, reproducible locally.</h2>
                </div>
                <p className="band-desc">
                  Code Mode switched from QuickJS to Monty in <code>v0.0.17</code>. Timings below are from <code>bench/codemode.py</code> on Linux (Python&nbsp;3.11.18, Monty&nbsp;1.7.0 vs <code>quickjs-ng 0.18.0.2</code>, 50 timed runs per engine, fresh worker each run).
                </p>
              </div>

              <div className="table-wrap">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>Code Mode Workload</th>
                      <th className="num">Monty p50</th>
                      <th className="num">QuickJS p50</th>
                      <th className="num">Monty p95</th>
                      <th className="num">Speedup (p50)</th>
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
                Peak sampled child RSS on 12 parallel reads: <strong>13.04&nbsp;MiB</strong> (Monty) vs 14.64&nbsp;MiB (QuickJS). Reproduce Code Mode, <code>core_ai</code> streaming, or Harbor SWE-bench trials via <a href={benchDoc}>bench/README.md</a>.
              </p>
            </section>

            <section className="band" id="install">
              <div className="band-head">
                <div>
                  <p className="band-kicker">[7] Install &amp; Run</p>
                  <h2>One command. macOS and Linux.</h2>
                </div>
                <p className="band-desc">
                  Installs <code>uv</code> if needed and installs <code>symphony-code</code> from PyPI with no sudo required. Requires Python&nbsp;3.11+.
                </p>
              </div>

              <CopyInstall full />

              <div className="install-grid">
                <div className="install-box">
                  <h3>Package managers</h3>
                  <pre><code>{`pip install symphony-code
uv tool install symphony-code`}</code></pre>
                  <p>Run the installer script again any time to upgrade to the latest release.</p>
                </div>
                <div className="install-box">
                  <h3>Interactive</h3>
                  <pre><code>{`symphony --workspace .
symphony web --workspace .`}</code></pre>
                  <p>First launch guides provider setup or reads <code>ANTHROPIC_API_KEY</code> / <code>OPENAI_API_KEY</code>.</p>
                </div>
                <div className="install-box">
                  <h3>CI &amp; Editors</h3>
                  <pre><code>{`symphony run --unattended
symphony acp`}</code></pre>
                  <p>Headless runs for scripts and Agent Client Protocol support for external editors.</p>
                </div>
              </div>

              <div className="cap-grid" aria-label="Full capability index">
                <div className="cap-item"><b>7+ Providers</b><span>Anthropic, OpenAI, Gemini, Grok, OpenRouter, Vercel, Ollama, vLLM.</span></div>
                <div className="cap-item"><b>Subscriptions</b><span>Sign in via <code>/login</code> with ChatGPT, Claude, or Grok plans.</span></div>
                <div className="cap-item"><b>Usage Dashboard</b><span>Inspect ChatGPT and Grok subscription quotas directly in TUI.</span></div>
                <div className="cap-item"><b>Reasoning Effort</b><span><code>Ctrl+T</code> slider + top-bar indicator, saved per session.</span></div>
                <div className="cap-item"><b>MCP Servers</b><span>stdio, streamable HTTP, SSE, OAuth, and <code>/mcp</code> panel.</span></div>
                <div className="cap-item"><b>Monty Code Mode</b><span>Isolated 64&nbsp;MiB Python worker with top-level <code>await</code>.</span></div>
                <div className="cap-item"><b>Build &amp; Verify</b><span>Headless Chromium app verification and runtime diagnostics.</span></div>
                <div className="cap-item"><b>Symphony Web</b><span>Local workspace cockpit with split/unified diff review.</span></div>
                <div className="cap-item"><b>Subagents</b><span>Background child agents with isolated context and models.</span></div>
                <div className="cap-item"><b>Session Inbox</b><span>Completion wakeups for background bash jobs and subagents.</span></div>
                <div className="cap-item"><b>Thread Links</b><span>Reference prior sessions with <code>#</code> and <code>read_thread</code>.</span></div>
                <div className="cap-item"><b>Skill Triggers</b><span>Invoke <code>SKILL.md</code> workflows via <code>/&lt;skill&gt;</code> in composer.</span></div>
                <div className="cap-item"><b>Checkpoints</b><span>Resume interrupted runs and named Python workflows cleanly.</span></div>
                <div className="cap-item"><b>Learning Memory</b><span>Editable corrections and preferences via <code>/learning</code>.</span></div>
                <div className="cap-item"><b>Agent Profiles</b><span>YAML model, instructions, and tool allowlists via <code>--profile</code>.</span></div>
                <div className="cap-item"><b>Context Control</b><span><code>/compact</code>, <code>/context</code>, and turn recaps outside history.</span></div>
              </div>
            </section>
          </main>

          <footer className="site-footer">
            <span>Symphony is MIT licensed.</span>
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
