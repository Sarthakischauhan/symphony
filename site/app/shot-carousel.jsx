'use client';

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import './shot-carousel.css';

const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';

const slides = [
  {
    id: 'web',
    label: 'Web UI',
    caption: 'The same session, in your browser.',
    chrome: 'symphony web · 127.0.0.1',
    shot: 'web-cockpit',
    width: 2560,
    height: 1570,
    alt: 'Symphony Web workspace with the file tree and composer',
    icon: 'globe',
  },
  {
    id: 'diff',
    label: 'Split diff',
    caption: 'Review every change side by side.',
    chrome: 'symphony web · src/acme/ratelimit.py',
    shot: 'web-diff-context',
    width: 2560,
    height: 1570,
    alt: 'Symphony Web split diff comparing two versions of a file',
    icon: 'diff',
  },
  {
    id: 'effort',
    label: 'Effort',
    caption: 'Tune reasoning depth while it runs.',
    chrome: 'symphony · effort',
    shot: 'effort',
    width: 3200,
    height: 1962,
    alt: 'Symphony terminal reasoning effort slider',
    icon: 'sliders',
  },
  {
    id: 'threads',
    label: 'Threads',
    caption: 'Pick up an earlier session.',
    chrome: 'symphony · threads',
    shot: 'threads-skills',
    width: 3200,
    height: 1962,
    alt: 'Symphony terminal thread picker listing recent sessions',
    icon: 'hash',
  },
];

function SlideIcon({ name }) {
  switch (name) {
    case 'globe':
      return <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true"><circle cx="8" cy="8" r="6" /><path d="M2.5 8h11M8 2a9 9 0 0 1 0 12M8 2a9 9 0 0 0 0 12" /></svg>;
    case 'diff':
      return <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true"><rect x="2" y="2.5" width="12" height="11" rx="1.5" /><path d="M8 2.5v11M4.5 6.5h2M9.5 6.5h2M10.5 5.5v2" /></svg>;
    case 'sliders':
      return <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true"><path d="M2.5 4.5h11M2.5 8h11M2.5 11.5h11" /><circle cx="5.5" cy="4.5" r="1.4" fill="currentColor" /><circle cx="10.5" cy="8" r="1.4" fill="currentColor" /><circle cx="7" cy="11.5" r="1.4" fill="currentColor" /></svg>;
    default:
      return <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true"><path d="M6 2.5 4.5 13.5M11.5 2.5 10 13.5M2.5 6h11M2 10h11" /></svg>;
  }
}

export function useTabIndicator(listRef, active) {
  const [style, setStyle] = useState({ x: 0, w: 0, ready: false });
  useLayoutEffect(() => {
    const list = listRef.current;
    if (!list) return undefined;
    const measure = () => {
      const tab = list.querySelectorAll('[role="tab"]')[active];
      if (!tab) return;
      setStyle({ x: tab.offsetLeft, w: tab.offsetWidth, ready: true });
    };
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(list);
    if (document.fonts?.ready) document.fonts.ready.then(measure);
    return () => ro.disconnect();
  }, [active, listRef]);
  return style;
}

export function onTabListKey(event, active, count, go) {
  let next = null;
  if (event.key === 'ArrowRight') next = (active + 1) % count;
  else if (event.key === 'ArrowLeft') next = (active - 1 + count) % count;
  else if (event.key === 'Home') next = 0;
  else if (event.key === 'End') next = count - 1;
  if (next === null) return;
  event.preventDefault();
  go(next);
  const tabs = event.currentTarget.querySelectorAll('[role="tab"]');
  tabs[next]?.focus();
}

export default function ShotCarousel({ labelledBy }) {
  const trackRef = useRef(null);
  const bgRef = useRef(null);
  const listRef = useRef(null);
  const shellRef = useRef(null);
  const [active, setActive] = useState(0);
  const [reducedMotion, setReducedMotion] = useState(false);
  const [pressed, setPressed] = useState(null);
  const [announce, setAnnounce] = useState('');
  const indicator = useTabIndicator(listRef, active);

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
        bgRef.current.style.transform = 'none';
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
    setAnnounce(`${slides[clamped].label}, ${clamped + 1} of ${slides.length}`);
  }, [reducedMotion]);

  useEffect(() => {
    const shell = shellRef.current;
    if (!shell) return undefined;
    let timer = 0;
    const onKey = (event) => {
      if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
      if (!shell.contains(document.activeElement)) return;
      setPressed(event.key === 'ArrowLeft' ? 'left' : 'right');
      clearTimeout(timer);
      timer = window.setTimeout(() => setPressed(null), 140);
    };
    shell.addEventListener('keydown', onKey);
    return () => {
      shell.removeEventListener('keydown', onKey);
      clearTimeout(timer);
    };
  }, []);

  const current = slides[active];

  return (
    <div
      className="carousel"
      ref={shellRef}
      role="region"
      aria-roledescription="carousel"
      aria-labelledby={labelledBy}
    >
      <div className="wrap">
        <div className="carousel-toolbar">
          <div
            className="carousel-tabs"
            role="tablist"
            aria-label="Product screenshots"
            ref={listRef}
            onKeyDown={(event) => onTabListKey(event, active, slides.length, goTo)}
          >
            {slides.map((s, i) => (
              <button
                key={s.id}
                type="button"
                role="tab"
                id={`shot-tab-${s.id}`}
                aria-controls={`shot-panel-${s.id}`}
                aria-selected={active === i}
                tabIndex={active === i ? 0 : -1}
                className="carousel-tab"
                onClick={() => goTo(i)}
              >
                <SlideIcon name={s.icon} />
                <span>{s.label}</span>
              </button>
            ))}
            <span
              className="tab-indicator"
              aria-hidden="true"
              style={{
                transform: `translateX(${indicator.x}px) scaleX(${indicator.w || 0})`,
                opacity: indicator.ready ? 1 : 0,
              }}
            />
          </div>
          <div className="carousel-arrows">
            <button
              type="button"
              className="icon-btn"
              aria-label="Previous screenshot"
              aria-disabled={active === 0}
              onClick={() => { if (active > 0) goTo(active - 1); }}
            >
              <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true"><path d="M10 3.5 5.5 8 10 12.5" /></svg>
            </button>
            <button
              type="button"
              className="icon-btn"
              aria-label="Next screenshot"
              aria-disabled={active === slides.length - 1}
              onClick={() => { if (active < slides.length - 1) goTo(active + 1); }}
            >
              <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true"><path d="M6 3.5 10.5 8 6 12.5" /></svg>
            </button>
          </div>
        </div>
      </div>

      <div className="stage-wrap">
        <div className="carousel-stage">
          <div className="carousel-parallax-bg" ref={bgRef} aria-hidden="true" />
          <div className="carousel-track" ref={trackRef}>
            {slides.map((s, i) => (
              <div
                className="carousel-slide"
                key={s.id}
                role="tabpanel"
                id={`shot-panel-${s.id}`}
                aria-labelledby={`shot-tab-${s.id}`}
                tabIndex={active === i ? 0 : -1}
                inert={active === i ? undefined : true}
              >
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
          <p>{current.caption}</p>
          <span className="carousel-hint" aria-hidden="true">
            <kbd className="kbd" data-pressed={pressed === 'left' ? 'true' : 'false'}>←</kbd>
            <kbd className="kbd" data-pressed={pressed === 'right' ? 'true' : 'false'}>→</kbd>
          </span>
        </div>
      </div>
      <p className="sr-only" aria-live="polite">{announce}</p>
    </div>
  );
}
