import HeroShot from './hero-shot';
import FeatureRows from './feature-rows';
import InstallPanel from './install-panel';
import { CopyInstall, GitHubLink, ThemeToggle } from './site-controls';

const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';
const repo = 'https://github.com/Sarthakischauhan/symphony';
const security = `${repo}/blob/main/SECURITY.md`;
const installCommand = 'curl -fsSL https://raw.githubusercontent.com/Sarthakischauhan/symphony/main/install.sh | sh';

export default function Page() {
  return (
    <>
      <a className="skip-link" href="#main-content">Skip to content</a>

      <header className="site-header">
        <div className="wrap site-header-inner">
          <a className="brand" href="#top">
            <img src={`${basePath}/symphony-logo.svg`} width="1686" height="268" alt="Symphony" />
          </a>
          <nav className="nav-actions" aria-label="Main">
            <a className="nav-docs" href={`${basePath}/docs/`}>Docs</a>
            <GitHubLink href={repo} />
            <ThemeToggle />
            <a className="nav-cta" href="#install">Install</a>
          </nav>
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
              <div className="hero-actions" id="install">
                <CopyInstall command={installCommand} label="Copy install command" />
                <a className="hero-docs" href={`${basePath}/docs/`}>
                  Read docs <span aria-hidden="true">→</span>
                </a>
              </div>
            </div>

            <HeroShot />
          </div>
        </section>

        <section className="band" id="features" aria-label="What Symphony does">
          <div className="wrap">
            <FeatureRows />
          </div>
        </section>

        <section className="band" id="build" aria-labelledby="build-heading">
          <div className="wrap build-grid">
            <div className="build-copy">
              <h2 id="build-heading">Build with the Python SDK.</h2>
              <p className="band-sub">Embed the same agent in your own tools, or drive it from the terminal.</p>
              <div className="pip-alt">
                <span className="pip-label">Prefer pip?</span>
                <CopyInstall command="pip install symphony-code" label="Copy pip install command" prompt={false} />
              </div>
            </div>
            <InstallPanel />
          </div>
        </section>
      </main>

      <footer className="wrap site-footer">
        <span>MIT License · Symphony</span>
        <div className="site-footer-links">
          <a href={repo}>GitHub</a>
          <a href="https://pypi.org/project/symphony-code/">PyPI</a>
          <a href={`${basePath}/docs/`}>
            Docs
          </a>
          <a href={`${basePath}/changelog/`}>Changelog</a>
          <a href={security}>Security</a>
        </div>
      </footer>
    </>
  );
}
