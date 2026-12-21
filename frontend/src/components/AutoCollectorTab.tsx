import { useEffect, useMemo, useRef, useState } from 'react';
import {
  Archive,
  Download,
  ListChecks,
  Loader2,
  Play,
  Plus,
  RefreshCw,
  Sparkles,
  Square,
  Trash2,
} from 'lucide-react';
import type {
  AutoCollectorArchiveItem,
  AutoCollectorChapterRef,
} from '../types/scanflow';
import type { ConcretePipelineLang } from '../utils/lang';
import {
  DATASET_CATEGORIES,
  getCategoryMeta,
  normalizeCategoryId,
  UNCATEGORIZED_LABEL,
  type CategoryOrEmpty,
} from '../utils/categories';
import { parseChapterRange } from '../utils/grouping';
import {
  detectSeriesAndChapterFromUrl,
  parseAutoCollectorLine,
  pickSmart6Chapters,
  resolveAutoCollectorSeriesName,
  resolveChapterUrlFromTemplate,
} from '../utils/autoCollector';
import {
  deleteAutoCollectorArchive,
  extractAutoCollectorChapterImages,
  fetchAutoCollectorArchives,
  fetchChaptersForAutoCollector,
  processAutoCollectorChapter,
} from '../services/api';

interface AutoCollectorTabProps {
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

interface QueueJob {
  id: string;
  series: string;
  url: string;
  chapters: AutoCollectorChapterRef[];
  lang: ConcretePipelineLang;
  category: CategoryOrEmpty;
  autoStitch: boolean;
  status: 'pending' | 'running' | 'done' | 'stopped';
  statusText: string;
}

interface LogEntry {
  id: string;
  time: string;
  level: 'info' | 'ok' | 'warn' | 'err';
  message: string;
}

export function AutoCollectorTab({ onNotify, onLog }: AutoCollectorTabProps) {
  const [inputUrl, setInputUrl] = useState('');
  const [customSeriesName, setCustomSeriesName] = useState('');
  const [loadedApiTitle, setLoadedApiTitle] = useState('');
  const [chapterSpec, setChapterSpec] = useState('1-3');
  const [selectedLang, setSelectedLang] = useState<ConcretePipelineLang>('kr');
  const [selectedCategory, setSelectedCategory] = useState<CategoryOrEmpty>('');
  const [autoStitch, setAutoStitch] = useState(true);

  const [loadingChapters, setLoadingChapters] = useState(false);
  const [pickerVisible, setPickerVisible] = useState(false);
  const [pickerChapters, setPickerChapters] = useState<AutoCollectorChapterRef[]>([]);
  const [pickedIndices, setPickedIndices] = useState<Set<number>>(new Set());

  const [multiUrls, setMultiUrls] = useState('');
  const [sampling, setSampling] = useState(false);

  const [queue, setQueue] = useState<QueueJob[]>([]);
  const [running, setRunning] = useState(false);
  const stopRequestedRef = useRef(false);
  const mountedRef = useRef(true);
  const [confirmDeleteArchiveKey, setConfirmDeleteArchiveKey] = useState<string | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      stopRequestedRef.current = true;
    };
  }, []);

  const [logs, setLogs] = useState<LogEntry[]>([]);
  const logContainerRef = useRef<HTMLDivElement | null>(null);

  const [archives, setArchives] = useState<AutoCollectorArchiveItem[]>([]);
  const [totalArchives, setTotalArchives] = useState(0);
  const [totalMb, setTotalMb] = useState(0);
  const [loadingArchives, setLoadingArchives] = useState(true);

  const parsedInput = useMemo(() => parseAutoCollectorLine(inputUrl), [inputUrl]);
  const effectiveInputUrl = parsedInput.url;
  const effectiveCustomName = customSeriesName.trim() || parsedInput.customName;
  const detected = useMemo(
    () => detectSeriesAndChapterFromUrl(effectiveInputUrl),
    [effectiveInputUrl]
  );
  const resolvedInputSeries = useMemo(
    () =>
      effectiveInputUrl
        ? resolveAutoCollectorSeriesName(effectiveCustomName, loadedApiTitle, effectiveInputUrl)
        : '',
    [effectiveCustomName, loadedApiTitle, effectiveInputUrl]
  );

  const appendLog = (message: string, level: LogEntry['level'] = 'info') => {
    if (!mountedRef.current) return;
    setLogs((prev) => [
      ...prev.slice(-299),
      {
        id: `${Date.now()}_${Math.random().toString(36).slice(2, 7)}`,
        time: new Date().toLocaleTimeString(),
        level,
        message,
      },
    ]);
    const mappedLevel = level === 'ok' ? 'success' : level === 'err' ? 'error' : level;
    onLog('AutoCollector', message, mappedLevel);
  };

  useEffect(() => {
    if (logContainerRef.current) {
      logContainerRef.current.scrollTop = logContainerRef.current.scrollHeight;
    }
  }, [logs]);

  const loadArchives = async () => {
    setLoadingArchives(true);
    try {
      const data = await fetchAutoCollectorArchives();
      setArchives(data.items || []);
      setTotalArchives(data.total_archives || 0);
      setTotalMb(data.total_mb || 0);
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Unable to load archives';
      appendLog(`Archive list error: ${msg}`, 'err');
    } finally {
      setLoadingArchives(false);
    }
  };

  useEffect(() => {
    loadArchives();
  }, []);

  const handleLoadChapters = async () => {
    const trimmed = effectiveInputUrl;
    if (!trimmed) return;
    setLoadingChapters(true);
    setPickerChapters([]);
    setPickedIndices(new Set());
    try {
      const { chapters, title } = await fetchChaptersForAutoCollector(trimmed);
      setLoadedApiTitle(title);
      setPickerChapters(chapters);
      setPickedIndices(new Set(chapters.map((_, idx) => idx)));
      setPickerVisible(true);
      const displaySeries = resolveAutoCollectorSeriesName(effectiveCustomName, title, trimmed);
      appendLog(`Loaded ${chapters.length} chapters for ${displaySeries}`, 'ok');
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Chapter loading failed';
      appendLog(`Chapter loading error: ${msg}`, 'err');
      onNotify('Auto-Collector', msg, 'error');
    } finally {
      setLoadingChapters(false);
    }
  };

  const handleAddManualToQueue = () => {
    const trimmed = effectiveInputUrl;
    if (!trimmed) return;
    const startCh = detected.chapter ? parseInt(detected.chapter, 10) || 1 : 1;
    const nums = parseChapterRange(chapterSpec, startCh);
    if (nums.length === 0) {
      onNotify('Invalid range', 'Enter a valid chapter spec such as 1-5, 1,3,7, or +5.', 'warning');
      return;
    }
    const chapters: AutoCollectorChapterRef[] = nums.map((n) => ({
      chapter: String(n),
      title: `Ch.${n}`,
    }));
    const job: QueueJob = {
      id: `job_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`,
      series: resolveAutoCollectorSeriesName(effectiveCustomName, loadedApiTitle, trimmed),
      url: trimmed,
      chapters,
      lang: selectedLang,
      category: selectedCategory,
      autoStitch,
      status: 'pending',
      statusText: 'Pending',
    };
    setQueue((prev) => [...prev, job]);
    setInputUrl('');
    setCustomSeriesName('');
    setLoadedApiTitle('');
    appendLog(`Queued ${job.series} (${chapters.length} chapters)`, 'info');
  };

  const handleAddPickedChapters = () => {
    const trimmed = effectiveInputUrl;
    const picked = pickerChapters.filter((_, idx) => pickedIndices.has(idx));
    if (picked.length === 0) return;
    const job: QueueJob = {
      id: `job_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`,
      series: resolveAutoCollectorSeriesName(effectiveCustomName, loadedApiTitle, trimmed),
      url: trimmed,
      chapters: picked,
      lang: selectedLang,
      category: selectedCategory,
      autoStitch,
      status: 'pending',
      statusText: `${picked.length} chapters selected`,
    };
    setQueue((prev) => [...prev, job]);
    setPickerVisible(false);
    setInputUrl('');
    setCustomSeriesName('');
    setLoadedApiTitle('');
    appendLog(`Queued ${job.series} (${picked.length} picked chapters)`, 'info');
  };

  const handleSmartSample6 = async () => {
    const entries = multiUrls
      .split(/[\r\n]+/)
      .map((line) => parseAutoCollectorLine(line))
      .filter((entry) => /^https?:\/\//i.test(entry.url));
    if (entries.length === 0) return;

    setSampling(true);
    try {
      const added: QueueJob[] = [];
      for (const entry of entries) {
        const preliminarySeries = resolveAutoCollectorSeriesName(entry.customName, '', entry.url);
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
            lang: selectedLang,
            category: selectedCategory,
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
      if (added.length > 0) {
        setQueue((prev) => [...prev, ...added]);
        setMultiUrls('');
      }
    } finally {
      setSampling(false);
    }
  };

  const updateJob = (jobId: string, patch: Partial<QueueJob>) => {
    if (!mountedRef.current) return;
    setQueue((prev) => prev.map((j) => (j.id === jobId ? { ...j, ...patch } : j)));
  };

  const handleStartQueue = async () => {
    if (running || queue.length === 0) return;
    setRunning(true);
    stopRequestedRef.current = false;

    const snapshot = [...queue];
    for (const job of snapshot) {
      if (stopRequestedRef.current) break;
      if (job.status === 'done') continue;

      updateJob(job.id, { status: 'running', statusText: 'Starting...' });
      let okCount = 0;

      for (let i = 0; i < job.chapters.length; i++) {
        if (stopRequestedRef.current) break;
        const chItem = job.chapters[i];
        const chLabel = chItem.chapter;
        updateJob(job.id, {
          status: 'running',
          statusText: `Ch.${chLabel} (${i + 1}/${job.chapters.length}) — Extract & OCR...`,
        });
        appendLog(`[${job.series}] Extracting Ch.${chLabel}...`, 'info');

        try {
          const targetUrl = chItem.url || resolveChapterUrlFromTemplate(job.url, chLabel);
          const { title, urls, targetUrl: finalUrl } = await extractAutoCollectorChapterImages(
            targetUrl,
            chItem.mdId
          );
          if (urls.length === 0) {
            appendLog(`[${job.series}] Ch.${chLabel}: 0 images found`, 'warn');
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
            images: urls.map((u) => ({ url: u })),
          });
          okCount += 1;
          const mb = (res.zip_bytes / (1024 * 1024)).toFixed(2);
          appendLog(
            `[${job.series}] Ch.${chLabel} ✓ ${res.total_bubbles} bubbles → ${res.filename} (${mb} MB)`,
            'ok'
          );
          await loadArchives();
        } catch (err) {
          const msg = err instanceof Error ? err.message : 'Processing failed';
          appendLog(`[${job.series}] Ch.${chLabel} ERROR: ${msg}`, 'err');
        }
      }

      updateJob(job.id, {
        status: stopRequestedRef.current ? 'stopped' : 'done',
        statusText: `${okCount}/${job.chapters.length} chapters compressed`,
      });
    }

    if (!mountedRef.current) return;
    setRunning(false);
    if (stopRequestedRef.current) {
      onNotify('Auto-Collector stopped', 'Queue halted after the current chapter.', 'warning');
    } else {
      onNotify('Auto-Collector finished', 'Queue processing completed.', 'success');
    }
  };

  const handleDeleteArchive = async (item: AutoCollectorArchiveItem) => {
    try {
      await deleteAutoCollectorArchive(item.series, item.filename);
      setConfirmDeleteArchiveKey(null);
      appendLog(`Deleted archive ${item.series}/${item.filename}`, 'info');
      onNotify('Archive deleted', `Removed ${item.series}/${item.filename}.`, 'info');
      await loadArchives();
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Delete failed';
      appendLog(`Delete error: ${msg}`, 'err');
      onNotify('Delete failed', msg, 'error');
    }
  };

  const togglePickedIndex = (idx: number) => {
    setPickedIndices((prev) => {
      const next = new Set(prev);
      if (next.has(idx)) next.delete(idx);
      else next.add(idx);
      return next;
    });
  };

  return (
    <div className="space-y-6">
      {/* Add to queue */}
      <section className="rounded-xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-sm font-bold text-slate-900 dark:text-white">
            Add Manga / Manhwa to Queue
          </h2>
          {resolvedInputSeries && (
            <span className="px-2.5 py-1 rounded-lg bg-indigo-500/15 text-indigo-600 dark:text-indigo-400 text-xs font-semibold">
              {resolvedInputSeries}
              {detected.chapter ? ` · Ch.${detected.chapter}` : ''}
            </span>
          )}
        </div>

        <div className="grid grid-cols-1 lg:grid-cols-12 gap-3">
          <div className="lg:col-span-5 space-y-1">
            <label
              htmlFor="ac-input-url"
              className="text-xs font-semibold text-slate-600 dark:text-slate-300"
            >
              Manga / Chapter URL
            </label>
            <div className="flex gap-1.5">
              <input
                id="ac-input-url"
                type="url"
                value={inputUrl}
                onChange={(e) => {
                  setInputUrl(e.target.value);
                  setLoadedApiTitle('');
                }}
                placeholder="https://mangadex.org/title/... or URL | Series Name"
                className="flex-1 min-w-0 px-3 py-2 rounded-lg text-xs border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0b0d14] text-slate-900 dark:text-white focus:outline-none focus:ring-2 focus:ring-indigo-500/40"
              />
              <button
                type="button"
                disabled={loadingChapters || !effectiveInputUrl}
                onClick={handleLoadChapters}
                className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg text-xs font-semibold bg-sky-600 hover:bg-sky-500 text-white disabled:opacity-50 shrink-0"
              >
                {loadingChapters ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <ListChecks className="h-3.5 w-3.5" />
                )}
                <span>Chapters</span>
              </button>
            </div>
          </div>

          <div className="lg:col-span-2 space-y-1">
            <label
              htmlFor="ac-input-series"
              className="text-xs font-semibold text-slate-600 dark:text-slate-300"
            >
              Series Name (optional)
            </label>
            <input
              id="ac-input-series"
              type="text"
              value={customSeriesName}
              onChange={(e) => setCustomSeriesName(e.target.value)}
              placeholder="e.g. Teenage Mercenary"
              className="w-full px-3 py-2 rounded-lg text-xs border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0b0d14] text-slate-900 dark:text-white focus:outline-none focus:ring-2 focus:ring-indigo-500/40"
            />
          </div>

          <div className="lg:col-span-2 space-y-1">
            <label
              htmlFor="ac-input-chapters"
              className="text-xs font-semibold text-slate-600 dark:text-slate-300"
            >
              Range (1-10 | 1,3,7 | +5)
            </label>
            <input
              id="ac-input-chapters"
              type="text"
              value={chapterSpec}
              onChange={(e) => setChapterSpec(e.target.value)}
              placeholder="1-5"
              className="w-full px-3 py-2 rounded-lg text-xs font-semibold text-center border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0b0d14] text-slate-900 dark:text-white focus:outline-none focus:ring-2 focus:ring-indigo-500/40"
            />
          </div>

          <div className="lg:col-span-1 space-y-1">
            <label
              htmlFor="ac-select-lang"
              className="text-xs font-semibold text-slate-600 dark:text-slate-300"
            >
              Lang
            </label>
            <select
              id="ac-select-lang"
              value={selectedLang}
              onChange={(e) => setSelectedLang(e.target.value as ConcretePipelineLang)}
              className="w-full px-2 py-2 rounded-lg text-xs font-semibold border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0b0d14] text-slate-900 dark:text-white focus:outline-none focus:ring-2 focus:ring-indigo-500/40"
            >
              <option value="kr">KR</option>
              <option value="zh">ZH</option>
              <option value="en">EN</option>
            </select>
          </div>

          <div className="lg:col-span-2 space-y-1">
            <label
              htmlFor="ac-select-category"
              className="text-xs font-semibold text-slate-600 dark:text-slate-300"
            >
              Catégorie
            </label>
            <select
              id="ac-select-category"
              value={selectedCategory}
              onChange={(e) => setSelectedCategory(normalizeCategoryId(e.target.value))}
              className="w-full px-2.5 py-2 rounded-lg text-xs font-semibold border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0b0d14] text-slate-900 dark:text-white focus:outline-none focus:ring-2 focus:ring-indigo-500/40"
            >
              <option value="">{UNCATEGORIZED_LABEL}</option>
              {DATASET_CATEGORIES.map((cat) => (
                <option key={cat.id} value={cat.id}>
                  {cat.shortLabel}
                </option>
              ))}
            </select>
          </div>

          <div className="lg:col-span-2 flex items-end">
            <button
              type="button"
              disabled={!effectiveInputUrl}
              onClick={handleAddManualToQueue}
              className="w-full inline-flex items-center justify-center gap-1.5 px-3 py-2 rounded-lg text-xs font-semibold bg-indigo-600 hover:bg-indigo-500 text-white disabled:opacity-50"
            >
              <Plus className="h-3.5 w-3.5" />
              <span>Add to Queue</span>
            </button>
          </div>
        </div>

        {/* Interactive Chapter Picker */}
        {pickerVisible && (
          <div className="rounded-xl bg-sky-500/10 border border-sky-500/25 p-4 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              <span className="font-semibold text-sky-700 dark:text-sky-400">
                {pickerChapters.length} chapters found ({pickedIndices.size} selected)
              </span>
              <div className="flex flex-wrap items-center gap-1.5">
                <button
                  type="button"
                  onClick={() => setPickedIndices(new Set(pickerChapters.map((_, idx) => idx)))}
                  className="px-2.5 py-1 rounded-md bg-white dark:bg-[#1a2030] border border-slate-200 dark:border-[#2b344a] text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-[#232b40]"
                >
                  All
                </button>
                <button
                  type="button"
                  onClick={() =>
                    setPickedIndices(
                      new Set(pickerChapters.slice(0, 10).map((_, idx) => idx))
                    )
                  }
                  className="px-2.5 py-1 rounded-md bg-white dark:bg-[#1a2030] border border-slate-200 dark:border-[#2b344a] text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-[#232b40]"
                >
                  First 10
                </button>
                <button
                  type="button"
                  onClick={() => setPickedIndices(new Set())}
                  className="px-2.5 py-1 rounded-md bg-white dark:bg-[#1a2030] border border-slate-200 dark:border-[#2b344a] text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-[#232b40]"
                >
                  None
                </button>
                <button
                  type="button"
                  disabled={pickedIndices.size === 0}
                  onClick={handleAddPickedChapters}
                  className="px-3 py-1 rounded-md font-semibold bg-sky-600 hover:bg-sky-500 text-white disabled:opacity-50"
                >
                  + Add Selected
                </button>
              </div>
            </div>

            <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-6 gap-2 max-h-56 overflow-y-auto pr-1 text-xs">
              {pickerChapters.map((c, idx) => (
                <label
                  key={`${c.mdId || c.url || c.chapter}_${idx}`}
                  className="flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg bg-white dark:bg-[#0b0d14] border border-slate-200 dark:border-[#23293a] hover:border-sky-500/50 cursor-pointer truncate"
                >
                  <input
                    type="checkbox"
                    checked={pickedIndices.has(idx)}
                    onChange={() => togglePickedIndex(idx)}
                    className="h-3.5 w-3.5 accent-sky-500 shrink-0"
                  />
                  <span className="truncate text-slate-800 dark:text-slate-200" title={c.title}>
                    {c.title}
                  </span>
                </label>
              ))}
            </div>
          </div>
        )}

        {/* Multi-Manga Smart 6-Chapter Sampler */}
        <div className="rounded-xl bg-indigo-500/5 border border-indigo-500/20 p-4 space-y-2.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 className="text-xs font-bold text-indigo-700 dark:text-indigo-400 flex items-center gap-1.5">
                <Sparkles className="h-3.5 w-3.5" aria-hidden="true" />
                <span>Smart Sampler (6 chapters / series)</span>
              </h3>
              <p className="text-[11px] text-slate-500 dark:text-slate-400 mt-0.5">
                Paste one URL per line (optional <code className="font-mono">URL | Series Name</code>) — skips Ch.0, picks Ch.1, Ch.5, and 4 evenly spaced chapters.
              </p>
            </div>
            <button
              type="button"
              disabled={sampling || !multiUrls.trim()}
              onClick={handleSmartSample6}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold bg-indigo-600 hover:bg-indigo-500 text-white disabled:opacity-50 shrink-0"
            >
              {sampling && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
              <span>Auto-Sample 6 Ch / Series</span>
            </button>
          </div>
          <textarea
            rows={3}
            value={multiUrls}
            onChange={(e) => setMultiUrls(e.target.value)}
            placeholder={'https://comic.naver.com/webtoon/list?titleId=758150 | Teenage Mercenary\nhttps://www.webtoons.com/.../list?title_no=4816&page=1'}
            className="w-full p-2.5 rounded-lg font-mono text-xs border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0b0d14] text-slate-900 dark:text-white resize-y focus:outline-none focus:ring-2 focus:ring-indigo-500/40"
          />
        </div>

        {/* Controls */}
        <div className="flex flex-wrap items-center justify-between gap-3 pt-2 border-t border-slate-200 dark:border-[#23293a] text-xs">
          <label className="inline-flex items-center gap-2 cursor-pointer text-slate-700 dark:text-slate-300">
            <input
              type="checkbox"
              checked={autoStitch}
              onChange={(e) => setAutoStitch(e.target.checked)}
              className="h-4 w-4 accent-indigo-500"
            />
            <span>Smart Stitch (avoid split speech bubbles)</span>
          </label>

          <div className="flex items-center gap-2">
            {!running ? (
              <button
                type="button"
                disabled={queue.length === 0}
                onClick={handleStartQueue}
                className="inline-flex items-center gap-1.5 px-4 py-2 rounded-lg text-xs font-semibold bg-emerald-600 hover:bg-emerald-500 text-white disabled:opacity-50"
              >
                <Play className="h-3.5 w-3.5" aria-hidden="true" />
                <span>Start Queue (Extract → OCR → ZIP)</span>
              </button>
            ) : (
              <button
                type="button"
                onClick={() => {
                  stopRequestedRef.current = true;
                  appendLog('Stop requested — halting after current chapter...', 'warn');
                }}
                className="inline-flex items-center gap-1.5 px-4 py-2 rounded-lg text-xs font-semibold bg-rose-600 hover:bg-rose-500 text-white"
              >
                <Square className="h-3.5 w-3.5" aria-hidden="true" />
                <span>Stop</span>
              </button>
            )}
          </div>
        </div>
      </section>

      {/* Queue & Live Logs */}
      <section className="grid grid-cols-1 lg:grid-cols-12 gap-4">
        <div className="lg:col-span-7 rounded-xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] p-5 space-y-3">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-bold text-slate-900 dark:text-white">
              Queue ({queue.length})
            </h2>
            <button
              type="button"
              disabled={running || queue.length === 0}
              onClick={() => setQueue([])}
              className="text-xs font-medium text-rose-500 hover:underline disabled:opacity-40"
            >
              Clear
            </button>
          </div>

          <div className="space-y-2 max-h-72 overflow-y-auto pr-1">
            {queue.length === 0 ? (
              <p className="text-xs text-slate-500 dark:text-slate-400 py-8 text-center">
                Add one or more series above to start collecting.
              </p>
            ) : (
              queue.map((job) => (
                <div
                  key={job.id}
                  className="p-3 rounded-lg bg-slate-50 dark:bg-[#0b0d14] border border-slate-200 dark:border-[#23293a] flex items-center justify-between gap-3 text-xs"
                >
                  <div className="min-w-0 space-y-0.5">
                    <p className="font-semibold text-slate-900 dark:text-white truncate flex flex-wrap items-center gap-1.5">
                      <span>{job.series}</span>
                      <span className="text-indigo-600 dark:text-indigo-400 uppercase font-mono">
                        [{job.lang}]
                      </span>
                      {(() => {
                        const catMeta = getCategoryMeta(job.category);
                        if (!catMeta) return null;
                        return (
                          <span className={`inline-flex items-center px-1.5 py-0.5 rounded border text-[10px] font-semibold ${catMeta.badgeClass}`}>
                            {catMeta.shortLabel}
                          </span>
                        );
                      })()}
                    </p>
                    <p className="text-[11px] text-slate-500 dark:text-slate-400 truncate">
                      {job.chapters.length} chapters: {job.chapters.map((c) => c.chapter).join(', ')}
                    </p>
                    <p
                      className={`text-[10px] font-mono ${
                        job.status === 'done'
                          ? 'text-emerald-600 dark:text-emerald-400'
                          : job.status === 'running'
                            ? 'text-amber-600 dark:text-amber-400'
                            : job.status === 'stopped'
                              ? 'text-rose-500'
                              : 'text-slate-500 dark:text-slate-400'
                      }`}
                    >
                      {job.statusText}
                    </p>
                  </div>

                  {!running && (
                    <button
                      type="button"
                      onClick={() => setQueue((prev) => prev.filter((q) => q.id !== job.id))}
                      aria-label={`Remove ${job.series} from queue`}
                      className="p-1.5 rounded-lg text-slate-400 hover:text-rose-500 hover:bg-rose-500/10 shrink-0"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  )}
                </div>
              ))
            )}
          </div>
        </div>

        <div className="lg:col-span-5 rounded-xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] p-5 space-y-3">
          <h2 className="text-sm font-bold text-slate-900 dark:text-white">Live Log</h2>
          <div
            ref={logContainerRef}
            className="h-64 overflow-y-auto rounded-lg bg-slate-950 border border-slate-800 p-3 font-mono text-[11px] space-y-1 text-slate-300"
          >
            {logs.length === 0 ? (
              <p className="text-slate-500">Waiting for activity...</p>
            ) : (
              logs.map((entry) => (
                <div
                  key={entry.id}
                  className={
                    entry.level === 'ok'
                      ? 'text-emerald-400'
                      : entry.level === 'warn'
                        ? 'text-amber-400'
                        : entry.level === 'err'
                          ? 'text-rose-400'
                          : 'text-slate-300'
                  }
                >
                  [{entry.time}] {entry.message}
                </div>
              ))
            )}
          </div>
        </div>
      </section>

      {/* Compressed Archives */}
      <section className="rounded-xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="text-sm font-bold text-slate-900 dark:text-white flex items-center gap-2">
              <Archive className="h-4 w-4 text-indigo-500" aria-hidden="true" />
              <span>
                Compressed Archives (<code className="font-mono text-xs">data/auto_dataset/</code>)
              </span>
            </h2>
            <p className="text-[11px] text-slate-500 dark:text-slate-400 mt-0.5">
              Each chapter is compressed as a <code>.zip</code> (WebP pages + <code>ocr_bubbles.json</code>).
            </p>
          </div>

          <div className="flex items-center gap-2 text-xs font-semibold">
            <span className="px-2.5 py-1 rounded-lg bg-indigo-500/15 text-indigo-600 dark:text-indigo-400 font-mono-tabular">
              {totalArchives} chapters
            </span>
            <span className="px-2.5 py-1 rounded-lg bg-emerald-500/15 text-emerald-600 dark:text-emerald-400 font-mono-tabular">
              {totalMb} MB
            </span>
            <button
              type="button"
              onClick={loadArchives}
              className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border border-slate-200 dark:border-[#23293a] hover:bg-slate-50 dark:hover:bg-[#1a2030] text-slate-700 dark:text-slate-200"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loadingArchives ? 'animate-spin' : ''}`} />
              <span>Refresh</span>
            </button>
          </div>
        </div>

        {loadingArchives && archives.length === 0 ? (
          <div className="py-10 text-center text-xs text-slate-500">Loading archives...</div>
        ) : archives.length === 0 ? (
          <div className="rounded-lg border border-dashed border-slate-300 dark:border-[#23293a] py-10 text-center text-xs text-slate-500 dark:text-slate-400">
            No compressed archives yet.
          </div>
        ) : (
          <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-3 lg:grid-cols-4 gap-3">
            {archives.map((item) => (
              <article
                key={`${item.series}/${item.filename}`}
                className="p-3.5 rounded-xl bg-slate-50 dark:bg-[#0b0d14] border border-slate-200 dark:border-[#23293a] space-y-2 text-xs"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="font-bold text-indigo-600 dark:text-indigo-400 truncate">
                    {item.series}
                  </span>
                  <span className="px-1.5 py-0.5 rounded bg-slate-200 dark:bg-slate-800 text-[10px] uppercase font-mono shrink-0">
                    {item.lang}
                  </span>
                </div>
                {(() => {
                  const catMeta = getCategoryMeta(item.category);
                  if (!catMeta) return null;
                  return (
                    <span className={`inline-flex items-center px-1.5 py-0.5 rounded border text-[10px] font-semibold ${catMeta.badgeClass}`}>
                      {catMeta.shortLabel}
                    </span>
                  );
                })()}
                <p className="font-semibold text-slate-900 dark:text-white truncate">
                  {item.filename} — {item.total_bubbles} bubbles
                </p>
                <p className="text-[11px] text-slate-500 dark:text-slate-400">
                  {item.total_pages} pages · <strong>{item.size_mb} MB</strong>
                </p>
                <div className="flex items-center gap-1.5 pt-1">
                  <a
                    href={item.download_url}
                    className="flex-1 inline-flex items-center justify-center gap-1.5 py-1.5 rounded-lg font-semibold bg-emerald-600 hover:bg-emerald-500 text-white"
                  >
                    <Download className="h-3.5 w-3.5" aria-hidden="true" />
                    <span>Download</span>
                  </a>
                  {confirmDeleteArchiveKey === `${item.series}/${item.filename}` ? (
                    <div className="inline-flex items-center gap-1">
                      <button
                        type="button"
                        onClick={() => void handleDeleteArchive(item)}
                        className="px-2 py-1 rounded-md bg-rose-600 hover:bg-rose-500 text-white text-[10px] font-bold"
                      >
                        Oui
                      </button>
                      <button
                        type="button"
                        onClick={() => setConfirmDeleteArchiveKey(null)}
                        className="px-2 py-1 rounded-md bg-slate-200 dark:bg-[#23293a] text-slate-700 dark:text-slate-200 text-[10px] font-semibold"
                      >
                        Non
                      </button>
                    </div>
                  ) : (
                    <button
                      type="button"
                      onClick={() => setConfirmDeleteArchiveKey(`${item.series}/${item.filename}`)}
                      aria-label={`Delete archive ${item.series}/${item.filename}`}
                      className="p-1.5 rounded-lg bg-rose-500/10 text-rose-500 hover:bg-rose-500 hover:text-white transition-colors"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  )}
                </div>
              </article>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
