import { useState } from 'react';
import {
  ArrowLeft,
  ArrowRight,
  Columns2,
  ZoomIn,
  ZoomOut,
} from 'lucide-react';
import type { CaptureDetail } from '../../types/scanflow';
import { SplitCurtainViewer } from '../SplitCurtainViewer';

export interface SingleViewProps {
  detail: CaptureDetail;
  activePageIdx: number;
  onChangePageIdx: (updater: number | ((prev: number) => number)) => void;
  effectiveArabic: boolean;
}

export function SingleView({
  detail,
  activePageIdx,
  onChangePageIdx,
  effectiveArabic,
}: SingleViewProps) {
  const [singleZoom, setSingleZoom] = useState(100);
  const [singleFit, setSingleFit] = useState<'width' | 'height'>('width');
  const [singleCurtain, setSingleCurtain] = useState(false);

  return (
    /* Mode 4: Single-Page Reader */
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-2.5 rounded-xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] text-xs">
        <div className="flex items-center gap-2">
          <button
            type="button"
            disabled={activePageIdx <= 0}
            onClick={() => onChangePageIdx((p) => Math.max(0, p - 1))}
            className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-[#23293a] hover:bg-slate-100 dark:hover:bg-[#1a2030] disabled:opacity-40"
          >
            <ArrowLeft className="h-3.5 w-3.5" />
            <span>Prev</span>
          </button>
          <span className="font-mono-tabular font-semibold px-2 text-slate-900 dark:text-white">
            {activePageIdx + 1} / {detail.images.length}
          </span>
          <button
            type="button"
            disabled={activePageIdx >= detail.images.length - 1}
            onClick={() => onChangePageIdx((p) => Math.min(detail.images.length - 1, p + 1))}
            className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-[#23293a] hover:bg-slate-100 dark:hover:bg-[#1a2030] disabled:opacity-40"
          >
            <span>Next</span>
            <ArrowRight className="h-3.5 w-3.5" />
          </button>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => setSingleZoom((z) => Math.max(50, z - 15))}
            aria-label="Zoom out"
            className="p-1.5 rounded-lg border border-slate-200 dark:border-[#23293a] hover:bg-slate-100 dark:hover:bg-[#1a2030]"
          >
            <ZoomOut className="h-3.5 w-3.5" />
          </button>
          <span className="font-mono-tabular w-10 text-center">{singleZoom}%</span>
          <button
            type="button"
            onClick={() => setSingleZoom((z) => Math.min(180, z + 15))}
            aria-label="Zoom in"
            className="p-1.5 rounded-lg border border-slate-200 dark:border-[#23293a] hover:bg-slate-100 dark:hover:bg-[#1a2030]"
          >
            <ZoomIn className="h-3.5 w-3.5" />
          </button>

          <button
            type="button"
            onClick={() => setSingleFit((f) => (f === 'width' ? 'height' : 'width'))}
            className="px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-[#23293a] font-medium hover:bg-slate-100 dark:hover:bg-[#1a2030] whitespace-nowrap"
          >
            Fit: {singleFit === 'width' ? 'Width' : 'Height'}
          </button>

          {detail.images[activePageIdx]?.translated_url && (
            <button
              type="button"
              onClick={() => setSingleCurtain((c) => !c)}
              className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg border font-semibold whitespace-nowrap ${
                singleCurtain
                  ? 'border-indigo-500 bg-indigo-500/15 text-indigo-600 dark:text-indigo-300'
                  : 'border-slate-200 dark:border-[#23293a] text-slate-700 dark:text-slate-200'
              }`}
            >
              <Columns2 className="h-3.5 w-3.5" />
              <span>Split Curtain</span>
            </button>
          )}
        </div>
      </div>

      <div className="rounded-xl border border-slate-200 dark:border-[#23293a] bg-slate-950/5 dark:bg-[#07090e] p-6 flex justify-center overflow-auto max-h-[calc(100vh-260px)]">
        {detail.images[activePageIdx] && (
          <div
            style={{
              width: singleFit === 'width' ? `${Math.round(singleZoom * 0.72)}%` : 'auto',
            }}
          >
            {singleCurtain && detail.images[activePageIdx].translated_url ? (
              <SplitCurtainViewer
                originalUrl={detail.images[activePageIdx].url}
                translatedUrl={detail.images[activePageIdx].translated_url!}
                alt={`Page ${activePageIdx + 1}`}
                className="rounded-lg shadow-2xl"
              />
            ) : (
              <img
                src={
                  effectiveArabic && detail.images[activePageIdx].translated_url
                    ? detail.images[activePageIdx].translated_url
                    : detail.images[activePageIdx].url
                }
                alt={`Page ${activePageIdx + 1}`}
                referrerPolicy="no-referrer"
                style={singleFit === 'height' ? { maxHeight: `${Math.round(singleZoom * 0.72)}vh` } : undefined}
                className="w-full h-auto block rounded-lg shadow-2xl"
              />
            )}
          </div>
        )}
      </div>
    </div>
  );
}
