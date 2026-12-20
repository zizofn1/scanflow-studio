import { useEffect, useState } from 'react';
import { Check, Download, Loader2, Sparkles } from 'lucide-react';
import type { MangaChaptersResponse, SeriesGroup } from '../../types/scanflow';
import { toConcretePipelineLang } from '../../utils/lang';
import { parseChapterNumber } from '../../utils/grouping';
import { startPipelineJob } from '../../services/api';
import { useExtensionVersion } from '../../hooks/useExtensionVersion';
import { extractAndImportChapter, isWebtoonSnapInstalled } from '../../utils/extensionBridge';

export interface RemoteChaptersProps {
  series: SeriesGroup;
  remoteData: MangaChaptersResponse | null;
  loading: boolean;
  error: string | null;
  onRetry: () => void;
  onRefreshCaptures?: () => void | Promise<void>;
  onNotify?: (
    title: string,
    description: string,
    variant?: 'info' | 'success' | 'warning' | 'error'
  ) => void;
}

export function RemoteChapters({
  series,
  remoteData,
  loading,
  error,
  onRetry,
  onRefreshCaptures,
  onNotify,
}: RemoteChaptersProps) {
  const extVersion = useExtensionVersion();
  const [selectedRemoteUrls, setSelectedRemoteUrls] = useState<string[]>([]);
  const [importingRemoteUrl, setImportingRemoteUrl] = useState<string | null>(null);
  const [remoteBatchProg, setRemoteBatchProg] = useState<{ cur: number; tot: number } | null>(null);
  const [extExtractStatus, setExtExtractStatus] = useState<{
    title: string;
    progress: number;
    statusText: string;
    captchaDetected?: boolean;
  } | null>(null);

  useEffect(() => {
    setSelectedRemoteUrls([]);
  }, [series.id]);

  return (
    <div className="p-4 space-y-3">
      {extExtractStatus && (
        <div
          className={`p-3 rounded-xl border text-xs flex items-center justify-between gap-3 ${
            extExtractStatus.captchaDetected
              ? 'border-amber-500/40 bg-amber-500/10 text-amber-800 dark:text-amber-200'
              : 'border-sky-500/40 bg-sky-500/10 text-sky-800 dark:text-sky-200'
          }`}
        >
          <div className="flex items-center gap-2 min-w-0">
            <Loader2 className="h-3.5 w-3.5 animate-spin shrink-0" />
            <div className="min-w-0">
              <p className="font-semibold truncate">WebtoonSnap · {extExtractStatus.title}</p>
              <p className="text-[11px] opacity-85 truncate">{extExtractStatus.statusText}</p>
            </div>
          </div>
          <span className="font-mono-tabular text-[11px] font-bold shrink-0">
            {Math.round(extExtractStatus.progress)}%
          </span>
        </div>
      )}
      {loading ? (
        <div className="py-12 flex items-center justify-center gap-2 text-xs text-slate-500">
          <Loader2 className="h-4 w-4 animate-spin" />
          <span>Chargement des chapitres depuis le site original...</span>
        </div>
      ) : error ? (
        <div className="py-8 text-center space-y-2">
          <p className="text-xs text-rose-400">{error}</p>
          <button
            type="button"
            onClick={onRetry}
            className="px-3 py-1.5 rounded-lg text-xs font-semibold bg-indigo-600 text-white"
          >
            Réessayer
          </button>
        </div>
      ) : !remoteData || remoteData.chapters.length === 0 ? (
        <p className="py-10 text-center text-xs text-slate-500">Aucun chapitre trouvé sur le site original.</p>
      ) : (
        <>
          <div className="flex flex-wrap items-center justify-between gap-2 pb-2 border-b border-slate-200 dark:border-[#23293a]">
            <div className="flex items-center gap-2">
              <button
                type="button"
                disabled={Boolean(remoteBatchProg)}
                onClick={() => {
                  const all = remoteData.chapters.map((c) => c.url);
                  setSelectedRemoteUrls(selectedRemoteUrls.length === all.length ? [] : all);
                }}
                className="px-2.5 py-1.5 rounded-md text-[11px] font-semibold border border-slate-300 dark:border-[#2a3147] text-slate-700 dark:text-slate-200"
              >
                {selectedRemoteUrls.length === remoteData.chapters.length ? 'Tout désélectionner' : 'Tout sélectionner'}
              </button>
              <span className="text-[11px] text-slate-500">{selectedRemoteUrls.length} sélectionné(s)</span>
            </div>
            <button
              type="button"
              disabled={selectedRemoteUrls.length === 0 || Boolean(importingRemoteUrl) || Boolean(remoteBatchProg)}
              onClick={async () => {
                const targets = [...remoteData.chapters.filter((c) => selectedRemoteUrls.includes(c.url))].sort(
                  (a, b) => parseChapterNumber(a.chapter, a.title) - parseChapterNumber(b.chapter, b.title)
                );
                setRemoteBatchProg({ cur: 0, tot: targets.length });
                let importedCount = 0;
                let failedCount = 0;
                const lang = toConcretePipelineLang(series.lang);
                for (let i = 0; i < targets.length; i++) {
                  const ch = targets[i];
                  setRemoteBatchProg({ cur: i + 1, tot: targets.length });
                  setImportingRemoteUrl(ch.url);
                  try {
                    const res = await extractAndImportChapter({
                      url: ch.url,
                      title: `${series.name} — ${ch.title}`,
                      series: series.name,
                      chapter: ch.chapter,
                      lang,
                      coverUrl: series.coverUrl || undefined,
                      extensionInstalled: extVersion.installed || isWebtoonSnapInstalled(),
                      onProgress: (st) => {
                        if (st.via === 'extension') {
                          setExtExtractStatus({
                            title: `${ch.title} (${i + 1}/${targets.length})`,
                            progress: st.progress,
                            statusText: st.statusText,
                            captchaDetected: st.captchaDetected,
                          });
                        }
                      },
                    });
                    if (res.ok) {
                      importedCount += 1;
                      if (res.via === 'extension' && i < targets.length - 1) {
                        await new Promise((resolve) => setTimeout(resolve, 250));
                      }
                    } else {
                      failedCount += 1;
                    }
                  } catch {
                    failedCount += 1;
                  }
                }
                setExtExtractStatus(null);
                if (importedCount > 0) {
                  await onRefreshCaptures?.();
                }
                if (failedCount > 0) {
                  onNotify?.(
                    'Import partiel',
                    `${importedCount} importé(s), ${failedCount} échec(s) (Cloudflare ou 0 image).`,
                    importedCount > 0 ? 'warning' : 'error'
                  );
                } else if (importedCount > 0) {
                  onNotify?.('Import terminé', `${importedCount} chapitre(s) importé(s).`, 'success');
                }
                setImportingRemoteUrl(null);
                setRemoteBatchProg(null);
                setSelectedRemoteUrls([]);
              }}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md text-[11px] font-semibold bg-emerald-600 hover:bg-emerald-500 text-white disabled:opacity-45"
            >
              <Download className="h-3.5 w-3.5" />
              <span>
                {remoteBatchProg
                  ? `Import ${remoteBatchProg.cur}/${remoteBatchProg.tot}...`
                  : `Importer (${selectedRemoteUrls.length}) ↑`}
              </span>
            </button>

            <button
              type="button"
              disabled={selectedRemoteUrls.length === 0 || Boolean(importingRemoteUrl) || Boolean(remoteBatchProg)}
              onClick={async () => {
                const targets = [...remoteData.chapters.filter((c) => selectedRemoteUrls.includes(c.url))].sort(
                  (a, b) => parseChapterNumber(a.chapter, a.title) - parseChapterNumber(b.chapter, b.title)
                );
                const lang = toConcretePipelineLang(series.lang);
                setRemoteBatchProg({ cur: 0, tot: targets.length });
                let importedCount = 0;
                let failedCount = 0;
                for (let i = 0; i < targets.length; i++) {
                  const ch = targets[i];
                  setRemoteBatchProg({ cur: i + 1, tot: targets.length });
                  setImportingRemoteUrl(ch.url);
                  try {
                    const res = await extractAndImportChapter({
                      url: ch.url,
                      title: `${series.name} — ${ch.title}`,
                      series: series.name,
                      chapter: ch.chapter,
                      lang,
                      coverUrl: series.coverUrl || undefined,
                      extensionInstalled: extVersion.installed || isWebtoonSnapInstalled(),
                      onProgress: (st) => {
                        if (st.via === 'extension') {
                          setExtExtractStatus({
                            title: `${ch.title} (${i + 1}/${targets.length})`,
                            progress: st.progress,
                            statusText: st.statusText,
                            captchaDetected: st.captchaDetected,
                          });
                        }
                      },
                    });
                    if (res.ok) {
                      importedCount += 1;
                      if (res.folder) {
                        await startPipelineJob({
                          folder: res.folder,
                          lang,
                          series: series.name,
                          auto_stitch: true,
                          run_ocr: true,
                          run_translate: true,
                          run_typeset: true,
                          stream_pages: true,
                          ctx_window: 1,
                        });
                      }
                      if (res.via === 'extension' && i < targets.length - 1) {
                        await new Promise((resolve) => setTimeout(resolve, 250));
                      }
                    } else {
                      failedCount += 1;
                    }
                  } catch {
                    failedCount += 1;
                  }
                }
                setExtExtractStatus(null);
                if (importedCount > 0) {
                  await onRefreshCaptures?.();
                }
                if (failedCount > 0) {
                  onNotify?.(
                    'Import & Auto All partiel',
                    `${importedCount} lancé(s), ${failedCount} échec(s).`,
                    importedCount > 0 ? 'warning' : 'error'
                  );
                } else if (importedCount > 0) {
                  onNotify?.('Import & Auto All lancés', `${importedCount} chapitre(s) en file.`, 'success');
                }
                setImportingRemoteUrl(null);
                setRemoteBatchProg(null);
                setSelectedRemoteUrls([]);
              }}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md text-[11px] font-semibold bg-indigo-600 hover:bg-indigo-500 text-white disabled:opacity-45"
            >
              <Sparkles className="h-3.5 w-3.5" />
              <span>Importer & Auto All ({selectedRemoteUrls.length}) ↑</span>
            </button>
          </div>
          <div className="max-h-[520px] overflow-y-auto space-y-2 pr-1">
            {remoteData.chapters.map((ch) => {
              const alreadyLocal = series.chapters.some(
                (loc) => loc.url === ch.url || (ch.chapter && String(loc.chapter) === String(ch.chapter))
              );
              const checked = selectedRemoteUrls.includes(ch.url);
              const busy = importingRemoteUrl === ch.url;
              return (
                <div
                  key={ch.url}
                  className="flex items-center justify-between gap-3 px-3 py-2 rounded-lg border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0f131f]"
                >
                  <label className="flex items-center gap-2.5 min-w-0 flex-1 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={checked}
                      disabled={Boolean(remoteBatchProg)}
                      onChange={() =>
                        setSelectedRemoteUrls((prev) =>
                          prev.includes(ch.url) ? prev.filter((u) => u !== ch.url) : [...prev, ch.url]
                        )
                      }
                      className="h-4 w-4 rounded text-indigo-600 focus:ring-indigo-500 shrink-0"
                    />
                    <span className="text-xs font-medium text-slate-800 dark:text-slate-200 truncate">
                      {ch.title}
                    </span>
                    {alreadyLocal && (
                      <span className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded bg-emerald-500/15 text-emerald-500 text-[10px] font-semibold shrink-0">
                        <Check className="h-3 w-3" />
                        Téléchargé
                      </span>
                    )}
                  </label>
                  <button
                    type="button"
                    disabled={Boolean(importingRemoteUrl) || Boolean(remoteBatchProg)}
                    onClick={async () => {
                      setImportingRemoteUrl(ch.url);
                      try {
                        const res = await extractAndImportChapter({
                          url: ch.url,
                          title: `${series.name} — ${ch.title}`,
                          series: series.name,
                          chapter: ch.chapter,
                          lang: toConcretePipelineLang(series.lang),
                          coverUrl: series.coverUrl || undefined,
                          extensionInstalled: extVersion.installed || isWebtoonSnapInstalled(),
                          onProgress: (st) => {
                            if (st.via === 'extension') {
                              setExtExtractStatus({
                                title: ch.title,
                                progress: st.progress,
                                statusText: st.statusText,
                                captchaDetected: st.captchaDetected,
                              });
                            }
                          },
                        });
                        if (res.ok) {
                          await onRefreshCaptures?.();
                          onNotify?.(
                            'Chapitre importé',
                            `${ch.title}${res.via === 'extension' ? ' (via WebtoonSnap)' : ''}`,
                            'success'
                          );
                        } else {
                          onNotify?.(
                            res.blocked ? 'Extraction bloquée' : 'WebtoonSnap',
                            res.error,
                            'warning'
                          );
                        }
                      } catch (err) {
                        onNotify?.(
                          'Erreur import',
                          err instanceof Error ? err.message : `Échec pour ${ch.title}.`,
                          'error'
                        );
                      } finally {
                        setExtExtractStatus(null);
                        setImportingRemoteUrl(null);
                      }
                    }}
                    className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-md text-[11px] font-semibold border border-slate-300 dark:border-[#2a3147] text-slate-700 dark:text-slate-200 hover:bg-slate-200/60 dark:hover:bg-[#1a2030] disabled:opacity-50 shrink-0"
                  >
                    <Download className="h-3 w-3" />
                    <span>{busy ? '...' : alreadyLocal ? 'Re-sauver' : 'Sauver'}</span>
                  </button>
                </div>
              );
            })}
          </div>
        </>
      )}
    </div>
  );
}
