import Snippet from './snippet';
import Link from 'next/link';
import DocsShell from './docs-shell';
import { groups } from './navigation';

export const metadata = {
  title: 'Get started with Symphony',
  description: 'Install Symphony Code or build an agent with the Symphony Python SDK.',
};

export default function DocsPage() {
  return (
    <DocsShell currentPath="/docs" groups={groups} toc={[
      { label: 'Use the coding agent', href: '#start-with-symphony-code' },
      { label: 'Build an agent', href: '#build-with-symphony' },
      { label: 'Reference', href: '#find-a-reference' },
      { label: 'Security', href: '#work-safely' },
    ]}>
      <article>
        <h1>Get started with Symphony</h1>
        <p>Use Symphony Code to work on a project from your terminal, or use the Python libraries to build an agent for your application.</p>

        <h2 id="start-with-symphony-code">Use the coding agent</h2>
        <p>Symphony Code needs Python 3.11 or later and access to a model provider. Install it with pip:</p>
        <Snippet language="sh">{`python -m pip install symphony-code`}</Snippet>
        <p>Open a terminal in a project you trust. Start Symphony in that directory:</p>
        <Snippet language="sh">{`symphony --workspace .`}</Snippet>
        <p>Connect a model provider when prompted. Try this first request in the Symphony terminal:</p>
        <blockquote>Find the test command for this project. Show me the file that defines it. Don’t run tests or edit files.</blockquote>
        <p>Check the command against the file Symphony cites. Review any tool requests before approving them. Tools run with your user permissions.</p>
        <ul>
          <li><Link href="/docs/user-guide/install-symphony">Install Symphony</Link> with pip, uv, or from source.</li>
          <li><Link href="/docs/user-guide/your-first-coding-task">Complete your first task</Link> and resume a session.</li>
          <li><Link href="/docs/user-guide/configure-symphony-code">Configure Symphony Code</Link>, including models and permissions.</li>
        </ul>

        <h2 id="build-with-symphony">Build an agent</h2>
        <p>Symphony separates model providers, the agent loop, and product-specific tools into Python packages. Use the harness when you want to bring your own tools and application interface.</p>
        <Snippet language="sh">{`python -m pip install symphony-harness`}</Snippet>
        <ul>
          <li><Link href="/docs/sdk-guide">Python SDK guide</Link> — build and run an agent, register tools, and handle events.</li>
          <li><Link href="/docs/developer-guide/architecture">Architecture</Link> — understand the package boundaries.</li>
          <li><Link href="/docs/developer-guide/core-server">HTTP server</Link> — expose agent runs and events over HTTP.</li>
        </ul>

        <h2 id="find-a-reference">Reference</h2>
        <ul>
          <li><Link href="/docs/reference/command-line-reference">Command-line options</Link> and <Link href="/docs/reference/slash-commands">slash commands</Link>.</li>
          <li><Link href="/docs/reference/environment-variables">Environment variables</Link> and provider configuration.</li>
          <li><Link href="/docs/developer-guide/harness-events">Harness events</Link>, <Link href="/docs/developer-guide/user-addons">user add-ons</Link>, and <Link href="/docs/developer-guide/skills-and-plugins">skills and plugins</Link>.</li>
        </ul>

        <h2 id="work-safely">Security</h2>
        <p>Tools and shell commands run with your user permissions. Approval prompts are not a sandbox, and the workspace is not a path jail. Read the <a href="https://github.com/Sarthakischauhan/symphony/blob/main/SECURITY.md">security policy</a> before using untrusted projects or running unattended.</p>
      </article>
    </DocsShell>
  );
}
