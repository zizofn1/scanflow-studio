import { useRef, useState } from 'react';
import { MoveHorizontal } from 'lucide-react';

interface SplitCurtainViewerProps {
  originalUrl: string;
  translatedUrl: string;
  alt: string;
  className?: string;
}

export function SplitCurtainViewer({
  originalUrl,
  translatedUrl,
  alt,
  className = '',
}: SplitCurtainViewerProps) {
  const [splitPct, setSplitPct] = useState(50);
  const containerRef = useRef<HTMLDivElement | null>(null);
  const draggingRef = useRef(false);

  const updateFromClientX = (clientX: number) => {
    const el = containerRef.current;
    if (!el) return;
    const rect = el.getBoundingClientRect();
    const pct = ((clientX - rect.left) / rect.width) * 100;
    setSplitPct(Math.max(4, Math.min(96, pct)));
  };

  return (
    <div
      ref={containerRef}
      onPointerDown={(e) => {
        draggingRef.current = true;
        (e.currentTarget as HTMLDivElement).setPointerCapture(e.pointerId);
        updateFromClientX(e.clientX);
      }}
      onPointerMove={(e) => {
        if (!draggingRef.current) return;
        updateFromClientX(e.clientX);
      }}
      onPointerUp={() => {
        draggingRef.current = false;
      }}
      onPointerCancel={() => {
        draggingRef.current = false;
      }}
      className={`relative select-none overflow-hidden cursor-ew-resize ${className}`}
    >
      {/* Base layer: Arabic Translated */}
      <img
        src={translatedUrl}
        alt={`${alt} (Arabic Typeset)`}
        loading="lazy"
        decoding="async"
        referrerPolicy="no-referrer"
        draggable={false}
        className="w-full h-auto block"
      />

      {/* Clipped overlay: Original Source */}
      <div
        className="absolute inset-0 overflow-hidden"
        style={{ clipPath: `inset(0 ${100 - splitPct}% 0 0)` }}
      >
        <img
          src={originalUrl}
          alt={`${alt} (Original)`}
          loading="lazy"
          decoding="async"
          referrerPolicy="no-referrer"
          draggable={false}
          className="w-full h-full object-cover block"
        />
      </div>

      {/* Labels */}
      <div className="pointer-events-none absolute top-3 left-3 px-2 py-0.5 rounded bg-black/70 text-[11px] font-semibold text-white backdrop-blur-xs">
        Original
      </div>
      <div className="pointer-events-none absolute top-3 right-3 px-2 py-0.5 rounded bg-indigo-600/90 text-[11px] font-semibold text-white backdrop-blur-xs font-arabic">
        العربية (AR)
      </div>

      {/* Curtain divider & handle */}
      <div
        className="pointer-events-none absolute inset-y-0 w-0.5 bg-white shadow-[0_0_12px_rgba(0,0,0,0.65)]"
        style={{ left: `${splitPct}%` }}
      >
        <div className="absolute top-1/2 -translate-y-1/2 -translate-x-1/2 h-9 w-9 rounded-full bg-white text-slate-900 shadow-lg flex items-center justify-center border border-slate-200">
          <MoveHorizontal className="h-4 w-4" aria-hidden="true" />
        </div>
      </div>

      {/* Accessible range control */}
      <input
        type="range"
        min={4}
        max={96}
        value={Math.round(splitPct)}
        onChange={(e) => setSplitPct(Number(e.target.value))}
        aria-label="Compare Original and Arabic translation split slider"
        className="sr-only"
      />
    </div>
  );
}
