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
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const refreshHealth = useCallback(async () => {
    const h = await checkHealth();
    if (mountedRef.current) setHealth(h);
    return h;
  }, []);

  useEffect(() => {
    let active = true;

    const initial = async () => {
      const h = await checkHealth();
      if (!active) return;
      setHealth(h);
      onInitialCheckRef.current?.(h);
    };

    void initial();

    const interval = setInterval(async () => {
      const h = await checkHealth();
      if (active) setHealth(h);
    }, pollIntervalMs);

    return () => {
      active = false;
      clearInterval(interval);
    };
  }, [pollIntervalMs]);

  return { health, refreshHealth };
}
