import { test } from 'vitest';
import assert from 'node:assert/strict';
import {
  AUTO_COLLECTOR_LOGS_STORAGE_KEY,
  AUTO_COLLECTOR_MAX_LOGS,
  AUTO_COLLECTOR_QUEUE_STORAGE_KEY,
  classifyEmptyExtractOutcome,
  clearPersistedLogs,
  clearPersistedQueue,
  detectSeriesAndChapterFromUrl,
  extractHostFromUrl,
  findExistingAutoCollectorArchive,
  isGenericSeriesName,
  loadPersistedLogs,
  loadPersistedQueue,
  parseAutoCollectorLine,
  resolveAutoCollectorSeriesName,
  savePersistedLogs,
  savePersistedQueue,
  type AutoCollectorLogEntry,
  type AutoCollectorQueueJob,
  type StorageLike,
} from './autoCollector';

function createMemoryStorage(): StorageLike & { data: Map<string, string> } {
  const data = new Map<string, string>();
  return {
    data,
    getItem: (key) => data.get(key) ?? null,
    setItem: (key, value) => {
      data.set(key, value);
    },
    removeItem: (key) => {
      data.delete(key);
    },
  };
}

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

test('queue persistence hydrates stale running items as pending and clears storage when empty', () => {
  const storage = createMemoryStorage();
  const jobs: AutoCollectorQueueJob[] = [
    {
      id: 'j1',
      series: 'Solo Leveling',
      url: 'https://example.com/solo',
      chapters: [{ chapter: '1', title: 'Ch.1' }],
      lang: 'kr',
      category: '',
      autoStitch: true,
      status: 'running',
      statusText: 'Ch.1 (1/1) — Extract & OCR...',
    },
    {
      id: 'j2',
      series: 'Tower of God',
      url: 'https://example.com/tog',
      chapters: [{ chapter: '5', title: 'Ch.5' }],
      lang: 'kr',
      category: '',
      autoStitch: true,
      status: 'done',
      statusText: '1/1 chapters compressed',
    },
    {
      id: 'j3',
      series: 'Omniscient Reader',
      url: 'https://example.com/orv',
      chapters: [{ chapter: '3', title: 'Ch.3' }],
      lang: 'kr',
      category: '',
      autoStitch: true,
      status: 'stopped',
      statusText: '0/1 chapters compressed',
    },
  ];

  savePersistedQueue(jobs, storage);
  assert.equal(storage.data.has(AUTO_COLLECTOR_QUEUE_STORAGE_KEY), true);

  const hydrated = loadPersistedQueue(storage);
  assert.equal(hydrated.length, 3);
  assert.equal(hydrated[0].status, 'pending');
  assert.equal(hydrated[0].statusText, 'Interrupted — ready to resume');
  assert.equal(hydrated[1].status, 'done');
  assert.equal(hydrated[2].status, 'stopped');

  savePersistedQueue([], storage);
  assert.equal(storage.data.has(AUTO_COLLECTOR_QUEUE_STORAGE_KEY), false);

  savePersistedQueue(jobs, storage);
  clearPersistedQueue(storage);
  assert.equal(storage.data.has(AUTO_COLLECTOR_QUEUE_STORAGE_KEY), false);
});

test('logs persistence caps to latest 300 entries and clears storage', () => {
  const storage = createMemoryStorage();
  const manyLogs: AutoCollectorLogEntry[] = Array.from({ length: 350 }, (_, idx) => ({
    id: `log_${idx}`,
    time: '12:00:00',
    level: 'info',
    message: `line ${idx}`,
  }));

  savePersistedLogs(manyLogs, storage);
  assert.equal(storage.data.has(AUTO_COLLECTOR_LOGS_STORAGE_KEY), true);

  const loaded = loadPersistedLogs(storage);
  assert.equal(loaded.length, AUTO_COLLECTOR_MAX_LOGS);
  assert.equal(loaded[0].id, 'log_50');
  assert.equal(loaded[loaded.length - 1].id, 'log_349');

  savePersistedLogs([], storage);
  assert.equal(storage.data.has(AUTO_COLLECTOR_LOGS_STORAGE_KEY), false);

  savePersistedLogs(loaded, storage);
  clearPersistedLogs(storage);
  assert.equal(storage.data.has(AUTO_COLLECTOR_LOGS_STORAGE_KEY), false);
});

test('findExistingAutoCollectorArchive matches normalized series slug and padded chapter zip', () => {
  const archives = [
    {
      series: 'solo_leveling',
      filename: 'ch05.zip',
      title: 'Solo Ch.5',
      chapter: '5',
      lang: 'kr',
      total_pages: 10,
      total_bubbles: 25,
      size_mb: 1.5,
      download_url: '/api/auto-collector/download/solo_leveling/ch05.zip',
    },
    {
      series: 'naver_758150',
      filename: 'ch12.zip',
      title: 'Naver Ch.12',
      chapter: '12',
      lang: 'kr',
      total_pages: 20,
      total_bubbles: 40,
      size_mb: 2.3,
      download_url: '/api/auto-collector/download/naver_758150/ch12.zip',
    },
  ];

  const match1 = findExistingAutoCollectorArchive(archives, 'Solo Leveling', '5');
  assert.equal(match1?.filename, 'ch05.zip');

  const match2 = findExistingAutoCollectorArchive(
    archives,
    'list',
    '12',
    'https://comic.naver.com/webtoon/list?titleId=758150'
  );
  assert.equal(match2?.filename, 'ch12.zip');

  const missing = findExistingAutoCollectorArchive(archives, 'Solo Leveling', '6');
  assert.equal(missing, null);
});

test('extractHostFromUrl normalizes hostnames and handles invalid URLs', () => {
  assert.equal(
    extractHostFromUrl('https://mihumh.com/comic/836572100972549/chapter/836572101197829'),
    'mihumh.com'
  );
  assert.equal(
    extractHostFromUrl('https://www.webtoons.com/en/action/solo/list?title_no=1'),
    'webtoons.com'
  );
  assert.equal(
    extractHostFromUrl('https://comic.naver.com/webtoon/detail?titleId=758150&no=1'),
    'comic.naver.com'
  );
  assert.equal(extractHostFromUrl('not-a-url'), '');
  assert.equal(extractHostFromUrl(''), '');
});

test('classifyEmptyExtractOutcome distinguishes app_exclusive, daily_limit, and empty', () => {
  assert.equal(classifyEmptyExtractOutcome({ app_exclusive: true }), 'app_exclusive');
  assert.equal(classifyEmptyExtractOutcome({ reason: 'app_exclusive' }), 'app_exclusive');
  assert.equal(classifyEmptyExtractOutcome({ daily_limit: true }), 'daily_limit');
  assert.equal(classifyEmptyExtractOutcome({ reason: 'daily_limit' }), 'daily_limit');
  assert.equal(classifyEmptyExtractOutcome({}), 'empty');
  assert.equal(classifyEmptyExtractOutcome({ reason: 'unknown' }), 'empty');
});

test('rateLimitedHosts halts only the rate-limited host while allowing other hosts', () => {
  const rateLimitedHosts = new Set<string>();
  const mihumhUrl = 'https://mihumh.com/comic/836572100972549/chapter/836572101197829';
  const webtoonsUrl = 'https://www.webtoons.com/en/action/demo/ep-1/viewer?title_no=1&episode_no=1';
  const naverUrl = 'https://comic.naver.com/webtoon/detail?titleId=758150&no=1';

  const limitHost = extractHostFromUrl(mihumhUrl);
  assert.equal(limitHost, 'mihumh.com');
  rateLimitedHosts.add(limitHost);

  assert.equal(rateLimitedHosts.has(extractHostFromUrl('https://mihumh.com/comic/123/chapter/456')), true);
  assert.equal(rateLimitedHosts.has(extractHostFromUrl(webtoonsUrl)), false);
  assert.equal(rateLimitedHosts.has(extractHostFromUrl(naverUrl)), false);
});
