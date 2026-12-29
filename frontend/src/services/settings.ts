import type {
  AppSettings,
  BackupRestoreResponse,
  BackupVerifyResponse,
  CapturesDiskUsage,
  CompactVaultsResponse,
  FreeMemoryResponse,
  HealthStatus,
  LlmActionResponse,
  LlmProfileId,
  LlmSlots,
  LlmSwitchResponse,
  MemoryStats,
  PruneOvCacheResponse,
  PurgeExecuteResponse,
  PurgePreviewResponse,
  SettingsResponse,
  SystemRestartResponse,
  TmCacheListResponse,
  TmCachePurgeMode,
  TmCachePurgeResponse,
} from '../types/scanflow';
import { apiRequest, jsonInit, readTextError } from './http';

export async function checkHealth(signal?: AbortSignal): Promise<HealthStatus> {
  try {
    const res = await apiRequest('/health', { method: 'GET', signal }, 10000);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    return {
      online: true,
      bridgeOnline: data.status === 'ok',
      llamaOnline: Boolean(data.llama_online),
      llamaModel: String(data.llama_model || ''),
      llamaSlots: Number(data.llama_slots || 0),
      capturesCount: Number(data.captures_count || 0),
      lastChecked: Date.now(),
    };
  } catch {
    return {
      online: false,
      bridgeOnline: false,
      llamaOnline: false,
      capturesCount: 0,
      lastChecked: Date.now(),
    };
  }
}

export async function fetchSettings(): Promise<SettingsResponse> {
  const res = await apiRequest('/api/settings', { method: 'GET' }, 10000);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

export async function updateSettings(payload: Partial<AppSettings>): Promise<SettingsResponse> {
  const res = await apiRequest('/api/settings', jsonInit('PUT', payload), 10000);
  if (!res.ok) {
    throw await readTextError(res, `HTTP ${res.status}`);
  }
  return res.json();
}

export async function fetchMemoryStats(): Promise<{ ok: boolean } & MemoryStats> {
  const res = await apiRequest('/api/settings/memory', { method: 'GET' }, 10000);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

export async function freeMemory(): Promise<FreeMemoryResponse> {
  const res = await apiRequest('/api/settings/memory/free', { method: 'POST' }, 30000);
  if (!res.ok) {
    throw await readTextError(res, `HTTP ${res.status}`);
  }
  return res.json();
}

export async function startLlmServer(): Promise<LlmActionResponse> {
  const res = await apiRequest('/api/settings/llm/start', { method: 'POST' }, 70000);
  if (!res.ok) {
    throw await readTextError(res, `HTTP ${res.status}`);
  }
  return res.json();
}

export async function switchLlmLive(payload?: {
  llm_profile?: LlmProfileId;
  llm_slots?: LlmSlots;
}): Promise<LlmSwitchResponse> {
  const res = await apiRequest(
    '/api/settings/llm/switch',
    jsonInit('POST', payload || {}),
    100000
  );
  if (!res.ok) {
    throw await readTextError(res, `HTTP ${res.status}`);
  }
  return res.json();
}

export async function verifyBackupZip(file: File): Promise<BackupVerifyResponse> {
  const res = await apiRequest(
    '/api/settings/backup/verify',
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/zip' },
      body: file,
    },
    60000
  );
  if (!res.ok) {
    throw await readTextError(res, `HTTP ${res.status}`);
  }
  return res.json();
}

export async function restoreBackupZip(file: File): Promise<BackupRestoreResponse> {
  const res = await apiRequest(
    '/api/settings/backup/restore',
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/zip' },
      body: file,
    },
    90000
  );
  if (!res.ok) {
    throw await readTextError(res, `HTTP ${res.status}`);
  }
  return res.json();
}

export async function restartSystem(payload?: {
  llm_profile?: LlmProfileId;
  llm_slots?: LlmSlots;
}): Promise<SystemRestartResponse> {
  const res = await apiRequest(
    '/api/settings/system/restart',
    jsonInit('POST', payload || {}),
    20000
  );
  if (!res.ok) {
    throw await readTextError(res, `HTTP ${res.status}`);
  }
  return res.json();
}

export async function fetchStorageStats(): Promise<{ ok: boolean } & CapturesDiskUsage> {
  const res = await apiRequest('/api/settings/storage', { method: 'GET' }, 15000);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

export async function fetchPurgePreview(days?: number): Promise<PurgePreviewResponse> {
  const qs = typeof days === 'number' ? `?days=${encodeURIComponent(String(days))}` : '';
  const res = await apiRequest(`/api/settings/purge-preview${qs}`, { method: 'GET' }, 20000);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

export async function executePurge(days?: number): Promise<PurgeExecuteResponse> {
  const qs = typeof days === 'number' ? `?days=${encodeURIComponent(String(days))}` : '';
  const res = await apiRequest(`/api/settings/purge-execute${qs}`, { method: 'POST' }, 60000);
  if (!res.ok) {
    throw await readTextError(res, `HTTP ${res.status}`);
  }
  return res.json();
}

export async function compactVaults(dryRun: boolean): Promise<CompactVaultsResponse> {
  const res = await apiRequest(
    `/api/settings/storage/compact-vaults?dry_run=${dryRun ? 'true' : 'false'}`,
    { method: 'POST' },
    dryRun ? 30000 : 120000
  );
  if (!res.ok) {
    throw await readTextError(res, `HTTP ${res.status}`);
  }
  return res.json();
}

export async function pruneOvCache(dryRun: boolean): Promise<PruneOvCacheResponse> {
  const res = await apiRequest(
    `/api/settings/storage/prune-ov-cache?dry_run=${dryRun ? 'true' : 'false'}`,
    { method: 'POST' },
    30000
  );
  if (!res.ok) {
    throw await readTextError(res, `HTTP ${res.status}`);
  }
  return res.json();
}

export async function downloadBackupZip(): Promise<{ filename: string; size: number }> {
  const res = await apiRequest('/api/settings/backup/export', { method: 'GET' }, 60000);
  if (!res.ok) {
    throw await readTextError(res, `HTTP ${res.status}`);
  }
  const cd = res.headers.get('content-disposition') || '';
  const match = cd.match(/filename="?([^";]+)"?/i);
  const filename = match?.[1] || 'scanflow_backup.zip';
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  return { filename, size: blob.size };
}

export async function fetchTmCache(params?: {
  q?: string;
  model?: string;
  limit?: number;
  offset?: number;
}): Promise<TmCacheListResponse> {
  const qs = new URLSearchParams();
  if (params?.q) qs.set('q', params.q);
  if (params?.model) qs.set('model', params.model);
  if (typeof params?.limit === 'number') qs.set('limit', String(params.limit));
  if (typeof params?.offset === 'number') qs.set('offset', String(params.offset));
  const query = qs.toString();
  const res = await apiRequest(
    `/api/settings/tm-cache${query ? `?${query}` : ''}`,
    { method: 'GET' },
    20000
  );
  if (!res.ok) {
    throw await readTextError(res, `HTTP ${res.status}`);
  }
  return res.json();
}

export async function deleteTmCacheEntry(key: string): Promise<{ ok: boolean; deleted: string }> {
  const res = await apiRequest(
    `/api/settings/tm-cache/${encodeURIComponent(key)}`,
    { method: 'DELETE' },
    15000
  );
  if (!res.ok) {
    throw await readTextError(res, `HTTP ${res.status}`);
  }
  return res.json();
}

export async function purgeTmCache(
  mode: TmCachePurgeMode,
  model?: string
): Promise<TmCachePurgeResponse> {
  const payload: { mode: TmCachePurgeMode; model?: string } = { mode };
  if (model) payload.model = model;
  const res = await apiRequest('/api/settings/tm-cache/purge', jsonInit('POST', payload), 20000);
  if (!res.ok) {
    throw await readTextError(res, `HTTP ${res.status}`);
  }
  return res.json();
}
