import type {
  AutoGlossaryDraftResponse,
  GlossaryAuditResponse,
  GlossaryData,
  GlossaryEntryValue,
} from '../types/scanflow';
import { apiRequest, jsonInit, readJsonDetailError } from './http';

// --- Glossaries ---
export async function fetchGlossarySeries(): Promise<string[]> {
  const res = await apiRequest('/api/glossaries', {}, 4000);
  if (!res.ok) throw new Error(`Failed loading glossaries (${res.status})`);
  const data = await res.json();
  return data.series || [];
}

export async function fetchGlossary(series: string): Promise<GlossaryData> {
  const res = await apiRequest(`/api/glossaries/${encodeURIComponent(series)}`, {}, 4000);
  if (!res.ok) {
    throw await readJsonDetailError(res, `Failed loading glossary (${res.status})`);
  }
  return res.json();
}

export async function saveGlossary(
  series: string,
  entries: Record<string, GlossaryEntryValue>,
  isPrivate?: boolean
): Promise<{ ok: boolean }> {
  const body: { entries: Record<string, GlossaryEntryValue>; private?: boolean } = { entries };
  if (isPrivate !== undefined) body.private = isPrivate;
  const res = await apiRequest(`/api/glossaries/${encodeURIComponent(series)}`, jsonInit('PUT', body));
  if (!res.ok) throw new Error(`Failed saving glossary (${res.status})`);
  return { ok: true };
}

export async function autoGenerateGlossary(
  series: string,
  folder: string
): Promise<AutoGlossaryDraftResponse> {
  const res = await apiRequest(
    `/api/glossaries/${encodeURIComponent(series)}/auto`,
    jsonInit('POST', { folder })
  );
  if (!res.ok) {
    throw await readJsonDetailError(res, `Auto glossary failed (${res.status})`);
  }
  return res.json();
}

export async function deleteGlossary(series: string): Promise<{ ok: boolean; deleted: string }> {
  const res = await apiRequest(`/api/glossaries/${encodeURIComponent(series)}`, {
    method: 'DELETE',
  });
  if (!res.ok) {
    throw await readJsonDetailError(res, `Failed deleting glossary (${res.status})`);
  }
  return res.json();
}

export async function auditGlossary(series: string): Promise<GlossaryAuditResponse> {
  const res = await apiRequest(`/api/glossaries/${encodeURIComponent(series)}/audit`, {
    method: 'POST',
  });
  if (!res.ok) {
    throw await readJsonDetailError(res, `Failed auditing glossary (${res.status})`);
  }
  return res.json();
}
