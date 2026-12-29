import type {
  CaptureSummary,
  CatalogTagEntry,
  LangCode,
  PersistedLibrarySeries,
  RecentReadItem,
  SeriesGroup,
} from '../types/scanflow';
import { normalizeLangCode } from './lang';
import {
  normalizeCategoryId,
  UNCATEGORIZED_ID,
  type CategoryFilterValue,
} from './categories';

export { normalizeLangCode } from './lang';

export const ADULT_KEYWORDS_RE =
  /hentai|18\+|nsfw|manhwa18|adult|drunken maniac|milf exchange|soeun|good at football|professor.*secret/i;

export const CATALOG_TAG_TO_LIBRARY_LABEL: Record<string, string> = {
  plan: 'À lire',
  reading: 'En cours',
  completed: 'Terminé',
  favorite: 'Préféré',
};

export function normalizeSeriesKey(name: string): string {
  return cleanSeriesSuffixes(name).toLowerCase().trim();
}

export function toSeriesId(name: string): string {
  return cleanSeriesSuffixes(name)
    .toLowerCase()
    .replace(/[^a-z0-9\u0600-\u06ff\uac00-\ud7af\u4e00-\u9fff]+/gi, '-');
}

export function isAdultText(text: string): boolean {
  return ADULT_KEYWORDS_RE.test(text || '');
}

export function isAdultSeries(
  g: Pick<SeriesGroup, 'name' | 'chapters' | 'adult' | 'sourceUrl' | 'sourceId' | 'catalogTag'>
): boolean {
  if (g.adult === true) return true;
  const chaptersTxt = (g.chapters || [])
    .map((c) => `${c.series || ''} ${c.url || ''} ${c.title || ''}`)
    .join(' ');
  const combined = `${g.name || ''} ${g.sourceUrl || ''} ${g.sourceId || ''} ${g.catalogTag || ''} ${chaptersTxt}`;
  return isAdultText(combined);
}

export function isAdultCapture(
  capture: Pick<CaptureSummary, 'series' | 'title' | 'url' | 'folder'>,
  adultSeriesLookup?: ReadonlyMap<string, boolean> | ReadonlySet<string>
): boolean {
  if (adultSeriesLookup) {
    const key = normalizeSeriesKey(extractSeriesName(capture));
    if (adultSeriesLookup instanceof Set) {
      if (adultSeriesLookup.has(key)) return true;
    } else if (adultSeriesLookup instanceof Map) {
      const hit = adultSeriesLookup.get(key);
      if (hit !== undefined) return hit;
    }
  }
  const combined = `${capture.series || ''} ${capture.title || ''} ${capture.url || ''}`;
  return isAdultText(combined);
}

/**
 * Extracts a clean series name from either an explicit `series` field or a raw capture title/folder.
 * Handles formats like:
 *   "Episode 42 | Crimson Blade" -> "Crimson Blade"
 *   "Crimson Blade - Ch. 15 (2026-03-11)" -> "Crimson Blade"
 *   "Lookism_ch_512_20260401" -> "Lookism"
 */
export function extractSeriesName(capture: Pick<CaptureSummary, 'series' | 'title' | 'folder'>): string {
  if (capture.series && capture.series.trim().length > 0) {
    return cleanSeriesSuffixes(capture.series.trim());
  }

  const raw = (capture.title || capture.folder || 'Untitled Series').trim();
  if (raw.includes('|')) {
    const parts = raw.split('|').map((p) => p.trim()).filter(Boolean);
    if (parts.length >= 2) {
      // Typically "<Episode> | <Series Name>" (including Chinese 第10話 - 10 | Series Name)
      const firstLooksLikeEp = /^(ep\.?|episode|ch\.?|chapter|第\s*\d+|제\s*\d+|\d+\s*[화話话回]|\d+)/i.test(parts[0]);
      const candidate = firstLooksLikeEp ? parts[parts.length - 1] : parts[0];
      return cleanSeriesSuffixes(candidate);
    }
  }

  return cleanSeriesSuffixes(raw);
}

const MONTH_NAMES_RE_PART =
  '(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\\.?';

export function cleanSeriesSuffixes(name: string): string {
  return name
    .replace(/_/g, ' ')
    .replace(/^第\s*\d+\s*[話话回]\s*[-–—]?\s*\d*\s*/i, '')
    .replace(/^(?:ep\.?|episode|ch\.?|chapter)\s*\d+(?:\.\d+)?\s*[-–—:|]+\s*/i, '')
    .replace(new RegExp(`[(\\[{]\\s*${MONTH_NAMES_RE_PART}\\s+\\d{1,2},?\\s+(?:19|20)\\d{2}\\s*[)\\]}]`, 'gi'), '')
    .replace(/\(\s*\d{1,4}[-/.]\d{1,2}[-/.]\d{1,4}\s*\)/g, '')
    .replace(new RegExp(`\\b${MONTH_NAMES_RE_PART}\\s+\\d{1,2},?\\s+(?:19|20)\\d{2}\\b`, 'gi'), '')
    .replace(new RegExp(`\\b\\d{1,2}\\s+${MONTH_NAMES_RE_PART}\\s+(?:19|20)\\d{2}\\b`, 'gi'), '')
    .replace(/\b(?:19|20)\d{2}[-/.]\d{1,2}[-/.]\d{1,2}(?:[T\s_-]\d{2}[:_-]\d{2}(?:[:_-]\d{2})?(?:[_-][0-9a-f]{4,8})?)?\b/gi, '')
    .replace(/\b\d{1,2}[-/.]\d{1,2}[-/.](?:19|20)\d{2}\b/g, '')
    .replace(/\b(?:19|20)\d{6}(?:[_-]\d{4,6})?\b/g, '')
    .replace(/\s*:\s*Read\s+Webtoon.*$/i, '')
    .replace(/\s*[-–—:]\s*(ch\.?|chapter|ep\.?|episode|vol\.?)\s*\d+(\.\d+)?.*$/i, '')
    .replace(/\s+(ch\.?|chapter|ep\.?|episode)\s*\d+(\.\d+)?.*$/i, '')
    .replace(/\s+\d+화.*$/i, '')
    .replace(/\(\s*\)|\[\s*\]/g, '')
    .replace(/[\s\-–—:|·,]+$/g, '')
    .replace(/^[\s\-–—:|·,]+/g, '')
    .replace(/\s+/g, ' ')
    .trim() || 'Untitled Series';
}

/**
 * Parses a numeric chapter index from chapter string or title for reliable descending/ascending sorting.
 */
export function parseChapterNumber(chapterStr?: string, title?: string): number {
  const chClean = (chapterStr || '').trim();
  if (/^\d+(?:\.\d+)?$/.test(chClean)) {
    return parseFloat(chClean);
  }
  const candidates = [chClean, title || ''];
  for (const rawText of candidates) {
    // Strip dates like "October 23, 2026", "15 Nov 2025", "15/11/2025" or "2026-12-16_14-58" so years/days aren't parsed as chapters
    const text = rawText
      .replace(new RegExp(`\\b${MONTH_NAMES_RE_PART}\\s+\\d{1,2},?\\s+(?:19|20)\\d{2}\\b`, 'gi'), '')
      .replace(new RegExp(`\\b\\d{1,2}\\s+${MONTH_NAMES_RE_PART}\\s+(?:19|20)\\d{2}\\b`, 'gi'), '')
      .replace(/\b(?:19|20)\d{2}[-/.]\d{1,2}[-/.]\d{1,2}(?:[T\s_-]\d{2}[:_-]\d{2}(?:[:_-]\d{2})?)?\b/gi, '')
      .replace(/\b\d{1,2}[-/.]\d{1,2}[-/.](?:19|20)\d{2}\b/g, '')
      .replace(/\b(?:19|20)\d{6}(?:[_-]\d{4,6})?\b/g, '');
    const zh = text.match(/第\s*(\d+(?:\.\d+)?)\s*[話话回]/);
    if (zh) return parseFloat(zh[1]);
    const explicit = text.match(/(?:ch\.?|chapter|ep\.?|episode|#)\s*(\d+(?:\.\d+)?)/i);
    if (explicit) return parseFloat(explicit[1]);
    const kr = text.match(/(\d+(?:\.\d+)?)\s*화/);
    if (kr) return parseFloat(kr[1]);
    const plain = text.match(/^\s*(\d+(?:\.\d+)?)\s*$/);
    if (plain) return parseFloat(plain[1]);
  }
  const fallback = (chClean || title || '').match(/(\d+(?:\.\d+)?)/);
  return fallback ? parseFloat(fallback[1]) : 0;
}

/**
 * Formats a short chapter badge label like "Ch. 15" or "Ch. 42.5".
 */
export function formatChapterLabel(chapter: Pick<CaptureSummary, 'chapter' | 'title'>): string {
  const num = parseChapterNumber(chapter.chapter, chapter.title);
  if (num > 0) {
    return `Ch. ${Number.isInteger(num) ? num : num.toFixed(1)}`;
  }
  const fallback = (chapter.chapter || chapter.title || 'Ch. 1')
    .replace(/_/g, ' ')
    .replace(new RegExp(`\\b${MONTH_NAMES_RE_PART}\\s+\\d{1,2},?\\s+(?:19|20)\\d{2}\\b`, 'gi'), '')
    .replace(/\b(?:19|20)\d{2}[-/.]\d{1,2}[-/.]\d{1,2}(?:[T\s_-]\d{2}[:_-]\d{2}(?:[:_-]\d{2})?)?\b/gi, '')
    .replace(/\b\d{1,2}[-/.]\d{1,2}[-/.](?:19|20)\d{2}\b/g, '')
    .replace(/[\s\-–—:|·,]+$/g, '')
    .replace(/\s+/g, ' ')
    .trim();
  return fallback || 'Ch. 1';
}

export function isChapterPageFallbackUrl(url?: string): boolean {
  if (!url) return false;
  const clean = url.split(/[?#]/, 1)[0];
  const match = clean.match(/\/captures\/[^/]+\/(.+)$/i);
  if (!match) return false;
  return !/^cover\.(?:webp|jpe?g|png)$/i.test(match[1]);
}

/**
 * Groups flat capture folders into SeriesGroups sorted by latest chapter activity.
 */
export function groupCapturesBySeries(captures: CaptureSummary[]): SeriesGroup[] {
  const map = new Map<string, CaptureSummary[]>();

  for (const cap of captures) {
    const seriesName = extractSeriesName(cap);
    const key = seriesName.toLowerCase();
    const list = map.get(key) || [];
    list.push({ ...cap, series: seriesName });
    map.set(key, list);
  }

  const groups: SeriesGroup[] = [];
  for (const [, list] of map.entries()) {
    const sorted = [...list].sort((a, b) => {
      const chDiff = parseChapterNumber(b.chapter, b.title) - parseChapterNumber(a.chapter, a.title);
      if (chDiff !== 0) return chDiff;
      const ua = (a.updated_at || '').trim();
      const ub = (b.updated_at || '').trim();
      if (ua !== ub) return ub.localeCompare(ua);
      return (a.folder || '').localeCompare(b.folder || '');
    });
    const primary = sorted[0];
    const firstCat = sorted.map((c) => normalizeCategoryId(c.category)).find(Boolean) || '';
    const bestCover =
      sorted.find((c) => c.cover_url && c.cover_url.includes('/api/library/series-cover/'))?.cover_url ||
      sorted.find((c) => c.cover_url && !isChapterPageFallbackUrl(c.cover_url))?.cover_url ||
      primary.cover_url ||
      sorted.find((c) => c.cover_url)?.cover_url ||
      '';
    groups.push({
      id: toSeriesId(primary.series),
      name: primary.series,
      lang: normalizeLangCode(primary.lang),
      category: firstCat,
      coverUrl: bestCover,
      chapters: sorted,
      latestChapters: sorted.slice(0, 2),
      totalChapters: sorted.length,
      inDatasetCount: sorted.filter((c) => c.in_dataset).length,
      translatedCount: sorted.filter((c) => c.has_translation || c.has_typeset).length,
      sourceUrl: sorted.find((c) => c.url)?.url || undefined,
      origin: 'local',
    });
  }

  return groups.sort((a, b) => b.totalChapters - a.totalChapters || a.name.localeCompare(b.name));
}

/**
 * Merges (1) local captures, (2) persisted library series (data/library_series.json),
 * and (3) tagged catalog entries (data/catalog_tags.json) into deduplicated SeriesGroups.
 */
export function mergeLibrarySeries(
  captures: CaptureSummary[],
  persistedSeries: PersistedLibrarySeries[] = [],
  catalogTags: Record<string, CatalogTagEntry> = {},
  resolveExternalCover?: (rawCover: string, sourceUrl: string) => string,
  precomputedGroups?: SeriesGroup[]
): SeriesGroup[] {
  const byKey = new Map<string, SeriesGroup>();

  for (const g of precomputedGroups ?? groupCapturesBySeries(captures)) {
    const key = normalizeSeriesKey(g.name);
    byKey.set(key, { ...g });
  }

  for (const ps of persistedSeries) {
    const rawName = (ps.name || '').trim();
    if (!rawName) continue;
    const cleanName = cleanSeriesSuffixes(rawName);
    const key = normalizeSeriesKey(cleanName);
    const existing = byKey.get(key);
    if (existing) {
      existing.isPersisted = true;
      if (ps.category) existing.category = normalizeCategoryId(ps.category);
      if (ps.cover_url) {
        const shouldUsePersistedCover =
          !existing.coverUrl ||
          isChapterPageFallbackUrl(existing.coverUrl) ||
          (ps.cover_url.includes('/api/library/series-cover/') &&
            existing.coverUrl.includes('/captures/'));
        if (shouldUsePersistedCover) existing.coverUrl = ps.cover_url;
      }
      if (!existing.sourceUrl && ps.source_url) existing.sourceUrl = ps.source_url;
      if (!existing.sourceId && ps.source_id) existing.sourceId = ps.source_id;
      if (!existing.synopsis && ps.synopsis) existing.synopsis = ps.synopsis;
      if (ps.adult) existing.adult = true;
    } else {
      const adult = Boolean(
        ps.adult || isAdultText(`${cleanName} ${ps.source_url || ''} ${ps.source_id || ''}`)
      );
      byKey.set(key, {
        id: toSeriesId(cleanName),
        name: cleanName,
        lang: normalizeLangCode(ps.lang),
        category: normalizeCategoryId(ps.category),
        coverUrl: ps.cover_url || '',
        chapters: [],
        latestChapters: [],
        totalChapters: 0,
        inDatasetCount: 0,
        translatedCount: 0,
        sourceUrl: ps.source_url || undefined,
        sourceId: ps.source_id || undefined,
        synopsis: ps.synopsis || undefined,
        adult,
        isPersisted: true,
        origin: 'persisted',
      });
    }
  }

  for (const [tagKey, entry] of Object.entries(catalogTags || {})) {
    if (!entry || !entry.tag || entry.tag === 'hidden') continue;
    const rawTitle = (entry.title || '').trim();
    if (!rawTitle) continue;
    const cleanName = cleanSeriesSuffixes(rawTitle);
    const key = normalizeSeriesKey(cleanName);
    const entryUrl = (entry.url || (tagKey.startsWith('http') ? tagKey : '')).trim();
    const rawCover = (entry.cover || '').trim();
    const resolvedCover = rawCover
      ? resolveExternalCover
        ? resolveExternalCover(rawCover, entryUrl)
        : rawCover
      : '';
    const adultFromTag = isAdultText(
      `${cleanName} ${entryUrl} ${entry.source || ''} ${entry.tag || ''}`
    );

    const existing = byKey.get(key);
    if (existing) {
      if (!existing.catalogTag) existing.catalogTag = entry.tag;
      if (!existing.catalogTagKey) existing.catalogTagKey = tagKey;
      if ((!existing.coverUrl || isChapterPageFallbackUrl(existing.coverUrl)) && resolvedCover) {
        existing.coverUrl = resolvedCover;
      }
      if (!existing.sourceUrl && entryUrl) existing.sourceUrl = entryUrl;
      if (!existing.sourceId && entry.source) existing.sourceId = entry.source;
      if (adultFromTag) existing.adult = true;
    } else {
      byKey.set(key, {
        id: toSeriesId(cleanName),
        name: cleanName,
        lang: normalizeLangCode(entry.lang),
        coverUrl: resolvedCover,
        chapters: [],
        latestChapters: [],
        totalChapters: 0,
        inDatasetCount: 0,
        translatedCount: 0,
        sourceUrl: entryUrl || undefined,
        sourceId: entry.source || undefined,
        adult: adultFromTag,
        catalogTag: entry.tag,
        catalogTagKey: tagKey,
        isPersisted: false,
        origin: 'tagged',
      });
    }
  }

  return Array.from(byKey.values()).sort(
    (a, b) => b.totalChapters - a.totalChapters || a.name.localeCompare(b.name)
  );
}

/**
 * Deduplicates recent reads by series and filters by adult mode:
 * - showAdultLibrary === true  -> BOTH normal and +18 chapters
 * - showAdultLibrary === false -> ONLY non-+18 (normal) chapters
 */
export function filterContinueReadingItems(
  captures: CaptureSummary[],
  recentReads: RecentReadItem[],
  showAdultLibrary: boolean,
  adultSeriesLookup?: ReadonlyMap<string, boolean> | ReadonlySet<string>
): Array<{ chapter: CaptureSummary; pct: number; seriesKey: string }> {
  if (!Array.isArray(recentReads) || recentReads.length === 0) return [];
  const byFolder = new Map(captures.map((c) => [c.folder, c]));
  const seenSeries = new Set<string>();
  const out: Array<{ chapter: CaptureSummary; pct: number; seriesKey: string }> = [];

  for (const item of recentReads) {
    const cap = byFolder.get(item.folder);
    if (!cap) continue;
    const isAdult = isAdultCapture(cap, adultSeriesLookup);
    if (!showAdultLibrary && isAdult) continue;
    const sKey = normalizeSeriesKey(extractSeriesName(cap));
    if (seenSeries.has(sKey)) continue;
    seenSeries.add(sKey);
    out.push({
      chapter: cap,
      pct: Math.min(100, Math.max(0, Number(item.pct || 0))),
      seriesKey: sKey,
    });
  }
  return out;
}

export type DatasetFilterMode = 'all' | 'in_dataset' | 'not_in_dataset';

export function filterSeriesGroups(
  groups: SeriesGroup[],
  query: string,
  langFilter: 'ALL' | LangCode,
  datasetFilter: DatasetFilterMode,
  categoryFilter: CategoryFilterValue = 'ALL'
): SeriesGroup[] {
  const q = query.trim().toLowerCase();
  return groups.filter((group) => {
    if (langFilter !== 'ALL' && group.lang !== langFilter) return false;
    if (datasetFilter === 'in_dataset' && group.inDatasetCount === 0) return false;
    if (datasetFilter === 'not_in_dataset' && group.inDatasetCount === group.totalChapters) return false;
    if (categoryFilter !== 'ALL') {
      const normCat = normalizeCategoryId(group.category);
      if (categoryFilter === UNCATEGORIZED_ID) {
        if (normCat !== '') return false;
      } else if (normCat !== categoryFilter) {
        return false;
      }
    }
    if (!q) return true;
    if (group.name.toLowerCase().includes(q)) return true;
    return group.chapters.some(
      (c) =>
        c.title.toLowerCase().includes(q) ||
        c.folder.toLowerCase().includes(q) ||
        c.chapter.toLowerCase().includes(q)
    );
  });
}

/**
 * Parses chapter range expressions supported by ScanFlow Extractor:
 * - "42" -> [42]
 * - "1-5" -> [1, 2, 3, 4, 5]
 * - "1,3,7" -> [1, 3, 7]
 * - "+5" (with startChapter=10) -> [10, 11, 12, 13, 14]
 */
export function parseChapterRange(expr: string, startChapter = 1): number[] {
  const cleaned = expr.trim();
  if (!cleaned) return [];

  if (cleaned.startsWith('+')) {
    const count = parseInt(cleaned.slice(1), 10);
    if (!Number.isFinite(count) || count <= 0) return [];
    const safeCount = Math.min(count, 100);
    return Array.from({ length: safeCount }, (_, i) => startChapter + i);
  }

  const out = new Set<number>();
  const tokens = cleaned.split(',').map((t) => t.trim()).filter(Boolean);
  for (const token of tokens) {
    const rangeMatch = token.match(/^(\d+)\s*-\s*(\d+)$/);
    if (rangeMatch) {
      const a = parseInt(rangeMatch[1], 10);
      const b = parseInt(rangeMatch[2], 10);
      const low = Math.min(a, b);
      const high = Math.min(Math.max(a, b), low + 100);
      for (let i = low; i <= high; i++) {
        out.add(i);
      }
      continue;
    }
    const single = parseInt(token, 10);
    if (Number.isFinite(single) && single > 0) {
      out.add(single);
    }
  }

  return Array.from(out).sort((a, b) => a - b);
}

/**
 * Matches a chapter's series name against the available glossary list across
 * exact, case-insensitive, slug-normalized, and `private:` prefix variants.
 */
export function findMatchingGlossary(
  seriesName: string | undefined | null,
  glossaryList: string[]
): string | null {
  const raw = (seriesName || '').trim();
  if (!raw || !glossaryList || glossaryList.length === 0) return null;
  if (glossaryList.includes(raw)) return raw;

  const stripPrivate = (s: string) => s.replace(/^private:/i, '').trim();
  const targetLow = stripPrivate(raw).toLowerCase();
  const targetSlug = targetLow.replace(/[^a-z0-9\u0600-\u06ff\uac00-\ud7af\u4e00-\u9fff]+/g, '');

  for (const g of glossaryList) {
    if (stripPrivate(g).toLowerCase() === targetLow) return g;
  }
  if (targetSlug) {
    for (const g of glossaryList) {
      const gSlug = stripPrivate(g)
        .toLowerCase()
        .replace(/[^a-z0-9\u0600-\u06ff\uac00-\ud7af\u4e00-\u9fff]+/g, '');
      if (gSlug && gSlug === targetSlug) return g;
    }
  }
  return null;
}
