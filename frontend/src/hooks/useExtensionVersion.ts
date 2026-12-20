import { useCallback, useEffect, useRef, useState } from 'react';

export const REQUIRED_EXTENSION_VERSION = '2.1';

export interface ExtensionVersionState {
  installed: boolean;
  version: string | null;
  isOutdated: boolean;
  recheck: () => void;
}

/**
 * Checks whether the WebtoonSnap Chrome extension is installed and matches
 * the required v2.1 handshake version (`SCANFLOW_PING` -> `SCANFLOW_PONG { version }`).
 */
export function useExtensionVersion(): ExtensionVersionState {
  const [installed, setInstalled] = useState<boolean>(false);
  const [version, setVersion] = useState<string | null>(null);
  const pongTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const clearPongTimer = useCallback(() => {
    if (pongTimerRef.current) {
      clearTimeout(pongTimerRef.current);
      pongTimerRef.current = null;
    }
  }, []);

  const recheck = useCallback(() => {
    clearPongTimer();
    if (typeof window !== 'undefined') {
      window.postMessage({ type: 'SCANFLOW_PING' }, '*');
      pongTimerRef.current = setTimeout(() => {
        pongTimerRef.current = null;
        setInstalled(false);
        setVersion(null);
        if (typeof document !== 'undefined') {
          delete document.documentElement.dataset.webtoonsnapInstalled;
        }
      }, 600);
    }
  }, [clearPongTimer]);

  useEffect(() => {
    const onMessage = (event: MessageEvent) => {
      if (event.source !== window || !event.data || typeof event.data !== 'object') return;
      if (event.data.type !== 'SCANFLOW_PONG') return;
      clearPongTimer();
      setInstalled(true);
      setVersion(event.data.version ? String(event.data.version) : null);
    };

    window.addEventListener('message', onMessage);
    recheck();
    return () => {
      clearPongTimer();
      window.removeEventListener('message', onMessage);
    };
  }, [clearPongTimer, recheck]);

  const isOutdated = installed && version !== REQUIRED_EXTENSION_VERSION;

  return { installed, version, isOutdated, recheck };
}
