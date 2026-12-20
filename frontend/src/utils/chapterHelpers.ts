import type { MangaChapterListing, SeriesGroup } from '../types/scanflow';
import { normalizeSeriesKey } from './grouping';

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
