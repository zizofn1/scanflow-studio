import { useCallback, useEffect, useRef, useState } from 'react';
import type { HealthStatus } from '../types/scanflow';
import { checkHealth } from '../services/api';

export interface UseHealthOptions {
  pollIntervalMs?: number;
  onInitialCheck?: (status: HealthStatus) => void;
}

export function useHealth(options: UseHealthOptions = {}) {
  const { pollIntervalMs = 15000, onInitialCheck } = options;
  const [health, setHealth] = useState<HealthStatus>({
    online: false,
    bridgeOnline: false,
    llamaOnline: false,
    capturesCount: 0,
    lastChecked: 0,
  });

  const onInitialCheckRef = useRef(onInitialCheck);
  onInitialCheckRef.current = onInitialCheck;

  const mountedRef = useRef(true);
  const inFlightRef = useRef(false);
  const abortRef = useRef<AbortController | null>(null);
  const wasOnlineRef = useRef(false);
  const consecutiveFailuresRef = useRef(0);
  const retryTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const bridgeOnlineRef = useRef(false);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      abortRef.current?.abort();
      abortRef.current = null;
      if (retryTimerRef.current !== null) {
        clearTimeout(retryTimerRef.current);
        retryTimerRef.current = null;
      }
    };
  }, []);

  const fetchHealthImpl = useCallback(async (isPoll: boolean) => {
    if (isPoll && inFlightRef.current) return null;
    if (retryTimerRef.current !== null) {
      clearTimeout(retryTimerRef.current);
      retryTimerRef.current = null;
    }
    if (!isPoll) {
      abortRef.current?.abort();
    }
    const controller = new AbortController();
    abortRef.current = controller;
    inFlightRef.current = true;
    try {
      const h = await checkHealth(controller.signal);
      if (!mountedRef.current || controller.signal.aborted) return null;
      if (h.bridgeOnline) {
        wasOnlineRef.current = true;
        bridgeOnlineRef.current = true;
        consecutiveFailuresRef.current = 0;
        setHealth(h);
        return h;
      }
      consecutiveFailuresRef.current += 1;
      if (isPoll && wasOnlineRef.current) {
        if (consecutiveFailuresRef.current < 3) {
          retryTimerRef.current = setTimeout(() => {
            retryTimerRef.current = null;
            if (mountedRef.current && !document.hidden) {
              void fetchHealthImpl(true);
            }
          }, 3000);
          return null;
        }
      } else if (!isPoll && !wasOnlineRef.current && consecutiveFailuresRef.current <= 2) {
        // Retry quickly on initial boot before showing "Backend hors ligne"
        retryTimerRef.current = setTimeout(() => {
          retryTimerRef.current = null;
          if (mountedRef.current && !document.hidden) {
            void fetchHealthImpl(false);
          }
        }, 1500);
        return null;
      }
      wasOnlineRef.current = false;
      bridgeOnlineRef.current = false;
      setHealth(h);
      return h;
    } finally {
      if (abortRef.current === controller) {
        abortRef.current = null;
        inFlightRef.current = false;
      }
    }
  }, []);

  const markBridgeOnline = useCallback(() => {
    wasOnlineRef.current = true;
    bridgeOnlineRef.current = true;
    consecutiveFailuresRef.current = 0;
    if (retryTimerRef.current !== null) {
      clearTimeout(retryTimerRef.current);
      retryTimerRef.current = null;
    }
    setHealth((prev) =>
      prev.bridgeOnline
        ? prev
        : {
            ...prev,
            online: true,
            bridgeOnline: true,
            lastChecked: Date.now(),
          }
    );
  }, []);

  const refreshHealth = useCallback(async () => {
    const h = await fetchHealthImpl(false);
    return h ?? {
      online: false,
      bridgeOnline: false,
      llamaOnline: false,
      capturesCount: 0,
      lastChecked: Date.now(),
    };
  }, [fetchHealthImpl]);

  useEffect(() => {
    const initial = async () => {
      const h = await fetchHealthImpl(false);
      if (h && mountedRef.current) {
        onInitialCheckRef.current?.(h);
      }
    };

    void initial();

    let interval: ReturnType<typeof setInterval> | null = null;

    const getIntervalMs = () => (bridgeOnlineRef.current ? pollIntervalMs : Math.min(pollIntervalMs, 4000));

    const start = () => {
      if (interval !== null || document.hidden) return;
      interval = setInterval(() => {
        if (!document.hidden) {
          void fetchHealthImpl(true);
        }
      }, getIntervalMs());
    };

    const stop = () => {
      if (interval !== null) {
        clearInterval(interval);
        interval = null;
      }
    };

    const onVisibilityChange = () => {
      if (document.hidden) {
        stop();
      } else {
        void fetchHealthImpl(true);
        start();
      }
    };

    start();
    document.addEventListener('visibilitychange', onVisibilityChange);

    return () => {
      stop();
      document.removeEventListener('visibilitychange', onVisibilityChange);
    };
  }, [pollIntervalMs, fetchHealthImpl]);

  return { health, refreshHealth, markBridgeOnline };
}
