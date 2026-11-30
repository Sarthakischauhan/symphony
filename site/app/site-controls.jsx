'use client';

import { useEffect, useRef, useState } from 'react';

export function GitHubLink({ href }) {
  return (
    <a className="github-link" href={href} aria-label="GitHub">
      <svg viewBox="0 0 16 16" fill="currentColor" aria-hidden="true">
        <path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38l-.01-1.49c-2.23.48-2.7-.95-2.7-.95-.36-.92-.88-1.16-.88-1.16-.73-.5.06-.49.06-.49.8.06 1.22.82 1.22.82.71 1.22 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.13 0 0 .67-.21 2.2.82a7.65 7.65 0 0 1 4 0c1.53-1.03 2.2-.82 2.2-.82.44 1.11.16 1.93.08 2.13.51.56.82 1.28.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48l-.01 2.2c0 .21.15.46.55.38A8 8 0 0 0 8 0Z" />
      </svg>
    </a>
  );
}

export function ThemeToggle() {
  function toggleTheme() {
    const root = document.documentElement;
    const current = root.dataset.theme
      || (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
    const next = current === 'dark' ? 'light' : 'dark';
    root.dataset.theme = next;
    try { localStorage.setItem('symphony.site.theme', next); } catch {}
  }

  return (
    <button className="theme" type="button" aria-label="Toggle day and night" onClick={toggleTheme}>
      <svg className="sun" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true">
        <circle cx="8" cy="8" r="3" />
        <path d="M8 1.5v1.6M8 12.9v1.6M1.5 8h1.6M12.9 8h1.6M3.4 3.4l1.1 1.1M11.5 11.5l1.1 1.1M3.4 12.6l1.1-1.1M11.5 4.5l1.1-1.1" />
      </svg>
      <svg className="moon" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true">
        <path d="M13.2 9.6A5.6 5.6 0 0 1 6.4 2.8a5.6 5.6 0 1 0 6.8 6.8Z" />
      </svg>
    </button>
  );
}

export function CopyInstall({ full = false }) {
  const command = 'curl -fsSL https://raw.githubusercontent.com/Sarthakischauhan/symphony/main/install.sh | sh';
  const [status, setStatus] = useState('');
  const clearStatus = useRef(null);

  useEffect(() => () => clearTimeout(clearStatus.current), []);

  async function copyCommand() {
    let message;
    try {
      await navigator.clipboard.writeText(command);
      message = 'Copied';
    } catch {
      message = 'Could not copy';
    }
    clearTimeout(clearStatus.current);
    setStatus(message);
    clearStatus.current = setTimeout(() => setStatus(''), 1400);
  }

  return (
    <button className={full ? 'cmd big' : 'cmd'} type="button" onClick={copyCommand} aria-label="Copy install command">
      <span className="prompt" aria-hidden="true">$</span>
      <span className="command-text">{full ? command : 'curl -fsSL …/install.sh | sh'}</span>
      <span className="copied" role="status">{status}</span>
    </button>
  );
}
