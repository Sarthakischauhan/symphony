'use client';

import { useEffect, useRef } from 'react';
import './code-blocks.css';

function fallbackCopy(text) {
  const field = document.createElement('textarea');
  field.value = text;
  field.setAttribute('readonly', '');
  field.style.position = 'fixed';
  field.style.left = '-9999px';
  document.body.appendChild(field);
  field.select();
  try {
    return document.execCommand('copy');
  } finally {
    field.remove();
  }
}

export default function CodeBlocks({ html }) {
  const container = useRef(null);
  const timers = useRef(new Map());

  useEffect(() => {
    const root = container.current;
    root.querySelectorAll('.docs-code-copy').forEach((button) => { button.hidden = false; });
    const pendingTimers = timers.current;
    return () => { pendingTimers.forEach(clearTimeout); pendingTimers.clear(); };
  }, [html]);

  async function handleClick(event) {
    const button = event.target.closest('.docs-code-copy');
    if (!button || !container.current?.contains(button)) return;
    const block = button.closest('.docs-code-block');
    const code = block?.querySelector('pre code');
    const status = block?.querySelector('.docs-code-status');
    if (!code || !status) return;
    const text = code.textContent;
    let copied = false;
    try {
      if (navigator.clipboard?.writeText) {
        try { await navigator.clipboard.writeText(text); copied = true; } catch {}
      }
      if (!copied) copied = fallbackCopy(text);
    } catch {}
    button.focus();
    clearTimeout(timers.current.get(button));
    button.textContent = copied ? 'Copied' : 'Copy failed';
    status.textContent = copied ? 'Code copied to clipboard.' : 'Copy failed. Select the code and copy it manually.';
    const timer = setTimeout(() => {
      button.textContent = 'Copy';
      status.textContent = '';
      timers.current.delete(button);
    }, 3000);
    timers.current.set(button, timer);
  }

  return <div ref={container} onClick={handleClick} dangerouslySetInnerHTML={{ __html: html }} />;
}
