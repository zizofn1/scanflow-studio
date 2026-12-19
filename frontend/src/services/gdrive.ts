import { apiRequest, readTextError } from './http';

export async function fetchGDriveStatus(): Promise<{
  installed: boolean;
  has_credentials: boolean;
  authorized: boolean;
  credentials_file?: string | null;
}> {
  try {
    const res = await apiRequest('/api/gdrive/status', {}, 4000);
    if (!res.ok) return { installed: false, has_credentials: false, authorized: false };
    return res.json();
  } catch {
    return { installed: false, has_credentials: false, authorized: false };
  }
}

export async function authorizeGDrive(): Promise<{ ok: boolean; authorized: boolean }> {
  const res = await apiRequest('/api/gdrive/auth', { method: 'POST' });
  if (!res.ok) {
    throw await readTextError(res, `Drive auth failed (${res.status})`);
  }
  return res.json();
}

export async function syncCaptureToDrive(
  folder: string,
  force = false
): Promise<{ ok: boolean; verified?: boolean; replaced?: boolean; drive_status?: string; reason?: string }> {
  const res = await apiRequest(
    `/api/captures/${encodeURIComponent(folder)}/drive-sync?force=${force ? 'true' : 'false'}`,
    { method: 'POST' }
  );
  if (!res.ok) {
    throw await readTextError(res, `Drive sync failed (${res.status})`);
  }
  return res.json();
}
