import { useCallback, useEffect, useRef, useState } from 'react';
import type { ReadingProgressEntry, ReadingState, RecentReadItem } from '../types/scanflow';
import {
  fetchReadingState,
  importLegacyReadingState,
  removeRecentRead,
  saveReadingProgress,
  type ImportLegacyReadingStatePayload,
  type SaveReadingProgressPayload,
} from '../services/readingState';

const PROGRESS_CACHE_KEY = 'scanflow_lecture_progress';
const RECENT_CACHE_KEY = 'scanflow_recent_reads';
const READ_CHAPTERS_LEGACY_KEY = 'scanflow_read_chapters';
const MIGRATED_V2_FLAG = 'scanflow_reading_migrated_v2';

function readCachedProgress(): Record<string, ReadingProgressEntry> {
  try {
    const raw = JSON.parse(localStorage.getItem(PROGRESS_CACHE_KEY) || '{}');
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return {};
    const out: Record<string, ReadingProgressEntry> = {};
    for (const [folder, val] of Object.entries(raw)) {
      if (val && typeof val === 'object' && !Array.isArray(val)) {
        const entry = val as Record<string, unknown>;
        if (typeof entry.pct === 'number' && typeof entry.updated_at === 'string') {
          out[folder] = {
            pct: Math.min(100, Math.max(0, entry.pct)),
            updated_at: entry.updated_at,
          };
        }
      }
    }
    return out;
  } catch {
    return {};
  }
}

function readCachedRecentReads(): RecentReadItem[] {
  try {
    const raw = JSON.parse(localStorage.getItem(RECENT_CACHE_KEY) || '[]');
    if (!Array.isArray(raw)) return [];
    return raw
      .filter((item): item is Record<string, unknown> => Boolean(item && typeof item === 'object'))
      .filter((item) => typeof item.folder === 'string' && typeof item.updated_at === 'string')
      .map((item) => ({
        folder: String(item.folder),
        series: String(item.series || ''),
        title: String(item.title || ''),
        pct: Math.min(100, Math.max(0, Number(item.pct || 0))),
        updated_at: String(item.updated_at),
      }));
  } catch {
    return [];
  }
}

function readLegacyLocalState(): ImportLegacyReadingStatePayload | null {
  try {
    const progress: Record<string, ReadingProgressEntry> = {};
    const recent_reads: RecentReadItem[] = [];
    const read_chapters: string[] = [];
    const nowIso = new Date().toISOString();

    const rawProgress = JSON.parse(localStorage.getItem(PROGRESS_CACHE_KEY) || '{}');
    if (rawProgress && typeof rawProgress === 'object' && !Array.isArray(rawProgress)) {
      for (const [folder, val] of Object.entries(rawProgress)) {
        if (val && typeof val === 'object' && !Array.isArray(val)) {
          const entry = val as Record<string, unknown>;
          const pct = Number(entry.pct ?? 0);
          if (Number.isFinite(pct) && pct >= 0 && pct <= 100) {
            const ts =
              typeof entry.updated_at === 'string'
                ? entry.updated_at
                : typeof entry.updatedAt === 'number'
                  ? new Date(entry.updatedAt).toISOString()
                  : nowIso;
            progress[folder] = { pct, updated_at: ts };
          }
        } else if (typeof val === 'number' && Number.isFinite(val) && val > 0 && val <= 100) {
          // Ignore legacy 0-pixel or >100px scrollTop values
          progress[folder] = { pct: val, updated_at: nowIso };
        }
      }
    }

    const rawRecent = JSON.parse(localStorage.getItem(RECENT_CACHE_KEY) || '[]');
    if (Array.isArray(rawRecent)) {
      for (const item of rawRecent) {
        if (!item || typeof item !== 'object') continue;
        const rec = item as Record<string, unknown>;
        if (typeof rec.folder !== 'string' || !rec.folder.trim()) continue;
        const ts =
          typeof rec.updated_at === 'string'
            ? rec.updated_at
            : typeof rec.updatedAt === 'number' && rec.updatedAt > 0
              ? new Date(rec.updatedAt).toISOString()
              : nowIso;
        recent_reads.push({
          folder: rec.folder,
          series: String(rec.series || ''),
          title: String(rec.title || ''),
          pct: Math.min(100, Math.max(0, Number(rec.pct || 0))),
          updated_at: ts,
        });
      }
    }

    const rawReadChapters = JSON.parse(localStorage.getItem(READ_CHAPTERS_LEGACY_KEY) || '[]');
    if (Array.isArray(rawReadChapters)) {
      for (const item of rawReadChapters) {
        if (typeof item === 'string' && item.trim()) {
          read_chapters.push(item.trim());
        }
      }
    }

    if (
      Object.keys(progress).length === 0 &&
      recent_reads.length === 0 &&
      read_chapters.length === 0
    ) {
      return null;
    }
    return { progress, recent_reads, read_chapters };
  } catch {
    return null;
  }
}

function writeCache(state: ReadingState): void {
  try {
    localStorage.setItem(PROGRESS_CACHE_KEY, JSON.stringify(state.progress));
    localStorage.setItem(RECENT_CACHE_KEY, JSON.stringify(state.recent_reads));
  } catch {
    // ignore quota errors
  }
}

function isMigratedV2(): boolean {
  try {
    return localStorage.getItem(MIGRATED_V2_FLAG) === '1';
  } catch {
    return false;
  }
}

function markMigratedV2(): void {
  try {
    localStorage.setItem(MIGRATED_V2_FLAG, '1');
  } catch {
    // ignore
  }
}

export interface UseReadingStateOptions {
  onBackfilledRead?: () => void | Promise<void>;
}

export function useReadingState(options: UseReadingStateOptions = {}) {
  const [readingState, setReadingState] = useState<ReadingState>(() => ({
    progress: readCachedProgress(),
    recent_reads: readCachedRecentReads(),
  }));

  const mountedRef = useRef(true);
  const inFlightRef = useRef(false);
  const pendingRefreshRef = useRef(false);
  const migratingRef = useRef(false);
  const onBackfilledReadRef = useRef(options.onBackfilledRead);

  useEffect(() => {
    onBackfilledReadRef.current = options.onBackfilledRead;
  }, [options.onBackfilledRead]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const applyServerState = useCallback((next: ReadingState) => {
    setReadingState(next);
    writeCache(next);
  }, []);

  const refreshReadingState = useCallback(async () => {
    if (inFlightRef.current) {
      pendingRefreshRef.current = true;
      return;
    }
    inFlightRef.current = true;
    try {
      // One-time per-browser v2 migration (merges per-folder into server even if non-empty)
      if (!isMigratedV2() && !migratingRef.current) {
        const legacy = readLegacyLocalState();
        if (legacy) {
          migratingRef.current = true;
          try {
            const imported = await importLegacyReadingState(legacy);
            if (!mountedRef.current) return;
            markMigratedV2();
            applyServerState({
              progress: imported.progress,
              recent_reads: imported.recent_reads,
            });
            if (imported.backfilled_read && imported.backfilled_read.length > 0) {
              void onBackfilledReadRef.current?.();
            }
            return;
          } catch {
            // Do NOT set migrated flag if HTTP request failed; retry on next refresh
          } finally {
            migratingRef.current = false;
          }
        } else {
          markMigratedV2();
        }
      }

      const server = await fetchReadingState();
      if (!mountedRef.current) return;
      applyServerState(server);
    } catch {
      // Offline: keep optimistic local cache without overwriting server
    } finally {
      inFlightRef.current = false;
      if (pendingRefreshRef.current && mountedRef.current) {
        pendingRefreshRef.current = false;
        void refreshReadingState();
      }
    }
  }, [applyServerState]);

  useEffect(() => {
    void refreshReadingState();
  }, [refreshReadingState]);

  const saveProgress = useCallback(
    async (folder: string, payload: SaveReadingProgressPayload) => {
      if (!folder) return;
      const updated_at = payload.updated_at || new Date().toISOString();
      const clampedPct = Math.round(Math.min(100, Math.max(0, payload.pct)) * 100) / 100;

      // Optimistic local state update
      setReadingState((prev) => {
        const prevRecent = prev.recent_reads.find((r) => r.folder === folder);
        const nextProgress = {
          ...prev.progress,
          [folder]: { pct: clampedPct, updated_at },
        };
        const nextRecent: RecentReadItem[] = [
          {
            folder,
            series: payload.series ?? prevRecent?.series ?? '',
            title: payload.title ?? prevRecent?.title ?? '',
            pct: clampedPct,
            updated_at,
          },
          ...prev.recent_reads.filter((r) => r.folder !== folder),
        ].slice(0, 30);
        const optimistic = { progress: nextProgress, recent_reads: nextRecent };
        writeCache(optimistic);
        return optimistic;
      });

      try {
        const res = await saveReadingProgress(folder, { ...payload, pct: clampedPct, updated_at });
        if (!mountedRef.current) return;
        applyServerState({ progress: res.progress, recent_reads: res.recent_reads });
      } catch {
        // Keep optimistic state if temporarily offline
      }
    },
    [applyServerState]
  );

  const dismissRecentSeries = useCallback(
    async (folders: string[]) => {
      if (folders.length === 0) return;
      const folderSet = new Set(folders);
      setReadingState((prev) => {
        const next: ReadingState = {
          progress: prev.progress,
          recent_reads: prev.recent_reads.filter((r) => !folderSet.has(r.folder)),
        };
        writeCache(next);
        return next;
      });

      try {
        let latest: ReadingState | null = null;
        for (const folder of folders) {
          const res = await removeRecentRead(folder);
          latest = { progress: res.progress, recent_reads: res.recent_reads };
        }
        if (latest && mountedRef.current) {
          applyServerState(latest);
        }
      } catch {
        // Keep optimistic removal
      }
    },
    [applyServerState]
  );

  return {
    readingState,
    refreshReadingState,
    saveProgress,
    dismissRecentSeries,
  };
}
