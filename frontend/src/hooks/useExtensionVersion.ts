import { useCallback, useEffect, useState } from 'react';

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
  const [installed, setInstalled] = useState<boolean>(() => {
    if (typeof document === 'undefined') return false;
    return Boolean(document.documentElement.dataset.webtoonsnapInstalled);
  });
  const [version, setVersion] = useState<string | null>(() => {
    if (typeof document === 'undefined') return null;
    const ds = document.documentElement.dataset.webtoonsnapInstalled;
    return ds ? String(ds) : null;
  });

  const recheck = useCallback(() => {
    if (typeof document !== 'undefined') {
      const ds = document.documentElement.dataset.webtoonsnapInstalled;
      if (ds) {
        setInstalled(true);
        setVersion(String(ds));
      }
    }
    if (typeof window !== 'undefined') {
      window.postMessage({ type: 'SCANFLOW_PING' }, '*');
    }
  }, []);

  useEffect(() => {
    const onMessage = (event: MessageEvent) => {
      if (event.source !== window || !event.data || typeof event.data !== 'object') return;
      if (event.data.type !== 'SCANFLOW_PONG') return;
      setInstalled(true);
      setVersion(event.data.version ? String(event.data.version) : null);
    };

    window.addEventListener('message', onMessage);
    recheck();
    return () => {
      window.removeEventListener('message', onMessage);
    };
  }, [recheck]);

  const isOutdated = installed && version !== REQUIRED_EXTENSION_VERSION;

  return { installed, version, isOutdated, recheck };
}
