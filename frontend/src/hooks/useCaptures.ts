import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type {
  ActivityLogEntry,
  CaptureDetail,
  CaptureSummary,
  ToastItem,
} from '../types/scanflow';
import {
  collectChapterToDataset,
  deleteCapture,
  fetchCaptureDetail,
  fetchCaptures,
  fetchGlossarySeries,
  runBatchOcr,
} from '../services/api';
import { groupCapturesBySeries } from '../utils/grouping';

export interface UseCapturesOptions {
  addLog: (source: string, message: string, level?: ActivityLogEntry['level']) => void;
  notify: (title: string, description: string, variant?: ToastItem['variant']) => void;
}

export function useCaptures({ addLog, notify }: UseCapturesOptions) {
  const [captures, setCaptures] = useState<CaptureSummary[]>([]);
  const [capturesError, setCapturesError] = useState<string | null>(null);
  const [loadingCaptures, setLoadingCaptures] = useState(true);
  const [glossarySeriesList, setGlossarySeriesList] = useState<string[]>([]);

  const [readChapters, setReadChapters] = useState<Set<string>>(() => {
    try {
      const arr = JSON.parse(localStorage.getItem('scanflow_read_chapters') || '[]');
      return new Set(Array.isArray(arr) ? arr : []);
    } catch {
      return new Set();
    }
  });

  const [activeChapter, setActiveChapter] = useState<CaptureSummary | null>(null);
  const [activeDetail, setActiveDetail] = useState<CaptureDetail | null>(null);
  const [loadingDetail, setLoadingDetail] = useState(false);

  const mountedRef = useRef(true);
  const capturesAbortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      capturesAbortRef.current?.abort();
      capturesAbortRef.current = null;
    };
  }, []);

  const markChapterRead = useCallback((folder: string) => {
    if (!folder) return;
    setReadChapters((prev) => {
      if (prev.has(folder)) return prev;
      const next = new Set(prev);
      next.add(folder);
      try {
        localStorage.setItem('scanflow_read_chapters', JSON.stringify(Array.from(next)));
      } catch {
        // ignore
      }
      return next;
    });
  }, []);

  const unmarkChapterRead = useCallback((folder: string) => {
    if (!folder) return;
    setReadChapters((prev) => {
      if (!prev.has(folder)) return prev;
      const next = new Set(prev);
      next.delete(folder);
      try {
        localStorage.setItem('scanflow_read_chapters', JSON.stringify(Array.from(next)));
      } catch {
        // ignore
      }
      return next;
    });
  }, []);

  const refreshCaptures = useCallback(async () => {
    capturesAbortRef.current?.abort();
    const controller = new AbortController();
    capturesAbortRef.current = controller;
    try {
      const list = await fetchCaptures(controller.signal);
      if (!mountedRef.current || controller.signal.aborted) return;
      setCaptures(list);
      setCapturesError(null);
      setActiveChapter((prev) => (prev ? list.find((c) => c.folder === prev.folder) || prev : null));
      // Sync backend-confirmed read status across devices
      setReadChapters((prev) => {
        let changed = false;
        const next = new Set(prev);
        for (const c of list) {
          if (c.read_confirmed_at && !next.has(c.folder)) {
            next.add(c.folder);
            changed = true;
          }
        }
        if (!changed) return prev;
        try {
          localStorage.setItem('scanflow_read_chapters', JSON.stringify(Array.from(next)));
        } catch {
          // ignore
        }
        return next;
      });
    } catch (err) {
      if (!mountedRef.current || controller.signal.aborted) return;
      const msg = err instanceof Error ? err.message : 'Impossible de contacter le backend local (127.0.0.1:8000).';
      setCapturesError(msg);
      addLog('Library', msg, 'error');
    } finally {
      if (capturesAbortRef.current === controller) {
        capturesAbortRef.current = null;
      }
    }
  }, [addLog]);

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
      setActiveChapter(chapter);
      setLoadingDetail(true);
      try {
        const detail = await fetchCaptureDetail(chapter.folder);
        setActiveDetail(detail);
        addLog('Studio', `Chapitre ouvert: ${chapter.title} (${detail.images.length} pages).`, 'info');
        return true;
      } catch (err) {
        notify('Failed to open chapter', err instanceof Error ? err.message : 'Unable to load pages.', 'error');
        return false;
      } finally {
        setLoadingDetail(false);
      }
    },
    [addLog, notify]
  );

  const deleteChapter = useCallback(
    async (folder: string) => {
      await deleteCapture(folder);
      await refreshCaptures();
      if (activeChapter?.folder === folder) {
        setActiveChapter(null);
        setActiveDetail(null);
      }
      addLog('Library', `Chapitre supprimé: ${folder}`, 'warn');
      notify('Chapter removed', 'Deleted capture folder from workspace.', 'info');
    },
    [activeChapter?.folder, addLog, notify, refreshCaptures]
  );

  const addChapterToDataset = useCallback(
    async (folder: string) => {
      await collectChapterToDataset(folder);
      await refreshCaptures();
      addLog('Dataset', `Bulles OCR collectées pour ${folder}.`, 'success');
      notify('Added to OCR Dataset', 'Bubble crops collected for training.', 'success');
    },
    [addLog, notify, refreshCaptures]
  );

  const batchOcrChapters = useCallback(
    async (folders: string[]) => {
      const res = await runBatchOcr(folders);
      await refreshCaptures();
      addLog('Batch OCR', `Batch OCR terminé sur ${res.count} chapitres.`, 'success');
      notify('Batch OCR Complete', `Processed ${res.count} chapter(s) with Smart Stitch + OCR.`, 'success');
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
    deleteChapter,
    addChapterToDataset,
    batchOcrChapters,
  };
}
