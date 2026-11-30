'use client';

import { useEffect, useState } from 'react';

const releasesUrl = 'https://api.github.com/repos/Sarthakischauhan/symphony/releases?per_page=100';

function textOf(value) {
  return String(value ?? '').replace(/&amp;/g, '&').replace(/&lt;/g, '<').replace(/&gt;/g, '>');
}

function inline(value) {
  const pattern = /\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)|`([^`]+)`|\*\*([^*]+)\*\*/g;
  const nodes = [];
  let cursor = 0;
  for (const match of value.matchAll(pattern)) {
    if (match.index > cursor) nodes.push(value.slice(cursor, match.index));
    if (match[1]) nodes.push(<a key={nodes.length} href={match[2]}>{match[1]}</a>);
    else nodes.push(<code key={nodes.length}>{match[3] ?? match[4]}</code>);
    cursor = match.index + match[0].length;
  }
  if (cursor < value.length) nodes.push(value.slice(cursor));
  return nodes;
}

function ChangelogSkeleton() {
  return (
    <div className="changelog-layout changelog-skeleton" role="status" aria-label="Loading releases">
      <div className="release-index">
        <span className="bone label" />
        {Array.from({ length: 8 }, (_, index) => <span className="bone link" key={index} />)}
      </div>
      <div className="release-list">
        {Array.from({ length: 3 }, (_, index) => (
          <article key={index}>
            <span className="bone meta" />
            <span className="bone title" />
            <span className="bone line" />
            <span className="bone line short" />
            <span className="bone line" />
          </article>
        ))}
      </div>
    </div>
  );
}

function Notes({ body }) {
  const blocks = textOf(body).trim().split(/\n{2,}/).filter(Boolean);
  return blocks.map((block, index) => {
    const lines = block.split('\n').map((line) => line.trim()).filter(Boolean);
    if (lines.every((line) => /^[-*] /.test(line))) {
      return <ul key={index}>{lines.map((line) => <li key={line}>{inline(line.slice(2))}</li>)}</ul>;
    }
    return <p key={index}>{inline(lines.join(' '))}</p>;
  });
}

export default function Releases() {
  const [releases, setReleases] = useState(null);
  const [error, setError] = useState('');

  useEffect(() => {
    const controller = new AbortController();
    fetch(releasesUrl, {
      headers: { Accept: 'application/vnd.github+json' },
      signal: controller.signal,
    })
      .then((response) => {
        if (!response.ok) throw new Error(`GitHub returned ${response.status}`);
        return response.json();
      })
      .then((items) => {
        if (!Array.isArray(items)) throw new Error('GitHub returned an unexpected response');
        setReleases(items.filter((item) => !item.draft && !item.prerelease && /^v\d+\.\d+\.\d+$/.test(item.tag_name)));
      })
      .catch((reason) => {
        if (reason.name !== 'AbortError') setError('The releases could not be loaded.');
      });
    return () => controller.abort();
  }, []);

  if (error) return <p className="changelog-status" role="alert">{error}</p>;
  if (!releases) return <ChangelogSkeleton />;
  if (!releases.length) return <p className="changelog-status">No releases yet.</p>;

  return (
    <div className="changelog-layout">
      <nav className="release-index" aria-labelledby="release-index">
        <h2 id="release-index">Releases</h2>
        <ul>
          {releases.map((release, index) => (
            <li key={release.id}>
              <a href={`#${release.tag_name}`}>{release.tag_name}{index === 0 ? <span>latest</span> : null}</a>
            </li>
          ))}
        </ul>
      </nav>
      <div className="release-list">
        {releases.map((release) => (
          <article id={release.tag_name} key={release.id}>
            <p className="release-meta">
              <a href={release.html_url}>{release.tag_name} on GitHub</a>
              <time dateTime={release.published_at}>{new Date(release.published_at).toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric', timeZone: 'UTC' })}</time>
            </p>
            <h2>{release.name || release.tag_name}</h2>
            <div className="release-notes"><Notes body={release.body || ''} /></div>
          </article>
        ))}
      </div>
    </div>
  );
}
