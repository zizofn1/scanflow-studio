import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { cancelPipelineJob, fetchAllJobs } from '../services/api';

export function useJobs(activePollMs = 2000, idlePollMs = 12000) {
  const [jobs, setJobs] = useState<Array<Record<string, unknown>>>([]);
  const mountedRef = useRef(true);
  const inFlightRef = useRef(false);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      abortRef.current?.abort();
      abortRef.current = null;
    };
  }, []);

  const fetchJobsImpl = useCallback(async (isPoll: boolean) => {
    if (isPoll && inFlightRef.current) return;
    if (!isPoll) {
      abortRef.current?.abort();
    }
    const controller = new AbortController();
    abortRef.current = controller;
    inFlightRef.current = true;
    try {
      const next = await fetchAllJobs(controller.signal);
      if (!mountedRef.current || controller.signal.aborted) return;
      setJobs((prev) => (prev.length === 0 && next.length === 0 ? prev : next));
    } finally {
      if (abortRef.current === controller) {
        abortRef.current = null;
        inFlightRef.current = false;
      }
    }
  }, []);

  const refreshJobs = useCallback(async () => {
    await fetchJobsImpl(false);
  }, [fetchJobsImpl]);

  const cancelJob = useCallback(
    async (jobId: string) => {
      await cancelPipelineJob(jobId);
      await refreshJobs();
    },
    [refreshJobs]
  );

  const hasActiveJobs = useMemo(
    () => jobs.some((j) => j.status === 'running' || j.status === 'queued'),
    [jobs]
  );

  useEffect(() => {
    void fetchJobsImpl(false);
  }, [fetchJobsImpl]);

  useEffect(() => {
    const intervalMs = hasActiveJobs ? activePollMs : idlePollMs;
    let id: ReturnType<typeof setInterval> | null = null;

    const start = () => {
      if (id !== null || document.hidden) return;
      id = setInterval(() => {
        if (!document.hidden) {
          void fetchJobsImpl(true);
        }
      }, intervalMs);
    };

    const stop = () => {
      if (id !== null) {
        clearInterval(id);
        id = null;
      }
    };

    const onVisibilityChange = () => {
      if (document.hidden) {
        stop();
      } else {
        void fetchJobsImpl(true);
        start();
      }
    };

    start();
    document.addEventListener('visibilitychange', onVisibilityChange);
    return () => {
      stop();
      document.removeEventListener('visibilitychange', onVisibilityChange);
    };
  }, [hasActiveJobs, activePollMs, idlePollMs, fetchJobsImpl]);

  const runningJobsCount = useMemo(
    () => jobs.filter((j) => j.status === 'running').length,
    [jobs]
  );

  return { jobs, runningJobsCount, refreshJobs, cancelJob };
}
