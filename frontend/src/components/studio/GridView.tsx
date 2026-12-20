import { useEffect, useState } from 'react';
import { Maximize2, X } from 'lucide-react';
import type { CaptureDetail } from '../../types/scanflow';
import { getCaptureThumbUrl } from '../../services/api';

export interface GridViewProps {
  detail: CaptureDetail;
  effectiveArabic: boolean;
  lightboxIdx: number | null;
  onChangeLightboxIdx: (idx: number | null) => void;
  onEditPage: (pageIdx: number) => void;
}

export function GridView({
  detail,
  effectiveArabic,
  lightboxIdx,
  onChangeLightboxIdx,
  onEditPage,
}: GridViewProps) {
  const [selectedGridPages, setSelectedGridPages] = useState<number[]>([]);
  const [hideSmallAds, setHideSmallAds] = useState(false);

  useEffect(() => {
    setSelectedGridPages([]);
  }, [detail.folder]);

  return (
    /* Mode 3: Grid Overview */
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-2.5 rounded-xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] text-xs">
        <div className="flex items-center gap-3">
          <span className="font-semibold text-slate-800 dark:text-slate-200 font-mono-tabular">
            {selectedGridPages.length} / {detail.images.length} selected
          </span>
          <button
            type="button"
            onClick={() =>
              setSelectedGridPages(
                selectedGridPages.length === detail.images.length
                  ? []
                  : detail.images.map((_, i) => i)
              )
            }
            className="text-indigo-600 dark:text-indigo-400 font-semibold hover:underline"
          >
            {selectedGridPages.length === detail.images.length ? 'Clear' : 'Select All'}
          </button>
        </div>

        <label className="inline-flex items-center gap-2 text-slate-600 dark:text-slate-300 cursor-pointer">
          <input
            type="checkbox"
            checked={hideSmallAds}
            onChange={(e) => setHideSmallAds(e.target.checked)}
            className="h-3.5 w-3.5 rounded text-indigo-600"
          />
          <span>Filter small icons / ads (&lt;250px)</span>
        </label>
      </div>

      <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5 gap-4">
        {detail.images.map((img, idx) => {
          if (hideSmallAds && (img.isSmallAd || (img.height && img.height < 250))) return null;
          const isSelected = selectedGridPages.includes(idx);
          const src = effectiveArabic && img.translated_url ? img.translated_url : img.url;
          return (
            <div
              key={`${img.filename}-${idx}`}
              className={`rounded-xl border overflow-hidden bg-white dark:bg-[#131722] transition-all ${
                isSelected
                  ? 'border-indigo-500 ring-2 ring-indigo-500/30'
                  : 'border-slate-200 dark:border-[#23293a]'
              }`}
            >
              <div className="relative aspect-[3/4] bg-slate-100 dark:bg-[#0b0d14] overflow-hidden">
                <img
                  src={getCaptureThumbUrl(src, 360)}
                  alt={`Page ${idx + 1}`}
                  loading="lazy"
                  decoding="async"
                  referrerPolicy="no-referrer"
                  className="w-full h-full object-cover"
                />
                <button
                  type="button"
                  onClick={() => onChangeLightboxIdx(idx)}
                  aria-label={`Zoom page ${idx + 1}`}
                  className="absolute bottom-2 right-2 p-1.5 rounded-lg bg-black/70 text-white hover:bg-indigo-600 transition-colors"
                >
                  <Maximize2 className="h-3.5 w-3.5" />
                </button>
              </div>

              <div className="px-3 py-2 flex items-center justify-between gap-2 text-xs">
                <label className="inline-flex items-center gap-2 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={isSelected}
                    onChange={() =>
                      setSelectedGridPages((prev) =>
                        prev.includes(idx) ? prev.filter((p) => p !== idx) : [...prev, idx]
                      )
                    }
                    className="h-3.5 w-3.5 rounded text-indigo-600"
                  />
                  <span className="font-mono-tabular font-semibold text-slate-800 dark:text-slate-200">
                    Page {idx + 1}
                  </span>
                </label>
                <button
                  type="button"
                  onClick={() => onEditPage(idx)}
                  className="text-[11px] font-semibold text-indigo-600 dark:text-indigo-400 hover:underline"
                >
                  Edit
                </button>
              </div>
            </div>
          );
        })}
      </div>

      {/* Lightbox Zoom Modal */}
      {lightboxIdx !== null && detail.images[lightboxIdx] && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label={`Page ${lightboxIdx + 1} zoom preview`}
          className="fixed inset-0 z-50 bg-black/85 backdrop-blur-sm flex items-center justify-center p-4"
          onClick={() => onChangeLightboxIdx(null)}
        >
          <div
            className="relative max-w-4xl max-h-[90vh] overflow-auto rounded-xl"
            onClick={(e) => e.stopPropagation()}
          >
            <button
              type="button"
              onClick={() => onChangeLightboxIdx(null)}
              aria-label="Close lightbox"
              className="fixed top-5 right-5 p-2 rounded-full bg-white/15 hover:bg-white/25 text-white"
            >
              <X className="h-5 w-5" />
            </button>
            <img
              src={
                effectiveArabic && detail.images[lightboxIdx].translated_url
                  ? detail.images[lightboxIdx].translated_url
                  : detail.images[lightboxIdx].url
              }
              alt={`Zoomed page ${lightboxIdx + 1}`}
              decoding="async"
              referrerPolicy="no-referrer"
              className="max-h-[88vh] w-auto rounded-lg shadow-2xl"
            />
          </div>
        </div>
      )}
    </div>
  );
}
