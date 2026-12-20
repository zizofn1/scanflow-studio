import type { ReadingState } from '../types/scanflow';
import { apiRequest, jsonInit } from './http';

export interface SaveReadingProgressPayload {
  pct: number;
  series?: string;
  title?: string;
  updated_at?: string;
}

export interface ImportLegacyReadingStatePayload extends ReadingState {
  read_chapters?: string[];
}

export interface ReadingStateMutationResponse extends ReadingState {
  ok: boolean;
  updated?: boolean;
  imported?: boolean;
  backfilled_read?: string[];
}

export async function fetchReadingState(signal?: AbortSignal): Promise<ReadingState> {
  const res = await apiRequest('/api/reading-state', { signal }, 5000);
  if (!res.ok) {
    throw new Error(`Failed to fetch reading state (HTTP ${res.status})`);
  }
  const data = await res.json();
  return {
    progress: data?.progress && typeof data.progress === 'object' ? data.progress : {},
    recent_reads: Array.isArray(data?.recent_reads) ? data.recent_reads : [],
  };
}

export async function saveReadingProgress(
  folder: string,
  payload: SaveReadingProgressPayload
): Promise<ReadingStateMutationResponse> {
  const init = jsonInit('PUT', payload);
  const res = await apiRequest(`/api/reading-state/progress/${encodeURIComponent(folder)}`, {
    ...init,
    keepalive: true,
  });
  if (!res.ok) {
    throw new Error(`Failed to save reading progress (HTTP ${res.status})`);
  }
  return res.json();
}

export async function importLegacyReadingState(
  payload: ImportLegacyReadingStatePayload
): Promise<ReadingStateMutationResponse> {
  const res = await apiRequest('/api/reading-state/import', jsonInit('POST', payload));
  if (!res.ok) {
    throw new Error(`Failed to import legacy reading state (HTTP ${res.status})`);
  }
  return res.json();
}

export async function removeRecentRead(folder: string): Promise<ReadingStateMutationResponse> {
  const res = await apiRequest(`/api/reading-state/recent/${encodeURIComponent(folder)}`, {
    method: 'DELETE',
  });
  if (!res.ok) {
    throw new Error(`Failed to remove recent read (HTTP ${res.status})`);
  }
  return res.json();
}
