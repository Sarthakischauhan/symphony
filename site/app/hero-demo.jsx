'use client';

import { useEffect, useState } from 'react';
import demo from './demo-frames.json';
import './hero-demo.css';

const steps = [
  { id: 'welcome', label: 'Ask' },
  { id: 'approval', label: 'Approve' },
  { id: 'result', label: 'Result' },
  { id: 'diff', label: 'Diff' },
];
const intervalMs = 6000;
const fadeMs = 320;

function Terminal({ frames, stepId }) {
  return (
    <pre className="demo-terminal">{frames[stepId].map((row, y) => (
      <span className="demo-line" key={y}>{row.map(([text, color, backgroundColor, bold], x) => (
        <span key={x} style={{ color: color ?? undefined, backgroundColor: backgroundColor ?? undefined, fontWeight: bold ? 700 : undefined }}>{text}</span>
      ))}{'\n'}</span>
    ))}</pre>
  );
}

export default function HeroDemo() {
  const [stepId, setStepId] = useState('welcome');
  const [outgoingId, setOutgoingId] = useState(null);
  const [paused, setPaused] = useState(false);
  const [theme, setTheme] = useState('dark');
  const [reducedMotion, setReducedMotion] = useState(false);
  const frames = demo.themes[theme] ?? demo.themes.dark;

  function show(id) {
    setOutgoingId(null);
    setStepId(id);
  }

  useEffect(() => {
    const root = document.documentElement;
    const syncTheme = () => setTheme(root.dataset.theme === 'light' ? 'light' : 'dark');
    const motionQuery = matchMedia('(prefers-reduced-motion: reduce)');
    const syncMotion = () => setReducedMotion(motionQuery.matches);
    syncTheme();
    syncMotion();
    const observer = new MutationObserver(syncTheme);
    observer.observe(root, { attributes: true, attributeFilter: ['data-theme'] });
    motionQuery.addEventListener('change', syncMotion);
    return () => {
      observer.disconnect();
      motionQuery.removeEventListener('change', syncMotion);
    };
  }, []);

  useEffect(() => {
    if (reducedMotion || paused) return undefined;
    const timer = window.setTimeout(() => {
      const index = steps.findIndex(({ id }) => id === stepId);
      setOutgoingId(stepId);
      setStepId(steps[(index + 1) % steps.length].id);
    }, intervalMs);
    return () => window.clearTimeout(timer);
  }, [reducedMotion, paused, stepId]);

  useEffect(() => {
    if (!outgoingId) return undefined;
    const timer = window.setTimeout(() => setOutgoingId(null), reducedMotion ? 0 : fadeMs);
    return () => window.clearTimeout(timer);
  }, [reducedMotion, outgoingId]);

  const label = steps.find(({ id }) => id === stepId).label;

  return (
    <div className="hero-demo" aria-label="Interactive Symphony terminal session">
      <div className="demo-stage">
        <div className="window float-window demo-window">
          <div className="chrome">
            <div className="dots" aria-hidden="true"><i /><i /><i /></div>
            <div className="title">~/acme-api — symphony · v0.0.18</div>
          </div>
          <div className="demo-viewport" tabIndex={0} role="region" aria-label={`${label} terminal output`}>
            <div className="demo-layer">
              <Terminal frames={frames} stepId={stepId} />
            </div>
            {outgoingId ? <div className="demo-layer outgoing" aria-hidden="true"><Terminal frames={frames} stepId={outgoingId} /></div> : null}
          </div>
        </div>
      </div>
      <div className="demo-bar">
        <div className="demo-progress" role="group" aria-label="Session steps">
          {steps.map(({ id, label: stepLabel }) => (
            <button key={id} type="button" aria-pressed={stepId === id} onClick={() => show(id)}>{stepLabel}</button>
          ))}
        </div>
        <button
          className="demo-pause"
          type="button"
          aria-pressed={paused}
          onClick={() => setPaused((p) => !p)}
        >
          {paused ? 'Resume' : 'Pause'}
        </button>
      </div>
    </div>
  );
}
