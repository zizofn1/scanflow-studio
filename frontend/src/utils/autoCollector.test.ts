import { test } from 'vitest';
import assert from 'node:assert/strict';
import {
  detectSeriesAndChapterFromUrl,
  isGenericSeriesName,
  parseAutoCollectorLine,
  resolveAutoCollectorSeriesName,
} from './autoCollector';

test('parseAutoCollectorLine parses URL | Name, plain URL, extra spaces, and empty lines', () => {
  assert.deepEqual(
    parseAutoCollectorLine('https://comic.naver.com/webtoon/list?titleId=758150 | Teenage Mercenary'),
    {
      url: 'https://comic.naver.com/webtoon/list?titleId=758150',
      customName: 'Teenage Mercenary',
    }
  );
  assert.deepEqual(
    parseAutoCollectorLine('   https://example.com/series/foo   |   My Custom Name   '),
    {
      url: 'https://example.com/series/foo',
      customName: 'My Custom Name',
    }
  );
  assert.deepEqual(parseAutoCollectorLine('https://example.com/series/bar'), {
    url: 'https://example.com/series/bar',
    customName: '',
  });
  assert.deepEqual(parseAutoCollectorLine('   '), {
    url: '',
    customName: '',
  });
  assert.deepEqual(
    parseAutoCollectorLine('https://example.com/a | Part 1 | Part 2'),
    {
      url: 'https://example.com/a',
      customName: 'Part 1 | Part 2',
    }
  );
});

test('detectSeriesAndChapterFromUrl extracts unique IDs for Naver and Mihumh and guards generic tokens', () => {
  assert.deepEqual(
    detectSeriesAndChapterFromUrl('https://comic.naver.com/webtoon/list?titleId=758150'),
    { series: 'naver_758150', chapter: '' }
  );
  assert.deepEqual(
    detectSeriesAndChapterFromUrl('https://comic.naver.com/webtoon/detail?titleId=812354&no=5'),
    { series: 'naver_812354', chapter: '5' }
  );
  assert.deepEqual(
    detectSeriesAndChapterFromUrl('https://www.webtoons.com/en/super-hero/unordinary/list?title_no=679'),
    { series: 'Unordinary', chapter: '' }
  );
  assert.deepEqual(
    detectSeriesAndChapterFromUrl('https://mihumh.com/comic/12345'),
    { series: 'mihumh_12345', chapter: '' }
  );

  const genericA = detectSeriesAndChapterFromUrl('https://example.com/webtoon/list');
  const genericB = detectSeriesAndChapterFromUrl('https://example.com/webtoon/list');
  assert.notEqual(genericA.series.toLowerCase(), 'list');
  assert.equal(isGenericSeriesName(genericA.series), false);
  assert.match(genericA.series, /^example_[0-9a-f]{8}$/);
  assert.equal(genericA.series, genericB.series);
});

test('resolveAutoCollectorSeriesName follows customName > non-generic apiTitle > detected URL slug', () => {
  const naverUrl = 'https://comic.naver.com/webtoon/list?titleId=758150';

  // 1. Custom name always wins
  assert.equal(
    resolveAutoCollectorSeriesName('Teenage Mercenary', 'API Title', naverUrl),
    'Teenage Mercenary'
  );
  // 2. Non-generic API title used when customName is empty
  assert.equal(
    resolveAutoCollectorSeriesName('', 'Mercenary Enrollment', naverUrl),
    'Mercenary Enrollment'
  );
  // 3. Generic API title is ignored and falls back to URL detection
  assert.equal(resolveAutoCollectorSeriesName('', 'List', naverUrl), 'naver_758150');
  assert.equal(resolveAutoCollectorSeriesName('', '   ', naverUrl), 'naver_758150');
});
