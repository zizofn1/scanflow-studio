export interface DetectedSeriesInfo {
  series: string;
  chapter: string;
}

export function detectSeriesAndChapterFromUrl(urlStr = ''): DetectedSeriesInfo {
  let series = '';
  let chapter = '';

  const trimmed = urlStr.trim();
  if (trimmed) {
    try {
      const normalized = /^https?:\/\//i.test(trimmed) ? trimmed : `https://${trimmed}`;
      const u = new URL(normalized);
      const epParam =
        u.searchParams.get('episode_no') ||
        u.searchParams.get('ch') ||
        u.searchParams.get('chapter');
      if (epParam) chapter = epParam;

      const parts = u.pathname.split('/').filter(Boolean);
      // Webtoons: /en/action/doom-breaker/s3-episode-102/...
      if (u.hostname.includes('webtoons.com') && parts.length >= 3) {
        series = parts[2];
      } else {
        // Generic: /manga/<series>/<chapter>/ or /series/<series>/chapter-59/
        const mIdx = parts.findIndex((p) =>
          /^(?:manga|series|comic|manhwa|webtoon|title)$/i.test(p)
        );
        if (mIdx >= 0 && parts[mIdx + 1] && !/^[a-f0-9-]{36}$/i.test(parts[mIdx + 1])) {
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
    } catch {
      // Invalid URL while typing
    }
  }

  const prettySeries = series
    .replace(/[-_]+/g, ' ')
    .replace(/\b\w/g, (c) => c.toUpperCase())
    .trim();

  return { series: prettySeries, chapter };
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
