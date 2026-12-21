import { createContext, useCallback, useContext, useEffect, useRef, useState } from 'react';
import type { AutoCollectorArchiveItem } from '../types/scanflow';
import type { ConcretePipelineLang } from '../utils/lang';
import type { CategoryOrEmpty } from '../utils/categories';
import {
  AUTO_COLLECTOR_MAX_LOGS,
  classifyEmptyExtractOutcome,
  clearPersistedLogs,
  clearPersistedQueue,
  extractHostFromUrl,
  findExistingAutoCollectorArchive,
  loadPersistedLogs,
  loadPersistedQueue,
  parseAutoCollectorLine,
  pickSmart6Chapters,
  resolveAutoCollectorSeriesName,
  resolveChapterUrlFromTemplate,
  savePersistedLogs,
  savePersistedQueue,
  type AutoCollectorLogEntry,
  type AutoCollectorProgress,
  type AutoCollectorQueueJob,
} from '../utils/autoCollector';
import {
  deleteAutoCollectorArchive,
  extractAutoCollectorChapterImages,
  fetchAutoCollectorArchives,
  fetchChaptersForAutoCollector,
  processAutoCollectorChapter,
} from '../services/api';

interface UseAutoCollectorRunnerOptions {
  onNotify: (
    title: string,
    description: string,
    variant?: 'info' | 'success' | 'warning' | 'error'
  ) => void;
  onLog: (
    source: string,
    message: string,
    level?: 'info' | 'success' | 'warn' | 'error'
  ) => void;
}

export interface AutoCollectorContextValue {
  queue: AutoCollectorQueueJob[];
  logs: AutoCollectorLogEntry[];
  isRunning: boolean;
  isSampling: boolean;
  currentProgress: AutoCollectorProgress;
  ocrLang: ConcretePipelineLang;
  setOcrLang: (lang: ConcretePipelineLang) => void;
  category: CategoryOrEmpty;
  setCategory: (category: CategoryOrEmpty) => void;
  autoStitch: boolean;
  setAutoStitch: (val: boolean) => void;
  archives: AutoCollectorArchiveItem[];
  totalArchives: number;
  totalMb: number;
  loadingArchives: boolean;
  loadArchives: () => Promise<AutoCollectorArchiveItem[]>;
  appendLog: (message: string, level?: AutoCollectorLogEntry['level']) => void;
  addJob: (job: AutoCollectorQueueJob) => void;
  addJobs: (jobs: AutoCollectorQueueJob[]) => void;
  removeJob: (jobId: string) => void;
  clearQueue: () => void;
  clearLogs: () => void;
  smartSample6: (multiUrls: string) => Promise<boolean>;
  startQueue: () => Promise<void>;
  stopQueue: () => void;
  deleteArchive: (item: AutoCollectorArchiveItem) => Promise<void>;
}

const EMPTY_PROGRESS: AutoCollectorProgress = {
  done: 0,
  total: 0,
  currentSeries: '',
  currentChapter: '',
};

export function useAutoCollectorRunner({
  onNotify,
  onLog,
}: UseAutoCollectorRunnerOptions): AutoCollectorContextValue {
  const [queue, setQueue] = useState<AutoCollectorQueueJob[]>(() => loadPersistedQueue());
  const [logs, setLogs] = useState<AutoCollectorLogEntry[]>(() => loadPersistedLogs());
  const [isRunning, setIsRunning] = useState(false);
  const [isSampling, setIsSampling] = useState(false);
  const [currentProgress, setCurrentProgress] = useState<AutoCollectorProgress>(EMPTY_PROGRESS);
  const [ocrLang, setOcrLang] = useState<ConcretePipelineLang>('kr');
  const [category, setCategory] = useState<CategoryOrEmpty>('');
  const [autoStitch, setAutoStitch] = useState(true);

  const [archives, setArchives] = useState<AutoCollectorArchiveItem[]>([]);
  const [totalArchives, setTotalArchives] = useState(0);
  const [totalMb, setTotalMb] = useState(0);
  const [loadingArchives, setLoadingArchives] = useState(true);

  const queueRef = useRef<AutoCollectorQueueJob[]>(queue);
  const archivesRef = useRef<AutoCollectorArchiveItem[]>(archives);
  const runningRef = useRef(false);
  const stopRequestedRef = useRef(false);
  const mountedRef = useRef(true);
  const onNotifyRef = useRef(onNotify);
  const onLogRef = useRef(onLog);

  useEffect(() => {
    queueRef.current = queue;
    savePersistedQueue(queue);
  }, [queue]);

  useEffect(() => {
    savePersistedLogs(logs);
  }, [logs]);

  useEffect(() => {
    archivesRef.current = archives;
  }, [archives]);

  useEffect(() => {
    onNotifyRef.current = onNotify;
    onLogRef.current = onLog;
  }, [onNotify, onLog]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      stopRequestedRef.current = true;
    };
  }, []);

  const appendLog = useCallback(
    (message: string, level: AutoCollectorLogEntry['level'] = 'info') => {
      if (!mountedRef.current) return;
      setLogs((prev) => [
        ...prev.slice(-(AUTO_COLLECTOR_MAX_LOGS - 1)),
        {
          id: `${Date.now()}_${Math.random().toString(36).slice(2, 7)}`,
          time: new Date().toLocaleTimeString(),
          level,
          message,
        },
      ]);
      const mappedLevel = level === 'ok' ? 'success' : level === 'err' ? 'error' : level;
      onLogRef.current('AutoCollector', message, mappedLevel);
    },
    []
  );

  const loadArchives = useCallback(async (): Promise<AutoCollectorArchiveItem[]> => {
    if (mountedRef.current) {
      setLoadingArchives(true);
    }
    try {
      const data = await fetchAutoCollectorArchives();
      const items = data.items || [];
      archivesRef.current = items;
      if (mountedRef.current) {
        setArchives(items);
        setTotalArchives(data.total_archives || 0);
        setTotalMb(data.total_mb || 0);
      }
      return items;
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Unable to load archives';
      appendLog(`Archive list error: ${msg}`, 'err');
      return archivesRef.current;
    } finally {
      if (mountedRef.current) {
        setLoadingArchives(false);
      }
    }
  }, [appendLog]);

  const updateJob = useCallback((jobId: string, patch: Partial<AutoCollectorQueueJob>) => {
    if (!mountedRef.current) return;
    setQueue((prev) => prev.map((j) => (j.id === jobId ? { ...j, ...patch } : j)));
  }, []);

  const addJob = useCallback((job: AutoCollectorQueueJob) => {
    setQueue((prev) => [...prev, job]);
  }, []);

  const addJobs = useCallback((jobs: AutoCollectorQueueJob[]) => {
    if (jobs.length === 0) return;
    setQueue((prev) => [...prev, ...jobs]);
  }, []);

  const removeJob = useCallback((jobId: string) => {
    if (runningRef.current) return;
    setQueue((prev) => prev.filter((q) => q.id !== jobId));
  }, []);

  const clearQueue = useCallback(() => {
    if (runningRef.current) return;
    setQueue([]);
    clearPersistedQueue();
  }, []);

  const clearLogs = useCallback(() => {
    setLogs([]);
    clearPersistedLogs();
  }, []);

  const smartSample6 = useCallback(
    async (multiUrls: string): Promise<boolean> => {
      const entries = multiUrls
        .split(/[\r\n]+/)
        .map((line) => parseAutoCollectorLine(line))
        .filter((entry) => /^https?:\/\//i.test(entry.url));
      if (entries.length === 0) return false;

      setIsSampling(true);
      try {
        const added: AutoCollectorQueueJob[] = [];
        for (const entry of entries) {
          const preliminarySeries = resolveAutoCollectorSeriesName(
            entry.customName,
            '',
            entry.url
          );
          appendLog(`[Smart-6] Reading chapters for ${preliminarySeries}...`, 'info');
          try {
            const { chapters: allChs, title: apiTitle } = await fetchChaptersForAutoCollector(
              entry.url
            );
            const series = resolveAutoCollectorSeriesName(entry.customName, apiTitle, entry.url);
            const picked = pickSmart6Chapters(allChs);
            if (picked.length === 0) {
              appendLog(`[Smart-6] ${series}: no chapters found`, 'warn');
              continue;
            }
            added.push({
              id: `job_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`,
              series,
              url: entry.url,
              chapters: picked,
              lang: ocrLang,
              category,
              autoStitch,
              status: 'pending',
              statusText: `Smart-6 (${picked.map((c) => c.chapter).join(', ')}) / ${allChs.length} total`,
            });
            appendLog(
              `[Smart-6] ${series}: ${picked.map((c) => `Ch.${c.chapter}`).join(', ')} (of ${allChs.length})`,
              'ok'
            );
          } catch (err) {
            const msg = err instanceof Error ? err.message : 'Sampling failed';
            appendLog(`[Smart-6] ${preliminarySeries} error: ${msg}`, 'err');
          }
        }
        if (added.length > 0 && mountedRef.current) {
          setQueue((prev) => [...prev, ...added]);
          return true;
        }
        return false;
      } finally {
        if (mountedRef.current) {
          setIsSampling(false);
        }
      }
    },
    [appendLog, autoStitch, category, ocrLang]
  );

  const startQueue = useCallback(async () => {
    const snapshot = [...queueRef.current];
    if (runningRef.current || snapshot.length === 0) return;

    runningRef.current = true;
    stopRequestedRef.current = false;
    setIsRunning(true);

    try {
      let knownArchives = await loadArchives();
      const rateLimitedHosts = new Set<string>();
      const pendingJobs = snapshot.filter((j) => j.status !== 'done');
      const totalChapters = pendingJobs.reduce((sum, j) => sum + j.chapters.length, 0);
      let globalDone = 0;

      if (mountedRef.current) {
        setCurrentProgress({
          done: 0,
          total: totalChapters,
          currentSeries: pendingJobs[0]?.series || '',
          currentChapter: pendingJobs[0]?.chapters[0]?.chapter || '',
        });
      }

      for (const job of snapshot) {
        if (stopRequestedRef.current) break;
        if (job.status === 'done') continue;

        updateJob(job.id, { status: 'running', statusText: 'Starting...' });
        let okCount = 0;
        let skippedCount = 0;

        for (let i = 0; i < job.chapters.length; i++) {
          if (stopRequestedRef.current) break;
          const chItem = job.chapters[i];
          const chLabel = chItem.chapter;

          if (mountedRef.current) {
            setCurrentProgress({
              done: globalDone,
              total: totalChapters,
              currentSeries: job.series,
              currentChapter: chLabel,
            });
          }

          const existing = findExistingAutoCollectorArchive(
            knownArchives,
            job.series,
            chLabel,
            job.url
          );
          if (existing) {
            okCount += 1;
            skippedCount += 1;
            globalDone += 1;
            appendLog(
              `[${job.series}] Ch.${chLabel} ⏭ already exists (${existing.filename}), skipped`,
              'info'
            );
            updateJob(job.id, {
              status: 'running',
              completedChapters: okCount,
              skippedChapters: skippedCount,
              statusText: `Ch.${chLabel} (${i + 1}/${job.chapters.length}) — skipped (exists)`,
            });
            if (mountedRef.current) {
              setCurrentProgress({
                done: globalDone,
                total: totalChapters,
                currentSeries: job.series,
                currentChapter: chLabel,
              });
            }
            continue;
          }

          const targetUrl = chItem.url || resolveChapterUrlFromTemplate(job.url, chLabel);
          const host = extractHostFromUrl(targetUrl || job.url);
          if (!chItem.mdId && host && rateLimitedHosts.has(host)) {
            globalDone += 1;
            appendLog(`[${job.series}] Ch.${chLabel} ⏭ skipped (${host} daily_limit reached)`, 'warn');
            updateJob(job.id, {
              status: 'running',
              completedChapters: okCount,
              skippedChapters: skippedCount,
              statusText: `Ch.${chLabel} (${i + 1}/${job.chapters.length}) — skipped (${host} daily limit)`,
            });
            if (mountedRef.current) {
              setCurrentProgress({
                done: globalDone,
                total: totalChapters,
                currentSeries: job.series,
                currentChapter: chLabel,
              });
            }
            continue;
          }

          updateJob(job.id, {
            status: 'running',
            completedChapters: okCount,
            skippedChapters: skippedCount,
            statusText: `Ch.${chLabel} (${i + 1}/${job.chapters.length}) — Extract & OCR...`,
          });
          appendLog(`[${job.series}] Extracting Ch.${chLabel}...`, 'info');

          try {
            const extractRes = await extractAutoCollectorChapterImages(
              targetUrl,
              chItem.mdId
            );
            const { title, urls, targetUrl: finalUrl } = extractRes;
            if (urls.length === 0) {
              const outcome = classifyEmptyExtractOutcome(extractRes);
              if (outcome === 'app_exclusive') {
                appendLog(`[${job.series}] Ch.${chLabel} 🔒 APP-exclusive (skipped)`, 'warn');
              } else if (outcome === 'daily_limit') {
                const limitHost = extractHostFromUrl(finalUrl || targetUrl || job.url) || host;
                if (limitHost) rateLimitedHosts.add(limitHost);
                const hostLabel = limitHost || 'host';
                appendLog(
                  `[${job.series}] Ch.${chLabel} ⏳ daily_limit reached for ${hostLabel} — halting further requests to ${hostLabel}`,
                  'warn'
                );
              } else {
                appendLog(`[${job.series}] Ch.${chLabel}: 0 images found`, 'warn');
              }
              globalDone += 1;
              if (mountedRef.current) {
                setCurrentProgress({
                  done: globalDone,
                  total: totalChapters,
                  currentSeries: job.series,
                  currentChapter: chLabel,
                });
              }
              continue;
            }

            appendLog(
              `[${job.series}] Ch.${chLabel}: ${urls.length} imgs → OCR (${job.lang.toUpperCase()}) + WebP ZIP...`,
              'info'
            );
            const res = await processAutoCollectorChapter({
              title,
              url: finalUrl,
              series: job.series,
              chapter: chLabel,
              lang: job.lang,
              category: job.category || undefined,
              auto_stitch: job.autoStitch,
              skip_existing: true,
              images: urls.map((u) => ({ url: u })),
            });
            okCount += 1;
            globalDone += 1;
            if (res.skipped) {
              skippedCount += 1;
              appendLog(
                `[${job.series}] Ch.${chLabel} ⏭ already exists (${res.filename}), skipped`,
                'info'
              );
            } else {
              const mb = (res.zip_bytes / (1024 * 1024)).toFixed(2);
              const driveSuffix =
                res.drive_status === 'synced'
                  ? ' · Drive ✓'
                  : res.drive_status === 'pending'
                    ? ' · Drive en attente'
                    : res.drive_status === 'error'
                      ? ' · Drive erreur (local conservé)'
                      : '';
              appendLog(
                `[${job.series}] Ch.${chLabel} ✓ ${res.total_bubbles} bubbles → ${res.filename} (${mb} MB)${driveSuffix}`,
                'ok'
              );
              knownArchives = await loadArchives();
            }
          } catch (err) {
            globalDone += 1;
            const msg = err instanceof Error ? err.message : 'Processing failed';
            appendLog(`[${job.series}] Ch.${chLabel} ERROR: ${msg}`, 'err');
          }

          if (mountedRef.current) {
            setCurrentProgress({
              done: globalDone,
              total: totalChapters,
              currentSeries: job.series,
              currentChapter: chLabel,
            });
          }
        }

        const skipSuffix = skippedCount > 0 ? ` (${skippedCount} skipped)` : '';
        updateJob(job.id, {
          status: stopRequestedRef.current ? 'stopped' : 'done',
          completedChapters: okCount,
          skippedChapters: skippedCount,
          statusText: `${okCount}/${job.chapters.length} chapters compressed${skipSuffix}`,
        });
      }

      if (mountedRef.current) {
        if (stopRequestedRef.current) {
          onNotifyRef.current(
            'Auto-Collector stopped',
            'Queue halted after the current chapter.',
            'warning'
          );
        } else {
          onNotifyRef.current(
            'Auto-Collector finished',
            'Queue processing completed.',
            'success'
          );
        }
      }
    } finally {
      runningRef.current = false;
      if (mountedRef.current) {
        setIsRunning(false);
        setCurrentProgress(EMPTY_PROGRESS);
      }
    }
  }, [appendLog, loadArchives, updateJob]);

  const stopQueue = useCallback(() => {
    stopRequestedRef.current = true;
    appendLog('Stop requested — halting after current chapter...', 'warn');
  }, [appendLog]);

  const deleteArchive = useCallback(
    async (item: AutoCollectorArchiveItem) => {
      try {
        await deleteAutoCollectorArchive(item.series, item.filename);
        appendLog(`Deleted archive ${item.series}/${item.filename}`, 'info');
        onNotifyRef.current('Archive deleted', `Removed ${item.series}/${item.filename}.`, 'info');
        await loadArchives();
      } catch (err) {
        const msg = err instanceof Error ? err.message : 'Delete failed';
        appendLog(`Delete error: ${msg}`, 'err');
        onNotifyRef.current('Delete failed', msg, 'error');
      }
    },
    [appendLog, loadArchives]
  );

  return {
    queue,
    logs,
    isRunning,
    isSampling,
    currentProgress,
    ocrLang,
    setOcrLang,
    category,
    setCategory,
    autoStitch,
    setAutoStitch,
    archives,
    totalArchives,
    totalMb,
    loadingArchives,
    loadArchives,
    appendLog,
    addJob,
    addJobs,
    removeJob,
    clearQueue,
    clearLogs,
    smartSample6,
    startQueue,
    stopQueue,
    deleteArchive,
  };
}

export const AutoCollectorContext = createContext<AutoCollectorContextValue | null>(null);

export function useAutoCollector(): AutoCollectorContextValue {
  const ctx = useContext(AutoCollectorContext);
  if (!ctx) {
    throw new Error('useAutoCollector must be used within AutoCollectorContext.Provider');
  }
  return ctx;
}
