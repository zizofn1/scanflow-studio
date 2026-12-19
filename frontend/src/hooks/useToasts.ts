import { useCallback, useEffect, useRef, useState } from 'react';
import type { ActivityLogEntry, ToastItem } from '../types/scanflow';

export function useToasts() {
  const [toasts, setToasts] = useState<ToastItem[]>([]);
  const [logs, setLogs] = useState<ActivityLogEntry[]>([
    {
      id: 'init-1',
      timestamp: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }),
      level: 'info',
      source: 'ScanFlow',
      message: 'Workspace initialized. Polling local Python bridge (127.0.0.1:8000).',
    },
  ]);

  const timersRef = useRef<Map<string, ReturnType<typeof setTimeout>>>(new Map());

  useEffect(() => {
    const timers = timersRef.current;
    return () => {
      timers.forEach((timer) => clearTimeout(timer));
      timers.clear();
    };
  }, []);

  const dismissToast = useCallback((id: string) => {
    const timer = timersRef.current.get(id);
    if (timer) {
      clearTimeout(timer);
      timersRef.current.delete(id);
    }
    setToasts((prev) => prev.filter((t) => t.id !== id));
  }, []);

  const notify = useCallback(
    (title: string, description = '', variant: ToastItem['variant'] = 'info') => {
      const id = `toast-${Date.now()}-${Math.random().toString(36).slice(2, 5)}`;
      setToasts((prev) => [...prev.slice(-3), { id, title, description, variant }]);
      const timer = setTimeout(() => {
        dismissToast(id);
      }, 4200);
      timersRef.current.set(id, timer);
    },
    [dismissToast]
  );

  const addLog = useCallback(
    (source: string, message: string, level: ActivityLogEntry['level'] = 'info') => {
      const entry: ActivityLogEntry = {
        id: `log-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
        timestamp: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }),
        level,
        source,
        message,
      };
      setLogs((prev) => [entry, ...prev].slice(0, 80));
    },
    []
  );

  return { toasts, notify, dismissToast, logs, addLog };
}
