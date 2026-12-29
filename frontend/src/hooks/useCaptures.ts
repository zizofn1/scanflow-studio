import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type {
  ActivityLogEntry,
  CaptureDetail,
  CaptureSummary,
  ToastItem,
} from '../types/scanflow';
import {
  collectChapterToDataset,
  confirmChapterRead,
  deleteCapture,
  fetchCaptureDetail,
  fetchCaptures,
  fetchGlossarySeries,
  runBatchOcr,
} from '../services/api';
import { resolveBackendUrl } from '../services/http';
import { groupCapturesBySeries } from '../utils/grouping';

export interface UseCapturesOptions {
  addLog: (source: string, message: string, level?: ActivityLogEntry['level']) => void;
  notify: (title: string, description: string, variant?: ToastItem['variant']) => void;
  onBridgeAlive?: () => void;
}

const CAPTURES_CACHE_KEY = 'scanflow_captures_cache_v1';

function readCachedCaptures(): CaptureSummary[] {
  if (typeof localStorage === 'undefined') return [];
  try {
    const raw = localStorage.getItem(CAPTURES_CACHE_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed
      .filter((c): c is CaptureSummary => Boolean(c && typeof c === 'object' && typeof c.folder === 'string'))
      .map((c) => ({ ...c, cover_url: resolveBackendUrl(c.cover_url) }));
  } catch {
    return [];
  }
}

function writeCachedCaptures(list: CaptureSummary[]): void {
  if (typeof localStorage === 'undefined') return;
  try {
    localStorage.setItem(CAPTURES_CACHE_KEY, JSON.stringify(list.slice(0, 500)));
  } catch {
    // ignore quota errors
  }
}

export function useCaptures({ addLog, notify, onBridgeAlive }: UseCapturesOptions) {
  const onBridgeAliveRef = useRef(onBridgeAlive);
  onBridgeAliveRef.current = onBridgeAlive;

  const initialCachedRef = useRef<CaptureSummary[] | null>(null);
  if (initialCachedRef.current === null) {
    initialCachedRef.current = readCachedCaptures();
  }
  const [captures, setCaptures] = useState<CaptureSummary[]>(initialCachedRef.current);
  const capturesRef = useRef<CaptureSummary[]>(captures);
  capturesRef.current = captures;
  const [capturesError, setCapturesError] = useState<string | null>(null);
  const [loadingCaptures, setLoadingCaptures] = useState(initialCachedRef.current.length === 0);
  const [glossarySeriesList, setGlossarySeriesList] = useState<string[]>([]);

  const [activeChapter, setActiveChapter] = useState<CaptureSummary | null>(null);
  const [activeDetail, setActiveDetail] = useState<CaptureDetail | null>(null);
  const [loadingDetail, setLoadingDetail] = useState(false);

  const mountedRef = useRef(true);
  const inFlightRef = useRef(false);
  const pendingRefreshRef = useRef(false);
  const loadSeqRef = useRef(0);
  const loadAbortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      loadAbortRef.current?.abort();
    };
  }, []);

  // Unified source of truth for "Lu" badges: derived strictly from backend read_confirmed_at
  const readChapters = useMemo(() => {
    const next = new Set<string>();
    for (const c of captures) {
      if (c.read_confirmed_at) {
        next.add(c.folder);
      }
    }
    return next;
  }, [captures]);

  const refreshCaptures = useCallback(async () => {
    if (inFlightRef.current) {
      pendingRefreshRef.current = true;
      return;
    }
    inFlightRef.current = true;
    try {
      let list: CaptureSummary[];
      try {
        list = await fetchCaptures();
      } catch {
        // Retry once after a short backoff before surfacing a failure
        await new Promise((resolve) => setTimeout(resolve, 1500));
        if (!mountedRef.current) return;
        list = await fetchCaptures();
      }
      if (!mountedRef.current) return;
      setCaptures(list);
      writeCachedCaptures(list);
      setCapturesError(null);
      setActiveChapter((prev) => (prev ? list.find((c) => c.folder === prev.folder) || prev : null));
      onBridgeAliveRef.current?.();
    } catch (err) {
      if (!mountedRef.current) return;
      const msg = err instanceof Error ? err.message : 'Impossible de contacter le backend local (127.0.0.1:8000).';
      if (capturesRef.current.length === 0) {
        setCapturesError(msg);
        addLog('Library', msg, 'error');
      } else {
        // Keep displaying valid cached/loaded captures during transient timeouts
        addLog('Library', `Actualisation différée (${msg})`, 'warn');
      }
    } finally {
      inFlightRef.current = false;
      if (pendingRefreshRef.current && mountedRef.current) {
        pendingRefreshRef.current = false;
        void refreshCaptures();
      }
    }
  }, [addLog]);

  const markChapterRead = useCallback(
    async (folder: string, markPreviousOnly = false) => {
      if (!folder) return;
      const nowSec = Date.now() / 1000;
      if (!markPreviousOnly) {
        setCaptures((prev) =>
          prev.map((c) => (c.folder === folder && !c.read_confirmed_at ? { ...c, read_confirmed_at: nowSec } : c))
        );
        setActiveChapter((prev) =>
          prev && prev.folder === folder && !prev.read_confirmed_at
            ? { ...prev, read_confirmed_at: nowSec }
            : prev
        );
      }
      const res = await confirmChapterRead(folder, markPreviousOnly, true);
      if (!mountedRef.current) return;
      if (!res.ok) {
        notify('Erreur synchronisation "Lu"', res.error || 'Impossible de marquer ce chapitre comme lu.', 'error');
        void refreshCaptures();
        return;
      }
      if (res.confirmed && res.confirmed.length > 0) {
        const confirmedSet = new Set(res.confirmed);
        setCaptures((prev) =>
          prev.map((c) =>
            confirmedSet.has(c.folder) && !c.read_confirmed_at ? { ...c, read_confirmed_at: nowSec } : c
          )
        );
        setActiveChapter((prev) =>
          prev && confirmedSet.has(prev.folder) && !prev.read_confirmed_at
            ? { ...prev, read_confirmed_at: nowSec }
            : prev
        );
      }
    },
    [notify, refreshCaptures]
  );

  const unmarkChapterRead = useCallback(
    async (folder: string) => {
      if (!folder) return;
      setCaptures((prev) =>
        prev.map((c) => (c.folder === folder ? { ...c, read_confirmed_at: null } : c))
      );
      setActiveChapter((prev) =>
        prev && prev.folder === folder ? { ...prev, read_confirmed_at: null } : prev
      );
      const res = await confirmChapterRead(folder, false, false);
      if (!mountedRef.current) return;
      if (!res.ok) {
        notify('Erreur mise à jour "Lu"', res.error || 'Impossible de retirer le statut Lu.', 'error');
        void refreshCaptures();
      }
    },
    [notify, refreshCaptures]
  );

  const refreshGlossaries = useCallback(async () => {
    try {
      const list = await fetchGlossarySeries();
      setGlossarySeriesList(list);
    } catch (err) {
      addLog('Glossaries', err instanceof Error ? err.message : 'Erreur chargement glossaires.', 'warn');
    }
  }, [addLog]);

  const reloadAll = useCallback(async () => {
    setLoadingCaptures(true);
    try {
      await Promise.all([refreshCaptures(), refreshGlossaries()]);
    } finally {
      setLoadingCaptures(false);
    }
  }, [refreshCaptures, refreshGlossaries]);

  useEffect(() => {
    let active = true;
    const bootstrap = async () => {
      setLoadingCaptures(true);
      try {
        await Promise.all([refreshCaptures(), refreshGlossaries()]);
      } finally {
        if (active) setLoadingCaptures(false);
      }
    };
    void bootstrap();
    return () => {
      active = false;
    };
  }, [refreshCaptures, refreshGlossaries]);

  const loadChapter = useCallback(
    async (chapter: CaptureSummary): Promise<boolean> => {
      loadAbortRef.current?.abort();
      const controller = new AbortController();
      loadAbortRef.current = controller;
      const seq = ++loadSeqRef.current;

      setActiveChapter(chapter);
      setLoadingDetail(true);
      try {
        const detail = await fetchCaptureDetail(chapter.folder, controller.signal);
        if (!mountedRef.current || seq !== loadSeqRef.current || controller.signal.aborted) {
          return false;
        }
        setActiveDetail(detail);
        addLog('Studio', `Chapitre ouvert: ${chapter.title} (${detail.images.length} pages).`, 'info');
        return true;
      } catch (err) {
        if (
          controller.signal.aborted ||
          (err instanceof Error && err.name === 'AbortError') ||
          !mountedRef.current ||
          seq !== loadSeqRef.current
        ) {
          return false;
        }
        notify('Failed to open chapter', err instanceof Error ? err.message : 'Unable to load pages.', 'error');
        return false;
      } finally {
        if (mountedRef.current && seq === loadSeqRef.current) {
          setLoadingDetail(false);
        }
      }
    },
    [addLog, notify]
  );

  const upsertCapture = useCallback((capture: CaptureSummary) => {
    if (!capture || !capture.folder) return;
    const normalized: CaptureSummary = {
      ...capture,
      cover_url: resolveBackendUrl(capture.cover_url),
    };
    setCaptures((prev) => {
      const idx = prev.findIndex((c) => c.folder === normalized.folder);
      const next =
        idx >= 0
          ? prev.map((c, i) => (i === idx ? { ...c, ...normalized } : c))
          : [normalized, ...prev];
      writeCachedCaptures(next);
      return next;
    });
    setCapturesError(null);
    setActiveChapter((prev) =>
      prev && prev.folder === normalized.folder ? { ...prev, ...normalized } : prev
    );
  }, []);

  const removeCaptureLocal = useCallback((folder: string) => {
    if (!folder) return;
    setCaptures((prev) => {
      const next = prev.filter((c) => c.folder !== folder);
      writeCachedCaptures(next);
      return next;
    });
    setActiveChapter((prev) => {
      if (prev?.folder === folder) {
        setActiveDetail(null);
        return null;
      }
      return prev;
    });
  }, []);

  const deleteChapter = useCallback(
    async (folder: string) => {
      try {
        await deleteCapture(folder);
        removeCaptureLocal(folder);
        void refreshCaptures();
        addLog('Library', `Chapitre supprimé: ${folder}`, 'warn');
        notify('Chapter removed', 'Deleted capture folder from workspace.', 'info');
      } catch (err) {
        const msg = err instanceof Error ? err.message : 'Impossible de supprimer ce chapitre.';
        addLog('Library', msg, 'error');
        notify('Delete failed', msg, 'error');
      }
    },
    [addLog, notify, refreshCaptures, removeCaptureLocal]
  );

  const addChapterToDataset = useCallback(
    async (folder: string) => {
      try {
        await collectChapterToDataset(folder);
        await refreshCaptures();
        addLog('Dataset', `Bulles OCR collectées pour ${folder}.`, 'success');
        notify('Added to OCR Dataset', 'Bubble crops collected for training.', 'success');
      } catch (err) {
        const msg = err instanceof Error ? err.message : 'Impossible d\u2019ajouter ce chapitre au dataset.';
        addLog('Dataset', msg, 'error');
        notify('Dataset error', msg, 'error');
      }
    },
    [addLog, notify, refreshCaptures]
  );

  const batchOcrChapters = useCallback(
    async (folders: string[]) => {
      const res = await runBatchOcr(folders);
      await refreshCaptures();
      addLog('Batch OCR', `Batch OCR lancé sur ${res.count} chapitre(s) en arrière-plan.`, 'info');
      notify('Batch OCR Started', `Started Smart Stitch + OCR for ${res.count} chapter(s) in background.`, 'info');
    },
    [addLog, notify, refreshCaptures]
  );

  const seriesGroups = useMemo(() => groupCapturesBySeries(captures), [captures]);

  const activeSeriesChapters = useMemo(() => {
    if (!activeChapter) return [];
    const group = seriesGroups.find(
      (g) => g.name.toLowerCase() === (activeChapter.series || '').toLowerCase()
    );
    return group ? group.chapters : [];
  }, [activeChapter, seriesGroups]);

  return {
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
  };
}
