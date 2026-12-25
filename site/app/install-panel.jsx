'use client';

import { useEffect, useRef, useState } from 'react';
import { CopyButton, CopyInstall } from './site-controls';
import { onTabListKey, useTabIndicator } from './shot-carousel';

const installCommand = 'curl -fsSL https://raw.githubusercontent.com/Sarthakischauhan/symphony/main/install.sh | sh';

const sdkText = `import asyncio

from core_ai import build_default_registry, default_model_id
from coding_agent import CodingAgent


async def main() -> None:
    registry = build_default_registry()
    agent = CodingAgent(
        registry=registry,
        model_id=default_model_id(registry),
        workspace=".",
    )
    result = await agent.run("Fix the failing test")
    print(result.output_text)


asyncio.run(main())`;

const cliText = `symphony --workspace .
symphony web --workspace .`;

const tabs = [
  { id: 'sdk', label: 'Python SDK', text: sdkText, file: 'agent.py' },
  { id: 'cli', label: 'Terminal', text: cliText, file: 'shell' },
];

export default function InstallPanel() {
  const [active, setActive] = useState(0);
  const [entering, setEntering] = useState(false);
  const listRef = useRef(null);
  const indicator = useTabIndicator(listRef, active);
  const current = tabs[active];

  useEffect(() => {
    setEntering(true);
    let inner = 0;
    const outer = requestAnimationFrame(() => {
      inner = requestAnimationFrame(() => setEntering(false));
    });
    return () => {
      cancelAnimationFrame(outer);
      cancelAnimationFrame(inner);
    };
  }, [active]);

  return (
    <div className="install-block">
      <div className="install-cmd-wrap">
        <CopyInstall command={installCommand} label="Copy install command" />
      </div>

      <div className="code-panel">
        <div className="code-header">
          <div
            className="code-tabs"
            role="tablist"
            aria-label="Code examples"
            ref={listRef}
            onKeyDown={(event) => onTabListKey(event, active, tabs.length, setActive)}
          >
            {tabs.map((tab, i) => (
              <button
                key={tab.id}
                type="button"
                role="tab"
                id={`code-tab-${tab.id}`}
                aria-controls={`code-panel-${tab.id}`}
                aria-selected={active === i}
                tabIndex={active === i ? 0 : -1}
                onClick={() => setActive(i)}
              >
                {tab.label}
              </button>
            ))}
            <span
              className="tab-indicator"
              aria-hidden="true"
              style={{
                transform: `translateX(${indicator.x}px) scaleX(${indicator.w || 0})`,
                opacity: indicator.ready ? 1 : 0,
              }}
            />
          </div>
          <CopyButton text={current.text} label={`Copy ${current.label} example`} resetKey={current.id} />
        </div>

        <div className="code-stack">
          <div
            role="tabpanel"
            id="code-panel-sdk"
            aria-labelledby="code-tab-sdk"
            tabIndex={0}
            hidden={active !== 0}
            className="code-panel-body"
            data-enter={active === 0 && entering ? 'true' : 'false'}
          >
            <pre><code>
              <span className="syn-kw">import</span> asyncio{'\n\n'}
              <span className="syn-kw">from</span> core_ai <span className="syn-kw">import</span> build_default_registry, default_model_id{'\n'}
              <span className="syn-kw">from</span> coding_agent <span className="syn-kw">import</span> CodingAgent{'\n\n'}
              <span className="syn-kw">async def</span> <span className="syn-fn">main</span>() <span className="syn-op">-&gt;</span> <span className="syn-num">None</span>:{'\n'}
              {'    '}registry <span className="syn-op">=</span> <span className="syn-fn">build_default_registry</span>(){'\n'}
              {'    '}agent <span className="syn-op">=</span> <span className="syn-fn">CodingAgent</span>({'\n'}
              {'        '}registry<span className="syn-op">=</span>registry,{'\n'}
              {'        '}model_id<span className="syn-op">=</span><span className="syn-fn">default_model_id</span>(registry),{'\n'}
              {'        '}workspace<span className="syn-op">=</span><span className="syn-str">&quot;.&quot;</span>,{'\n'}
              {'    '}){'\n'}
              {'    '}result <span className="syn-op">=</span> <span className="syn-kw">await</span> agent.<span className="syn-fn">run</span>(<span className="syn-str">&quot;Fix the failing test&quot;</span>){'\n'}
              {'    '}<span className="syn-fn">print</span>(result.output_text){'\n\n'}
              asyncio.<span className="syn-fn">run</span>(<span className="syn-fn">main</span>())
            </code></pre>
          </div>
          <div
            role="tabpanel"
            id="code-panel-cli"
            aria-labelledby="code-tab-cli"
            tabIndex={0}
            hidden={active !== 1}
            className="code-panel-body"
            data-enter={active === 1 && entering ? 'true' : 'false'}
          >
            <pre><code>
              <span className="syn-fn">symphony</span> <span className="syn-op">--workspace</span> <span className="syn-str">.</span>{'\n'}
              <span className="syn-fn">symphony</span> <span className="syn-kw">web</span> <span className="syn-op">--workspace</span> <span className="syn-str">.</span>
            </code></pre>
          </div>
        </div>
      </div>
    </div>
  );
}
