'use client';

import { useEffect, useRef } from 'react';

/* Scenic stage whose backdrop drifts at 0.25x of the scroll offset from the viewport center. */
export default function ScenicStage({ children, className = '' }) {
  const stageRef = useRef(null);
  const bgRef = useRef(null);

  useEffect(() => {
    const stage = stageRef.current;
    const bg = bgRef.current;
    if (!stage || !bg) return undefined;
    const mq = matchMedia('(prefers-reduced-motion: reduce)');
    let raf = 0;
    const update = () => {
      raf = 0;
      if (mq.matches) {
        bg.style.transform = 'none';
        return;
      }
      const rect = stage.getBoundingClientRect();
      if (rect.bottom < 0 || rect.top > window.innerHeight) return;
      const offset = rect.top + rect.height / 2 - window.innerHeight / 2;
      const limit = rect.height * 0.18;
      const shift = Math.max(-limit, Math.min(limit, -offset * 0.25));
      bg.style.transform = `translate3d(0, ${shift.toFixed(1)}px, 0)`;
    };
    const schedule = () => {
      if (!raf) raf = requestAnimationFrame(update);
    };
    update();
    window.addEventListener('scroll', schedule, { passive: true });
    window.addEventListener('resize', schedule);
    mq.addEventListener('change', schedule);
    return () => {
      window.removeEventListener('scroll', schedule);
      window.removeEventListener('resize', schedule);
      mq.removeEventListener('change', schedule);
      if (raf) cancelAnimationFrame(raf);
    };
  }, []);

  return (
    <div className={`scenic-stage ${className}`.trim()} ref={stageRef}>
      <div className="scenic-bg" ref={bgRef} aria-hidden="true" />
      {children}
    </div>
  );
}
