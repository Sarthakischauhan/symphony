import Snippet from '../snippet';
import DocsShell from '../docs-shell';
import { groups } from '../navigation';

const toc = [
  { href: '#start-locally', label: 'Start locally' },
  { href: '#create-and-follow', label: 'Create and follow a run' },
  { href: '#run-control', label: 'Run control' },
  { href: '#embed', label: 'Embed in an ASGI app' },
];

const repo = 'https://github.com/Sarthakischauhan/symphony';

export default function CoreServerPage() {
  return (
    <DocsShell groups={groups} currentPath="/docs/core-server" toc={toc}>
      <article>
        <h1>HTTP and SSE: core_server</h1>
        <p><code>symphony-server</code> exposes harness runs and their events over HTTP and Server-Sent Events. Its import is <code>core_server</code>; its command is <code>core-server</code>.</p>
        <h2 id="start-locally">Start locally</h2>
        <Snippet language="sh">{`uv sync
uv run --package symphony-server core-server`}</Snippet>
        <p>The default address is <code>127.0.0.1:8000</code>. Browser origins are not allowed by default; pass <code>--cors ORIGIN</code> for each permitted origin. The server has no built-in authentication: do not expose it to an untrusted network without an external authentication boundary.</p>
        <h2 id="create-and-follow">Create and follow a run</h2>
        <Snippet language="sh">{`curl -X POST http://127.0.0.1:8000/runs \\
  -H 'Content-Type: application/json' \\
  -d '{"message":"Hello"}'`}</Snippet>
        <p>A successful submission returns HTTP 202 with <code>run_id</code>, <code>session_id</code>, <code>status</code>, and <code>events_url</code>. Connect to that URL to replay and follow events:</p>
        <Snippet language="sh">{`curl -N http://127.0.0.1:8000/runs/RUN_ID/events`}</Snippet>
        <p>SSE IDs are <code>run_id:ordinal</code>. Reconnect with the <code>Last-Event-ID</code> header or the <code>after</code> query parameter. Configure a provider before submitting a real run.</p>
        <h2 id="run-control">Run control</h2>
        <ul>
          <li><code>POST /runs/&#123;id&#125;/cancel</code> cancels the run task.</li>
          <li>The built-in backend also supports <code>POST /runs/&#123;id&#125;/interrupt</code> and <code>POST /runs/&#123;id&#125;/answer</code>. Answer with the <code>request_id</code> from <code>question_asked</code> and a string <code>value</code>; stale or already answered questions return 409.</li>
          <li>A custom backend without <code>RunControl</code> does not expose answer and interrupt. The in-process manager retains the 1024 most recently finished runs by default; older runs return 404.</li>
        </ul>
        <h2 id="embed">Embed in an ASGI app</h2>
        <Snippet language="python">{`from fastapi import FastAPI
from core_server import build_config, create_app

app = FastAPI()
app.mount("/agent", create_app(build_config()))`}</Snippet>
        <p>See the <a href={`${repo}/blob/main/core_server/openapi.json`}>OpenAPI schema</a>, <a href={`${repo}/blob/main/docs/developer-guide.md#core-server`}>server guide</a>, <a href={`${repo}/blob/main/docs/reference.md#core-server`}>CLI reference</a>, and <a href={`${repo}/blob/main/SECURITY.md`}>security policy</a> for deployment and API details.</p>
      </article>
    </DocsShell>
  );
}
