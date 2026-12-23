import type { PersistedLibrarySeries } from '../types/scanflow';
import { apiRequest, resolveBackendUrl } from './http';

export async function fetchLibrarySeries(throwOnError = false): Promise<PersistedLibrarySeries[]> {
  try {
    const res = await apiRequest('/api/library/series', {}, 6000);
    if (!res.ok) {
      if (throwOnError) throw new Error(`Failed to fetch library series (${res.status})`);
      return [];
    }
    const data = await res.json();
    const list: PersistedLibrarySeries[] = Array.isArray(data.series) ? data.series : [];
    return list.map((s) => ({
      ...s,
      cover_url: s.cover_url ? resolveBackendUrl(s.cover_url) : '',
    }));
  } catch (err) {
    if (throwOnError) throw err;
    return [];
  }
}

export async function deleteLibrarySeries(seriesName: string): Promise<{ ok: boolean }> {
  const res = await apiRequest(
    `/api/library/series/${encodeURIComponent(seriesName)}`,
    { method: 'DELETE' }
  );
  if (!res.ok) throw new Error(`Failed to remove series (${res.status})`);
  return { ok: true };
}
