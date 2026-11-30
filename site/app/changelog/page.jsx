import { GitHubLink, ThemeToggle } from '../site-controls';
import Releases from './releases';

const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';
const repo = 'https://github.com/Sarthakischauhan/symphony';

export const metadata = {
  title: 'Changelog — Symphony Code',
  description: 'Release notes for Symphony Code, loaded from the GitHub releases.',
};

export default function ChangelogPage() {
  return (
    <>
      <header className="wrap">
        <nav aria-label="Main">
          <a className="brand" href={`${basePath}/`}>
            <img src={`${basePath}/symphony-logo.svg`} width="1686" height="268" alt="Symphony" />
          </a>
          <div className="navlinks">
            <a className="nav-changelog" href={`${basePath}/changelog/`} aria-current="page">Changelog</a>
            <GitHubLink href={repo} />
            <ThemeToggle />
          </div>
        </nav>
      </header>
      <main className="wrap changelog">
        <h1>Changelog</h1>
        <p className="lede">Release notes from the Symphony GitHub repository.</p>
        <Releases />
      </main>
    </>
  );
}
