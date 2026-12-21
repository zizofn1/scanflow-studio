export type CategoryId =
  | 'action_fantasy'
  | 'murim_cultivation'
  | 'modern_drama'
  | 'romance_rofan'
  | 'comedy_parody'
  | 'thriller_scifi';

export type CategoryOrEmpty = CategoryId | '';
export type CategoryFilterValue = 'ALL' | 'uncategorized' | CategoryId;

export const UNCATEGORIZED_ID = 'uncategorized' as const;
export const UNCATEGORIZED_LABEL = 'Non classé';

export interface CategoryTargets {
  kr: number;
  cn: number;
  en: number;
  total: number;
}

export interface CategoryDefinition {
  id: CategoryId;
  label: string;
  shortLabel: string;
  badgeClass: string;
  barClass: string;
  targets: CategoryTargets;
}

export const DATASET_CATEGORIES: readonly CategoryDefinition[] = [
  {
    id: 'action_fantasy',
    label: 'Action / Fantasy / System',
    shortLabel: 'Action / Fantasy',
    badgeClass: 'bg-indigo-500/15 text-indigo-600 dark:text-indigo-300 border-indigo-500/30',
    barClass: 'bg-indigo-500',
    targets: { kr: 148, cn: 117, en: 64, total: 329 },
  },
  {
    id: 'murim_cultivation',
    label: 'Murim / Cultivation / Historical',
    shortLabel: 'Murim / Cult.',
    badgeClass: 'bg-amber-500/15 text-amber-700 dark:text-amber-300 border-amber-500/30',
    barClass: 'bg-amber-500',
    targets: { kr: 84, cn: 120, en: 40, total: 244 },
  },
  {
    id: 'modern_drama',
    label: 'Modern / Drama / School / Business',
    shortLabel: 'Modern / Drama',
    badgeClass: 'bg-sky-500/15 text-sky-700 dark:text-sky-300 border-sky-500/30',
    barClass: 'bg-sky-500',
    targets: { kr: 85, cn: 85, en: 90, total: 260 },
  },
  {
    id: 'romance_rofan',
    label: 'Romance / Rofan',
    shortLabel: 'Romance / Rofan',
    badgeClass: 'bg-rose-500/15 text-rose-700 dark:text-rose-300 border-rose-500/30',
    barClass: 'bg-rose-500',
    targets: { kr: 75, cn: 53, en: 67, total: 195 },
  },
  {
    id: 'comedy_parody',
    label: 'Comedy / Parody',
    shortLabel: 'Comedy / Parody',
    badgeClass: 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border-emerald-500/30',
    barClass: 'bg-emerald-500',
    targets: { kr: 23, cn: 35, en: 78, total: 136 },
  },
  {
    id: 'thriller_scifi',
    label: 'Thriller / Mystery / Horror / Sci-Fi',
    shortLabel: 'Thriller / Sci-Fi',
    badgeClass: 'bg-violet-500/15 text-violet-700 dark:text-violet-300 border-violet-500/30',
    barClass: 'bg-violet-500',
    targets: { kr: 20, cn: 25, en: 91, total: 136 },
  },
] as const;

const CATEGORY_MAP = new Map<string, CategoryDefinition>(
  DATASET_CATEGORIES.map((c) => [c.id, c])
);

const EMPTY_ALIASES = new Set([
  '',
  'uncategorized',
  'none',
  'null',
  'non classé',
  'non classe',
  'non_classe',
]);

export function normalizeCategoryId(raw?: string | null): CategoryOrEmpty {
  if (!raw || typeof raw !== 'string') return '';
  const norm = raw.trim().toLowerCase();
  if (EMPTY_ALIASES.has(norm)) return '';
  if (CATEGORY_MAP.has(norm)) return norm as CategoryId;
  return '';
}

export function getCategoryMeta(raw?: string | null): CategoryDefinition | null {
  const id = normalizeCategoryId(raw);
  return id ? (CATEGORY_MAP.get(id) ?? null) : null;
}

export function getCategoryLabel(raw?: string | null): string {
  return getCategoryMeta(raw)?.label ?? UNCATEGORIZED_LABEL;
}

export function getCategoryShortLabel(raw?: string | null): string {
  return getCategoryMeta(raw)?.shortLabel ?? UNCATEGORIZED_LABEL;
}
