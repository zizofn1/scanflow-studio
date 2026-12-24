import { test } from 'vitest';
import assert from 'node:assert/strict';
import {
  applyGroupFilter,
  buildImportedChapterMatcher,
  cleanChapterDisplayName,
  cleanSeriesDisplayName,
  extractAvailableGroups,
  formatShortChapterBadge,
  normalizeCanonicalChapterKey,
  selectChaptersByRange,
} from './chapterHelpers';
import type { MangaChapterListing, SeriesGroup } from '../types/scanflow';

test('normalizeCanonicalChapterKey normalizes numeric strings and keeps non-numeric null', () => {
  assert.equal(normalizeCanonicalChapterKey('010'), '10');
  assert.equal(normalizeCanonicalChapterKey('10.0'), '10');
  assert.equal(normalizeCanonicalChapterKey('10.50'), '10.5');
  assert.equal(normalizeCanonicalChapterKey('Ch. 042.0'), '42');
  assert.equal(normalizeCanonicalChapterKey('Prologue'), null);
  assert.equal(normalizeCanonicalChapterKey('Extra'), null);
});

test('extractAvailableGroups and applyGroupFilter switch row url/title/group cleanly', () => {
  const chapters: MangaChapterListing[] = [
    {
      chapter: '10',
      title: 'Ch.10 — Awakening',
      url: 'https://comix.li/title/a/2-chapter-10',
      group: 'Official',
      is_official: true,
      alternates: [
        {
          url: 'https://comix.li/title/a/1-chapter-10',
          title: 'Ch.10',
          group: 'Team Alpha',
          date: '2026-01-01',
          is_official: false,
        },
        {
          url: 'https://comix.li/title/a/3-chapter-10',
          title: 'Ch.10 Alt',
          group: 'Team Beta',
          date: '2026-01-02',
          is_official: false,
        },
      ],
    },
    {
      chapter: '11',
      title: 'Ch.11',
      url: 'https://comix.li/title/a/11-alpha',
      group: 'Team Alpha',
    },
  ];

  const groups = extractAvailableGroups(chapters);
  assert.equal(groups[0], 'Official');
  assert.deepEqual(groups, ['Official', 'Team Alpha', 'Team Beta']);

  const autoRows = applyGroupFilter(chapters, 'auto');
  assert.equal(autoRows[0].url, 'https://comix.li/title/a/2-chapter-10');

  const alphaRows = applyGroupFilter(chapters, 'Team Alpha');
  assert.equal(alphaRows[0].url, 'https://comix.li/title/a/1-chapter-10');
  assert.equal(alphaRows[0].group, 'Team Alpha');
  assert.equal(alphaRows[0].is_official, false);
  assert.equal(alphaRows[1].url, 'https://comix.li/title/a/11-alpha');
});

test('selectChaptersByRange returns exactly 20 unique chapters for 1-20', () => {
  const deduped: MangaChapterListing[] = Array.from({ length: 25 }, (_, i) => ({
    chapter: String(i + 1),
    title: `Ch.${i + 1}`,
    url: `https://comix.li/title/a/${i + 1}-chapter-${i + 1}`,
    group: 'Official',
    is_official: true,
    alternates: [
      { url: `https://comix.li/title/a/alt1-${i + 1}`, group: 'G1' },
      { url: `https://comix.li/title/a/alt2-${i + 1}`, group: 'G2' },
    ],
  }));

  const selected = selectChaptersByRange(deduped, '1-20');
  assert.ok(selected);
  assert.equal(selected.length, 20);
  assert.equal(new Set(selected).size, 20);
});

test('selectChaptersByRange supports single chapters, reversed ranges, comma-separated lists, and rejects invalid input', () => {
  const chapters: MangaChapterListing[] = Array.from({ length: 20 }, (_, i) => ({
    chapter: String(i + 1),
    title: `Ch.${i + 1}`,
    url: `https://comix.li/title/a/${i + 1}`,
  }));

  const single = selectChaptersByRange(chapters, '15');
  assert.deepEqual(single, ['https://comix.li/title/a/15']);

  const reversed = selectChaptersByRange(chapters, '5-3');
  assert.deepEqual(reversed, [
    'https://comix.li/title/a/3',
    'https://comix.li/title/a/4',
    'https://comix.li/title/a/5',
  ]);

  const multi = selectChaptersByRange(chapters, '2, 5, 10-12');
  assert.deepEqual(multi, [
    'https://comix.li/title/a/2',
    'https://comix.li/title/a/5',
    'https://comix.li/title/a/10',
    'https://comix.li/title/a/11',
    'https://comix.li/title/a/12',
  ]);

  const overlap = selectChaptersByRange(chapters, '1-3, 2-4');
  assert.deepEqual(overlap, [
    'https://comix.li/title/a/1',
    'https://comix.li/title/a/2',
    'https://comix.li/title/a/3',
    'https://comix.li/title/a/4',
  ]);

  assert.equal(selectChaptersByRange(chapters, ''), null);
  assert.equal(selectChaptersByRange(chapters, 'abc'), null);
  assert.equal(selectChaptersByRange(chapters, '1-5, bad'), null);
});

test('buildImportedChapterMatcher matches by URL or canonical chapter number within current series', () => {
  const libraryGroups: SeriesGroup[] = [
    {
      id: 'demo-series',
      name: 'Demo Series',
      lang: 'EN',
      coverUrl: '',
      totalChapters: 1,
      inDatasetCount: 0,
      translatedCount: 0,
      latestChapters: [],
      chapters: [
        {
          folder: 'demo_ch10',
          title: 'Demo Series Ch. 10',
          series: 'Demo Series',
          chapter: '010.0',
          url: 'https://other-group.example/demo/10',
          lang: 'en',
          image_count: 10,
          has_prepared: false,
          has_ocr: false,
          has_translation: false,
          has_typeset: false,
          in_dataset: false,
          cover_url: '',
        },
      ],
    },
    {
      id: 'different-series',
      name: 'Different Series',
      lang: 'EN',
      coverUrl: '',
      totalChapters: 1,
      inDatasetCount: 0,
      translatedCount: 0,
      latestChapters: [],
      chapters: [
        {
          folder: 'diff_ch12',
          title: 'Different Series Ch. 12',
          series: 'Different Series',
          chapter: '12',
          url: 'https://diff.example/12',
          lang: 'en',
          image_count: 10,
          has_prepared: false,
          has_ocr: false,
          has_translation: false,
          has_typeset: false,
          in_dataset: false,
          cover_url: '',
        },
      ],
    },
  ];

  const matcher = buildImportedChapterMatcher(libraryGroups, 'Demo Series');
  // Matches by canonical chapter number in same series despite different group URL
  assert.equal(matcher.isImported({ chapter: '10', url: 'https://comix.li/title/demo/999-ch-10' }), true);
  // Matches by exact URL even from another series
  assert.equal(matcher.isImported({ chapter: '99', url: 'https://diff.example/12' }), true);
  // Does NOT match chapter 12 from a different series when URL differs
  assert.equal(matcher.isImported({ chapter: '12', url: 'https://comix.li/title/demo/12' }), false);
});

test('cleanChapterDisplayName and cleanSeriesDisplayName strip capture timestamps and release dates', () => {
  assert.equal(
    cleanChapterDisplayName('The_Patron_Of_Villains_—_Episode_13_2026-12-18_14-58'),
    'The Patron Of Villains — Episode 13'
  );
  assert.equal(
    cleanSeriesDisplayName('The_Patron_Of_Villains_—_Episode_13_2026-12-18_14-58'),
    'The Patron Of Villains'
  );
  assert.equal(cleanChapterDisplayName('Chapter 2 October 1, 2026'), 'Chapter 2');
  assert.equal(cleanChapterDisplayName('Chapter 114 August 26, 2026'), 'Chapter 114');
  assert.equal(cleanChapterDisplayName('Chapter 1 November 15, 2025'), 'Chapter 1');
  assert.equal(cleanChapterDisplayName('Ch. 12 - Jan 5, 2025'), 'Ch. 12');
  assert.equal(cleanChapterDisplayName('Chapter 7 15/11/2025'), 'Chapter 7');
  assert.equal(cleanChapterDisplayName('Chapter 7 (2026-12-18)'), 'Chapter 7');
});

test('formatShortChapterBadge extracts compact non-truncating badges after stripping dates', () => {
  assert.equal(
    formatShortChapterBadge({ chapter: '34', title: 'The Patron Of Villains — Episode 34' }),
    'Ep. 34'
  );
  assert.equal(
    formatShortChapterBadge({ chapter: '', title: 'Chapter 114 August 26, 2026' }),
    'Ch. 114'
  );
  assert.equal(
    formatShortChapterBadge({ chapter: '', title: '화산귀환 1화 2026-12-18' }),
    '1화'
  );
  assert.equal(
    formatShortChapterBadge({
      chapter: '013',
      title: 'The_Patron_Of_Villains_—_Episode_13_2026-12-18_14-58',
    }),
    'Ep. 13'
  );
});
