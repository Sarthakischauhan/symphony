'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import './shot-carousel.css';

const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';

const slides = [
  {
    id: 'web-cockpit',
    label: 'Web UI',
    title: 'Symphony Web cockpit',
    caption: 'Local browser workspace sharing TUI sessions and approvals.',
    chrome: 'symphony web · 127.0.0.1',
    shot: 'web-cockpit',
    width: 2560,
    height: 1570,
    alt: 'Symphony Web local browser cockpit showing workspace file tree and changes pill',
    icon: 'globe',
  },
  {
    id: 'web-diff',
    label: 'Split Diff',
    title: 'Inline split diff review',
    caption: 'Inspect workspace patches, copy diffs, and review changes.',
    chrome: 'symphony web · src/acme/ratelimit.py',
    shot: 'web-diff-context',
    width: 2560,
    height: 1570,
    alt: 'Symphony Web split diff modal comparing time.time() and time.monotonic()',
    icon: 'diff',
  },
  {
    id: 'mcp',
    label: 'MCP',
    title: 'Unified MCP gateway',
    caption: 'Stdio, HTTP, and SSE servers behind one audited tool.',
    chrome: '/mcp · 2/2 connected',
    shot: 'mcp',
    width: 3200,
    height: 1962,
    alt: 'Symphony /mcp modal showing connected github and postgres-staging stdio MCP servers',
    icon: 'plug',
  },
  {
    id: 'codemode',
    label: 'Code Mode',
    title: 'Monty Python Code Mode',
    caption: 'Batch parallel tool calls in a 64 MiB Python worker.',
    chrome: 'codemode · Monty worker',
    shot: 'codemode',
    width: 3200,
    height: 1962,
    alt: 'Symphony TUI running a Monty Python Code Mode pass across src/',
    icon: 'cpu',
  },
  {
    id: 'effort',
    label: 'Effort',
    title: 'Mid-run effort slider',
    caption: 'Tune reasoning depth live with Ctrl+T or the top bar.',
    chrome: 'Ctrl+T · /effort',
    shot: 'effort',
    width: 3200,
    height: 1962,
    alt: 'Symphony TUI reasoning effort slider with low, medium, high, and max levels',
    icon: 'sliders',
  },
  {
    id: 'threads',
    label: 'Threads',
    title: 'Thread links & skills',
    caption: 'Reference prior sessions with # or invoke /<skill> workflows.',
    chrome: '# thread picker',
    shot: 'threads-skills',
    width: 3200,
    height: 1962,
    alt: 'Symphony TUI composer showing # thread picker listing recent workspace sessions',
    icon: 'hash',
  },
];

function SlideIcon({ name }) {
  switch (name) {
    case 'globe':
      return <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true"><circle cx="8" cy="8" r="6" /><path d="M2.5 8h11M8 2a9 9 0 0 1 0 12M8 2a9 9 0 0 0 0 12" /></svg>;
    case 'diff':
      return <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true"><rect x="2" y="2.5" width="12" height="11" rx="1.5" /><path d="M8 2.5v11M4.5 6.5h2M9.5 6.5h2M10.5 5.5v2" /></svg>;
    case 'plug':
      return <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true"><path d="M6 2.5v3M10 2.5v3M4.5 5.5h7v2.5a3.5 3.5 0 0 1-7 0V5.5ZM8 11.5v2.5" /></svg>;
    case 'cpu':
      return <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true"><rect x="4.5" y="4.5" width="7" height="7" rx="1" /><path d="M6.5 2v2.5M9.5 2v2.5M6.5 11.5V14M9.5 11.5V14M2 6.5h2.5M2 9.5h2.5M11.5 6.5H14M11.5 9.5H14" /></svg>;
    case 'sliders':
      return <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true"><path d="M2.5 4.5h11M2.5 8h11M2.5 11.5h11" /><circle cx="5.5" cy="4.5" r="1.4" fill="currentColor" /><circle cx="10.5" cy="8" r="1.4" fill="currentColor" /><circle cx="7" cy="11.5" r="1.4" fill="currentColor" /></svg>;
    default:
      return <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true"><path d="M6 2.5 4.5 13.5M11.5 2.5 10 13.5M2.5 6h11M2 10h11" /></svg>;
  }
}

export default function ShotCarousel() {
  const trackRef = useRef(null);
  const bgRef = useRef(null);
  const [active, setActive] = useState(0);
  const [reducedMotion, setReducedMotion] = useState(false);

  useEffect(() => {
    const mq = matchMedia('(prefers-reduced-motion: reduce)');
    const sync = () => setReducedMotion(mq.matches);
    sync();
    mq.addEventListener('change', sync);
    return () => mq.removeEventListener('change', sync);
  }, []);

  const updateParallax = useCallback(() => {
    const track = trackRef.current;
    if (!track) return;
    const width = track.clientWidth || 1;
    const scrollLeft = track.scrollLeft;
    const idx = Math.max(0, Math.min(slides.length - 1, Math.round(scrollLeft / width)));
    setActive(idx);
    if (bgRef.current) {
      if (reducedMotion) {
        bgRef.current.style.transform = 'translate3d(0, 0, 0)';
      } else {
        const shift = -scrollLeft * 0.25;
        bgRef.current.style.transform = `translate3d(${shift.toFixed(1)}px, 0, 0)`;
      }
    }
  }, [reducedMotion]);

  useEffect(() => {
    const track = trackRef.current;
    if (!track) return undefined;
    let raf = 0;
    const onScroll = () => {
      cancelAnimationFrame(raf);
      raf = requestAnimationFrame(updateParallax);
    };
    track.addEventListener('scroll', onScroll, { passive: true });
    updateParallax();
    return () => {
      cancelAnimationFrame(raf);
      track.removeEventListener('scroll', onScroll);
    };
  }, [updateParallax]);

  const goTo = useCallback((index) => {
    const track = trackRef.current;
    if (!track) return;
    const clamped = Math.max(0, Math.min(slides.length - 1, index));
    track.scrollTo({
      left: clamped * track.clientWidth,
      behavior: reducedMotion ? 'auto' : 'smooth',
    });
    setActive(clamped);
  }, [reducedMotion]);

  const onKeyDown = (e) => {
    if (e.key === 'ArrowRight') {
      e.preventDefault();
      goTo(active + 1);
    } else if (e.key === 'ArrowLeft') {
      e.preventDefault();
      goTo(active - 1);
    }
  };

  const current = slides[active];

  return (
    <div className="carousel" onKeyDown={onKeyDown}>
      <div className="wrap">
        <div className="carousel-toolbar">
          <div className="carousel-tabs" role="tablist" aria-label="Product screenshots">
            {slides.map((s, i) => (
              <button
                key={s.id}
                type="button"
                role="tab"
                aria-selected={active === i}
                className="carousel-tab"
                onClick={() => goTo(i)}
              >
                <SlideIcon name={s.icon} />
                <span>{s.label}</span>
              </button>
            ))}
          </div>
          <div className="carousel-arrows">
            <span className="carousel-counter" aria-live="polite">
              {active + 1} / {slides.length}
            </span>
            <button
              type="button"
              className="icon-btn"
              aria-label="Previous screenshot"
              disabled={active === 0}
              onClick={() => goTo(active - 1)}
            >
              <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true"><path d="M10 3.5 5.5 8 10 12.5" /></svg>
            </button>
            <button
              type="button"
              className="icon-btn"
              aria-label="Next screenshot"
              disabled={active === slides.length - 1}
              onClick={() => goTo(active + 1)}
            >
              <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true"><path d="M6 3.5 10.5 8 6 12.5" /></svg>
            </button>
          </div>
        </div>
      </div>

      <div className="stage-wrap">
        <div className="carousel-stage">
          <div className="carousel-parallax-bg" ref={bgRef} aria-hidden="true" />
          <div
            className="carousel-track"
            ref={trackRef}
            tabIndex={0}
            role="region"
            aria-roledescription="carousel"
            aria-label="Symphony v0.0.18 real screenshots"
          >
            {slides.map((s) => (
              <div className="carousel-slide" key={s.id}>
                <div className="window float-window">
                  <div className="chrome">
                    <div className="dots" aria-hidden="true"><i /><i /><i /></div>
                    <div className="title">{s.chrome}</div>
                  </div>
                  <div className="screen">
                    <img
                      className="shot-light"
                      src={`${basePath}/shots/${s.shot}-light.webp`}
                      width={s.width}
                      height={s.height}
                      alt={s.alt}
                      loading="lazy"
                    />
                    <img
                      className="shot-dark"
                      src={`${basePath}/shots/${s.shot}.webp`}
                      width={s.width}
                      height={s.height}
                      alt={s.alt}
                      loading="lazy"
                    />
                  </div>
                </div>
              </div>
            ))}
          </div>
        </div>
      </div>

      <div className="wrap">
        <div className="carousel-caption-bar">
          <p>
            <strong>{current.title}</strong>
            <span>{current.caption}</span>
          </p>
          <span className="carousel-caption-hint">← / → keys to navigate</span>
        </div>
      </div>
    </div>
  );
}
