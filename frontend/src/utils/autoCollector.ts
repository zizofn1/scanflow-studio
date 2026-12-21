import type {
  AutoCollectorArchiveItem,
  AutoCollectorChapterRef,
} from '../types/scanflow';
import type { ConcretePipelineLang } from './lang';
import type { CategoryOrEmpty } from './categories';

export const AUTO_COLLECTOR_QUEUE_STORAGE_KEY = 'scanflow_autocollector_queue_v1';
export const AUTO_COLLECTOR_LOGS_STORAGE_KEY = 'scanflow_autocollector_logs_v1';
export const AUTO_COLLECTOR_MAX_LOGS = 300;

export interface StorageLike {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem(key: string): void;
}

export interface AutoCollectorQueueJob {
  id: string;
  series: string;
  url: string;
  chapters: AutoCollectorChapterRef[];
  lang: ConcretePipelineLang;
  category: CategoryOrEmpty;
  autoStitch: boolean;
  status: 'pending' | 'running' | 'done' | 'stopped';
  statusText: string;
  completedChapters?: number;
  skippedChapters?: number;
}

export interface AutoCollectorLogEntry {
  id: string;
  time: string;
  level: 'info' | 'ok' | 'warn' | 'err';
  message: string;
}

export interface AutoCollectorProgress {
  done: number;
  total: number;
  currentSeries: string;
  currentChapter: string;
}

export interface DetectedSeriesInfo {
  series: string;
  chapter: string;
}

export interface ParsedAutoCollectorLine {
  url: string;
  customName: string;
}

const GENERIC_SERIES_TOKENS = new Set([
  'list',
  'index',
  'comic',
  'manga',
  'manhwa',
  'webtoon',
  'title',
  'series',
  'chapters',
  'chapter',
  'detail',
  'episode',
]);

const QUERY_ID_PARAMS = [
  'titleId',
  'title_id',
  'title_no',
  'id',
  'comic_id',
  'manga_id',
  'series_id',
  'book_id',
];

const CHAPTER_QUERY_PARAMS = new Set(['no', 'episode_no', 'ch', 'chapter', 'page']);

export function parseAutoCollectorLine(line: string): ParsedAutoCollectorLine {
  const trimmed = line.trim();
  if (!trimmed) {
    return { url: '', customName: '' };
  }
  const pipeIdx = trimmed.indexOf('|');
  if (pipeIdx === -1) {
    return { url: trimmed, customName: '' };
  }
  return {
    url: trimmed.slice(0, pipeIdx).trim(),
    customName: trimmed.slice(pipeIdx + 1).trim(),
  };
}

export function isGenericSeriesName(name: string): boolean {
  const normalized = name.trim().toLowerCase().replace(/[\s_-]+/g, '');
  return !normalized || GENERIC_SERIES_TOKENS.has(normalized);
}

function shortUrlHash(input: string): string {
  let hash = 0x811c9dc5;
  for (let i = 0; i < input.length; i++) {
    hash ^= input.charCodeAt(i);
    hash = Math.imul(hash, 0x01000193);
  }
  return (hash >>> 0).toString(16).padStart(8, '0');
}

export function detectSeriesAndChapterFromUrl(urlStr = ''): DetectedSeriesInfo {
  let series = '';
  let rawSlug = false;
  let chapter = '';

  const trimmed = urlStr.trim();
  if (trimmed) {
    try {
      const normalized = /^https?:\/\//i.test(trimmed) ? trimmed : `https://${trimmed}`;
      const u = new URL(normalized);
      const hostname = u.hostname.toLowerCase();
      const epParam =
        u.searchParams.get('episode_no') ||
        u.searchParams.get('ch') ||
        u.searchParams.get('chapter');
      if (epParam) chapter = epParam;

      const parts = u.pathname.split('/').filter(Boolean);

      // Naver: comic.naver.com/webtoon/list?titleId=758150 or /detail?titleId=758150&no=5
      if (hostname.includes('comic.naver.com')) {
        const titleId = u.searchParams.get('titleId') || u.searchParams.get('title_id');
        if (titleId) {
          series = `naver_${titleId.trim()}`;
          rawSlug = true;
        }
        if (!chapter) {
          const noParam = u.searchParams.get('no');
          if (noParam) chapter = noParam;
        }
      }
      // Mihumh: mihumh.com/comic/<id>
      else if (hostname.includes('mihumh.com')) {
        const cIdx = parts.findIndex((p) => /^comic$/i.test(p));
        if (cIdx >= 0 && parts[cIdx + 1]) {
          series = `mihumh_${parts[cIdx + 1].trim()}`;
          rawSlug = true;
        }
        for (const seg of parts) {
          const cm =
            seg.match(/^(?:chapter|chapitre|ch|ep|episode)[-_]?(\d+(?:\.\d+)?)$/i) ||
            seg.match(/^(\d+(?:\.\d+)?)$/);
          if (cm && seg !== parts[cIdx + 1]) {
            chapter = cm[1];
          }
        }
      }
      // Webtoons: /en/action/doom-breaker/s3-episode-102/...
      else if (hostname.includes('webtoons.com')) {
        if (parts.length >= 3 && !isGenericSeriesName(parts[2])) {
          series = parts[2];
        } else {
          const titleNo = u.searchParams.get('title_no');
          if (titleNo) {
            series = `webtoons_${titleNo.trim()}`;
            rawSlug = true;
          }
        }
      } else {
        // Generic: /manga/<series>/<chapter>/ or /series/<series>/chapter-59/
        const mIdx = parts.findIndex((p) =>
          /^(?:manga|series|comic|manhwa|webtoon|title)$/i.test(p)
        );
        if (
          mIdx >= 0 &&
          parts[mIdx + 1] &&
          !/^[a-f0-9-]{36}$/i.test(parts[mIdx + 1]) &&
          !isGenericSeriesName(parts[mIdx + 1])
        ) {
          series = parts[mIdx + 1];
        }
        for (const seg of parts) {
          const cm =
            seg.match(/^(?:chapter|chapitre|ch|ep|episode)[-_]?(\d+(?:\.\d+)?)$/i) ||
            seg.match(/^(\d+(?:\.\d+)?)$/);
          if (cm) {
            chapter = cm[1];
          }
        }
      }

      // Generic fallback guard: never return empty or generic collision-prone tokens
      if (hostname.includes('.') && (!series || (!rawSlug && isGenericSeriesName(series)))) {
        const hostToken =
          hostname
            .replace(/^www\./i, '')
            .split('.')[0]
            .replace(/[^a-z0-9]/g, '') || 'site';

        let foundId = '';
        for (const key of QUERY_ID_PARAMS) {
          const val = u.searchParams.get(key);
          if (val && val.trim()) {
            foundId = val.trim().replace(/[^a-zA-Z0-9_-]/g, '');
            break;
          }
        }

        if (foundId) {
          series = `${hostToken}_${foundId}`;
        } else {
          const keptParams: string[] = [];
          const sortedKeys = Array.from(new Set(Array.from(u.searchParams.keys()))).sort();
          for (const k of sortedKeys) {
            if (!CHAPTER_QUERY_PARAMS.has(k.toLowerCase())) {
              const v = u.searchParams.get(k) || '';
              keptParams.push(`${k}=${v}`);
            }
          }
          const hashInput = `${hostname}${u.pathname}${keptParams.length ? `?${keptParams.join('&')}` : ''}`;
          series = `${hostToken}_${shortUrlHash(hashInput)}`;
        }
        rawSlug = true;
      }
    } catch {
      // Invalid URL while typing
    }
  }

  const finalSeries = rawSlug
    ? series.trim()
    : series
        .replace(/[-_]+/g, ' ')
        .replace(/\b\w/g, (c) => c.toUpperCase())
        .trim();

  return { series: finalSeries, chapter };
}

export function resolveAutoCollectorSeriesName(
  customName: string,
  apiTitle: string,
  url: string
): string {
  const custom = customName.trim();
  if (custom) return custom;
  const api = apiTitle.trim();
  if (api && !isGenericSeriesName(api)) return api;
  return detectSeriesAndChapterFromUrl(url).series || 'Manga';
}

export function resolveChapterUrlFromTemplate(baseUrl: string, ch: string): string {
  let url = baseUrl.trim();
  if (!/^https?:\/\//i.test(url)) url = `https://${url}`;
  if (!ch) return url;
  if (/\{ch(?:apter)?\}/i.test(url)) {
    return url.replace(/\{ch(?:apter)?\}/gi, encodeURIComponent(ch));
  }
  if (/mangadex\.org\/title\//i.test(url)) return url;
  const queryChapPattern = /([?&](?:episode_no|chapter_no|ch|chapter|ep)=)(\d+(?:\.\d+)?)/i;
  if (queryChapPattern.test(url)) {
    return url.replace(queryChapPattern, `$1${ch}`);
  }
  const chapPattern = /(\b(?:chapter|chapitre|ch|ep|episode)[-_\/]?)(\d+(?:\.\d+)?)/i;
  if (chapPattern.test(url)) {
    return url.replace(chapPattern, `$1${ch}`);
  }
  const trailingNum = url.match(/^(.*\/)(\d+(?:\.\d+)?)(\/?)$/);
  if (trailingNum) {
    return `${trailingNum[1]}${ch}${trailingNum[3]}`;
  }
  return `${url.replace(/\/+$/, '')}/chapter-${ch}/`;
}

export function pickSmart6Chapters<T extends { chapter: string }>(rawChapters: T[]): T[] {
  // Exclude chapter 0 / 0.0 (prologue) and sort ascending by chapter number
  const valid = rawChapters
    .filter(
      (c) => parseFloat(c.chapter) > 0 || !/^0(?:\.0+)?$/.test(String(c.chapter).trim())
    )
    .slice()
    .sort((a, b) => (parseFloat(a.chapter) || 0) - (parseFloat(b.chapter) || 0));

  if (valid.length <= 6) return valid;

  const picked: T[] = [];
  const usedIdx = new Set<number>();
  const addAt = (idx: number) => {
    const i = Math.max(0, Math.min(valid.length - 1, idx));
    if (!usedIdx.has(i)) {
      usedIdx.add(i);
      picked.push(valid[i]);
      return true;
    }
    return false;
  };

  // 1. Always Chapter 1 (not 0)
  const idx1 = valid.findIndex((c) => parseFloat(c.chapter) === 1);
  addAt(idx1 >= 0 ? idx1 : 0);

  // 2. Always Chapter 5
  const idx5 = valid.findIndex((c) => parseFloat(c.chapter) === 5);
  addAt(idx5 >= 0 ? idx5 : Math.min(4, valid.length - 1));

  // 3. Pick 4 evenly spaced chapters across the series
  const n = valid.length;
  const targets = [
    Math.round(n * 0.25),
    Math.round(n * 0.5),
    Math.round(n * 0.75),
    n - 1,
  ];
  for (let t of targets) {
    while (usedIdx.has(t) && t < n - 1) t++;
    while (usedIdx.has(t) && t > 0) t--;
    addAt(t);
  }

  return picked.slice(0, 6);
}

function getDefaultStorage(storage?: StorageLike | null): StorageLike | null {
  if (storage !== undefined) return storage;
  if (typeof window === 'undefined') return null;
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

export function hydrateAutoCollectorQueue(raw: unknown): AutoCollectorQueueJob[] {
  if (!Array.isArray(raw)) return [];
  const validStatuses = new Set(['pending', 'running', 'done', 'stopped']);
  const result: AutoCollectorQueueJob[] = [];
  for (const item of raw) {
    if (!item || typeof item !== 'object') continue;
    const obj = item as Partial<AutoCollectorQueueJob>;
    if (typeof obj.id !== 'string' || typeof obj.series !== 'string' || !Array.isArray(obj.chapters)) {
      continue;
    }
    const rawStatus = typeof obj.status === 'string' && validStatuses.has(obj.status)
      ? (obj.status as AutoCollectorQueueJob['status'])
      : 'pending';
    const wasRunning = rawStatus === 'running';
    result.push({
      id: obj.id,
      series: obj.series,
      url: typeof obj.url === 'string' ? obj.url : '',
      chapters: obj.chapters,
      lang: obj.lang || 'kr',
      category: typeof obj.category === 'string' ? (obj.category as CategoryOrEmpty) : '',
      autoStitch: obj.autoStitch !== false,
      status: wasRunning ? 'pending' : rawStatus,
      statusText: wasRunning
        ? 'Interrupted — ready to resume'
        : typeof obj.statusText === 'string'
          ? obj.statusText
          : 'Pending',
      completedChapters: typeof obj.completedChapters === 'number' ? obj.completedChapters : undefined,
      skippedChapters: typeof obj.skippedChapters === 'number' ? obj.skippedChapters : undefined,
    });
  }
  return result;
}

export function extractHostFromUrl(url: string): string {
  const raw = String(url || '').trim();
  if (!raw) return '';
  try {
    return new URL(raw).hostname.toLowerCase().replace(/^www\./, '');
  } catch {
    return '';
  }
}

export function classifyEmptyExtractOutcome(res: {
  reason?: string;
  daily_limit?: boolean;
  app_exclusive?: boolean;
}): 'app_exclusive' | 'daily_limit' | 'empty' {
  if (Boolean(res.app_exclusive) || res.reason === 'app_exclusive') {
    return 'app_exclusive';
  }
  if (Boolean(res.daily_limit) || res.reason === 'daily_limit') {
    return 'daily_limit';
  }
  return 'empty';
}

export function loadPersistedQueue(storage?: StorageLike | null): AutoCollectorQueueJob[] {
  const store = getDefaultStorage(storage);
  if (!store) return [];
  try {
    const raw = store.getItem(AUTO_COLLECTOR_QUEUE_STORAGE_KEY);
    if (!raw) return [];
    return hydrateAutoCollectorQueue(JSON.parse(raw));
  } catch {
    return [];
  }
}

export function savePersistedQueue(
  queue: AutoCollectorQueueJob[],
  storage?: StorageLike | null
): void {
  const store = getDefaultStorage(storage);
  if (!store) return;
  try {
    if (queue.length === 0) {
      store.removeItem(AUTO_COLLECTOR_QUEUE_STORAGE_KEY);
    } else {
      store.setItem(AUTO_COLLECTOR_QUEUE_STORAGE_KEY, JSON.stringify(queue));
    }
  } catch {
    // Ignore quota or private-mode errors
  }
}

export function clearPersistedQueue(storage?: StorageLike | null): void {
  const store = getDefaultStorage(storage);
  if (!store) return;
  try {
    store.removeItem(AUTO_COLLECTOR_QUEUE_STORAGE_KEY);
  } catch {
    // Ignore
  }
}

export function loadPersistedLogs(storage?: StorageLike | null): AutoCollectorLogEntry[] {
  const store = getDefaultStorage(storage);
  if (!store) return [];
  try {
    const raw = store.getItem(AUTO_COLLECTOR_LOGS_STORAGE_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    const validLevels = new Set(['info', 'ok', 'warn', 'err']);
    const result: AutoCollectorLogEntry[] = [];
    for (const item of parsed) {
      if (!item || typeof item !== 'object') continue;
      const obj = item as Partial<AutoCollectorLogEntry>;
      if (typeof obj.id !== 'string' || typeof obj.message !== 'string') continue;
      result.push({
        id: obj.id,
        time: typeof obj.time === 'string' ? obj.time : '',
        level:
          typeof obj.level === 'string' && validLevels.has(obj.level)
            ? (obj.level as AutoCollectorLogEntry['level'])
            : 'info',
        message: obj.message,
      });
    }
    return result.slice(-AUTO_COLLECTOR_MAX_LOGS);
  } catch {
    return [];
  }
}

export function savePersistedLogs(
  logs: AutoCollectorLogEntry[],
  storage?: StorageLike | null
): void {
  const store = getDefaultStorage(storage);
  if (!store) return;
  try {
    if (logs.length === 0) {
      store.removeItem(AUTO_COLLECTOR_LOGS_STORAGE_KEY);
    } else {
      store.setItem(
        AUTO_COLLECTOR_LOGS_STORAGE_KEY,
        JSON.stringify(logs.slice(-AUTO_COLLECTOR_MAX_LOGS))
      );
    }
  } catch {
    // Ignore quota or private-mode errors
  }
}

export function clearPersistedLogs(storage?: StorageLike | null): void {
  const store = getDefaultStorage(storage);
  if (!store) return;
  try {
    store.removeItem(AUTO_COLLECTOR_LOGS_STORAGE_KEY);
  } catch {
    // Ignore
  }
}

export function safeSegment(name: string, fallback = 'chapter'): string {
  const cleaned = (name || '')
    .trim()
    .replace(/[<>:"/\\|?*\x00-\x1F]+/g, '_')
    .replace(/\s+/g, '_')
    .replace(/^[._]+|[._]+$/g, '');
  return cleaned.slice(0, 80) || fallback;
}

export function resolveAutoCollectorSeriesSlug(series: string, url = ''): string {
  const cand = safeSegment((series || '').trim().toLowerCase().replace(/\s+/g, '_'), '');
  if (cand && !isGenericSeriesName(cand)) {
    return cand;
  }
  const detected = detectSeriesAndChapterFromUrl(url).series;
  const fromUrl = safeSegment((detected || '').trim().toLowerCase().replace(/\s+/g, '_'), '');
  if (fromUrl && !isGenericSeriesName(fromUrl)) {
    return fromUrl;
  }
  return 'manga';
}

export function formatAutoCollectorChapterFilename(chapter: string): string {
  const chClean = (chapter || '').trim();
  if (/^\d+$/.test(chClean)) {
    return `ch${String(parseInt(chClean, 10)).padStart(2, '0')}.zip`;
  }
  return `${safeSegment(chClean, 'ch01')}.zip`;
}

export function findExistingAutoCollectorArchive(
  archives: AutoCollectorArchiveItem[],
  series: string,
  chapter: string,
  url = ''
): AutoCollectorArchiveItem | null {
  if (!archives || archives.length === 0) return null;
  const expectedSlug = resolveAutoCollectorSeriesSlug(series, url).toLowerCase();
  const expectedFilename = formatAutoCollectorChapterFilename(chapter).toLowerCase();
  const chTrim = (chapter || '').trim();
  const chNum = /^\d+(?:\.\d+)?$/.test(chTrim) ? parseFloat(chTrim) : NaN;

  for (const item of archives) {
    if ((item.series || '').toLowerCase() !== expectedSlug) continue;
    if ((item.filename || '').toLowerCase() === expectedFilename) return item;
    const itemCh = (item.chapter || '').trim();
    if (itemCh && itemCh === chTrim) return item;
    if (!Number.isNaN(chNum) && /^\d+(?:\.\d+)?$/.test(itemCh) && parseFloat(itemCh) === chNum) {
      return item;
    }
  }
  return null;
}
