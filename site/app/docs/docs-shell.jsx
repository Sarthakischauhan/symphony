import Link from 'next/link';
import { GitHubLink, ThemeToggle } from '../site-controls';
import './docs.css';

function Navigation({ groups, currentPath }) {
  return (
    <nav className="docs-nav" aria-label="Documentation">
      {groups.map((group) => (
        <details className="docs-nav-group" key={group.title} open={group.items.some((item) => item.href === currentPath) || undefined}>
          <summary>{group.title}</summary>
          <ul>
            {group.items.map((item) => (
              <li key={item.href}>
                <Link href={item.href} aria-current={item.href === currentPath ? 'page' : undefined}>{item.label}</Link>
              </li>
            ))}
          </ul>
        </details>
      ))}
    </nav>
  );
}

export default function DocsShell({ children, groups = [], currentPath, toc = [] }) {
  const pages = groups.flatMap((group) => group.items);
  const index = pages.findIndex((page) => page.href === currentPath);
  const previous = pages[index - 1];
  const next = index >= 0 ? pages[index + 1] : undefined;
  const currentGroup = groups.find((group) => group.items.some((item) => item.href === currentPath));
  const currentItem = currentGroup?.items.find((item) => item.href === currentPath);

  return (
    <div className="docs-shell">
      <header className="docs-header">
        <div className="docs-header-inner">
          <Link href="/" className="docs-brand"><img src={`${process.env.NEXT_PUBLIC_BASE_PATH || ''}/symphony-logo.svg`} alt="Symphony" /><span>Docs</span></Link>
          <div className="docs-header-links">
            <Link href="/">Home</Link>
            <Link href="/changelog">Changelog</Link>
            <GitHubLink href="https://github.com/Sarthakischauhan/symphony" />
            <ThemeToggle />
          </div>
        </div>
      </header>
      <div className="docs-layout">
        <aside className="docs-sidebar"><div className="docs-sidebar-label">Documentation</div><Navigation groups={groups} currentPath={currentPath} /></aside>
        <div className="docs-mobile-nav">
          <details>
            <summary>Documentation menu</summary>
            <Navigation groups={groups} currentPath={currentPath} />
          </details>
        </div>
        <main className="docs-content" id="main-content">
          {currentItem && currentPath !== '/docs' && (
            <nav className="docs-breadcrumb" aria-label="Breadcrumb">
              <Link href="/docs">Docs</Link><span aria-hidden="true">/</span>
              {!currentGroup.href ? <span aria-current="page">{currentItem.label}</span> : currentPath === currentGroup.href ? <span aria-current="page">{currentGroup.title}</span> : <><Link href={currentGroup.href}>{currentGroup.title}</Link><span aria-hidden="true">/</span><span aria-current="page">{currentItem.label}</span></>}
            </nav>
          )}
          {toc.length > 0 && (
            <details className="docs-mobile-toc">
              <summary>On this page</summary>
              <nav aria-label="On this page"><ul>{toc.map((item) => <li key={item.href} className={item.level > 2 ? 'docs-toc-nested' : undefined}><a href={item.href}>{item.label}</a></li>)}</ul></nav>
            </details>
          )}
          {children}
          <nav className="docs-pager" aria-label="Documentation pages">
            {previous && (
              <Link rel="prev" href={previous.href}>
                <span>← Previous</span>{previous.label}
              </Link>
            )}
            {next && (
              <Link rel="next" href={next.href}>
                <span>Next →</span>{next.label}
              </Link>
            )}
          </nav>
        </main>
        {toc.length > 0 && (
          <aside className="docs-toc" aria-label="On this page">
            <div className="docs-toc-inner">
              <h2>On this page</h2>
              <ul>{toc.map((item) => <li key={item.href} className={item.level > 2 ? 'docs-toc-nested' : undefined}><a href={item.href}>{item.label}</a></li>)}</ul>
            </div>
          </aside>
        )}
      </div>
    </div>
  );
}
