import { test } from 'vitest';
import assert from 'node:assert/strict';
import {
  cleanSeriesSuffixes,
  extractSeriesName,
  filterSeriesGroups,
  formatChapterLabel,
  groupCapturesBySeries,
  normalizeLangCode,
  parseChapterNumber,
  parseChapterRange,
} from './grouping';
import { formatEta, hitTestBubble, scaleBubbleBox, withCacheBuster } from './bubbleCanvas';
import type { CaptureSummary, OcrBubble } from '../types/scanflow';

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
