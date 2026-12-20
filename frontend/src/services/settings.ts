import type {
  AppSettings,
  CapturesDiskUsage,
  FreeMemoryResponse,
  HealthStatus,
  LlmActionResponse,
  LlmProfileId,
  LlmSlots,
  MemoryStats,
  PurgeExecuteResponse,
  PurgePreviewResponse,
  SettingsResponse,
  SystemRestartResponse,
} from '../types/scanflow';
import { apiRequest, jsonInit, readTextError } from './http';

export async function checkHealth(signal?: AbortSignal): Promise<HealthStatus> {
  try {
    const res = await apiRequest('/health', { method: 'GET', signal }, 5000);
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

export async function stopLlmServer(): Promise<LlmActionResponse> {
  const res = await apiRequest('/api/settings/llm/stop', { method: 'POST' }, 20000);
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
