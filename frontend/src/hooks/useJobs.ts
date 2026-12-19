import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { cancelPipelineJob, fetchAllJobs } from '../services/api';

export function useJobs(pollIntervalMs = 2000) {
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
      setJobs(next);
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

  useEffect(() => {
    void fetchJobsImpl(false);
    const id = setInterval(() => {
      void fetchJobsImpl(true);
    }, pollIntervalMs);
    return () => {
      clearInterval(id);
    };
  }, [pollIntervalMs, fetchJobsImpl]);

  const runningJobsCount = useMemo(
    () => jobs.filter((j) => j.status === 'running').length,
    [jobs]
  );

  return { jobs, runningJobsCount, refreshJobs, cancelJob };
}
