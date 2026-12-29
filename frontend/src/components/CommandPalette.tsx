import { useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity,
  BookMarked,
  BookOpen,
  Database,
  Flame,
  Layers,
  Moon,
  Search,
  Settings,
  Sparkles,
  Sun,
  X,
} from 'lucide-react';
import type { CaptureSummary, SeriesGroup, SpaceId } from '../types/scanflow';
import { cleanSeriesDisplayName, formatShortChapterBadge } from '../utils/chapterHelpers';

interface CommandPaletteProps {
  open: boolean;
  onClose: () => void;
  seriesGroups: SeriesGroup[];
  activeChapter: CaptureSummary | null;
  darkMode: boolean;
  onNavigateSpace: (space: SpaceId) => void;
  onOpenSeries: (seriesId: string) => void;
  onOpenChapter: (chapter: CaptureSummary, autoRun?: boolean) => void;
  onToggleTheme: () => void;
}

export function CommandPalette({
  open,
  onClose,
  seriesGroups,
  activeChapter,
  darkMode,
  onNavigateSpace,
  onOpenSeries,
  onOpenChapter,
  onToggleTheme,
}: CommandPaletteProps) {
  const [query, setQuery] = useState('');
  const [selectedIndex, setSelectedIndex] = useState(0);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const focusTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const itemRefs = useRef<Array<HTMLButtonElement | null>>([]);

  useEffect(() => {
    if (open) {
      setQuery('');
      setSelectedIndex(0);
      if (focusTimerRef.current !== null) {
        clearTimeout(focusTimerRef.current);
      }
      focusTimerRef.current = setTimeout(() => {
        focusTimerRef.current = null;
        inputRef.current?.focus();
      }, 20);
    }
    return () => {
      if (focusTimerRef.current !== null) {
        clearTimeout(focusTimerRef.current);
        focusTimerRef.current = null;
      }
    };
  }, [open]);

  useEffect(() => {
    setSelectedIndex(0);
  }, [query]);

  useEffect(() => {
    if (!open) return;
    itemRefs.current[selectedIndex]?.scrollIntoView({ block: 'nearest' });
  }, [open, selectedIndex]);

  const actions = useMemo(() => {
    const list: Array<{
      id: string;
      group: string;
      label: string;
      hint: string;
      icon: typeof Search;
      run: () => void;
    }> = [
      {
        id: 'nav-library',
        group: 'Navigation',
        label: 'Go to Manhwa Library',
        hint: 'Library',
        icon: BookOpen,
        run: () => onNavigateSpace('library'),
      },
      {
        id: 'nav-catalogue',
        group: 'Navigation',
        label: 'Catalogue Multi-Sites & Discover',
        hint: 'Discover',
        icon: Flame,
        run: () => onNavigateSpace('browse'),
      },
      {
        id: 'nav-studio',
        group: 'Navigation',
        label: 'Open Reader & Scanlation Studio',
        hint: 'Studio',
        icon: Layers,
        run: () => onNavigateSpace('studio'),
      },
      {
        id: 'nav-jobs',
        group: 'Navigation',
        label: 'Open Jobs & Pipeline Queue',
        hint: 'Jobs',
        icon: Activity,
        run: () => onNavigateSpace('jobs'),
      },
      {
        id: 'nav-glossaries',
        group: 'Navigation',
        label: 'Open Glossaries Manager',
        hint: 'Glossaries',
        icon: BookMarked,
        run: () => onNavigateSpace('glossaries'),
      },
      {
        id: 'nav-dataset',
        group: 'Navigation',
        label: 'Open OCR Dataset Studio',
        hint: 'Dataset',
        icon: Database,
        run: () => onNavigateSpace('dataset'),
      },
      {
        id: 'nav-settings',
        group: 'Navigation',
        label: 'Open Settings (LLM / NER / RAM / Drive / Storage)',
        hint: 'Settings',
        icon: Settings,
        run: () => onNavigateSpace('settings'),
      },
      {
        id: 'act-theme',
        group: 'Preferences',
        label: darkMode ? 'Switch to Light Mode' : 'Switch to Obsidian Dark Mode',
        hint: 'Theme',
        icon: darkMode ? Sun : Moon,
        run: onToggleTheme,
      },
    ];

    if (activeChapter) {
      list.unshift({
        id: 'act-auto-all',
        group: 'Studio Action',
        label: `Run Auto All on ${cleanSeriesDisplayName(activeChapter.series || activeChapter.title)} (${formatShortChapterBadge(activeChapter)})`,
        hint: 'OCR → AR → Typeset',
        icon: Sparkles,
        run: () => onOpenChapter(activeChapter, true),
      });
    }

    for (const s of seriesGroups) {
      list.push({
        id: `series-${s.id}`,
        group: 'Library Series',
        label: s.name,
        hint: `${s.lang} · ${s.totalChapters} ch`,
        icon: BookOpen,
        run: () => onOpenSeries(s.id),
      });
    }

    const q = query.trim().toLowerCase();
    if (!q) return list.slice(0, 10);
    return list.filter(
      (item) =>
        item.label.toLowerCase().includes(q) ||
        item.group.toLowerCase().includes(q) ||
        item.hint.toLowerCase().includes(q)
    );
  }, [activeChapter, darkMode, onNavigateSpace, onOpenChapter, onOpenSeries, onToggleTheme, query, seriesGroups]);

  if (!open) return null;

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="ScanFlow Command Palette"
      onClick={onClose}
      className="fixed inset-0 z-50 bg-black/60 backdrop-blur-xs flex items-start justify-center pt-[12vh] px-4"
    >
      <div
        onClick={(e) => e.stopPropagation()}
        className="w-full max-w-xl rounded-2xl border border-slate-200 dark:border-[#2a3146] bg-white dark:bg-[#131722] shadow-2xl overflow-hidden"
      >
        <div className="flex items-center gap-3 px-4 py-3 border-b border-slate-200 dark:border-[#23293a]">
          <Search className="h-4 w-4 text-slate-400 shrink-0" aria-hidden="true" />
          <input
            ref={inputRef}
            type="text"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Escape') {
                onClose();
              } else if (e.key === 'ArrowDown') {
                e.preventDefault();
                if (actions.length > 0) {
                  setSelectedIndex((prev) => (prev + 1) % actions.length);
                }
              } else if (e.key === 'ArrowUp') {
                e.preventDefault();
                if (actions.length > 0) {
                  setSelectedIndex((prev) => (prev - 1 + actions.length) % actions.length);
                }
              } else if (e.key === 'Enter' && actions.length > 0) {
                e.preventDefault();
                const target = actions[selectedIndex] || actions[0];
                target.run();
                onClose();
              }
            }}
            placeholder="Jump to a Manhwa, switch spaces, or run Auto All..."
            aria-label="Command palette search"
            className="flex-1 bg-transparent text-sm text-slate-900 dark:text-white placeholder:text-slate-400 focus:outline-none"
          />
          <button
            type="button"
            onClick={onClose}
            aria-label="Close command palette"
            className="p-1 rounded-md text-slate-400 hover:text-slate-600 dark:hover:text-slate-200"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="max-h-80 overflow-y-auto py-2">
          {actions.length === 0 ? (
            <div className="py-10 text-center text-xs text-slate-500">No matching commands.</div>
          ) : (
            actions.map((item, idx) => {
              const Icon = item.icon;
              const isSelected = idx === selectedIndex;
              return (
                <button
                  key={item.id}
                  ref={(el) => {
                    itemRefs.current[idx] = el;
                  }}
                  type="button"
                  onMouseEnter={() => setSelectedIndex(idx)}
                  onClick={() => {
                    item.run();
                    onClose();
                  }}
                  className={`w-full px-4 py-2.5 flex items-center justify-between gap-3 text-left transition-colors ${
                    isSelected
                      ? 'bg-indigo-600/15 dark:bg-indigo-500/20'
                      : 'hover:bg-indigo-600/10 dark:hover:bg-indigo-500/15'
                  }`}
                >
                  <div className="flex items-center gap-3 min-w-0">
                    <Icon className="h-4 w-4 text-indigo-500 shrink-0" aria-hidden="true" />
                    <div className="min-w-0">
                      <div className="text-xs font-semibold text-slate-900 dark:text-slate-100 truncate">
                        {item.label}
                      </div>
                      <div className="text-[10px] text-slate-500 dark:text-slate-400">{item.group}</div>
                    </div>
                  </div>
                  <span className="text-[11px] font-mono-tabular text-slate-400 shrink-0">
                    {item.hint}
                  </span>
                </button>
              );
            })
          )}
        </div>
      </div>
    </div>
  );
}
