import React, { useEffect, useState } from 'react';

interface LiveThinkingStatusProps {
  text: string;
}

const CHAR_INTERVAL_MS = 30;
const HOLD_BEFORE_RETYPE_MS = 2200;

export const LiveThinkingStatus: React.FC<LiveThinkingStatusProps> = ({ text }) => {
  const [charIndex, setCharIndex] = useState<number>(0);
  const [reducedMotion, setReducedMotion] = useState<boolean>(false);

  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
      return;
    }
    const mq = window.matchMedia('(prefers-reduced-motion: reduce)');
    setReducedMotion(mq.matches);
    const handler = (e: MediaQueryListEvent) => setReducedMotion(e.matches);
    if (typeof mq.addEventListener === 'function') {
      mq.addEventListener('change', handler);
      return () => mq.removeEventListener('change', handler);
    }
    return undefined;
  }, []);

  useEffect(() => {
    if (reducedMotion || !text) {
      setCharIndex(text.length);
      return;
    }

    setCharIndex(0);
    let current = 0;
    let stepTimer: number | undefined;
    let holdTimer: number | undefined;
    let cancelled = false;

    const tick = () => {
      if (cancelled) return;
      if (current < text.length) {
        current += 1;
        setCharIndex(current);
        stepTimer = window.setTimeout(tick, CHAR_INTERVAL_MS);
      } else {
        holdTimer = window.setTimeout(() => {
          if (cancelled) return;
          current = 0;
          setCharIndex(0);
          stepTimer = window.setTimeout(tick, CHAR_INTERVAL_MS);
        }, HOLD_BEFORE_RETYPE_MS);
      }
    };

    stepTimer = window.setTimeout(tick, CHAR_INTERVAL_MS);

    return () => {
      cancelled = true;
      if (stepTimer !== undefined) window.clearTimeout(stepTimer);
      if (holdTimer !== undefined) window.clearTimeout(holdTimer);
    };
  }, [text, reducedMotion]);

  const displayedText = reducedMotion ? text : text.slice(0, charIndex);

  return (
    <div className="flex w-full items-center gap-2.5" aria-live="polite">
      {/* Compact modern orbital spinner */}
      <svg
        viewBox="0 0 20 20"
        fill="none"
        aria-hidden="true"
        className="h-4 w-4 shrink-0 animate-spin"
      >
        <circle
          cx="10"
          cy="10"
          r="7.5"
          stroke="#ffd7b0"
          strokeWidth="2.4"
        />
        <path
          d="M10 2.5A7.5 7.5 0 0 1 17.5 10"
          stroke="#ff7a00"
          strokeWidth="2.4"
          strokeLinecap="round"
        />
      </svg>

      <span className="min-w-0 text-[13.5px] font-semibold leading-snug tracking-[-0.01em] text-[#111827]">
        <span className="live-thinking-shimmer">{displayedText}</span>
        {!reducedMotion && (
          <span
            aria-hidden="true"
            className="live-thinking-caret ml-[2px] inline-block h-[14px] w-[2px] rounded-full bg-[#ff7a00] align-[-2px]"
          />
        )}
      </span>
    </div>
  );
};
