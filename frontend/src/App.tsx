import React, { Component, lazy, Suspense, useCallback, useEffect, useMemo, useState } from 'react';
import {
  Activity,
  AlertTriangle,
  BookMarked,
  BookOpen,
  ChevronDown,
  ChevronUp,
  Database,
  Flame,
  Layers,
  Menu,
  Moon,
  Search,
  Settings,
  Sun,
  Terminal,
  X,
} from 'lucide-react';
import type {
  CaptureSummary,
  OpenChapterOptions,
  PendingGlossaryDraft,
  SpaceId,
  StudioViewMode,
} from './types/scanflow';
import { ConfirmDialog } from './components/ConfirmDialog';
import { startSeriesPipelineJob } from './services/api';
import { toSeriesId } from './utils/grouping';
import { cleanChapterDisplayName, cleanSeriesDisplayName } from './utils/chapterHelpers';
import { useCaptures } from './hooks/useCaptures';
import { REQUIRED_EXTENSION_VERSION, useExtensionVersion } from './hooks/useExtensionVersion';
import { useHealth } from './hooks/useHealth';
import { useJobs } from './hooks/useJobs';
import { useLiveEvents } from './hooks/useLiveEvents';
import { useReadingState } from './hooks/useReadingState';
import { useToasts } from './hooks/useToasts';
import { AutoCollectorContext, useAutoCollectorRunner } from './hooks/useAutoCollector';
import { LibrarySpace } from './components/library/LibrarySpace';
import type { DatasetTab } from './components/DatasetSpace';

const BrowseSpace = lazy(() =>
  import('./components/BrowseSpace').then((m) => ({ default: m.BrowseSpace }))
);
const JobsSpace = lazy(() =>
  import('./components/JobsSpace').then((m) => ({ default: m.JobsSpace }))
);
const StudioSpace = lazy(() =>
  import('./components/studio/StudioSpace').then((m) => ({ default: m.StudioSpace }))
);
const GlossariesSpace = lazy(() =>
  import('./components/GlossariesSpace').then((m) => ({ default: m.GlossariesSpace }))
);
const DatasetSpace = lazy(() =>
  import('./components/DatasetSpace').then((m) => ({ default: m.DatasetSpace }))
);
const SettingsSpace = lazy(() =>
  import('./components/SettingsSpace').then((m) => ({ default: m.SettingsSpace }))
);
const CommandPalette = lazy(() =>
  import('./components/CommandPalette').then((m) => ({ default: m.CommandPalette }))
);

const NAV_ITEMS: Array<{ id: SpaceId; label: string; icon: typeof BookOpen }> = [
  { id: 'library', label: 'Library', icon: BookOpen },
  { id: 'browse', label: 'Catalogue', icon: Flame },
  { id: 'jobs', label: 'Jobs & Suivi', icon: Activity },
  { id: 'studio', label: 'Studio Reader', icon: Layers },
  { id: 'glossaries', label: 'Glossaries', icon: BookMarked },
  { id: 'dataset', label: 'OCR Dataset', icon: Database },
  { id: 'settings', label: 'Paramètres', icon: Settings },
];

const isCatalogueAlias = (space: SpaceId) =>
  space === 'browse' || space === 'tagged' || space === 'discover';

class SpaceErrorBoundary extends Component<
  { resetKey: string; onBack: () => void; children: React.ReactNode },
  { error: Error | null }
> {
  state: { error: Error | null } = { error: null };

  static getDerivedStateFromError(error: Error) {
    return { error };
  }

  componentDidUpdate(prevProps: { resetKey: string }) {
    if (prevProps.resetKey !== this.props.resetKey && this.state.error) {
      this.setState({ error: null });
    }
  }

  render() {
    if (this.state.error) {
      return (
        <div className="max-w-xl mx-auto my-12 p-6 rounded-2xl border border-rose-500/30 bg-rose-500/10 text-slate-900 dark:text-slate-100 space-y-4">
          <div className="flex items-center gap-2 text-rose-500 font-bold text-base">
            <AlertTriangle className="h-5 w-5" />
            <span>Erreur d&apos;affichage dans cette page</span>
          </div>
          <p className="text-xs font-mono break-all text-rose-400 bg-black/20 p-3 rounded-lg">
            {this.state.error.message || String(this.state.error)}
          </p>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => {
                this.setState({ error: null });
                this.props.onBack();
              }}
              className="px-4 py-2 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-semibold"
            >
              ← Retour à la page précédente
            </button>
          </div>
        </div>
      );
    }
    return this.props.children;
  }
}

function parseRouteFromLocation(): {
  space: SpaceId;
  folder: string | null;
  seriesId: string | null;
  datasetTab?: DatasetTab;
} {
  const path = (typeof window !== 'undefined' ? window.location.pathname : '/').replace(/\/+$/, '') || '/';
  if (path === '/browse') return { space: 'browse', folder: null, seriesId: null };
  if (path === '/tagged') return { space: 'tagged', folder: null, seriesId: null };
  if (path === '/jobs') return { space: 'jobs', folder: null, seriesId: null };
  if (path === '/discover') return { space: 'discover', folder: null, seriesId: null };
  if (path === '/glossaries') return { space: 'glossaries', folder: null, seriesId: null };
  if (path === '/dataset-space' || path === '/dataset-studio') {
    return { space: 'dataset', folder: null, seriesId: null, datasetTab: 'crops' };
  }
  if (path === '/auto-collector') {
    return { space: 'dataset', folder: null, seriesId: null, datasetTab: 'auto-collector' };
  }
  if (path === '/settings') return { space: 'settings', folder: null, seriesId: null };
  if (path === '/studio') return { space: 'studio', folder: null, seriesId: null };
  if (path.startsWith('/studio/')) {
    return { space: 'studio', folder: decodeURIComponent(path.slice('/studio/'.length)), seriesId: null };
  }
  if (path.startsWith('/library/')) {
    return { space: 'library', folder: null, seriesId: decodeURIComponent(path.slice('/library/'.length)) };
  }
  return { space: 'library', folder: null, seriesId: null };
}

function spaceToPath(space: SpaceId, folder?: string | null, seriesId?: string | null): string {
  if (space === 'browse') return '/browse';
  if (space === 'tagged') return '/tagged';
  if (space === 'jobs') return '/jobs';
  if (space === 'discover') return '/discover';
  if (space === 'glossaries') return '/glossaries';
  if (space === 'dataset') return '/dataset-space';
  if (space === 'settings') return '/settings';
  if (space === 'studio') return folder ? `/studio/${encodeURIComponent(folder)}` : '/studio';
  if (space === 'library' && seriesId) return `/library/${encodeURIComponent(seriesId)}`;
  return '/library';
}

export default function App() {
  const initialRoute = useMemo(() => parseRouteFromLocation(), []);
  const [darkMode, setDarkMode] = useState<boolean>(() => {
    try {
      const saved = localStorage.getItem('scanflow_dark_mode');
      return saved === null ? true : saved === 'true';
    } catch {
      return true;
    }
  });
  const extVersion = useExtensionVersion();
  const [extBannerDismissed, setExtBannerDismissed] = useState(false);

  useEffect(() => {
    setExtBannerDismissed(false);
  }, [extVersion.version]);

  useEffect(() => {
    try {
      localStorage.setItem('scanflow_dark_mode', String(darkMode));
    } catch {
      // ignore
    }
  }, [darkMode]);

  // Sync Tailwind dark class on <html>
  useEffect(() => {
    const root = document.documentElement;
    if (darkMode) {
      root.classList.add('dark');
    } else {
      root.classList.remove('dark');
    }
  }, [darkMode]);

  const [activeSpace, setActiveSpaceState] = useState<SpaceId>(initialRoute.space);
  const [visitedSpaces, setVisitedSpaces] = useState<Set<SpaceId>>(() => new Set([initialRoute.space]));
  const [libraryMetaVersion, setLibraryMetaVersion] = useState(0);
  const [pendingRouteFolder, setPendingRouteFolder] = useState<string | null>(initialRoute.folder);
  const [selectedSeriesId, setSelectedSeriesId] = useState<string | null>(initialRoute.seriesId);
  const [datasetInitialTab, setDatasetInitialTab] = useState<DatasetTab>(
    initialRoute.datasetTab ?? 'crops'
  );
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [studioHasUnsavedEdits, setStudioHasUnsavedEdits] = useState(false);
  const [pendingNavAction, setPendingNavAction] = useState<(() => void) | null>(null);
  const [studioInitialFlaggedOnly, setStudioInitialFlaggedOnly] = useState(false);
  const [studioInitialPageIdx, setStudioInitialPageIdx] = useState<number | undefined>(undefined);
  const [studioOpenToken, setStudioOpenToken] = useState(0);
  const [pendingGlossaryDraft, setPendingGlossaryDraft] = useState<PendingGlossaryDraft | null>(null);
  const [autoTriggerToken, setAutoTriggerToken] = useState(0);
  const [studioInitialView, setStudioInitialView] = useState<StudioViewMode>('lecture');
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [drawerTab, setDrawerTab] = useState<'logs' | 'jobs'>('logs');

  // Extracted state hooks
  const { toasts, notify, logs, addLog } = useToasts();
  const autoCollector = useAutoCollectorRunner({ onNotify: notify, onLog: addLog });
  const { jobs: bgJobs, runningJobsCount, refreshJobs, cancelJob } = useJobs();
  const { health, refreshHealth, markBridgeOnline } = useHealth({
    onInitialCheck: (h) => {
      if (!h.bridgeOnline) {
        addLog('Bridge', '127.0.0.1:8000 inaccessible — Backend hors ligne.', 'warn');
      } else {
        addLog('Bridge', `Connecté au pont Python (${h.capturesCount} captures, LLM ${h.llamaOnline ? 'ON' : 'OFF'}).`, 'success');
      }
    },
  });
  const {
    captures,
    capturesError,
    loadingCaptures,
    glossarySeriesList,
    readChapters,
    markChapterRead,
    unmarkChapterRead,
    activeChapter,
    activeDetail,
    setActiveDetail,
    loadingDetail,
    seriesGroups,
    activeSeriesChapters,
    refreshCaptures,
    refreshGlossaries,
    reloadAll,
    loadChapter,
    upsertCapture,
    removeCaptureLocal,
    deleteChapter,
    addChapterToDataset,
    batchOcrChapters,
  } = useCaptures({ addLog, notify, onBridgeAlive: markBridgeOnline });
  const {
    readingState,
    refreshReadingState,
    saveProgress: saveReadingProgress,
    dismissRecentSeries,
  } = useReadingState({ onBackfilledRead: refreshCaptures });

  // Live SSE updates across all tabs/devices without reloading
  useLiveEvents({
    onBridgeAlive: markBridgeOnline,
    onCaptureUpsert: upsertCapture,
    onCaptureRemoved: removeCaptureLocal,
    onRefreshCaptures: refreshCaptures,
    onLibraryChanged: () => setLibraryMetaVersion((v) => v + 1),
    onReadingChanged: refreshReadingState,
    onGlossariesChanged: refreshGlossaries,
    onJobsChanged: refreshJobs,
  });

  const handleDeleteChapter = useCallback(
    async (folder: string) => {
      await deleteChapter(folder);
      void refreshReadingState();
    },
    [deleteChapter, refreshReadingState]
  );

  // Throttled catch-up sync when returning to a hidden tab (SSE handles live updates while visible)
  useEffect(() => {
    let lastSync = Date.now();
    const onVisibilityChange = () => {
      if (document.visibilityState === 'visible') {
        const now = Date.now();
        if (now - lastSync >= 10000) {
          lastSync = now;
          void refreshReadingState();
          void refreshCaptures();
        }
      }
    };
    document.addEventListener('visibilitychange', onVisibilityChange);
    return () => {
      document.removeEventListener('visibilitychange', onVisibilityChange);
    };
  }, [refreshReadingState, refreshCaptures]);

  const shouldWarnBeforeUnload =
    studioHasUnsavedEdits || autoCollector.isRunning || autoCollector.isSampling;

  useEffect(() => {
    if (!shouldWarnBeforeUnload) return;
    const onBeforeUnload = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = '';
    };
    window.addEventListener('beforeunload', onBeforeUnload);
    return () => window.removeEventListener('beforeunload', onBeforeUnload);
  }, [shouldWarnBeforeUnload]);

  const commitSpaceChange = useCallback((space: SpaceId, folder?: string | null, seriesId?: string | null) => {
    setActiveSpaceState(space);
    setVisitedSpaces((prev) => {
      const normalized = isCatalogueAlias(space) ? 'browse' : space;
      if (prev.has(normalized)) return prev;
      const next = new Set(prev);
      next.add(normalized);
      return next;
    });
    if (typeof window !== 'undefined') {
      const nextPath = spaceToPath(space, folder, seriesId);
      if (window.location.pathname !== nextPath) {
        window.history.pushState({ space, folder: folder || null, seriesId: seriesId || null }, '', nextPath);
      }
    }
  }, []);

  const setActiveSpace = useCallback(
    (space: SpaceId, folder?: string | null, seriesId?: string | null, afterConfirm?: () => void): boolean => {
      if (studioHasUnsavedEdits && (space !== 'studio' || (folder !== undefined && folder !== null))) {
        setPendingNavAction(() => () => {
          setStudioHasUnsavedEdits(false);
          commitSpaceChange(space, folder, seriesId);
          afterConfirm?.();
        });
        return false;
      }
      commitSpaceChange(space, folder, seriesId);
      return true;
    },
    [commitSpaceChange, studioHasUnsavedEdits]
  );

  useEffect(() => {
    const onPopState = () => {
      const r = parseRouteFromLocation();
      setActiveSpaceState(r.space);
      setSelectedSeriesId(r.seriesId);
      if (r.datasetTab) {
        setDatasetInitialTab(r.datasetTab);
      }
      if (r.space === 'studio' && r.folder) {
        setPendingRouteFolder(r.folder);
      }
    };
    window.addEventListener('popstate', onPopState);
    return () => window.removeEventListener('popstate', onPopState);
  }, []);

  // Ctrl+K / Cmd+K global shortcut for Command Palette
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        setPaletteOpen((open) => !open);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, []);

  const retryLibraryConnection = useCallback(async () => {
    const [h] = await Promise.all([refreshHealth(), reloadAll()]);
    return h;
  }, [refreshHealth, reloadAll]);

  const handleOpenChapter = useCallback(
    async (
      chapter: CaptureSummary,
      autoRun = false,
      openMode?: StudioViewMode,
      options?: OpenChapterOptions
    ) => {
      const proceed = async () => {
        setStudioInitialView(openMode || (autoRun ? 'webtoon' : 'lecture'));
        setStudioInitialFlaggedOnly(Boolean(options?.flaggedOnly));
        setStudioInitialPageIdx(options?.pageIdx);
        setStudioOpenToken((t) => t + 1);
        setMobileNavOpen(false);
        const loaded = await loadChapter(chapter);
        if (loaded && autoRun) {
          setAutoTriggerToken((t) => t + 1);
        }
      };
      if (!setActiveSpace('studio', chapter.folder, undefined, () => { void proceed(); })) return;
      await proceed();
    },
    [loadChapter, setActiveSpace]
  );

  const handleBackToSeries = useCallback(
    (seriesName: string) => {
      const targetId = toSeriesId(seriesName);
      setSelectedSeriesId(targetId);
      setActiveSpace('library', null, targetId);
    },
    [setActiveSpace]
  );

  // Restore /studio/<folder> automatically after page reload or server restart
  useEffect(() => {
    if (!pendingRouteFolder || captures.length === 0) return;
    const match = captures.find((c) => c.folder === pendingRouteFolder);
    if (match) {
      setPendingRouteFolder(null);
      void handleOpenChapter(match, false);
    }
  }, [pendingRouteFolder, captures, handleOpenChapter]);

  const breadcrumbLabel =
    activeSpace === 'tagged'
      ? 'Catalogue / Mes Tags'
      : activeSpace === 'discover'
        ? 'Catalogue / Discover & Extract'
        : activeSpace === 'studio' && activeChapter
          ? `${NAV_ITEMS.find((n) => n.id === 'studio')?.label} / ${cleanSeriesDisplayName(activeChapter.series || activeChapter.title)}`
          : NAV_ITEMS.find((n) => n.id === activeSpace)?.label;

  return (
    <AutoCollectorContext.Provider value={autoCollector}>
    <div className="min-h-screen flex bg-slate-50 dark:bg-[#0b0d14] text-slate-900 dark:text-[#eef2f9]">
      {/* Desktop Left Sidebar */}
      <aside className="hidden lg:flex lg:flex-col lg:w-60 shrink-0 border-r border-slate-200 dark:border-[#1e2436] bg-white dark:bg-[#0f131f] sticky top-0 h-screen">
        {/* Brand Wordmark */}
        <div className="h-14 px-5 flex items-center border-b border-slate-200 dark:border-[#1e2436]">
          <button
            type="button"
            onClick={() => {
              setSelectedSeriesId(null);
              setActiveSpace('library');
            }}
            className="flex items-center gap-2.5 text-left focus-visible:outline-none"
          >
            <div className="h-7 w-7 rounded-lg bg-gradient-to-br from-indigo-500 via-violet-500 to-emerald-400 flex items-center justify-center text-white font-extrabold text-xs shadow-sm">
              SF
            </div>
            <span className="text-[15px] font-extrabold tracking-tight text-slate-900 dark:text-white whitespace-nowrap">
              ScanFlow Studio
            </span>
          </button>
        </div>

        {/* Navigation Links */}
        <nav aria-label="Main workspaces" className="flex-1 p-3 space-y-1">
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            const isActive = item.id === 'browse' ? isCatalogueAlias(activeSpace) : activeSpace === item.id;
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => {
                  if (item.id === 'library') {
                    setSelectedSeriesId(null);
                    setActiveSpace('library', null, null);
                  } else {
                    setActiveSpace(item.id);
                  }
                }}
                className={`w-full flex items-center justify-between px-3 py-2.5 rounded-lg text-xs font-semibold transition-colors whitespace-nowrap ${
                  isActive
                    ? 'bg-indigo-600/10 dark:bg-indigo-500/15 text-indigo-700 dark:text-indigo-300'
                    : 'text-slate-600 dark:text-slate-400 hover:bg-slate-100 dark:hover:bg-[#171d2e] hover:text-slate-900 dark:hover:text-slate-100'
                }`}
              >
                <span className="flex items-center gap-2.5">
                  <Icon className="h-4 w-4 shrink-0" aria-hidden="true" />
                  <span>{item.label}</span>
                </span>
                {item.id === 'library' && (
                  <span className="font-mono-tabular text-[11px] opacity-70">{seriesGroups.length}</span>
                )}
                {item.id === 'jobs' && runningJobsCount > 0 && (
                  <span className="px-1.5 py-0.5 rounded-full bg-emerald-500/20 text-emerald-400 font-mono-tabular text-[10px] font-bold">
                    {runningJobsCount}
                  </span>
                )}
                {item.id === 'dataset' && (autoCollector.isRunning || autoCollector.isSampling) && (
                  <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-full bg-emerald-500/20 text-emerald-400 font-mono-tabular text-[10px] font-bold">
                    <span className="h-1.5 w-1.5 rounded-full bg-emerald-400 animate-pulse" aria-hidden="true" />
                    <span>
                      {autoCollector.isRunning && autoCollector.currentProgress.total > 0
                        ? `${autoCollector.currentProgress.done}/${autoCollector.currentProgress.total}`
                        : '…'}
                    </span>
                  </span>
                )}
              </button>
            );
          })}
        </nav>

        {/* Bottom Command Shortcut & Theme */}
        <div className="p-3 border-t border-slate-200 dark:border-[#1e2436] space-y-2">
          <button
            type="button"
            onClick={() => setPaletteOpen(true)}
            className="w-full flex items-center justify-between px-3 py-2 rounded-lg border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0b0d14] text-xs text-slate-500 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white transition-colors"
          >
            <span className="inline-flex items-center gap-2">
              <Search className="h-3.5 w-3.5" aria-hidden="true" />
              <span>Quick Jump</span>
            </span>
            <kbd className="font-mono-tabular text-[10px] px-1.5 py-0.5 rounded bg-slate-200 dark:bg-[#1a2030] text-slate-600 dark:text-slate-300">
              Ctrl K
            </kbd>
          </button>
        </div>
      </aside>

      {/* Mobile Navigation Drawer */}
      {mobileNavOpen && (
        <div
          className="fixed inset-0 z-50 lg:hidden bg-black/60 backdrop-blur-xs"
          onClick={() => setMobileNavOpen(false)}
        >
          <aside
            onClick={(e) => e.stopPropagation()}
            className="w-64 h-full bg-white dark:bg-[#0f131f] border-r border-slate-200 dark:border-[#1e2436] p-4 flex flex-col"
          >
            <div className="flex items-center justify-between pb-4 border-b border-slate-200 dark:border-[#1e2436]">
              <span className="text-sm font-extrabold text-slate-900 dark:text-white">
                ScanFlow Studio
              </span>
              <button
                type="button"
                onClick={() => setMobileNavOpen(false)}
                aria-label="Close navigation menu"
                className="p-1.5 rounded-lg text-slate-500 hover:bg-slate-100 dark:hover:bg-[#1a2030]"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <nav className="mt-3 space-y-1 flex-1">
              {NAV_ITEMS.map((item) => {
                const Icon = item.icon;
                const isActive = item.id === 'browse' ? isCatalogueAlias(activeSpace) : activeSpace === item.id;
                return (
                  <button
                    key={item.id}
                    type="button"
                    onClick={() => {
                      if (item.id === 'library') {
                        setSelectedSeriesId(null);
                        setActiveSpace('library', null, null);
                      } else {
                        setActiveSpace(item.id);
                      }
                      setMobileNavOpen(false);
                    }}
                    className={`w-full flex items-center gap-2.5 px-3 py-2.5 rounded-lg text-xs font-semibold ${
                      isActive
                        ? 'bg-indigo-600/15 text-indigo-600 dark:text-indigo-300'
                        : 'text-slate-600 dark:text-slate-300'
                    }`}
                  >
                    <Icon className="h-4 w-4" />
                    <span>{item.label}</span>
                    {item.id === 'dataset' && (autoCollector.isRunning || autoCollector.isSampling) && (
                      <span className="ml-auto inline-flex items-center gap-1 px-1.5 py-0.5 rounded-full bg-emerald-500/20 text-emerald-400 font-mono-tabular text-[10px] font-bold">
                        <span className="h-1.5 w-1.5 rounded-full bg-emerald-400 animate-pulse" aria-hidden="true" />
                        <span>
                          {autoCollector.isRunning && autoCollector.currentProgress.total > 0
                            ? `${autoCollector.currentProgress.done}/${autoCollector.currentProgress.total}`
                            : '…'}
                        </span>
                      </span>
                    )}
                  </button>
                );
              })}
            </nav>
          </aside>
        </div>
      )}

      {/* Main Viewport Column */}
      <div className="flex-1 flex flex-col min-w-0">
        {/* Top Navbar */}
        <header className="sticky top-0 z-30 h-14 px-4 sm:px-6 border-b border-slate-200 dark:border-[#1e2436] bg-white/90 dark:bg-[#0b0d14]/90 backdrop-blur-md flex items-center justify-between gap-4">
          <div className="flex items-center gap-2.5 min-w-0">
            <button
              type="button"
              onClick={() => setMobileNavOpen(true)}
              aria-label="Open navigation menu"
              className="lg:hidden p-2 rounded-lg border border-slate-200 dark:border-[#23293a] text-slate-700 dark:text-slate-200 shrink-0"
            >
              <Menu className="h-4 w-4" />
            </button>
            <div className="text-xs font-medium text-slate-500 dark:text-slate-400 truncate">
              <span className="lg:hidden font-extrabold text-sm text-slate-900 dark:text-white whitespace-nowrap">
                ScanFlow
              </span>
              <span className="hidden lg:inline">{breadcrumbLabel}</span>
            </div>
          </div>

          {/* Live Bridge & LLM Status + Command Palette + Theme Toggle */}
          <div className="flex items-center gap-1.5 sm:gap-3 shrink-0">
            <div
              className="flex items-center gap-2 text-[11px] font-medium px-2 sm:px-2.5 py-1 rounded-lg border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#131722]"
              title="Live health from GET /health on 127.0.0.1:8000"
            >
              <span className="inline-flex items-center gap-1.5 whitespace-nowrap">
                <span
                  className={`h-2 w-2 rounded-full ${
                    health.bridgeOnline ? 'bg-emerald-500' : 'bg-rose-500'
                  }`}
                  aria-hidden="true"
                />
                <span className="text-slate-700 dark:text-slate-300">
                  <span className="hidden sm:inline">Bridge: </span>
                  {health.bridgeOnline ? 'Live' : 'Offline'}
                </span>
              </span>
              <span className="text-slate-300 dark:text-slate-700" aria-hidden="true">
                |
              </span>
              <span className="inline-flex items-center gap-1.5 whitespace-nowrap">
                <span
                  className={`h-2 w-2 rounded-full ${
                    health.llamaOnline ? 'bg-emerald-500' : 'bg-slate-400 dark:bg-slate-600'
                  }`}
                  aria-hidden="true"
                />
                <span className="text-slate-700 dark:text-slate-300">
                  <span className="hidden sm:inline">LLM: </span>
                  {health.llamaOnline
                    ? (() => {
                        const modelLow = (health.llamaModel || '').toLowerCase();
                        const label = modelLow.includes('7b')
                          ? '7B'
                          : modelLow.includes('q8')
                            ? '1.8B Q8'
                            : modelLow.includes('1.8b')
                              ? '1.8B'
                              : 'Online';
                        return health.llamaSlots ? `${label} · ${health.llamaSlots}x` : label;
                      })()
                    : 'Off'}
                </span>
              </span>
            </div>

            <button
              type="button"
              onClick={() => setPaletteOpen(true)}
              aria-label="Open command palette"
              className="lg:hidden p-2 rounded-lg border border-slate-200 dark:border-[#23293a] text-slate-600 dark:text-slate-300"
            >
              <Search className="h-4 w-4" />
            </button>

            <button
              type="button"
              onClick={() => setDarkMode((d) => !d)}
              aria-label={darkMode ? 'Switch to light mode' : 'Switch to dark mode'}
              className="p-2 rounded-lg border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-[#1a2030] transition-colors"
            >
              {darkMode ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
            </button>
          </div>
        </header>

        {/* Outdated WebtoonSnap extension banner (SITE-06) */}
        {extVersion.isOutdated && !extBannerDismissed && (
          <div className="px-4 sm:px-6 py-2 bg-amber-500/10 border-b border-amber-500/30 flex flex-wrap items-center justify-between gap-2 text-xs">
            <p className="text-amber-900 dark:text-amber-200">
              <strong className="font-semibold">WebtoonSnap obsolète :</strong> version détectée{' '}
              <code className="font-mono-tabular text-[11px]">
                {extVersion.version ? `v${extVersion.version}` : 'inconnue'}
              </code>{' '}
              (requis : <code className="font-mono-tabular text-[11px]">v{REQUIRED_EXTENSION_VERSION}</code>). Ouvrez{' '}
              <code className="font-mono-tabular text-[11px]">chrome://extensions</code> et cliquez sur{' '}
              <strong>« Reload WebtoonSnap »</strong>, puis rechargez la page.
            </p>
            <div className="flex items-center gap-3">
              <button
                type="button"
                onClick={extVersion.recheck}
                className="text-amber-800 dark:text-amber-300 font-semibold hover:underline whitespace-nowrap"
              >
                Re-vérifier
              </button>
              <button
                type="button"
                onClick={() => setExtBannerDismissed(true)}
                aria-label="Fermer l'alerte extension"
                className="text-amber-700/80 dark:text-amber-300/80 hover:text-amber-900 dark:hover:text-amber-100"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            </div>
          </div>
        )}

        {/* Backend Offline Banner when local Python bridge is unreachable */}
        {!health.bridgeOnline && health.lastChecked > 0 && (
          <div className="px-4 sm:px-6 py-2 bg-rose-500/10 border-b border-rose-500/25 flex flex-wrap items-center justify-between gap-2 text-xs">
            <p className="text-rose-900 dark:text-rose-200">
              <strong className="font-semibold">Backend hors ligne :</strong> le pont Python local{' '}
              <code className="font-mono-tabular text-[11px]">http://127.0.0.1:8000</code> est inaccessible.
              Démarrez le serveur FastAPI puis cliquez sur Réessayer.
            </p>
            <button
              type="button"
              onClick={async () => {
                const h = await retryLibraryConnection();
                notify(
                  h.bridgeOnline ? 'Backend connecté' : 'Backend toujours hors ligne',
                  h.bridgeOnline
                    ? 'Connexion rétablie avec le serveur FastAPI local.'
                    : 'Démarrez votre serveur FastAPI sur 127.0.0.1:8000.',
                  h.bridgeOnline ? 'success' : 'error'
                );
              }}
              className="text-rose-700 dark:text-rose-300 font-semibold hover:underline whitespace-nowrap"
            >
              Retry
            </button>
          </div>
        )}

        {/* Active Space Viewport */}
        <main className="flex-1 p-4 sm:p-6 max-w-[1600px] w-full mx-auto pb-16">
          <SpaceErrorBoundary
            resetKey={`${activeSpace}:${activeChapter?.folder || ''}`}
            onBack={() => {
              if (window.history.length > 1) {
                window.history.back();
              } else {
                setActiveSpace('library');
              }
            }}
          >
          <div className={activeSpace === 'library' ? '' : 'hidden'}>
            <LibrarySpace
              captures={captures}
              localSeriesGroups={seriesGroups}
              loading={loadingCaptures}
              error={capturesError}
              onRetry={() => {
                void retryLibraryConnection();
              }}
              selectedSeriesId={selectedSeriesId}
              onSelectSeries={(sid) => {
                setSelectedSeriesId(sid);
                setActiveSpace('library', null, sid);
              }}
              onOpenChapter={handleOpenChapter}
              onDeleteChapter={handleDeleteChapter}
              onAddToDataset={addChapterToDataset}
              onBatchOcr={batchOcrChapters}
              readChapters={readChapters}
              onUnmarkChapterRead={unmarkChapterRead}
              onCaptureImported={upsertCapture}
              onRefreshCaptures={refreshCaptures}
              libraryMetaVersion={libraryMetaVersion}
              recentReads={readingState.recent_reads}
              onDismissRecentSeries={dismissRecentSeries}
              onSeriesAutoAll={async (folders, seriesName, resume = true, glossaryMode) => {
                try {
                  const res = await startSeriesPipelineJob({
                    folders,
                    series: seriesName,
                    lang: 'auto',
                    resume,
                    glossary_mode: glossaryMode,
                  });
                  setDrawerTab('jobs');
                  setDrawerOpen(true);
                  void refreshJobs();
                  addLog('Auto All', `Série "${seriesName}" (${resume ? 'Resume' : 'Fresh'}) lancée (${res.total_chapters} chapitres).`, 'success');
                  notify('Auto All Série lancé', `${seriesName} — ${res.total_chapters} chapitres (du plus petit au plus grand).`, 'success');
                } catch (err) {
                  notify('Auto All Error', err instanceof Error ? err.message : 'Erreur lancement', 'error');
                }
              }}
              onOpenJobs={() => {
                setDrawerTab('jobs');
                setDrawerOpen(true);
                void refreshJobs();
              }}
              onGoToDiscover={() => setActiveSpace('discover')}
              onOpenSettings={() => setActiveSpace('settings')}
              onNotify={notify}
            />
          </div>

          <Suspense
            fallback={
              <div className="p-12 text-center text-xs text-slate-500 dark:text-slate-400">
                Chargement…
              </div>
            }
          >
          {(visitedSpaces.has('browse') || visitedSpaces.has('tagged') || visitedSpaces.has('discover') || isCatalogueAlias(activeSpace)) && (
            <div className={isCatalogueAlias(activeSpace) ? '' : 'hidden'}>
              <BrowseSpace
                initialTab={
                  activeSpace === 'tagged'
                    ? 'tagged'
                    : activeSpace === 'discover'
                      ? 'discover'
                      : 'explore'
                }
                onTabChange={(tab) =>
                  setActiveSpace(
                    tab === 'tagged' ? 'tagged' : tab === 'discover' ? 'discover' : 'browse'
                  )
                }
                libraryGroups={seriesGroups}
                onOpenLibrarySeries={(sid) => {
                  setSelectedSeriesId(sid);
                  setActiveSpace('library', null, sid);
                }}
                onImportedChapter={async (capture, openNow, autoTranslate) => {
                  upsertCapture(capture);
                  void refreshCaptures();
                  if (openNow || autoTranslate) {
                    handleOpenChapter(capture, Boolean(autoTranslate));
                  }
                }}
                onNotify={notify}
                onLog={addLog}
              />
            </div>
          )}

          {(visitedSpaces.has('jobs') || activeSpace === 'jobs') && (
            <div className={activeSpace === 'jobs' ? '' : 'hidden'}>
              <JobsSpace
                jobs={bgJobs}
                onRefreshJobs={refreshJobs}
                onNotify={notify}
              />
            </div>
          )}

          {activeSpace === 'studio' && (
            <StudioSpace
              chapter={activeChapter}
              detail={activeDetail}
              loadingDetail={loadingDetail}
              seriesChapters={activeSeriesChapters}
              glossarySeriesList={glossarySeriesList}
              autoTriggerToken={autoTriggerToken}
              initialViewMode={studioInitialView}
              initialFlaggedOnly={studioInitialFlaggedOnly}
              initialPageIdx={studioInitialPageIdx}
              openToken={studioOpenToken}
              readingProgress={readingState.progress}
              onSaveReadingProgress={saveReadingProgress}
              onMarkChapterRead={() => activeChapter && markChapterRead(activeChapter.folder)}
              onUnsavedChangesChange={setStudioHasUnsavedEdits}
              onOpenGlossaryDraft={(draft) => {
                setPendingGlossaryDraft(draft);
                setActiveSpace('glossaries');
              }}
              onUpdateDetail={setActiveDetail}
              onRefreshCaptures={refreshCaptures}
              onSelectChapter={(ch) => handleOpenChapter(ch, false)}
              onBackToLibrary={() => {
                setActiveSpace('library', null, selectedSeriesId);
              }}
              onBackToSeries={handleBackToSeries}
              onNotify={notify}
              onLog={addLog}
            />
          )}

          {(visitedSpaces.has('glossaries') || activeSpace === 'glossaries') && (
            <div className={activeSpace === 'glossaries' ? '' : 'hidden'}>
              <GlossariesSpace
                seriesList={glossarySeriesList}
                captures={captures}
                pendingDraft={pendingGlossaryDraft}
                onClearPendingDraft={() => setPendingGlossaryDraft(null)}
                onRefreshSeriesList={refreshGlossaries}
                onRefreshJobs={refreshJobs}
                onNotify={notify}
                onLog={addLog}
              />
            </div>
          )}

          {(visitedSpaces.has('dataset') || activeSpace === 'dataset') && (
            <div className={activeSpace === 'dataset' ? '' : 'hidden'}>
              <DatasetSpace initialTab={datasetInitialTab} onNotify={notify} onLog={addLog} />
            </div>
          )}

          {(visitedSpaces.has('settings') || activeSpace === 'settings') && (
            <div className={activeSpace === 'settings' ? '' : 'hidden'}>
              <SettingsSpace
                onNotify={notify}
                onLog={addLog}
                onRefreshCaptures={refreshCaptures}
                onHealthChanged={() => void refreshHealth()}
              />
            </div>
          )}
          </Suspense>
          </SpaceErrorBoundary>
        </main>
      </div>

      {/* Live Toast Notifications (bottom-right above activity drawer so they never cover top banners) */}
      <div
        aria-live="polite"
        className="fixed bottom-14 right-4 z-50 flex flex-col gap-2 w-80 max-w-[calc(100vw-2rem)] pointer-events-none"
      >
        {toasts.map((toast) => (
          <div
            key={toast.id}
            className={`pointer-events-auto rounded-xl border px-3.5 py-2.5 shadow-xl backdrop-blur-md text-xs bg-white/95 dark:bg-[#151a27]/95 ${
              toast.variant === 'success'
                ? 'border-emerald-500/40'
                : toast.variant === 'error'
                  ? 'border-rose-500/40'
                  : toast.variant === 'warning'
                    ? 'border-amber-500/40'
                    : 'border-slate-200 dark:border-[#2a3146]'
            }`}
          >
            <div className="font-bold text-slate-900 dark:text-white">{toast.title}</div>
            {toast.description && (
              <div className="text-[11px] text-slate-500 dark:text-slate-400 mt-0.5">
                {toast.description}
              </div>
            )}
          </div>
        ))}
      </div>

      {/* Collapsible Bottom-Right Activity Drawer (Logs + Auto All Queue) */}
      <div className="fixed bottom-3 right-4 z-40">
        {drawerOpen ? (
          <div className="w-80 sm:w-[430px] rounded-xl border border-slate-200 dark:border-[#2a3146] bg-white/95 dark:bg-[#131722]/95 backdrop-blur-md shadow-2xl overflow-hidden">
            <div className="px-3 py-2 border-b border-slate-200 dark:border-[#23293a] flex items-center justify-between gap-2">
              <div className="inline-flex items-center gap-1 p-0.5 rounded-lg bg-slate-100 dark:bg-[#0b0d14]">
                <button
                  type="button"
                  onClick={() => setDrawerTab('logs')}
                  className={`px-2.5 py-1 rounded-md text-[11px] font-semibold transition-colors ${
                    drawerTab === 'logs'
                      ? 'bg-white dark:bg-[#1f263b] text-slate-900 dark:text-white shadow-xs'
                      : 'text-slate-500 hover:text-slate-800 dark:hover:text-slate-200'
                  }`}
                >
                  Logs ({logs.length})
                </button>
                <button
                  type="button"
                  onClick={() => setDrawerTab('jobs')}
                  className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md text-[11px] font-semibold transition-colors ${
                    drawerTab === 'jobs'
                      ? 'bg-indigo-600 text-white shadow-xs'
                      : 'text-slate-500 hover:text-slate-800 dark:hover:text-slate-200'
                  }`}
                >
                  {runningJobsCount > 0 && (
                    <span className="h-1.5 w-1.5 rounded-full bg-emerald-400 animate-pulse" />
                  )}
                  <span>Auto All ({bgJobs.length})</span>
                </button>
              </div>
              <button
                type="button"
                onClick={() => setDrawerOpen(false)}
                aria-label="Collapse activity drawer"
                className="p-1 rounded hover:bg-slate-100 dark:hover:bg-[#1f263b] text-slate-500"
              >
                <ChevronDown className="h-4 w-4" />
              </button>
            </div>
            {drawerTab === 'logs' ? (
              <div className="max-h-60 overflow-y-auto p-3 space-y-1.5 font-mono-tabular text-[11px]">
                {logs.map((entry) => (
                  <div key={entry.id} className="flex items-start gap-2 leading-relaxed">
                    <span className="text-slate-400 shrink-0">{entry.timestamp}</span>
                    <span
                      className={`font-semibold shrink-0 ${
                        entry.level === 'success'
                          ? 'text-emerald-500'
                          : entry.level === 'warn'
                            ? 'text-amber-500'
                            : entry.level === 'error'
                              ? 'text-rose-500'
                              : 'text-indigo-400'
                      }`}
                    >
                      [{entry.source}]
                    </span>
                    <span className="text-slate-700 dark:text-slate-300 break-words">{entry.message}</span>
                  </div>
                ))}
              </div>
            ) : (
              <div className="max-h-72 overflow-y-auto p-3 space-y-2.5 text-xs">
                {bgJobs.length === 0 ? (
                  <div className="py-8 text-center text-[11px] text-slate-500">
                    Aucun traitement Auto All en cours.
                  </div>
                ) : (
                  bgJobs.map((j) => {
                    const jid = String(j.job_id || '');
                    const status = String(j.status || '');
                    const pct = Number(j.pct || 0);
                    const seriesLabel = cleanChapterDisplayName(String(j.series || j.folder || jid));
                    const stageLabel = String(j.stage || status);
                    const msg = String(j.message || '');
                    const qTot = Number(j.queue_total || 0);
                    const qIdx = Number(j.queue_index || 0);
                    return (
                      <div
                        key={jid}
                        className="rounded-lg border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0f131f] p-2.5 space-y-1.5"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="font-bold text-slate-900 dark:text-white truncate">
                            {seriesLabel}
                          </span>
                          <div className="flex items-center gap-1.5 shrink-0">
                            {qTot > 1 && (
                              <span className="px-1.5 py-0.5 rounded bg-indigo-500/15 text-indigo-400 font-mono-tabular text-[10px] font-semibold">
                                Ch {qIdx}/{qTot}
                              </span>
                            )}
                            <span
                              className={`px-1.5 py-0.5 rounded font-mono-tabular text-[10px] font-bold ${
                                status === 'running'
                                  ? 'bg-emerald-500/15 text-emerald-400'
                                  : status === 'done'
                                    ? 'bg-indigo-500/15 text-indigo-300'
                                    : status === 'error'
                                      ? 'bg-rose-500/15 text-rose-400'
                                      : 'bg-amber-500/15 text-amber-400'
                              }`}
                            >
                              {pct}%
                            </span>
                            {status === 'running' && (
                              <button
                                type="button"
                                onClick={() => {
                                  void cancelJob(jid).catch((err) => {
                                    notify(
                                      'Erreur annulation',
                                      err instanceof Error ? err.message : 'Impossible d\u2019annuler ce job.',
                                      'error'
                                    );
                                  });
                                }}
                                className="px-1.5 py-0.5 rounded bg-rose-600/85 hover:bg-rose-500 text-white text-[10px] font-semibold"
                              >
                                Stop
                              </button>
                            )}
                          </div>
                        </div>
                        <div className="text-[11px] text-slate-500 dark:text-slate-400 truncate">
                          <span className="font-semibold text-indigo-400">{stageLabel}</span> — {msg}
                        </div>
                        <div className="h-1.5 w-full rounded-full bg-slate-200 dark:bg-[#1e2436] overflow-hidden">
                          <div
                            className={`h-full transition-all duration-300 ${
                              status === 'error'
                                ? 'bg-rose-500'
                                : status === 'cancelled'
                                  ? 'bg-amber-500'
                                  : status === 'done'
                                    ? 'bg-emerald-500'
                                    : 'bg-indigo-500'
                            }`}
                            style={{ width: `${Math.max(3, pct)}%` }}
                          />
                        </div>
                      </div>
                    );
                  })
                )}
              </div>
            )}
          </div>
        ) : (
          <button
            type="button"
            onClick={() => setDrawerOpen(true)}
            aria-label={`Open activity log (${logs.length} entries)`}
            className="inline-flex items-center gap-1.5 px-2.5 sm:px-3 py-1.5 rounded-lg border border-slate-200 dark:border-[#23293a] bg-white/90 dark:bg-[#131722]/90 backdrop-blur-md shadow-md text-[11px] font-semibold text-slate-700 dark:text-slate-300 hover:text-indigo-600 dark:hover:text-indigo-300 transition-colors"
          >
            {runningJobsCount > 0 && (
              <span className="h-2 w-2 rounded-full bg-emerald-500 animate-pulse" />
            )}
            <Terminal className="h-3.5 w-3.5 text-indigo-500" aria-hidden="true" />
            <span className="hidden sm:inline">
              {runningJobsCount > 0 ? `Auto All (${runningJobsCount}) · Logs` : `Activity (${logs.length})`}
            </span>
            <span className="sm:hidden font-mono-tabular">{logs.length}</span>
            <ChevronUp className="h-3.5 w-3.5" aria-hidden="true" />
          </button>
        )}
      </div>

      <ConfirmDialog
        open={pendingNavAction !== null}
        title="Modifications non enregistrées"
        description="Vous avez des modifications de bulles non enregistrées dans Studio. Quitter sans sauvegarder ?"
        confirmLabel="Quitter sans enregistrer"
        cancelLabel="Rester"
        variant="warning"
        onConfirm={() => {
          const action = pendingNavAction;
          setPendingNavAction(null);
          action?.();
        }}
        onCancel={() => setPendingNavAction(null)}
      />

      {/* Global Ctrl+K Command Palette */}
      {paletteOpen && (
        <Suspense fallback={null}>
          <CommandPalette
            open={paletteOpen}
            onClose={() => setPaletteOpen(false)}
            seriesGroups={seriesGroups}
            activeChapter={activeChapter}
            darkMode={darkMode}
            onNavigateSpace={(space) => setActiveSpace(space)}
            onOpenSeries={(seriesId) => {
              setSelectedSeriesId(seriesId);
              setActiveSpace('library');
            }}
            onOpenChapter={handleOpenChapter}
            onToggleTheme={() => setDarkMode((d) => !d)}
          />
        </Suspense>
      )}
    </div>
    </AutoCollectorContext.Provider>
  );
}
