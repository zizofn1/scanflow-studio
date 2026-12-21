import { useEffect, useMemo, useState } from 'react';
import { AlertTriangle, Check, CheckCircle2, Database, Download, Loader2, RefreshCw, Trash2 } from 'lucide-react';
import type {
  DatasetCategoryProgressResponse,
  DatasetSample,
  DatasetStats,
  LangCode,
} from '../types/scanflow';
import { LANG_FILTER_OPTIONS } from '../utils/lang';
import {
  DATASET_CATEGORIES,
  getCategoryMeta,
  normalizeCategoryId,
  UNCATEGORIZED_ID,
  UNCATEGORIZED_LABEL,
  type CategoryFilterValue,
} from '../utils/categories';
import {
  deleteDatasetSample,
  fetchDatasetCategoryProgress,
  fetchDatasetStats,
  getDatasetExportUrl,
  syncManualEditsToDataset,
  updateDatasetSample,
} from '../services/api';
import { AutoCollectorTab } from './AutoCollectorTab';
import { useAutoCollector } from '../hooks/useAutoCollector';

export type DatasetTab = 'crops' | 'quotas' | 'auto-collector';

const PAGE_SIZE = 50;

interface DatasetSpaceProps {
  initialTab?: DatasetTab;
  onNotify: (title: string, description: string, variant?: 'info' | 'success' | 'warning' | 'error') => void;
  onLog: (source: string, message: string, level?: 'info' | 'success' | 'warn' | 'error') => void;
}

export function DatasetSpace({ initialTab = 'crops', onNotify, onLog }: DatasetSpaceProps) {
  const { isRunning: acRunning, isSampling: acSampling } = useAutoCollector();
  const [activeTab, setActiveTab] = useState<DatasetTab>(initialTab);
  const [stats, setStats] = useState<DatasetStats | null>(null);
  const [loading, setLoading] = useState(true);
  const [langFilter, setLangFilter] = useState<'ALL' | LangCode>('ALL');
  const [categoryFilter, setCategoryFilter] = useState<CategoryFilterValue>('ALL');
  const [quotaData, setQuotaData] = useState<DatasetCategoryProgressResponse | null>(null);
  const [quotaLoading, setQuotaLoading] = useState(false);
  const [quotaSource, setQuotaSource] = useState<'library' | 'dataset'>('dataset');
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

  const loadQuotaProgress = async () => {
    setQuotaLoading(true);
    try {
      const data = await fetchDatasetCategoryProgress();
      setQuotaData(data);
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Unable to load category quota progress.';
      onLog('Dataset', msg, 'error');
      onNotify('Quota Error', msg, 'error');
    } finally {
      setQuotaLoading(false);
    }
  };

  useEffect(() => {
    loadStats();
    void loadQuotaProgress();
  }, []);

  useEffect(() => {
    setVisibleCount(PAGE_SIZE);
  }, [langFilter, categoryFilter]);

  const visibleSamples = useMemo(() => {
    if (!stats) return [];
    return stats.samples.filter((s) => {
      if (langFilter !== 'ALL' && s.lang !== langFilter) return false;
      if (categoryFilter !== 'ALL') {
        const norm = normalizeCategoryId(s.category);
        if (categoryFilter === UNCATEGORIZED_ID) {
          if (norm !== '') return false;
        } else if (norm !== categoryFilter) {
          return false;
        }
      }
      return true;
    });
  }, [langFilter, categoryFilter, stats]);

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
              onClick={() => {
                setActiveTab('quotas');
                void loadQuotaProgress();
              }}
              className={`px-3 py-1.5 text-xs font-semibold rounded-md transition-colors whitespace-nowrap ${
                activeTab === 'quotas'
                  ? 'bg-white dark:bg-[#22293e] text-slate-900 dark:text-white shadow-xs'
                  : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white'
              }`}
            >
              Suivi Catégories (1000 ch)
            </button>
            <button
              type="button"
              onClick={() => setActiveTab('auto-collector')}
              className={`inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold rounded-md transition-colors whitespace-nowrap ${
                activeTab === 'auto-collector'
                  ? 'bg-white dark:bg-[#22293e] text-slate-900 dark:text-white shadow-xs'
                  : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white'
              }`}
            >
              {(acRunning || acSampling) && (
                <span className="h-1.5 w-1.5 rounded-full bg-emerald-500 animate-pulse" aria-hidden="true" />
              )}
              <span>Auto-Collector</span>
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
      ) : activeTab === 'quotas' ? (
        <section className="rounded-xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] p-5 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h2 className="text-sm font-bold text-slate-900 dark:text-white">
                Suivi Catégories (Plan 1 000 chapitres — 200 séries × 5 ch)
              </h2>
              <p className="text-xs text-slate-500 dark:text-slate-400 mt-0.5">
                Progression par catégorie et par langue (KR / CN / EN) vs objectifs par défaut.
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <div className="inline-flex p-1 rounded-lg bg-slate-200/70 dark:bg-[#0b0d14] border border-slate-200 dark:border-[#23293a]">
                <button
                  type="button"
                  onClick={() => setQuotaSource('library')}
                  className={`px-2.5 py-1 text-xs font-semibold rounded-md transition-colors ${
                    quotaSource === 'library'
                      ? 'bg-white dark:bg-[#22293e] text-slate-900 dark:text-white shadow-xs'
                      : 'text-slate-600 dark:text-slate-400'
                  }`}
                >
                  Bibliothèque (captures)
                </button>
                <button
                  type="button"
                  onClick={() => setQuotaSource('dataset')}
                  className={`px-2.5 py-1 text-xs font-semibold rounded-md transition-colors ${
                    quotaSource === 'dataset'
                      ? 'bg-white dark:bg-[#22293e] text-slate-900 dark:text-white shadow-xs'
                      : 'text-slate-600 dark:text-slate-400'
                  }`}
                >
                  Dataset
                </button>
              </div>
              <button
                type="button"
                disabled={quotaLoading}
                onClick={() => void loadQuotaProgress()}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border border-slate-200 dark:border-[#23293a] text-xs font-semibold text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-[#1a2030] disabled:opacity-50"
              >
                <RefreshCw className={`h-3.5 w-3.5 ${quotaLoading ? 'animate-spin' : ''}`} />
                <span>Actualiser</span>
              </button>
            </div>
          </div>

          {quotaData && (() => {
            const matrix = quotaSource === 'library' ? quotaData.library_matrix : quotaData.dataset_matrix;
            const srcTotals = quotaSource === 'library' ? quotaData.totals.library : quotaData.totals.dataset;
            const targets = quotaData.totals.targets;
            const uncatCount = srcTotals.uncategorized_chapters;
            const overallPct = Math.min(100, srcTotals.pct);

            return (
              <div className="space-y-4">
                <div className="rounded-lg border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0b0d14] p-3.5 space-y-2">
                  <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                    <span className="font-semibold text-slate-800 dark:text-slate-100">
                      Progression globale ({quotaSource === 'library' ? 'Bibliothèque' : 'Dataset'}) :{' '}
                      <span className="font-mono-tabular">{srcTotals.chapters.total} / {targets.total}</span> ch
                      {' · '}
                      <span className="font-mono-tabular text-slate-500 dark:text-slate-400">
                        {srcTotals.series.total} séries
                      </span>
                    </span>
                    <span className="font-mono-tabular font-bold text-indigo-600 dark:text-indigo-400">
                      {srcTotals.pct}%
                    </span>
                  </div>
                  <div className="h-2 w-full rounded-full bg-slate-200 dark:bg-[#1a2030] overflow-hidden">
                    <div
                      className="h-full rounded-full bg-indigo-600 transition-all"
                      style={{ width: `${overallPct}%` }}
                    />
                  </div>
                  {uncatCount > 0 && (
                    <div className="inline-flex items-center gap-1.5 text-[11px] font-semibold text-amber-700 dark:text-amber-300">
                      <AlertTriangle className="h-3.5 w-3.5" aria-hidden="true" />
                      <span>
                        {uncatCount} chapitre(s) &laquo; {UNCATEGORIZED_LABEL} &raquo; — assignez une catégorie pour les comptabiliser dans le quota.
                      </span>
                    </div>
                  )}
                </div>

                <div className="overflow-x-auto">
                  <table className="w-full text-xs border-collapse">
                    <thead>
                      <tr className="border-b border-slate-200 dark:border-[#23293a] text-left text-[11px] uppercase tracking-wider text-slate-500 dark:text-slate-400">
                        <th className="py-2 pr-3 font-semibold">Catégorie</th>
                        <th className="py-2 px-2 font-semibold text-center">KR</th>
                        <th className="py-2 px-2 font-semibold text-center">CN</th>
                        <th className="py-2 px-2 font-semibold text-center">EN</th>
                        <th className="py-2 px-2 font-semibold text-center">Total</th>
                        <th className="py-2 px-2 font-semibold text-center">Séries</th>
                        <th className="py-2 px-2 font-semibold text-center">Restant</th>
                        <th className="py-2 pl-3 font-semibold w-36">Progression</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-200/70 dark:divide-[#1f2536]">
                      {DATASET_CATEGORIES.map((cat) => {
                        const row = matrix[cat.id];
                        const cur = row?.chapters ?? { kr: 0, cn: 0, en: 0, total: 0 };
                        const ser = row?.series ?? { kr: 0, cn: 0, en: 0, total: 0 };
                        const pct = Math.min(100, Math.round((cur.total / Math.max(1, cat.targets.total)) * 100));
                        const rem = Math.max(0, cat.targets.total - cur.total);
                        return (
                          <tr key={cat.id} className="hover:bg-slate-50/70 dark:hover:bg-[#181d2b]">
                            <td className="py-2.5 pr-3 font-semibold text-slate-800 dark:text-slate-100 whitespace-nowrap">
                              <span className={`inline-flex items-center px-2 py-0.5 rounded border text-[11px] font-semibold ${cat.badgeClass}`}>
                                {cat.label}
                              </span>
                            </td>
                            <td className="py-2.5 px-2 text-center font-mono-tabular text-slate-700 dark:text-slate-200">
                              {cur.kr} <span className="text-slate-400">/ {cat.targets.kr}</span>
                            </td>
                            <td className="py-2.5 px-2 text-center font-mono-tabular text-slate-700 dark:text-slate-200">
                              {cur.cn} <span className="text-slate-400">/ {cat.targets.cn}</span>
                            </td>
                            <td className="py-2.5 px-2 text-center font-mono-tabular text-slate-700 dark:text-slate-200">
                              {cur.en} <span className="text-slate-400">/ {cat.targets.en}</span>
                            </td>
                            <td className="py-2.5 px-2 text-center font-mono-tabular font-bold text-slate-900 dark:text-white">
                              {cur.total} <span className="text-slate-400 font-normal">/ {cat.targets.total}</span>
                            </td>
                            <td className="py-2.5 px-2 text-center font-mono-tabular text-slate-500 dark:text-slate-400">
                              {ser.total}
                            </td>
                            <td className="py-2.5 px-2 text-center font-mono-tabular text-slate-600 dark:text-slate-300">
                              {rem}
                            </td>
                            <td className="py-2.5 pl-3">
                              <div className="flex items-center gap-2">
                                <div className="flex-1 h-1.5 rounded-full bg-slate-200 dark:bg-[#1a2030] overflow-hidden">
                                  <div
                                    className={`h-full rounded-full ${cat.barClass} transition-all`}
                                    style={{ width: `${pct}%` }}
                                  />
                                </div>
                                <span className="text-[11px] font-mono-tabular w-9 text-right text-slate-500 dark:text-slate-400">
                                  {pct}%
                                </span>
                              </div>
                            </td>
                          </tr>
                        );
                      })}
                      {uncatCount > 0 && (() => {
                        const row = matrix[UNCATEGORIZED_ID];
                        const cur = row?.chapters ?? { kr: 0, cn: 0, en: 0, total: 0 };
                        const ser = row?.series ?? { kr: 0, cn: 0, en: 0, total: 0 };
                        return (
                          <tr className="bg-amber-500/5">
                            <td className="py-2.5 pr-3 font-semibold text-amber-700 dark:text-amber-300">
                              {UNCATEGORIZED_LABEL}
                            </td>
                            <td className="py-2.5 px-2 text-center font-mono-tabular">{cur.kr}</td>
                            <td className="py-2.5 px-2 text-center font-mono-tabular">{cur.cn}</td>
                            <td className="py-2.5 px-2 text-center font-mono-tabular">{cur.en}</td>
                            <td className="py-2.5 px-2 text-center font-mono-tabular font-bold">{cur.total}</td>
                            <td className="py-2.5 px-2 text-center font-mono-tabular">{ser.total}</td>
                            <td className="py-2.5 px-2 text-center font-mono-tabular text-slate-400">—</td>
                            <td className="py-2.5 pl-3 text-[11px] text-amber-600 dark:text-amber-400">À classer</td>
                          </tr>
                        );
                      })()}
                    </tbody>
                    <tfoot>
                      <tr className="border-t-2 border-slate-200 dark:border-[#23293a] font-bold text-slate-900 dark:text-white">
                        <td className="py-2.5 pr-3">Total</td>
                        <td className="py-2.5 px-2 text-center font-mono-tabular">
                          {srcTotals.chapters.kr} <span className="text-slate-400 font-normal">/ {targets.kr}</span>
                        </td>
                        <td className="py-2.5 px-2 text-center font-mono-tabular">
                          {srcTotals.chapters.cn} <span className="text-slate-400 font-normal">/ {targets.cn}</span>
                        </td>
                        <td className="py-2.5 px-2 text-center font-mono-tabular">
                          {srcTotals.chapters.en} <span className="text-slate-400 font-normal">/ {targets.en}</span>
                        </td>
                        <td className="py-2.5 px-2 text-center font-mono-tabular">
                          {srcTotals.chapters.total} <span className="text-slate-400 font-normal">/ {targets.total}</span>
                        </td>
                        <td className="py-2.5 px-2 text-center font-mono-tabular">{srcTotals.series.total}</td>
                        <td className="py-2.5 px-2 text-center font-mono-tabular">
                          {Math.max(0, targets.total - srcTotals.chapters.total)}
                        </td>
                        <td className="py-2.5 pl-3 font-mono-tabular text-right">{srcTotals.pct}%</td>
                      </tr>
                    </tfoot>
                  </table>
                </div>
              </div>
            );
          })()}

          {!quotaData && quotaLoading && (
            <div className="py-10 text-center text-xs text-slate-500">Chargement du suivi catégories...</div>
          )}
        </section>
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
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2.5">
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

          <select
            aria-label="Filter dataset samples by category"
            value={categoryFilter}
            onChange={(e) => setCategoryFilter(e.target.value as CategoryFilterValue)}
            className="px-2.5 py-1.5 text-xs font-medium rounded-lg border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] text-slate-700 dark:text-slate-200"
          >
            <option value="ALL">Catégorie: Toutes</option>
            <option value={UNCATEGORIZED_ID}>{UNCATEGORIZED_LABEL}</option>
            {DATASET_CATEGORIES.map((cat) => (
              <option key={cat.id} value={cat.id}>
                {cat.label}
              </option>
            ))}
          </select>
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
                  <div className="flex items-center justify-between gap-2 text-[11px] text-slate-500 dark:text-slate-400">
                    <span className="truncate font-medium">
                      {sample.series} · {sample.chapter}
                    </span>
                    <span className="font-mono-tabular shrink-0 ml-2">
                      {sample.lang} · {Math.round(sample.confidence * 100)}%
                    </span>
                  </div>
                  {(() => {
                    const catMeta = getCategoryMeta(sample.category);
                    if (!catMeta) return null;
                    return (
                      <span className={`inline-flex items-center px-1.5 py-0.5 rounded border text-[10px] font-semibold ${catMeta.badgeClass}`}>
                        {catMeta.shortLabel}
                      </span>
                    );
                  })()}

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
