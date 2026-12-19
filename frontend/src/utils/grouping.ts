import type { CaptureSummary, LangCode, SeriesGroup } from '../types/scanflow';

/**
 * Normalizes backend language tags ('korean', 'ch', 'zh', 'en', etc.) into standard KR / ZH / EN codes.
 */
export function normalizeLangCode(lang?: string): LangCode {
  const value = (lang || '').trim().toLowerCase();
  if (value === 'ch' || value === 'zh' || value === 'cn' || value.startsWith('chin')) {
    return 'ZH';
  }
  if (value === 'en' || value.startsWith('eng')) {
    return 'EN';
  }
  return 'KR';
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

export function cleanSeriesSuffixes(name: string): string {
  return name
    .replace(/_/g, ' ')
    .replace(/^第\s*\d+\s*[話话回]\s*[-–—]?\s*\d*\s*/i, '')
    .replace(/^(?:ep\.?|episode|ch\.?|chapter)\s*\d+(?:\.\d+)?\s*[-–—:|]+\s*/i, '')
    .replace(/\(\s*\d{4}[-/.]\d{1,2}[-/.]\d{1,2}\s*\)/g, '')
    .replace(/\b\d{4}[-/.]\d{2}[-/.]\d{2}(?:[-_]\d{2}[-_]\d{2})?\b/g, '')
    .replace(/\b\d{8}\b/g, '')
    .replace(/\s*:\s*Read\s+Webtoon.*$/i, '')
    .replace(/\s*[-–—:]\s*(ch\.?|chapter|ep\.?|episode|vol\.?)\s*\d+(\.\d+)?.*$/i, '')
    .replace(/\s+(ch\.?|chapter|ep\.?|episode)\s*\d+(\.\d+)?.*$/i, '')
    .replace(/\s+\d+화.*$/i, '')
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
    // Strip dates like "October 23, 2026" or "2026-12-16" so years/days aren't parsed as chapters
    const text = rawText
      .replace(/\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\s+\d{1,2},?\s+\d{4}\b/gi, '')
      .replace(/\b\d{4}[-/.]\d{1,2}[-/.]\d{1,2}\b/g, '');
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
  return chapter.chapter || chapter.title || 'Ch. 1';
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
    const sorted = [...list].sort(
      (a, b) => parseChapterNumber(b.chapter, b.title) - parseChapterNumber(a.chapter, a.title)
    );
    const primary = sorted[0];
    groups.push({
      id: primary.series.toLowerCase().replace(/[^a-z0-9\u0600-\u06ff\uac00-\ud7af\u4e00-\u9fff]+/gi, '-'),
      name: primary.series,
      lang: normalizeLangCode(primary.lang),
      coverUrl: primary.cover_url,
      chapters: sorted,
      latestChapters: sorted.slice(0, 2),
      totalChapters: sorted.length,
      inDatasetCount: sorted.filter((c) => c.in_dataset).length,
      translatedCount: sorted.filter((c) => c.has_translation || c.has_typeset).length,
    });
  }

  return groups.sort((a, b) => b.totalChapters - a.totalChapters || a.name.localeCompare(b.name));
}

export type DatasetFilterMode = 'all' | 'in_dataset' | 'not_in_dataset';

export function filterSeriesGroups(
  groups: SeriesGroup[],
  query: string,
  langFilter: 'ALL' | LangCode,
  datasetFilter: DatasetFilterMode
): SeriesGroup[] {
  const q = query.trim().toLowerCase();
  return groups.filter((group) => {
    if (langFilter !== 'ALL' && group.lang !== langFilter) return false;
    if (datasetFilter === 'in_dataset' && group.inDatasetCount === 0) return false;
    if (datasetFilter === 'not_in_dataset' && group.inDatasetCount === group.totalChapters) return false;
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
