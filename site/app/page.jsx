import HeroDemo from './hero-demo';
import { CopyInstall, GitHubLink, ThemeToggle } from './site-controls';

const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';
const repo = 'https://github.com/Sarthakischauhan/symphony';
const security = `${repo}/blob/main/SECURITY.md`;

function FeatureShot({ position, title = '~/acme-api — symphony', shot, alt, crop }) {
  return (
    <div className="stage" style={{ '--bgpos': position }}>
      <div className="window term">
        <div className="chrome">
          <div className="dots" aria-hidden="true"><i /><i /><i /></div>
          <div className="title">{title}</div>
        </div>
        <div className="screen">
          <img className="shot-light" src={`${basePath}/shots/${shot}-light.webp`} style={crop ? { '--pos': crop } : undefined} width="2560" height="1570" alt={alt} loading="lazy" />
          <img className="shot-dark" src={`${basePath}/shots/${shot}.webp`} style={crop ? { '--pos': crop } : undefined} width="2560" height="1570" alt={alt} loading="lazy" />
        </div>
      </div>
    </div>
  );
}

export default function Page() {
  return (
    <>
      <header className="wrap">
        <nav aria-label="Main">
          <a className="brand" href="#top">
            <img src={`${basePath}/symphony-logo.svg`} width="1686" height="268" alt="Symphony" />
          </a>
          <div className="navlinks">
            <GitHubLink href={repo} />
            <ThemeToggle />
          </div>
        </nav>
      </header>

      <main id="top">
        <section className="wrap hero">
          <h1>A coding agent for your terminal. <span>Any model. You approve what it runs.</span></h1>
          <p className="sub-hero">Describe a change. Symphony reads the project, edits files, and runs your tests. It asks before it runs a shell command.</p>
          <div className="row">
            <CopyInstall />
            <a className="pill ghost nav-changelog" href={`${basePath}/changelog/`}>Changelog</a>
          </div>
        </section>

        <HeroDemo />

        <section className="wrap features" id="features">
          <article className="feature">
            <div className="copy">
              <p className="kicker">Control</p>
              <h2>You approve what it runs.</h2>
              <p className="lede">Shell commands, file overwrites, broad patches, and web searches stop for a decision.</p>
              <ul>
                <li>Allow once, always allow for this session, or deny. The agent is told no and keeps going.</li>
                <li>Allow and deny patterns in config. Deny always wins, even unattended.</li>
                <li>Open the whole workspace diff at any time with <code>/diff</code>.</li>
              </ul>
              <p className="note">Approval prompts are a review step, not a sandbox. Tools run with your user permissions. <a href={security}>Read the trust model</a>.</p>
            </div>
            <FeatureShot position="20% 70%" title="/diff" shot="diff" alt="The /diff modal showing time.time() replaced with time.monotonic() in ratelimit.py" />
          </article>

          <article className="feature">
            <div className="copy">
              <p className="kicker">Models</p>
              <h2>Any model. Switch mid-session.</h2>
              <p className="lede">Bring an API key or the subscription you already pay for.</p>
              <ul>
                <li>Anthropic, OpenAI, Gemini, Grok, OpenRouter, Vercel AI Gateway and Ollama.</li>
                <li>Any OpenAI-compatible server: LM Studio, vLLM, llama.cpp.</li>
                <li>Sign in with ChatGPT, Claude, or Grok through <code>/login</code> instead of paying per token.</li>
              </ul>
            </div>
            <FeatureShot position="80% 40%" title="/model" shot="model" crop="left bottom" alt="The /model picker listing Claude models from the anthropic provider" />
          </article>

          <article className="feature">
            <div className="copy">
              <p className="kicker">Q&amp;A</p>
              <h2>It asks when the task is ambiguous.</h2>
              <p className="lede">You get a short multiple-choice question instead of a wrong guess.</p>
              <ul>
                <li>Up to four questions at once, each with described options.</li>
                <li>Pick one with the arrow keys or type your own answer.</li>
                <li>Your answer goes straight back into the run.</li>
              </ul>
            </div>
            <FeatureShot position="35% 55%" shot="ask" crop="left bottom" alt="Symphony asking how deep a /healthz check should go, with three described options" />
          </article>

          <article className="feature">
            <div className="copy">
              <p className="kicker">Subagents</p>
              <h2>Hand bounded work to child agents.</h2>
              <p className="lede">The agent can split a task, run the parts in the background, and merge what they report.</p>
              <ul>
                <li>Each child gets its own context and can use a different model.</li>
                <li><kbd>Ctrl</kbd>+<kbd>G</kbd> lists children. Open one to watch it, message it, or stop it.</li>
                <li><kbd>Ctrl</kbd>+<kbd>B</kbd> shows live agents with their CPU, memory and disk use.</li>
              </ul>
            </div>
            <FeatureShot position="65% 65%" title="Auth audit · openai:gpt-5.5" shot="subagent-child" alt="A child agent's transcript: Auth audit on openai:gpt-5.5, completed, with a reply box" />
          </article>

          <article className="feature">
            <div className="copy">
              <p className="kicker">Commands</p>
              <h2>Everything is one slash away.</h2>
              <p className="lede">Type <code>/</code> to browse commands and <code>@</code> to mention a file.</p>
              <ul>
                <li><code>/effort</code>, <code>/personality</code>, <code>/theme</code>, <code>/compact</code> and <code>/context</code> tune the session.</li>
                <li><code>/learning</code> shows the corrections and preferences it has kept. Edit them, or turn learning off.</li>
                <li><code>/skills</code> and <code>/plugins</code> install from a path, a git URL, or a marketplace.</li>
              </ul>
            </div>
            <FeatureShot position="10% 45%" shot="slash" crop="left bottom" alt="The slash command menu listing /model, /personality, /theme, /voice, /effort and more" />
          </article>
        </section>

        <section className="wrap install" id="install">
          <h2>Try it in your terminal.</h2>
          <p className="lede">One command. It installs <a href="https://docs.astral.sh/uv/">uv</a> if you don&apos;t have it, then installs <code>symphony-code</code> from PyPI. No sudo needed. Run it again to upgrade.</p>
          <CopyInstall full />
          <p className="sub">Then <code>symphony --workspace path/to/project</code>. Prefer pip? <code>pip install symphony-code</code>. Needs macOS or Linux and Python 3.11+.</p>
        </section>

        <section className="wrap grid-section">
          <h2>Everything you need to ship.</h2>
          <p className="lede">Planning, editing, testing, and reviewing in one tool, all in your terminal.</p>
          <div className="grid">
            <div><b>Any model</b><span>Seven providers plus any OpenAI-compatible server</span></div>
            <div><b>Subscriptions</b><span>Sign in with ChatGPT, Claude or Grok</span></div>
            <div><b>Approvals</b><span>Review shell commands, overwrites and searches</span></div>
            <div><b>Workspace diff</b><span>Every change in one modal with <code>/diff</code></span></div>
            <div><b>Subagents</b><span>Background children, each with its own model</span></div>
            <div><b>Agent dashboard</b><span>Live CPU, memory and disk per agent</span></div>
            <div><b>Sessions</b><span>Every conversation saved; <code>--resume</code> any time</span></div>
            <div><b>Checkpoints</b><span>Interrupted runs continue where they stopped</span></div>
            <div><b>Learning</b><span>Keeps corrections as memory you can edit</span></div>
            <div><b>Agent profiles</b><span>Model, instructions and tools in one YAML file</span></div>
            <div><b>Skills</b><span>Auto-invoked <code>SKILL.md</code> workflows</span></div>
            <div><b>Plugins</b><span>Install from a path, git URL or marketplace</span></div>
            <div><b>AGENTS.md</b><span>Project conventions picked up on launch</span></div>
            <div><b>Context control</b><span><code>/compact</code> and <code>/context</code> keep long runs lean</span></div>
            <div><b>Web search</b><span>Look up current docs without leaving the run</span></div>
            <div><b>Voice</b><span>Talk through a task with <kbd>Ctrl</kbd>+<kbd>A</kbd></span></div>
            <div><b>Headless</b><span><code>symphony run --unattended</code> for scripts and CI</span></div>
            <div><b>Browser UI</b><span><code>symphony web</code> serves a local web client</span></div>
            <div><b>ACP</b><span><code>symphony acp</code> for Agent Client Protocol editors</span></div>
            <div><b>Themes</b><span>Preview and switch with <code>/theme</code></span></div>
            <div><b>Python harness</b><span>Build your own agent on <code>symphony-harness</code></span></div>
          </div>
        </section>

        <section className="wrap closer">
          <h2>Bring Symphony to your terminal.</h2>
          <div className="row">
            <CopyInstall />
            <a className="pill ghost" href={repo}>Star on GitHub</a>
          </div>
        </section>
      </main>

      <footer className="wrap">
        <span>Symphony is MIT licensed.</span>
        <span><a href={repo}>GitHub</a> · <a href="https://pypi.org/project/symphony-code/">PyPI</a> · <a href={security}>Security</a></span>
      </footer>
    </>
  );
}
