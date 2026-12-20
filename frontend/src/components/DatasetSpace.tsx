import { useEffect, useMemo, useState } from 'react';
import { Check, CheckCircle2, Database, Download, Loader2, RefreshCw, Trash2 } from 'lucide-react';
import type { DatasetSample, DatasetStats, LangCode } from '../types/scanflow';
import { LANG_FILTER_OPTIONS } from '../utils/lang';
import {
  deleteDatasetSample,
  fetchDatasetStats,
  getDatasetExportUrl,
  syncManualEditsToDataset,
  updateDatasetSample,
} from '../services/api';
import { AutoCollectorTab } from './AutoCollectorTab';

export type DatasetTab = 'crops' | 'auto-collector';

const PAGE_SIZE = 50;

interface DatasetSpaceProps {
  initialTab?: DatasetTab;
  onNotify: (title: string, description: string, variant?: 'info' | 'success' | 'warning' | 'error') => void;
  onLog: (source: string, message: string, level?: 'info' | 'success' | 'warn' | 'error') => void;
}

export function DatasetSpace({ initialTab = 'crops', onNotify, onLog }: DatasetSpaceProps) {
  const [activeTab, setActiveTab] = useState<DatasetTab>(initialTab);
  const [stats, setStats] = useState<DatasetStats | null>(null);
  const [loading, setLoading] = useState(true);
  const [langFilter, setLangFilter] = useState<'ALL' | LangCode>('ALL');
  const [visibleCount, setVisibleCount] = useState(PAGE_SIZE);
  const [draftTexts, setDraftTexts] = useState<Record<string, string>>({});
  const [savingId, setSavingId] = useState<string | null>(null);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [syncingEdits, setSyncingEdits] = useState(false);

  useEffect(() => {
    setActiveTab(initialTab);
  }, [initialTab]);

  const loadStats = async () => {
    setLoading(true);
    try {
      const data = await fetchDatasetStats();
      setStats(data);
      const map: Record<string, string> = {};
      data.samples.forEach((s) => {
        map[s.id] = s.ground_truth;
      });
      setDraftTexts(map);
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Unable to load OCR dataset stats.';
      onLog('Dataset', msg, 'error');
      onNotify('Dataset Error', msg, 'error');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadStats();
  }, []);

  useEffect(() => {
    setVisibleCount(PAGE_SIZE);
  }, [langFilter]);

  const visibleSamples = useMemo(() => {
    if (!stats) return [];
    if (langFilter === 'ALL') return stats.samples;
    return stats.samples.filter((s) => s.lang === langFilter);
  }, [langFilter, stats]);

  const paginatedSamples = useMemo(
    () => visibleSamples.slice(0, visibleCount),
    [visibleSamples, visibleCount]
  );

  const handleSaveGroundTruth = async (sample: DatasetSample) => {
    const gt = (draftTexts[sample.id] ?? sample.ground_truth).trim();
    if (!gt) return;
    setSavingId(sample.id);
    try {
      await updateDatasetSample(sample.id, gt);
      setStats((prev) =>
        prev
          ? {
              ...prev,
              verified_count: prev.samples.filter((s) => s.id === sample.id || s.verified).length,
              samples: prev.samples.map((s) =>
                s.id === sample.id ? { ...s, ground_truth: gt, verified: true } : s
              ),
            }
          : prev
      );
      onLog('Dataset', `Sample ${sample.id} Ground Truth vérifié.`, 'success');
      onNotify('Sample Verified', `Updated ground truth for ${sample.series} (${sample.chapter}).`, 'success');
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Unable to save ground truth.';
      onLog('Dataset', msg, 'error');
      onNotify('Save failed', msg, 'error');
    } finally {
      setSavingId(null);
    }
  };

  const handleDeleteSample = async (sample: DatasetSample) => {
    setDeletingId(sample.id);
    try {
      await deleteDatasetSample(sample.id);
      setStats((prev) => {
        if (!prev) return prev;
        const nextSamples = prev.samples.filter((s) => s.id !== sample.id);
        const nextByLang = { ...prev.by_lang };
        if (sample.lang === 'KR' || sample.lang === 'EN') {
          nextByLang[sample.lang] = Math.max(0, nextByLang[sample.lang] - 1);
        } else if (sample.lang === 'ZH') {
          nextByLang.CN = Math.max(0, nextByLang.CN - 1);
        }
        return {
          ...prev,
          total_crops: Math.max(0, prev.total_crops - 1),
          verified_count: Math.max(0, prev.verified_count - (sample.verified ? 1 : 0)),
          by_lang: nextByLang,
          samples: nextSamples,
        };
      });
      setConfirmDeleteId(null);
      onNotify('Sample deleted', 'Removed bubble crop from training dataset.', 'info');
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Unable to delete sample.';
      onLog('Dataset', msg, 'error');
      onNotify('Delete failed', msg, 'error');
    } finally {
      setDeletingId(null);
    }
  };

  const handleSyncManualEdits = async () => {
    setSyncingEdits(true);
    try {
      const res = await syncManualEditsToDataset();
      const msg = `${res.exported} paire(s) manuelle(s) détectée(s), ${res.added} ajoutée(s) (${res.total_pairs} au total dans pairs.jsonl).`;
      onLog('Dataset', `Sync corrections manuelles: ${msg}`, 'success');
      onNotify('Corrections synchronisées', msg, 'success');
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Erreur lors de la synchronisation.';
      onLog('Dataset', msg, 'error');
      onNotify('Échec sync corrections', msg, 'error');
    } finally {
      setSyncingEdits(false);
    }
  };

  const handleExportDataset = () => {
    if (!stats) return;
    window.location.href = getDatasetExportUrl();
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
        <div>
          <h1 className="text-xl sm:text-2xl font-bold tracking-tight text-slate-900 dark:text-white">
            OCR & Training Dataset Studio
          </h1>
          <p className="text-xs sm:text-sm text-slate-500 dark:text-slate-400 mt-0.5">
            {activeTab === 'crops'
              ? 'Curate verified bubble crops and ground-truth transcripts to fine-tune local PaddleOCR / MangaOCR models.'
              : 'Multi-series queue: extract chapters, run OCR, and pack compressed WebP + JSON ZIP archives.'}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2 self-start sm:self-auto">
          <div className="inline-flex p-1 rounded-lg bg-slate-200/70 dark:bg-[#131722] border border-slate-200 dark:border-[#23293a]">
            <button
              type="button"
              onClick={() => setActiveTab('crops')}
              className={`px-3 py-1.5 text-xs font-semibold rounded-md transition-colors whitespace-nowrap ${
                activeTab === 'crops'
                  ? 'bg-white dark:bg-[#22293e] text-slate-900 dark:text-white shadow-xs'
                  : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white'
              }`}
            >
              OCR Crops Dataset
            </button>
            <button
              type="button"
              onClick={() => setActiveTab('auto-collector')}
              className={`px-3 py-1.5 text-xs font-semibold rounded-md transition-colors whitespace-nowrap ${
                activeTab === 'auto-collector'
                  ? 'bg-white dark:bg-[#22293e] text-slate-900 dark:text-white shadow-xs'
                  : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white'
              }`}
            >
              Auto-Collector
            </button>
          </div>

          {activeTab === 'crops' && (
            <>
              <button
                type="button"
                disabled={syncingEdits}
                onClick={() => void handleSyncManualEdits()}
                title="Exporter les paires (src, ar) modifiées manuellement (edited_by == 'user') vers pairs.jsonl"
                className="inline-flex items-center gap-2 px-3.5 py-2 rounded-lg border border-emerald-500/40 bg-emerald-500/10 hover:bg-emerald-500/20 text-emerald-700 dark:text-emerald-300 text-xs font-semibold disabled:opacity-50 whitespace-nowrap transition-colors"
              >
                {syncingEdits ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                ) : (
                  <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
                )}
                <span>Sync corrections manuelles → Dataset</span>
              </button>
              <button
                type="button"
                onClick={handleExportDataset}
                className="inline-flex items-center gap-2 px-4 py-2 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-semibold whitespace-nowrap"
              >
                <Download className="h-3.5 w-3.5" aria-hidden="true" />
                <span>Export Dataset</span>
              </button>
            </>
          )}
        </div>
      </div>

      {activeTab === 'auto-collector' ? (
        <AutoCollectorTab onNotify={onNotify} onLog={onLog} />
      ) : (
        <>
          {/* Stats Strip */}
      {stats && (
        <section className="grid grid-cols-2 lg:grid-cols-4 gap-4">
          <div className="rounded-xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] p-4">
            <div className="text-xs text-slate-500 dark:text-slate-400">Collected Crops</div>
            <div className="mt-1 text-2xl font-bold font-mono-tabular text-slate-900 dark:text-white">
              {stats.total_crops}
            </div>
            <div className="mt-1 text-[11px] text-emerald-600 dark:text-emerald-400 font-mono-tabular">
              {stats.verified_count} verified ground truth
            </div>
          </div>

          <div className="rounded-xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] p-4">
            <div className="text-xs text-slate-500 dark:text-slate-400">Indexed Chapters</div>
            <div className="mt-1 text-2xl font-bold font-mono-tabular text-slate-900 dark:text-white">
              {stats.total_chapters}
            </div>
            <div className="mt-1 text-[11px] text-slate-500 dark:text-slate-400">
              Active workspace folders
            </div>
          </div>

          <div className="rounded-xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] p-4">
            <div className="text-xs text-slate-500 dark:text-slate-400">Korean / Chinese</div>
            <div className="mt-1 text-2xl font-bold font-mono-tabular text-slate-900 dark:text-white">
              {stats.by_lang.KR} <span className="text-slate-400 text-base">/</span> {stats.by_lang.CN}
            </div>
            <div className="mt-1 text-[11px] text-slate-500 dark:text-slate-400">
              KR Manhwa · CN Manhua crops
            </div>
          </div>

          <div className="rounded-xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] p-4">
            <div className="text-xs text-slate-500 dark:text-slate-400">English Crops</div>
            <div className="mt-1 text-2xl font-bold font-mono-tabular text-slate-900 dark:text-white">
              {stats.by_lang.EN}
            </div>
            <div className="mt-1 text-[11px] text-slate-500 dark:text-slate-400">
              Webtoons EN & MangaDex
            </div>
          </div>
        </section>
      )}

      {/* Filter Bar */}
      <div className="flex items-center justify-between gap-3">
        <div className="inline-flex p-1 rounded-lg bg-slate-200/70 dark:bg-[#131722] border border-slate-200 dark:border-[#23293a]">
          {LANG_FILTER_OPTIONS.map((lang) => (
            <button
              key={lang}
              type="button"
              onClick={() => setLangFilter(lang)}
              className={`px-3 py-1 text-xs font-semibold rounded-md transition-colors ${
                langFilter === lang
                  ? 'bg-white dark:bg-[#22293e] text-slate-900 dark:text-white shadow-xs'
                  : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white'
              }`}
            >
              {lang === 'ALL' ? 'All Languages' : lang}
            </button>
          ))}
        </div>

        <span className="text-xs font-mono-tabular text-slate-500 dark:text-slate-400">
          Showing {paginatedSamples.length} / {visibleSamples.length} crops
        </span>
      </div>

      {/* Visual Grid of Bubble Crops */}
      {loading ? (
        <div className="p-12 text-center text-xs text-slate-500">Loading OCR crops...</div>
      ) : visibleSamples.length === 0 ? (
        <div className="rounded-xl border border-dashed border-slate-300 dark:border-[#23293a] p-14 text-center">
          <Database className="h-8 w-8 mx-auto text-slate-400 mb-2" aria-hidden="true" />
          <p className="text-xs text-slate-500 dark:text-slate-400">
            No crops found for this filter. Use "+ Dataset" on any chapter in your Library to collect training crops.
          </p>
        </div>
      ) : (
        <>
        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4">
          {paginatedSamples.map((sample) => (
            <article
              key={sample.id}
              className="rounded-xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] overflow-hidden flex flex-col"
            >
              {/* Crop visual */}
              <div className="h-36 bg-slate-100 dark:bg-[#0b0d14] border-b border-slate-200 dark:border-[#23293a] flex items-center justify-center p-3 overflow-hidden">
                <img
                  src={sample.crop_url}
                  alt={`OCR crop ${sample.id}`}
                  loading="lazy"
                  decoding="async"
                  referrerPolicy="no-referrer"
                  className="max-h-full max-w-full object-contain rounded shadow-sm"
                />
              </div>

              {/* Ground truth editor */}
              <div className="p-4 space-y-3 flex-1 flex flex-col justify-between">
                <div className="space-y-2">
                  <div className="flex items-center justify-between text-[11px] text-slate-500 dark:text-slate-400">
                    <span className="truncate font-medium">
                      {sample.series} · {sample.chapter}
                    </span>
                    <span className="font-mono-tabular shrink-0 ml-2">
                      {sample.lang} · {Math.round(sample.confidence * 100)}%
                    </span>
                  </div>

                  <label className="block">
                    <span className="text-[10px] font-semibold text-slate-500 dark:text-slate-400">
                      Ground Truth Transcript
                    </span>
                    <input
                      type="text"
                      value={draftTexts[sample.id] ?? sample.ground_truth}
                      onChange={(e) =>
                        setDraftTexts((prev) => ({ ...prev, [sample.id]: e.target.value }))
                      }
                      className="mt-1 w-full px-2.5 py-1.5 text-xs rounded-lg border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0b0d14] text-slate-900 dark:text-white focus:outline-none focus:ring-2 focus:ring-indigo-500/40"
                    />
                  </label>
                </div>

                <div className="flex items-center justify-between pt-1">
                  <span
                    className={`inline-flex items-center gap-1 text-[11px] font-semibold ${
                      sample.verified
                        ? 'text-emerald-600 dark:text-emerald-400'
                        : 'text-amber-600 dark:text-amber-400'
                    }`}
                  >
                    <CheckCircle2 className="h-3.5 w-3.5" aria-hidden="true" />
                    <span>{sample.verified ? 'Verified' : 'Needs Check'}</span>
                  </span>

                  <div className="flex items-center gap-1.5">
                    <button
                      type="button"
                      disabled={savingId === sample.id}
                      onClick={() => handleSaveGroundTruth(sample)}
                      className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-[11px] font-semibold disabled:opacity-50"
                    >
                      {savingId === sample.id ? (
                        <Loader2 className="h-3 w-3 animate-spin" />
                      ) : (
                        <Check className="h-3 w-3" />
                      )}
                      <span>Save GT</span>
                    </button>
                    {confirmDeleteId === sample.id ? (
                      <div className="inline-flex items-center gap-1">
                        <button
                          type="button"
                          disabled={deletingId === sample.id}
                          onClick={() => void handleDeleteSample(sample)}
                          className="px-2 py-1 rounded-md bg-rose-600 hover:bg-rose-500 text-white text-[10px] font-bold disabled:opacity-50"
                        >
                          {deletingId === sample.id ? '...' : 'Oui'}
                        </button>
                        <button
                          type="button"
                          disabled={deletingId === sample.id}
                          onClick={() => setConfirmDeleteId(null)}
                          className="px-2 py-1 rounded-md bg-slate-200 dark:bg-[#23293a] text-slate-700 dark:text-slate-200 text-[10px] font-semibold"
                        >
                          Non
                        </button>
                      </div>
                    ) : (
                      <button
                        type="button"
                        onClick={() => setConfirmDeleteId(sample.id)}
                        aria-label={`Delete dataset sample ${sample.id}`}
                        className="p-1.5 rounded-lg text-slate-400 hover:text-rose-500 hover:bg-rose-500/10 transition-colors"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    )}
                  </div>
                </div>
              </div>
            </article>
          ))}
        </div>
        {visibleSamples.length > visibleCount && (
          <div className="flex justify-center pt-2">
            <button
              type="button"
              onClick={() => setVisibleCount((prev) => prev + PAGE_SIZE)}
              className="px-4 py-2 rounded-lg border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] text-xs font-semibold text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-[#1a2030] transition-colors"
            >
              Charger plus (+{PAGE_SIZE} · {visibleSamples.length - visibleCount} restants)
            </button>
          </div>
        )}
        </>
      )}
        </>
      )}
    </div>
  );
}
