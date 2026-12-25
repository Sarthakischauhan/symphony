import HeroShot from './hero-shot';
import ShotCarousel from './shot-carousel';
import InstallPanel from './install-panel';
import { GitHubLink, ThemeToggle } from './site-controls';

const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';
const repo = 'https://github.com/Sarthakischauhan/symphony';
const security = `${repo}/blob/main/SECURITY.md`;

const capabilities = [
  {
    icon: 'shield',
    title: 'You approve every action',
  },
  {
    icon: 'layers',
    title: 'Any model or subscription',
  },
  {
    icon: 'globe',
    title: 'Terminal and browser',
  },
];

function Icon({ kind }) {
  switch (kind) {
    case 'shield':
      return <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true"><path d="M8 2 13 4v4c0 3-2.2 5-5 6-2.8-1-5-3-5-6V4l5-2Z" /><path d="m5.8 8 1.6 1.6 2.9-3.1" /></svg>;
    case 'layers':
      return <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true"><path d="M8 2 14 5.5 8 9 2 5.5 8 2ZM2 8.5 8 12l6-3.5M2 11.5 8 15l6-3.5" /></svg>;
    default:
      return <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true"><circle cx="8" cy="8" r="6" /><path d="M2.5 8h11M8 2a9 9 0 0 1 0 12M8 2a9 9 0 0 0 0 12" /></svg>;
  }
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
            <a className="nav-anchor" href="#showcase">Showcase</a>
            <a className="nav-anchor" href="#capabilities">Capabilities</a>
            <a className="nav-anchor" href="#install">Install</a>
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
                <span className="release-arrow" aria-hidden="true">→</span>
              </a>
              <h1>
                An open-source<br />
                Python coding agent.
              </h1>
              <p className="hero-lede">
                Terminal or browser. Any model. You approve every action.
              </p>
              <div className="hero-actions">
                <a className="btn-primary" href="#install">Install</a>
                <a className="btn-secondary" href={`${basePath}/docs/`}>Read docs</a>
              </div>
            </div>
          </div>

          <div className="stage-wrap">
            <HeroShot />
          </div>
        </section>

        <section className="band" id="showcase" aria-labelledby="showcase-heading">
          <div className="wrap">
            <div className="band-head">
              <h2 id="showcase-heading">See Symphony at work.</h2>
            </div>
          </div>
          <ShotCarousel labelledBy="showcase-heading" />
        </section>

        <section className="band" id="capabilities" aria-labelledby="capabilities-heading">
          <div className="wrap">
            <div className="band-head">
              <h2 id="capabilities-heading">Built around your control.</h2>
            </div>
            <ul className="cap-row">
              {capabilities.map((item) => (
                <li key={item.title}>
                  <Icon kind={item.icon} />
                  <h3>{item.title}</h3>
                </li>
              ))}
            </ul>
          </div>
        </section>

        <section className="band" id="install" aria-labelledby="install-heading">
          <div className="wrap">
            <div className="band-head">
              <h2 id="install-heading">Install and build.</h2>
              <p className="band-sub">One command on macOS and Linux.</p>
            </div>
            <InstallPanel />
            <p className="install-docs">
              <a href={`${basePath}/docs/`}>Architecture and benchmarks in the docs <span aria-hidden="true">→</span></a>
            </p>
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
