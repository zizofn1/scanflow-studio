export type LangCode = 'KR' | 'ZH' | 'EN';
export type ConcretePipelineLang = 'kr' | 'zh' | 'en';
export type PipelineLang = 'auto' | ConcretePipelineLang;

export const LANG_CODES: readonly LangCode[] = ['KR', 'ZH', 'EN'] as const;
export const LANG_FILTER_OPTIONS: readonly ('ALL' | LangCode)[] = ['ALL', 'KR', 'ZH', 'EN'] as const;

export const LANG_LABELS: Record<LangCode, string> = {
  KR: 'Korean (KR)',
  ZH: 'Chinese (ZH)',
  EN: 'English (EN)',
};

export const PIPELINE_LANG_OPTIONS: ReadonlyArray<{ value: PipelineLang; label: string }> = [
  { value: 'auto', label: 'Lang: Auto' },
  { value: 'kr', label: 'Korean (KR)' },
  { value: 'zh', label: 'Chinese (ZH)' },
  { value: 'en', label: 'English (EN)' },
];

const LANG_CODE_ALIASES: Record<string, LangCode> = {
  kr: 'KR',
  ko: 'KR',
  kor: 'KR',
  korean: 'KR',
  zh: 'ZH',
  cn: 'ZH',
  ch: 'ZH',
  chinese: 'ZH',
  'zh-hant': 'ZH',
  'zh-hans': 'ZH',
  en: 'EN',
  eng: 'EN',
  english: 'EN',
};

const CODE_TO_PIPELINE: Record<LangCode, ConcretePipelineLang> = {
  KR: 'kr',
  ZH: 'zh',
  EN: 'en',
};

export function parseLangCode(lang?: string | null): LangCode | null {
  if (typeof lang !== 'string') return null;
  const value = lang.trim().toLowerCase();
  if (!value) return null;
  return LANG_CODE_ALIASES[value] ?? null;
}

export function normalizeLangCode(lang?: string | null, fallback: LangCode = 'KR'): LangCode {
  return parseLangCode(lang) ?? fallback;
}

export function toPipelineLang(
  lang?: string | null,
  options?: { allowAuto?: boolean; fallback?: PipelineLang }
): PipelineLang {
  const allowAuto = options?.allowAuto ?? false;
  if (typeof lang === 'string') {
    const low = lang.trim().toLowerCase();
    if (allowAuto && low === 'auto') return 'auto';
    const code = parseLangCode(low);
    if (code) return CODE_TO_PIPELINE[code];
  }
  if (options?.fallback !== undefined) {
    return options.fallback;
  }
  throw new Error(`Unsupported language: ${String(lang)}`);
}

export function toConcretePipelineLang(
  lang?: string | null,
  fallback: ConcretePipelineLang = 'kr'
): ConcretePipelineLang {
  return toPipelineLang(lang, { allowAuto: false, fallback }) as ConcretePipelineLang;
}

export function normalizePipelineLang(
  lang?: unknown,
  fallback: PipelineLang = 'auto'
): PipelineLang {
  if (typeof lang !== 'string') return fallback;
  return toPipelineLang(lang, { allowAuto: true, fallback });
}

export function inferPipelineLangFromUrl(url: string): ConcretePipelineLang {
  const low = url.toLowerCase();
  if (low.includes('zh') || low.includes('ac.qq.com') || low.includes('bilibili')) {
    return 'zh';
  }
  if (
    low.includes('/en/') ||
    low.includes('mangadex.org') ||
    low.includes('comix.li') ||
    low.includes('vortexscans') ||
    low.includes('asuracomic')
  ) {
    return 'en';
  }
  return 'kr';
}

export function getLangLabel(lang?: string | null): string {
  if (typeof lang === 'string' && lang.trim().toLowerCase() === 'auto') {
    return 'Auto';
  }
  const code = parseLangCode(lang);
  return code ? LANG_LABELS[code] : 'Unknown';
}
