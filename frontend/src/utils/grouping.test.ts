import { test } from 'vitest';
import assert from 'node:assert/strict';
import {
  cleanSeriesSuffixes,
  extractSeriesName,
  filterContinueReadingItems,
  filterSeriesGroups,
  findMatchingGlossary,
  formatChapterLabel,
  groupCapturesBySeries,
  isAdultCapture,
  isAdultSeries,
  isChapterPageFallbackUrl,
  mergeLibrarySeries,
  normalizeLangCode,
  normalizeSeriesKey,
  parseChapterNumber,
  parseChapterRange,
} from './grouping';
import { formatEta, hitTestBubble, scaleBubbleBox, withCacheBuster } from './bubbleCanvas';
import type {
  CaptureSummary,
  CatalogTagEntry,
  OcrBubble,
  PersistedLibrarySeries,
  RecentReadItem,
} from '../types/scanflow';

test('normalizeLangCode maps backend language strings accurately', () => {
  assert.equal(normalizeLangCode('korean'), 'KR');
  assert.equal(normalizeLangCode('ch'), 'ZH');
  assert.equal(normalizeLangCode('ZH'), 'ZH');
  assert.equal(normalizeLangCode('english'), 'EN');
  assert.equal(normalizeLangCode(''), 'KR');
});

test('extractSeriesName parses "<Episode> | <Series>" and strips chapter/date suffixes', () => {
  assert.equal(
    extractSeriesName({ series: '', title: 'Ep. 42 | Crimson Blade (2026-04-12)', folder: 'ep42' }),
    'Crimson Blade'
  );
  assert.equal(
    extractSeriesName({ series: '', title: 'Celestial Alchemy - Ch. 108', folder: 'ca_108' }),
    'Celestial Alchemy'
  );
  assert.equal(cleanSeriesSuffixes('Neon_Academy_ch_15_20260401'), 'Neon Academy');
});

test('groupCapturesBySeries groups and sorts chapters descending by number', () => {
  const sample: CaptureSummary[] = [
    {
      folder: 'cb_9',
      title: 'Ep. 9 | Crimson Blade',
      series: '',
      chapter: '9',
      url: '',
      lang: 'korean',
      image_count: 14,
      has_prepared: true,
      has_ocr: true,
      has_translation: false,
      has_typeset: false,
      in_dataset: false,
      cover_url: '/cover1.jpg',
    },
    {
      folder: 'cb_15',
      title: 'Ep. 15 | Crimson Blade',
      series: 'Crimson Blade',
      chapter: '15',
      url: '',
      lang: 'korean',
      image_count: 18,
      has_prepared: true,
      has_ocr: true,
      has_translation: true,
      has_typeset: true,
      in_dataset: true,
      cover_url: '/cover1.jpg',
    },
    {
      folder: 'ca_4',
      title: 'Celestial Alchemy Ch. 4',
      series: '',
      chapter: '4',
      url: '',
      lang: 'ch',
      image_count: 12,
      has_prepared: true,
      has_ocr: true,
      has_translation: true,
      has_typeset: false,
      in_dataset: false,
      cover_url: '/cover2.jpg',
    },
  ];

  const groups = groupCapturesBySeries(sample);
  assert.equal(groups.length, 2);
  assert.equal(groups[0].name, 'Crimson Blade');
  assert.equal(groups[0].totalChapters, 2);
  assert.equal(groups[0].latestChapters[0].folder, 'cb_15');
  assert.equal(groups[0].latestChapters[1].folder, 'cb_9');
  assert.equal(formatChapterLabel(groups[0].latestChapters[0]), 'Ch. 15');

  const zhOnly = filterSeriesGroups(groups, '', 'ZH', 'all');
  assert.equal(zhOnly.length, 1);
  assert.equal(zhOnly[0].name, 'Celestial Alchemy');

  const datasetOnly = filterSeriesGroups(groups, '', 'ALL', 'in_dataset');
  assert.equal(datasetOnly.length, 1);
  assert.equal(datasetOnly[0].name, 'Crimson Blade');
});

test('parseChapterRange supports single, range, list, and +N offset expressions', () => {
  assert.deepEqual(parseChapterRange('42'), [42]);
  assert.deepEqual(parseChapterRange('1-5'), [1, 2, 3, 4, 5]);
  assert.deepEqual(parseChapterRange('1, 3, 7'), [1, 3, 7]);
  assert.deepEqual(parseChapterRange('+4', 10), [10, 11, 12, 13]);
  assert.equal(parseChapterNumber('Ch. 24.5', ''), 24.5);
});

test('hitTestBubble accurately detects scaled OCR boxes and picks tightest overlap', () => {
  const bubbles: OcrBubble[] = [
    { bubble_box: [100, 100, 400, 300], text: 'Outer', translation: 'خارجي' },
    { bubble_box: [150, 140, 250, 220], text: 'Inner', translation: 'داخلي' },
  ];

  // Natural 1000x2000 displayed at 500x1000 (scale = 0.5)
  const scaled = scaleBubbleBox(bubbles[1].bubble_box, 1000, 2000, 500, 1000);
  assert.deepEqual(scaled, { x: 75, y: 70, w: 50, h: 40 });

  assert.equal(hitTestBubble(bubbles, 90, 85, 1000, 2000, 500, 1000), 1);
  assert.equal(hitTestBubble(bubbles, 180, 140, 1000, 2000, 500, 1000), 0);
  assert.equal(hitTestBubble(bubbles, 10, 10, 1000, 2000, 500, 1000), -1);
});

test('withCacheBuster and formatEta produce expected strings', () => {
  assert.equal(withCacheBuster('/api/img/p1.jpg', 12345), '/api/img/p1.jpg?t=12345');
  assert.equal(withCacheBuster('/api/img/p1.jpg?foo=1&t=99', 777), '/api/img/p1.jpg?foo=1&t=777');
  assert.equal(withCacheBuster('data:image/png;base64,abc', 777), 'data:image/png;base64,abc');
  assert.equal(formatEta(75), '~1m 15s restant');
  assert.equal(formatEta(12), '~12s restant');
  assert.equal(formatEta(null), 'Calcul...');
});

test('findMatchingGlossary matches exact, case-insensitive, slug, and private variants', () => {
  const list = ['default', 'lookism', 'solo_leveling', 'private:eleceed'];
  assert.equal(findMatchingGlossary('lookism', list), 'lookism');
  assert.equal(findMatchingGlossary('Lookism', list), 'lookism');
  assert.equal(findMatchingGlossary('Solo Leveling', list), 'solo_leveling');
  assert.equal(findMatchingGlossary('Eleceed', list), 'private:eleceed');
  assert.equal(findMatchingGlossary('Unknown Series', list), null);
  assert.equal(findMatchingGlossary('', list), null);
});

test('mergeLibrarySeries deduplicates local, persisted 0-chapter, and catalog tagged series', () => {
  const captures: CaptureSummary[] = [
    {
      folder: 'solo_1',
      title: 'Solo Leveling Ch. 1',
      series: 'Solo Leveling',
      chapter: '1',
      url: 'https://example.com/solo/1',
      lang: 'kr',
      image_count: 10,
      has_prepared: true,
      has_ocr: false,
      has_translation: false,
      has_typeset: false,
      in_dataset: false,
      cover_url: '/local-solo.jpg',
    },
  ];
  const persisted: PersistedLibrarySeries[] = [
    {
      name: 'Solo Leveling',
      cover_url: '/api/library/series-cover/Solo_Leveling.jpg',
      source_url: 'https://example.com/solo',
      lang: 'kr',
    },
    {
      name: 'Archived Hero',
      cover_url: '/api/library/series-cover/Archived_Hero.jpg',
      source_url: 'https://example.com/archived',
      lang: 'en',
    },
  ];
  const catalogTags: Record<string, CatalogTagEntry> = {
    'https://example.com/solo': {
      tag: 'reading',
      title: 'Solo Leveling',
      url: 'https://example.com/solo',
      cover: 'https://cdn.example.com/solo.jpg',
      lang: 'kr',
    },
    'https://example.com/tagged-only': {
      tag: 'plan',
      title: 'Tagged Only Manhwa',
      url: 'https://example.com/tagged-only',
      cover: 'https://cdn.example.com/tagged.jpg',
      lang: 'zh',
    },
    'https://example.com/hidden': {
      tag: 'hidden',
      title: 'Hidden Manhwa',
      url: 'https://example.com/hidden',
    },
  };

  const merged = mergeLibrarySeries(captures, persisted, catalogTags);
  assert.equal(merged.length, 3);

  const solo = merged.find((g) => g.name === 'Solo Leveling');
  assert.ok(solo);
  assert.equal(solo.totalChapters, 1);
  assert.equal(solo.isPersisted, true);
  assert.equal(solo.catalogTag, 'reading');
  assert.equal(solo.coverUrl, '/local-solo.jpg');

  const archived = merged.find((g) => g.name === 'Archived Hero');
  assert.ok(archived);
  assert.equal(archived.totalChapters, 0);
  assert.equal(archived.isPersisted, true);
  assert.equal(archived.origin, 'persisted');

  const taggedOnly = merged.find((g) => g.name === 'Tagged Only Manhwa');
  assert.ok(taggedOnly);
  assert.equal(taggedOnly.totalChapters, 0);
  assert.equal(taggedOnly.catalogTag, 'plan');
  assert.equal(taggedOnly.origin, 'tagged');

  assert.equal(merged.some((g) => g.name === 'Hidden Manhwa'), false);
});

test('filterContinueReadingItems includes +18 only when showAdultLibrary is true', () => {
  const normalCap: CaptureSummary = {
    folder: 'normal_ch1',
    title: 'Crimson Blade Ch. 1',
    series: 'Crimson Blade',
    chapter: '1',
    url: 'https://webtoons.com/crimson/1',
    lang: 'kr',
    image_count: 10,
    has_prepared: true,
    has_ocr: true,
    has_translation: true,
    has_typeset: true,
    in_dataset: false,
    cover_url: '/normal.jpg',
  };
  const adultCap: CaptureSummary = {
    folder: 'adult_ch1',
    title: 'Secret Night Ch. 1',
    series: 'Secret Night',
    chapter: '1',
    url: 'https://manhwa18.cc/webtoon/secret-night/ch-1',
    lang: 'kr',
    image_count: 10,
    has_prepared: true,
    has_ocr: false,
    has_translation: false,
    has_typeset: false,
    in_dataset: false,
    cover_url: '/adult.jpg',
  };
  const captures = [normalCap, adultCap];
  const recent: RecentReadItem[] = [
    { folder: 'adult_ch1', series: 'Secret Night', title: 'Secret Night Ch. 1', pct: 40, updated_at: '2026-12-20T10:00:00Z' },
    { folder: 'normal_ch1', series: 'Crimson Blade', title: 'Crimson Blade Ch. 1', pct: 60, updated_at: '2026-12-20T09:00:00Z' },
  ];

  const groups = mergeLibrarySeries(captures, [], {});
  const adultKeys = new Set(groups.filter((g) => isAdultSeries(g)).map((g) => normalizeSeriesKey(g.name)));
  assert.equal(isAdultCapture(adultCap, adultKeys), true);
  assert.equal(isAdultCapture(normalCap, adultKeys), false);

  const normalOnly = filterContinueReadingItems(captures, recent, false, adultKeys);
  assert.deepEqual(normalOnly.map((i) => i.chapter.folder), ['normal_ch1']);

  const allItems = filterContinueReadingItems(captures, recent, true, adultKeys);
  assert.deepEqual(allItems.map((i) => i.chapter.folder), ['adult_ch1', 'normal_ch1']);
});

test('groupCapturesBySeries breaks chapter-number ties deterministically by updated_at then folder', () => {
  const sample: CaptureSummary[] = [
    {
      folder: 'series_ch5_b',
      title: 'Demo Ch. 5',
      series: 'Demo',
      chapter: '5',
      url: '',
      lang: 'en',
      image_count: 10,
      has_prepared: false,
      has_ocr: false,
      has_translation: false,
      has_typeset: false,
      in_dataset: false,
      cover_url: '',
      updated_at: '2026-01-01T10:00:00Z',
    },
    {
      folder: 'series_ch5_a',
      title: 'Demo Ch. 5',
      series: 'Demo',
      chapter: '5',
      url: '',
      lang: 'en',
      image_count: 10,
      has_prepared: false,
      has_ocr: false,
      has_translation: false,
      has_typeset: false,
      in_dataset: false,
      cover_url: '',
      updated_at: '2026-01-01T10:00:00Z',
    },
    {
      folder: 'series_ch5_newest',
      title: 'Demo Ch. 5',
      series: 'Demo',
      chapter: '5',
      url: '',
      lang: 'en',
      image_count: 10,
      has_prepared: false,
      has_ocr: false,
      has_translation: false,
      has_typeset: false,
      in_dataset: false,
      cover_url: '',
      updated_at: '2026-01-02T10:00:00Z',
    },
  ];

  const groups = groupCapturesBySeries(sample);
  assert.deepEqual(
    groups[0].chapters.map((c) => c.folder),
    ['series_ch5_newest', 'series_ch5_a', 'series_ch5_b']
  );
});

test('isChapterPageFallbackUrl identifies chapter page fallbacks accurately', () => {
  assert.equal(isChapterPageFallbackUrl('/captures/ch1/prepared/004.webp'), true);
  assert.equal(isChapterPageFallbackUrl('/captures/ch1/004.webp'), true);
  assert.equal(isChapterPageFallbackUrl('/captures/ch1/cover.jpg'), false);
  assert.equal(isChapterPageFallbackUrl('/api/library/series-cover/X.jpg'), false);
});

test('groupCapturesBySeries prefers dedicated cover over latest chapter fallback page', () => {
  const captures: CaptureSummary[] = [
    {
      folder: 'barb_ch24',
      title: 'Barbarian Ch. 24',
      series: 'Barbarian',
      chapter: '24',
      url: '',
      lang: 'zh',
      image_count: 10,
      has_prepared: true,
      has_ocr: false,
      has_translation: false,
      has_typeset: false,
      in_dataset: false,
      cover_url: '/captures/barb_ch24/prepared/004.webp',
    },
    {
      folder: 'barb_ch23',
      title: 'Barbarian Ch. 23',
      series: 'Barbarian',
      chapter: '23',
      url: '',
      lang: 'zh',
      image_count: 10,
      has_prepared: true,
      has_ocr: false,
      has_translation: false,
      has_typeset: false,
      in_dataset: false,
      cover_url: '/captures/barb_ch23/cover.jpg',
    },
  ];

  const groups = groupCapturesBySeries(captures);
  assert.equal(groups.length, 1);
  assert.equal(groups[0].coverUrl, '/captures/barb_ch23/cover.jpg');
});

test('mergeLibrarySeries overrides chapter fallback and /captures/ cover with persisted series cover', () => {
  const captures: CaptureSummary[] = [
    {
      folder: 'barb_ch24',
      title: 'Barbarian Ch. 24',
      series: 'Barbarian',
      chapter: '24',
      url: '',
      lang: 'zh',
      image_count: 10,
      has_prepared: true,
      has_ocr: false,
      has_translation: false,
      has_typeset: false,
      in_dataset: false,
      cover_url: '/captures/barb_ch24/prepared/004.webp',
    },
    {
      folder: 'hero_ch1',
      title: 'Hero Ch. 1',
      series: 'Hero',
      chapter: '1',
      url: '',
      lang: 'en',
      image_count: 10,
      has_prepared: true,
      has_ocr: false,
      has_translation: false,
      has_typeset: false,
      in_dataset: false,
      cover_url: '/captures/hero_ch1/cover.jpg',
    },
  ];
  const persisted: PersistedLibrarySeries[] = [
    {
      name: 'Barbarian',
      cover_url: '/api/library/series-cover/Barbarian.jpg',
      source_url: '',
      lang: 'zh',
    },
    {
      name: 'Hero',
      cover_url: '/api/library/series-cover/Hero.jpg',
      source_url: '',
      lang: 'en',
    },
  ];

  const merged = mergeLibrarySeries(captures, persisted);
  assert.equal(merged.find((g) => g.name === 'Barbarian')?.coverUrl, '/api/library/series-cover/Barbarian.jpg');
  assert.equal(merged.find((g) => g.name === 'Hero')?.coverUrl, '/api/library/series-cover/Hero.jpg');
});
