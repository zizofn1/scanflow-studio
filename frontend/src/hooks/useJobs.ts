import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { cancelPipelineJob, fetchAllJobs } from '../services/api';

export function useJobs(pollIntervalMs = 2000) {
  const [jobs, setJobs] = useState<Array<Record<string, unknown>>>([]);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const refreshJobs = useCallback(async () => {
    const next = await fetchAllJobs();
    if (mountedRef.current) setJobs(next);
  }, []);

  const cancelJob = useCallback(
    async (jobId: string) => {
      await cancelPipelineJob(jobId);
      await refreshJobs();
    },
    [refreshJobs]
  );

  useEffect(() => {
    void refreshJobs();
    const id = setInterval(() => {
      void refreshJobs();
    }, pollIntervalMs);
    return () => {
      clearInterval(id);
    };
  }, [pollIntervalMs, refreshJobs]);

  const runningJobsCount = useMemo(
    () => jobs.filter((j) => j.status === 'running').length,
    [jobs]
  );

  return { jobs, runningJobsCount, refreshJobs, cancelJob };
}
