import type { CaptureSummary, MangaChapterListing, SeriesGroup } from '../types/scanflow';
import { cleanSeriesSuffixes, normalizeSeriesKey } from './grouping';

const MONTH_PATTERN =
  '(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\\.?';

const WRAPPED_DATE_RE = new RegExp(
  `[\\(\\[\\{]\\s*(?:(?:19|20)\\d{2}[-/.]\\d{1,2}[-/.]\\d{1,2}(?:[T\\s_-]\\d{2}[:_-]\\d{2}(?:[:_-]\\d{2})?)?|\\d{1,2}[-/.]\\d{1,2}[-/.](?:19|20)\\d{2}|${MONTH_PATTERN}\\s+\\d{1,2},?\\s+(?:19|20)\\d{2}|\\d{1,2}\\s+${MONTH_PATTERN}\\s+(?:19|20)\\d{2})\\s*[\\)\\]\\}]`,
  'gi'
);
const ISO_TS_RE =
  /\b(?:19|20)\d{2}[-/.]\d{1,2}[-/.]\d{1,2}(?:[T\s_-]\d{2}[:_-]\d{2}(?:[:_-]\d{2})?(?:[_-][0-9a-f]{4,8})?)?\b/gi;
const COMPACT_TS_RE = /\b(?:19|20)\d{6}(?:[_-]\d{4,6})?\b/g;
const NUMERIC_DMY_RE = /\b\d{1,2}[-/.]\d{1,2}[-/.](?:19|20)\d{2}\b/g;
const EN_MDY_RE = new RegExp(`\\b${MONTH_PATTERN}\\s+\\d{1,2},?\\s+(?:19|20)\\d{2}\\b`, 'gi');
const EN_DMY_RE = new RegExp(`\\b\\d{1,2}\\s+${MONTH_PATTERN}\\s+(?:19|20)\\d{2}\\b`, 'gi');

function formatCompactNumber(rawNum: string): string {
  const [intPartRaw, fracPartRaw] = rawNum.split('.');
  const intPart = intPartRaw.replace(/^0+(?=\d)/, '') || '0';
  if (!fracPartRaw) return intPart;
  const fracPart = fracPartRaw.replace(/0+$/, '');
  return fracPart ? `${intPart}.${fracPart}` : intPart;
}

/**
 * Strips leaked capture timestamps and scraped release dates from chapter/job display names
 * without modifying raw folder IDs.
 */
export function cleanChapterDisplayName(raw?: string | null): string {
  if (!raw) return '';
  return raw
    .replace(/_/g, ' ')
    .replace(WRAPPED_DATE_RE, ' ')
    .replace(ISO_TS_RE, ' ')
    .replace(COMPACT_TS_RE, ' ')
    .replace(NUMERIC_DMY_RE, ' ')
    .replace(EN_MDY_RE, ' ')
    .replace(EN_DMY_RE, ' ')
    .replace(/\(\s*\)|\[\s*\]/g, ' ')
    .replace(/\s+/g, ' ')
    .replace(/[\s\-–—:|·,]+$/g, '')
    .replace(/^[\s\-–—:|·,]+/g, '')
    .trim();
}

/**
 * Strips leaked dates/timestamps and chapter suffixes for clean series display names.
 */
export function cleanSeriesDisplayName(raw?: string | null): string {
  if (!raw) return 'Untitled Series';
  const cleaned = cleanChapterDisplayName(raw);
  if (!cleaned) return 'Untitled Series';
  return cleanSeriesSuffixes(cleaned);
}

/**
 * Formats a compact, non-truncating chapter badge (e.g., "Ep. 34", "Ch. 114", "1화")
 * after stripping leaked dates/timestamps so years or days are never mistaken for chapter numbers.
 */
export function formatShortChapterBadge(
  input?:
    | Pick<CaptureSummary, 'chapter' | 'title' | 'folder'>
    | { chapter?: string; title?: string; folder?: string }
    | string
    | null
): string {
  const chRaw = typeof input === 'string' ? '' : input?.chapter || '';
  const titleRaw = typeof input === 'string' ? input : input?.title || '';
  const folderRaw = typeof input === 'string' ? '' : input?.folder || '';

  const cleanedChapter = cleanChapterDisplayName(chRaw);
  const cleanedTitle = cleanChapterDisplayName(titleRaw);
  const cleanedFolder = cleanChapterDisplayName(folderRaw);
  const candidates = [cleanedChapter, cleanedTitle, cleanedFolder].filter(Boolean);

  for (const text of candidates) {
    const kr = text.match(/(\d+(?:\.\d+)?)\s*화/);
    if (kr) return `${formatCompactNumber(kr[1])}화`;
  }

  for (const text of candidates) {
    const ep = text.match(/\b(?:ep\.?|episode)\s*#?\s*(\d+(?:\.\d+)?)/i);
    if (ep) return `Ep. ${formatCompactNumber(ep[1])}`;
  }

  for (const text of candidates) {
    const zh = text.match(/第\s*(\d+(?:\.\d+)?)\s*[話话回]/);
    if (zh) return `Ch. ${formatCompactNumber(zh[1])}`;
    const ch = text.match(/\b(?:ch\.?|chapter|chapitre)\s*#?\s*(\d+(?:\.\d+)?)/i);
    if (ch) return `Ch. ${formatCompactNumber(ch[1])}`;
  }

  if (/^\d+(?:\.\d+)?$/.test(cleanedChapter)) {
    return `Ch. ${formatCompactNumber(cleanedChapter)}`;
  }

  if (cleanedChapter) {
    return cleanedChapter;
  }

  for (const text of [cleanedTitle, cleanedFolder]) {
    const m = text.match(/(\d+(?:\.\d+)?)/);
    if (m) return `Ch. ${formatCompactNumber(m[1])}`;
  }

  return 'Ch. 1';
}

export function normalizeChapterUrl(raw?: string): string {
  if (!raw) return '';
  try {
    const u = new URL(raw.trim());
    return `${u.protocol.toLowerCase()}//${u.host.toLowerCase()}${u.pathname.replace(/\/+$/, '')}${u.search}`;
  } catch {
    return raw.trim().replace(/\/+$/, '').toLowerCase();
  }
}

/**
 * Normalizes a strictly numeric chapter token ("010" -> "10", "10.0" -> "10", "10.50" -> "10.5").
 * Returns null for non-numeric titles ("Prologue", "Extra", "").
 */
export function normalizeCanonicalChapterKey(raw?: string | number | null): string | null {
  if (raw === null || raw === undefined) return null;
  const cleaned = String(raw)
    .trim()
    .replace(/^(?:ch(?:apter)?|chapitre|ep(?:isode)?)\s*\.?\s*/i, '')
    .trim();
  if (!cleaned || !/^\d+(?:\.\d+)?$/.test(cleaned)) return null;
  const [intPartRaw, fracPartRaw] = cleaned.split('.');
  const intPart = intPartRaw.replace(/^0+(?=\d)/, '') || '0';
  if (!fracPartRaw) return intPart;
  const fracPart = fracPartRaw.replace(/0+$/, '');
  return fracPart ? `${intPart}.${fracPart}` : intPart;
}

/**
 * Extracts distinct non-empty group names across chapters and their alternates,
 * putting "Official" first when present, then sorted by coverage count descending.
 */
export function extractAvailableGroups(chapters: MangaChapterListing[]): string[] {
  const counts = new Map<string, { label: string; count: number; isOfficial: boolean }>();
  const register = (group?: string, isOfficial?: boolean) => {
    const label = (group || '').trim();
    if (!label) return;
    const key = label.toLowerCase();
    const existing = counts.get(key);
    if (existing) {
      existing.count += 1;
      if (isOfficial || key === 'official') existing.isOfficial = true;
    } else {
      counts.set(key, {
        label,
        count: 1,
        isOfficial: Boolean(isOfficial || key === 'official'),
      });
    }
  };

  for (const ch of chapters) {
    const seenInRow = new Set<string>();
    const pGroup = (ch.group || '').trim();
    if (pGroup) {
      seenInRow.add(pGroup.toLowerCase());
      register(pGroup, ch.is_official);
    }
    for (const alt of ch.alternates || []) {
      const aGroup = (alt.group || '').trim();
      if (!aGroup) continue;
      const key = aGroup.toLowerCase();
      if (seenInRow.has(key)) continue;
      seenInRow.add(key);
      register(aGroup, alt.is_official);
    }
  }

  return Array.from(counts.values())
    .sort((a, b) => {
      if (a.isOfficial !== b.isOfficial) return a.isOfficial ? -1 : 1;
      if (a.count !== b.count) return b.count - a.count;
      return a.label.localeCompare(b.label);
    })
    .map((entry) => entry.label);
}

/**
 * Applies the selected group filter ("auto" keeps the canonical best row).
 * Selecting a specific group swaps each row's active url/title/group/date/is_official
 * to that group's alternate when available.
 */
export function applyGroupFilter(
  chapters: MangaChapterListing[],
  selectedGroup: string
): MangaChapterListing[] {
  const target = (selectedGroup || '').trim().toLowerCase();
  if (!target || target === 'auto') {
    return chapters;
  }

  return chapters.map((ch) => {
    const primaryGroup = (ch.group || '').trim().toLowerCase();
    if (primaryGroup === target) {
      return ch;
    }
    const matchingAlt = (ch.alternates || []).find(
      (alt) => (alt.group || '').trim().toLowerCase() === target
    );
    if (!matchingAlt) {
      return ch;
    }
    return {
      ...ch,
      url: matchingAlt.url,
      title: matchingAlt.title || ch.title,
      group: matchingAlt.group || ch.group,
      date: matchingAlt.date || ch.date,
      is_official: matchingAlt.is_official ?? (target === 'official'),
    };
  });
}

export interface ImportedChapterMatcher {
  urlSet: Set<string>;
  chapterKeySet: Set<string>;
  isImported: (ch: Pick<MangaChapterListing, 'url' | 'chapter'>) => boolean;
}

/**
 * Matches a chapter as imported by EITHER normalized URL across the library
 * OR canonical chapter number within the current series.
 */
export function buildImportedChapterMatcher(
  libraryGroups: SeriesGroup[],
  seriesTitle: string,
  sessionImportedUrls: string[] = [],
  sessionImportedChapterKeys: string[] = []
): ImportedChapterMatcher {
  const urlSet = new Set<string>();
  const chapterKeySet = new Set<string>();
  const targetSeriesKey = normalizeSeriesKey(seriesTitle || '');

  for (const grp of libraryGroups) {
    const isSameSeries =
      Boolean(targetSeriesKey) && normalizeSeriesKey(grp.name) === targetSeriesKey;
    for (const ch of grp.chapters) {
      const normUrl = normalizeChapterUrl(ch.url);
      if (normUrl) urlSet.add(normUrl);
      if (isSameSeries) {
        const canon = normalizeCanonicalChapterKey(ch.chapter);
        if (canon !== null) chapterKeySet.add(canon);
      }
    }
  }

  for (const u of sessionImportedUrls) {
    const normUrl = normalizeChapterUrl(u);
    if (normUrl) urlSet.add(normUrl);
  }
  for (const k of sessionImportedChapterKeys) {
    const canon = normalizeCanonicalChapterKey(k);
    if (canon !== null) chapterKeySet.add(canon);
  }

  const isImported = (ch: Pick<MangaChapterListing, 'url' | 'chapter'>): boolean => {
    const normUrl = normalizeChapterUrl(ch.url);
    if (normUrl && urlSet.has(normUrl)) return true;
    const canon = normalizeCanonicalChapterKey(ch.chapter);
    if (canon !== null && chapterKeySet.has(canon)) return true;
    return false;
  };

  return { urlSet, chapterKeySet, isImported };
}

export function parseRangeInput(raw: string): [number, number] | null {
  const clean = raw.trim().replace(/\s+/g, '');
  if (!clean) return null;
  const mRange = clean.match(/^(\d+(?:\.\d+)?)[-–:](\d+(?:\.\d+)?)$/);
  if (mRange) {
    const a = parseFloat(mRange[1]);
    const b = parseFloat(mRange[2]);
    return [Math.min(a, b), Math.max(a, b)];
  }
  const mSingle = clean.match(/^(\d+(?:\.\d+)?)$/);
  if (mSingle) {
    const n = parseFloat(mSingle[1]);
    return [n, n];
  }
  return null;
}

/**
 * Selects unique chapter URLs matching the given range expression over the displayed list.
 */
export function selectChaptersByRange(
  chapters: MangaChapterListing[],
  rawRange: string
): string[] | null {
  const parts = rawRange
    .split(',')
    .map((s) => s.trim())
    .filter(Boolean);
  if (parts.length === 0) return null;

  const ranges: [number, number][] = [];
  for (const part of parts) {
    const parsed = parseRangeInput(part);
    if (!parsed) return null;
    ranges.push(parsed);
  }

  const matched = new Set<string>();
  chapters.forEach((ch, idx) => {
    const num = parseFloat(ch.chapter);
    const val = Number.isFinite(num) ? num : idx + 1;
    if (ch.url && ranges.some(([minCh, maxCh]) => val >= minCh && val <= maxCh)) {
      matched.add(ch.url);
    }
  });
  return Array.from(matched);
}
