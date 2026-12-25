import { useEffect, useRef } from 'react';
import type { CaptureSummary } from '../types/scanflow';
import { API_BASE, resolveBackendUrl } from '../services/http';

export interface UseLiveEventsOptions {
  onBridgeAlive?: () => void;
  onCaptureUpsert?: (capture: CaptureSummary) => void;
  onCaptureRemoved?: (folder: string) => void;
  onRefreshCaptures?: () => void | Promise<void>;
  onLibraryChanged?: () => void;
  onReadingChanged?: () => void | Promise<void>;
  onGlossariesChanged?: () => void | Promise<void>;
  onJobsChanged?: () => void | Promise<void>;
}

/**
 * Subscribe to the backend's GET /api/events SSE stream so every chapter import,
 * deletion, edit, reading update, glossary change, and job update appears live
 * without reloading the page.
 */
export function useLiveEvents(options: UseLiveEventsOptions) {
  const optsRef = useRef(options);
  optsRef.current = options;

  useEffect(() => {
    if (typeof window === 'undefined' || typeof EventSource === 'undefined') {
      return;
    }

    const timers: Record<string, ReturnType<typeof setTimeout> | null> = {
      captures: null,
      library: null,
      reading: null,
      glossaries: null,
      jobs: null,
    };

    const schedule = (key: keyof typeof timers, fn: () => void, delayMs = 350) => {
      if (timers[key] !== null) {
        clearTimeout(timers[key]!);
      }
      timers[key] = setTimeout(() => {
        timers[key] = null;
        fn();
      }, delayMs);
    };

    const es = new EventSource(`${API_BASE}/api/events`);

    const markAlive = () => {
      optsRef.current.onBridgeAlive?.();
    };

    es.onopen = markAlive;
    es.addEventListener('connected', markAlive);

    es.addEventListener('captures_changed', (ev: MessageEvent) => {
      markAlive();
      try {
        const payload = JSON.parse(ev.data || '{}') as {
          action?: string;
          folder?: string;
          capture?: CaptureSummary;
        };
        if (payload.action === 'added' && payload.capture && payload.capture.folder) {
          optsRef.current.onCaptureUpsert?.({
            ...payload.capture,
            cover_url: resolveBackendUrl(payload.capture.cover_url),
          });
          schedule('captures', () => {
            void optsRef.current.onRefreshCaptures?.();
          });
          return;
        }
        if (payload.action === 'deleted' && payload.folder) {
          optsRef.current.onCaptureRemoved?.(payload.folder);
          schedule('captures', () => {
            void optsRef.current.onRefreshCaptures?.();
          });
          return;
        }
      } catch {
        // Fallback to full refresh on malformed event data
      }
      schedule('captures', () => {
        void optsRef.current.onRefreshCaptures?.();
      });
    });

    es.addEventListener('library_changed', () => {
      markAlive();
      schedule('library', () => {
        optsRef.current.onLibraryChanged?.();
      });
    });

    es.addEventListener('reading_changed', () => {
      markAlive();
      schedule('reading', () => {
        void optsRef.current.onReadingChanged?.();
      });
    });

    es.addEventListener('glossaries_changed', () => {
      markAlive();
      schedule('glossaries', () => {
        void optsRef.current.onGlossariesChanged?.();
      });
    });

    es.addEventListener('jobs_changed', () => {
      markAlive();
      schedule('jobs', () => {
        void optsRef.current.onJobsChanged?.();
      }, 250);
    });

    return () => {
      es.close();
      for (const k of Object.keys(timers) as Array<keyof typeof timers>) {
        if (timers[k] !== null) {
          clearTimeout(timers[k]!);
          timers[k] = null;
        }
      }
    };
  }, []);
}
