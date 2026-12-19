import { useCallback, useEffect, useState } from 'react';
import {
  AlertTriangle,
  Check,
  Cloud,
  Cpu,
  HardDrive,
  Loader2,
  RefreshCw,
  ShieldCheck,
  Trash2,
  X,
  Zap,
} from 'lucide-react';
import type {
  AppSettings,
  CapturesDiskUsage,
  LlamaLiveInfo,
  LlmProfileId,
  LlmProfileInfo,
  PurgePreviewResponse,
} from '../types/scanflow';
import {
  authorizeGDrive,
  executePurge,
  fetchGDriveStatus,
  fetchPurgePreview,
  fetchSettings,
  fetchStorageStats,
  updateSettings,
} from '../services/api';

interface SettingsSpaceProps {
  onNotify: (
    title: string,
    description: string,
    variant?: 'info' | 'success' | 'warning' | 'error'
  ) => void;
  onLog?: (source: string, message: string, level?: 'info' | 'success' | 'warn' | 'error') => void;
  onRefreshCaptures?: () => void | Promise<void>;
}

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 o';
  const units = ['o', 'Ko', 'Mo', 'Go', 'To'];
  let idx = 0;
  let val = bytes;
  while (val >= 1024 && idx < units.length - 1) {
    val /= 1024;
    idx += 1;
  }
  return `${val >= 10 || idx === 0 ? val.toFixed(0) : val.toFixed(2)} ${units[idx]}`;
}

function keepReasonLabel(reason: string, daysRemaining: number | null): string {
  if (reason === 'already_purged') return 'Déjà purgé (JSON conservé)';
  if (reason === 'not_confirmed_read') return 'Lecture non confirmée';
  if (reason === 'within_retention_window') {
    return daysRemaining !== null
      ? `Conservé encore ${daysRemaining.toFixed(1)} j`
      : 'Dans le délai de rétention';
  }
  return 'Conservé';
}

export function SettingsSpace({ onNotify, onLog, onRefreshCaptures }: SettingsSpaceProps) {
  const [loading, setLoading] = useState(true);
  const [savingProfile, setSavingProfile] = useState<LlmProfileId | null>(null);
  const [savingPurge, setSavingPurge] = useState(false);
  const [refreshingStorage, setRefreshingStorage] = useState(false);

  const [settings, setSettings] = useState<AppSettings>({
    llm_profile: 'turbo',
    auto_purge_enabled: false,
    purge_after_days: 3,
  });
  const [profiles, setProfiles] = useState<Record<LlmProfileId, LlmProfileInfo> | null>(null);
  const [llamaLive, setLlamaLive] = useState<LlamaLiveInfo | null>(null);
  const [diskUsage, setDiskUsage] = useState<CapturesDiskUsage | null>(null);
  const [restartRequired, setRestartRequired] = useState(false);
  const [purgeDaysInput, setPurgeDaysInput] = useState<number>(3);

  // Purge preview modal state
  const [previewOpen, setPreviewOpen] = useState(false);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewData, setPreviewData] = useState<PurgePreviewResponse | null>(null);
  const [executingPurge, setExecutingPurge] = useState(false);

  // Google Drive state
  const [driveStatus, setDriveStatus] = useState<{
    installed: boolean;
    has_credentials: boolean;
    authorized: boolean;
    credentials_file?: string | null;
  }>({
    installed: false,
    has_credentials: false,
    authorized: false,
  });
  const [driveAuthBusy, setDriveAuthBusy] = useState(false);

  const loadAll = useCallback(async () => {
    setLoading(true);
    try {
      const [res, gdrive] = await Promise.all([
        fetchSettings(),
        fetchGDriveStatus(),
      ]);
      setSettings(res.settings);
      setPurgeDaysInput(res.settings.purge_after_days);
      setProfiles(res.profiles);
      setLlamaLive(res.llama_live);
      setDiskUsage(res.disk_usage);
      setRestartRequired(
        Boolean(
          res.llama_live.online &&
            res.llama_live.detected_profile &&
            res.llama_live.detected_profile !== res.settings.llm_profile
        )
      );
      setDriveStatus(gdrive);
    } catch (err) {
      onNotify(
        'Erreur chargement paramètres',
        err instanceof Error ? err.message : 'Impossible de joindre le backend.',
        'error'
      );
    } finally {
      setLoading(false);
    }
  }, [onNotify]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const handleSelectProfile = async (profileId: LlmProfileId) => {
    if (savingProfile || settings.llm_profile === profileId) return;
    setSavingProfile(profileId);
    try {
      const res = await updateSettings({ llm_profile: profileId });
      setSettings(res.settings);
      setProfiles(res.profiles);
      setLlamaLive(res.llama_live);
      setDiskUsage(res.disk_usage);
      setRestartRequired(Boolean(res.restart_required));
      onLog?.('Settings', `Profil LLM sélectionné : ${res.profiles[profileId]?.label || profileId}`, 'success');
      onNotify(
        `Profil ${profileId === 'turbo' ? 'Turbo' : 'Qualité'} enregistré`,
        res.restart_required
          ? 'Redémarrez llama-server avec le nouveau modèle pour appliquer immédiatement.'
          : 'Enregistré dans data/settings.json.',
        res.restart_required ? 'warning' : 'success'
      );
    } catch (err) {
      onNotify(
        'Erreur sauvegarde profil',
        err instanceof Error ? err.message : 'Échec de mise à jour.',
        'error'
      );
    } finally {
      setSavingProfile(null);
    }
  };

  const handleToggleAutoPurge = async () => {
    const nextVal = !settings.auto_purge_enabled;
    setSavingPurge(true);
    try {
      const res = await updateSettings({ auto_purge_enabled: nextVal });
      setSettings(res.settings);
      setDiskUsage(res.disk_usage);
      onNotify(
        nextVal ? 'Purge automatique activée' : 'Purge automatique désactivée',
        nextVal
          ? `Les images lues depuis plus de ${res.settings.purge_after_days} j seront libérées.`
          : 'Aucune suppression automatique ne sera lancée en arrière-plan.',
        nextVal ? 'warning' : 'info'
      );
    } catch (err) {
      onNotify('Erreur', err instanceof Error ? err.message : 'Échec mise à jour.', 'error');
    } finally {
      setSavingPurge(false);
    }
  };

  const handleSavePurgeDays = async () => {
    const clamped = Math.max(1, Math.min(365, Math.round(Number(purgeDaysInput) || 3)));
    setPurgeDaysInput(clamped);
    setSavingPurge(true);
    try {
      const res = await updateSettings({ purge_after_days: clamped });
      setSettings(res.settings);
      setDiskUsage(res.disk_usage);
      onNotify(
        'Durée de rétention enregistrée',
        `Délai configuré à ${clamped} jour${clamped > 1 ? 's' : ''} après confirmation de lecture.`,
        'success'
      );
    } catch (err) {
      onNotify('Erreur', err instanceof Error ? err.message : 'Échec mise à jour.', 'error');
    } finally {
      setSavingPurge(false);
    }
  };

  const handleRefreshStorage = async () => {
    setRefreshingStorage(true);
    try {
      const stats = await fetchStorageStats();
      setDiskUsage(stats);
    } catch (err) {
      onNotify('Erreur stats disque', err instanceof Error ? err.message : 'Impossible de calculer.', 'error');
    } finally {
      setRefreshingStorage(false);
    }
  };

  const handleOpenPurgePreview = async () => {
    setPreviewOpen(true);
    setPreviewLoading(true);
    setPreviewData(null);
    try {
      const days = Math.max(1, Math.min(365, Math.round(Number(purgeDaysInput) || settings.purge_after_days)));
      const data = await fetchPurgePreview(days);
      setPreviewData(data);
    } catch (err) {
      onNotify('Erreur prévisualisation purge', err instanceof Error ? err.message : 'Échec preview.', 'error');
      setPreviewOpen(false);
    } finally {
      setPreviewLoading(false);
    }
  };

  const handleConfirmPurge = async () => {
    if (!previewData || executingPurge) return;
    setExecutingPurge(true);
    try {
      const res = await executePurge(previewData.purge_after_days);
      if (res.disk_usage) setDiskUsage(res.disk_usage);
      setPreviewOpen(false);
      setPreviewData(null);
      await onRefreshCaptures?.();
      onLog?.(
        'Purge',
        `${res.count} chapitre(s) purgés (${formatBytes(res.freed_bytes)} libérés).`,
        'success'
      );
      onNotify(
        'Purge terminée',
        res.count > 0
          ? `${res.count} chapitre(s) libérés (${formatBytes(res.freed_bytes)}). JSONs et couvertures conservés.`
          : 'Aucun chapitre éligible à purger.',
        'success'
      );
    } catch (err) {
      onNotify('Erreur purge', err instanceof Error ? err.message : 'Échec de la purge.', 'error');
    } finally {
      setExecutingPurge(false);
    }
  };

  const handleConnectDrive = async () => {
    if (driveAuthBusy) return;
    setDriveAuthBusy(true);
    try {
      await authorizeGDrive();
      const st = await fetchGDriveStatus();
      setDriveStatus(st);
      onLog?.('Google Drive', 'Compte Google Drive connecté avec succès.', 'success');
      onNotify('Google Drive connecté', 'Upload automatique et synchronisation actifs.', 'success');
    } catch (err) {
      onNotify(
        'Erreur connexion Google Drive',
        err instanceof Error ? err.message : 'Impossible de connecter Google Drive.',
        'error'
      );
    } finally {
      setDriveAuthBusy(false);
    }
  };

  if (loading) {
    return (
      <div className="flex items-center justify-center py-20 text-slate-400 gap-2 text-sm">
        <Loader2 className="h-4 w-4 animate-spin" />
        <span>Chargement des paramètres...</span>
      </div>
    );
  }

  return (
    <div className="max-w-4xl mx-auto space-y-6">
      <div className="flex items-center justify-between gap-4">
        <div>
          <h1 className="text-xl sm:text-2xl font-bold tracking-tight text-slate-900 dark:text-white">
            Paramètres
          </h1>
          <p className="text-xs sm:text-sm text-slate-500 dark:text-slate-400 mt-0.5">
            Profil LLM local, politique de purge de <code className="font-mono-tabular">data/captures/</code> et connexion Google Drive.
          </p>
        </div>
        <button
          type="button"
          onClick={() => void loadAll()}
          className="inline-flex items-center gap-1.5 px-3 py-2 text-xs font-medium rounded-lg border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-[#1a2030]"
        >
          <RefreshCw className="h-3.5 w-3.5" />
          <span>Actualiser</span>
        </button>
      </div>

      {/* Section 1: LLM Profile Toggle */}
      <section className="rounded-2xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Cpu className="h-4 w-4 text-indigo-500" />
            <h2 className="text-sm font-bold text-slate-900 dark:text-white">
              Profil LLM de traduction
            </h2>
          </div>
          {llamaLive && (
            <span
              className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[11px] font-semibold ${
                llamaLive.online
                  ? 'bg-emerald-500/15 text-emerald-600 dark:text-emerald-300'
                  : 'bg-slate-500/15 text-slate-500 dark:text-slate-400'
              }`}
            >
              <span
                className={`h-1.5 w-1.5 rounded-full ${
                  llamaLive.online ? 'bg-emerald-500' : 'bg-slate-400'
                }`}
              />
              {llamaLive.online
                ? `llama-server en ligne · ${llamaLive.total_slots || '?'} slots`
                : 'llama-server hors ligne'}
            </span>
          )}
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          {(['turbo', 'quality'] as LlmProfileId[]).map((pid) => {
            const prof = profiles?.[pid];
            const active = settings.llm_profile === pid;
            const busy = savingProfile === pid;
            return (
              <button
                key={pid}
                type="button"
                disabled={Boolean(savingProfile)}
                onClick={() => void handleSelectProfile(pid)}
                className={`text-left rounded-xl border p-4 transition-all ${
                  active
                    ? 'border-indigo-500 bg-indigo-500/10 ring-1 ring-indigo-500/40'
                    : 'border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0f131f] hover:border-indigo-500/40'
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2 font-bold text-sm text-slate-900 dark:text-white">
                    {pid === 'turbo' ? (
                      <Zap className="h-4 w-4 text-amber-500" />
                    ) : (
                      <ShieldCheck className="h-4 w-4 text-indigo-400" />
                    )}
                    <span>{pid === 'turbo' ? 'Turbo' : 'Qualité'}</span>
                    <span className="text-[11px] font-mono-tabular font-normal text-slate-500 dark:text-slate-400">
                      {pid === 'turbo' ? '1.8B Q4_K_M' : '7B Q4_K_M'}
                    </span>
                  </div>
                  {busy ? (
                    <Loader2 className="h-4 w-4 animate-spin text-indigo-500" />
                  ) : active ? (
                    <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-indigo-600 text-white text-[10px] font-bold">
                      <Check className="h-3 w-3" /> Actif
                    </span>
                  ) : null}
                </div>
                <p className="text-xs text-slate-500 dark:text-slate-400 mt-1.5">
                  {prof?.description || (pid === 'turbo' ? '6 slots parallèles' : '3 slots parallèles')}
                </p>
                <div className="mt-3 flex items-center justify-between text-[11px] font-mono-tabular">
                  <span
                    className={
                      prof?.available
                        ? 'text-emerald-600 dark:text-emerald-400'
                        : 'text-rose-500'
                    }
                  >
                    {prof?.available
                      ? `Disponible (${formatBytes(prof.size_bytes)})`
                      : 'Modèle absent de models/'}
                  </span>
                  <span className="text-slate-400">{prof?.slots ?? (pid === 'turbo' ? 6 : 3)} slots</span>
                </div>
              </button>
            );
          })}
        </div>

        {restartRequired && (
          <div className="flex items-start gap-2.5 rounded-xl border border-amber-500/40 bg-amber-500/10 p-3 text-xs text-amber-800 dark:text-amber-200">
            <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5 text-amber-500" />
            <div>
              Le serveur <code className="font-mono-tabular">llama-server</code> actif utilise encore{' '}
              <strong>{llamaLive?.detected_profile === 'quality' ? 'Qualité (7B)' : 'Turbo (1.8B)'}</strong>.
              Relancez-le avec le profil <strong>{settings.llm_profile === 'quality' ? 'Qualité (7B)' : 'Turbo (1.8B)'}</strong> pour appliquer ce choix.
            </div>
          </div>
        )}
      </section>

      {/* Section 2: Storage & Auto-Purge */}
      <section className="rounded-2xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <HardDrive className="h-4 w-4 text-sky-500" />
            <h2 className="text-sm font-bold text-slate-900 dark:text-white">
              Stockage local &amp; Purge automatique
            </h2>
          </div>
          <button
            type="button"
            disabled={refreshingStorage}
            onClick={() => void handleRefreshStorage()}
            className="inline-flex items-center gap-1.5 px-2.5 py-1.5 text-[11px] font-medium rounded-lg border border-slate-200 dark:border-[#23293a] text-slate-600 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-[#1a2030] disabled:opacity-50"
          >
            <RefreshCw className={`h-3 w-3 ${refreshingStorage ? 'animate-spin' : ''}`} />
            <span>Recalculer</span>
          </button>
        </div>

        {/* Disk Usage Cards */}
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
          <div className="rounded-xl border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0f131f] p-3">
            <div className="text-[11px] text-slate-500 dark:text-slate-400">Espace total</div>
            <div className="text-lg font-bold font-mono-tabular text-slate-900 dark:text-white mt-0.5">
              {formatBytes(diskUsage?.total_bytes || 0)}
            </div>
            <div className="text-[10px] text-slate-400 font-mono-tabular">data/captures/</div>
          </div>
          <div className="rounded-xl border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0f131f] p-3">
            <div className="text-[11px] text-slate-500 dark:text-slate-400">Vaults + Images</div>
            <div className="text-lg font-bold font-mono-tabular text-slate-900 dark:text-white mt-0.5">
              {formatBytes((diskUsage?.vault_bytes || 0) + (diskUsage?.images_bytes || 0))}
            </div>
            <div className="text-[10px] text-slate-400 font-mono-tabular">
              JSON: {formatBytes(diskUsage?.json_bytes || 0)}
            </div>
          </div>
          <div className="rounded-xl border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0f131f] p-3">
            <div className="text-[11px] text-slate-500 dark:text-slate-400">Chapitres</div>
            <div className="text-lg font-bold font-mono-tabular text-slate-900 dark:text-white mt-0.5">
              {diskUsage?.total_chapters || 0}
            </div>
            <div className="text-[10px] text-slate-400 font-mono-tabular">
              {diskUsage?.active_chapters || 0} actifs · {diskUsage?.purged_chapters || 0} purgés
            </div>
          </div>
          <div className="rounded-xl border border-amber-500/30 bg-amber-500/5 p-3">
            <div className="text-[11px] text-amber-600 dark:text-amber-300">Éligible à purger</div>
            <div className="text-lg font-bold font-mono-tabular text-amber-700 dark:text-amber-200 mt-0.5">
              {formatBytes(diskUsage?.eligible_reclaimable_bytes || 0)}
            </div>
            <div className="text-[10px] text-amber-600/80 dark:text-amber-300/80 font-mono-tabular">
              {diskUsage?.eligible_for_purge_count || 0} chapitre(s)
            </div>
          </div>
        </div>

        {/* Auto-purge Controls */}
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 pt-2 border-t border-slate-200 dark:border-[#23293a]">
          <div className="flex items-center gap-3">
            <button
              type="button"
              role="switch"
              aria-checked={settings.auto_purge_enabled}
              disabled={savingPurge}
              onClick={() => void handleToggleAutoPurge()}
              className={`relative inline-flex h-6 w-11 shrink-0 cursor-pointer rounded-full border-2 border-transparent transition-colors ${
                settings.auto_purge_enabled ? 'bg-indigo-600' : 'bg-slate-300 dark:bg-slate-700'
              } disabled:opacity-50`}
            >
              <span
                className={`pointer-events-none inline-block h-5 w-5 transform rounded-full bg-white shadow transition-transform ${
                  settings.auto_purge_enabled ? 'translate-x-5' : 'translate-x-0'
                }`}
              />
            </button>
            <div>
              <div className="text-xs font-semibold text-slate-900 dark:text-white">
                Purge automatique en arrière-plan
              </div>
              <div className="text-[11px] text-slate-500 dark:text-slate-400">
                Désactivée par défaut. Conserve toujours les JSONs et couvertures.
              </div>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <label className="text-xs text-slate-600 dark:text-slate-300" htmlFor="purge-days-input">
              Délai (jours) :
            </label>
            <input
              id="purge-days-input"
              type="number"
              min={1}
              max={365}
              value={purgeDaysInput}
              onChange={(e) => setPurgeDaysInput(Number(e.target.value))}
              className="w-20 px-2.5 py-1.5 text-xs font-mono-tabular rounded-lg border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0f131f] text-slate-900 dark:text-white"
            />
            <button
              type="button"
              disabled={savingPurge}
              onClick={() => void handleSavePurgeDays()}
              className="px-3 py-1.5 text-xs font-semibold rounded-lg border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#1a2030] text-slate-800 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-[#232b40] disabled:opacity-50"
            >
              Enregistrer
            </button>
            <button
              type="button"
              onClick={() => void handleOpenPurgePreview()}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold rounded-lg bg-rose-600 hover:bg-rose-500 text-white"
            >
              <Trash2 className="h-3.5 w-3.5" />
              <span>Purger</span>
            </button>
          </div>
        </div>
      </section>

      {/* Section 3: Google Drive */}
      <section className="rounded-2xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] p-5 flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div className="space-y-1">
          <div className="flex items-center gap-2">
            <Cloud className="h-4 w-4 text-sky-400" />
            <h2 className="text-sm font-bold text-slate-900 dark:text-white">Google Drive</h2>
            <span
              className={`px-2 py-0.5 rounded-full text-[10px] font-bold ${
                driveStatus.authorized
                  ? 'bg-sky-500/15 text-sky-600 dark:text-sky-300'
                  : 'bg-slate-500/15 text-slate-500 dark:text-slate-400'
              }`}
            >
              {driveStatus.authorized ? 'Connecté ✓' : 'Non connecté'}
            </span>
          </div>
          <p className="text-xs text-slate-500 dark:text-slate-400">
            {driveStatus.authorized
              ? 'Synchronisation et sauvegarde automatique des chapitres actives.'
              : 'Connectez votre compte Google Drive (OAuth) pour sauvegarder vos vaults avant purge.'}
          </p>
          {!driveStatus.has_credentials && !driveStatus.authorized && (
            <p className="text-[11px] text-amber-600 dark:text-amber-300">
              Fichier OAuth <code className="font-mono-tabular">client_secret_*.json</code> non détecté dans <code className="font-mono-tabular">data/</code>.
            </p>
          )}
        </div>

        <button
          type="button"
          disabled={driveAuthBusy}
          onClick={() => void handleConnectDrive()}
          className={`inline-flex items-center justify-center gap-1.5 px-4 py-2 text-xs font-semibold rounded-lg transition-colors whitespace-nowrap shrink-0 ${
            driveStatus.authorized
              ? 'border border-sky-500/40 bg-sky-500/10 text-sky-600 dark:text-sky-300 hover:bg-sky-500/20'
              : 'bg-indigo-600 hover:bg-indigo-500 text-white'
          } disabled:opacity-50`}
        >
          {driveAuthBusy ? (
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
          ) : (
            <Cloud className="h-3.5 w-3.5" />
          )}
          <span>
            {driveAuthBusy
              ? 'Connexion...'
              : driveStatus.authorized
                ? 'Reconnecter Drive'
                : 'Connecter Drive'}
          </span>
        </button>
      </section>

      {/* Purge Preview Confirmation Modal */}
      {previewOpen && (
        <div
          role="dialog"
          aria-modal="true"
          className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/60 backdrop-blur-xs"
        >
          <div className="w-full max-w-2xl max-h-[85vh] flex flex-col rounded-2xl border border-slate-200 dark:border-[#2a3146] bg-white dark:bg-[#131722] shadow-2xl overflow-hidden">
            <div className="px-5 py-4 border-b border-slate-200 dark:border-[#23293a] flex items-center justify-between gap-2">
              <div>
                <h3 className="text-sm font-bold text-slate-900 dark:text-white">
                  Aperçu de la purge ({previewData?.purge_after_days ?? purgeDaysInput} j)
                </h3>
                <p className="text-[11px] text-slate-500 dark:text-slate-400">
                  Vérifiez ce qui sera supprimé vs conservé avant de confirmer. Les JSONs et couvertures ne sont jamais supprimés.
                </p>
              </div>
              <button
                type="button"
                onClick={() => setPreviewOpen(false)}
                className="p-1.5 rounded-lg text-slate-400 hover:text-slate-700 dark:hover:text-white hover:bg-slate-100 dark:hover:bg-[#1f263b]"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <div className="p-5 overflow-y-auto space-y-4 flex-1 text-xs">
              {previewLoading ? (
                <div className="flex items-center justify-center py-12 text-slate-400 gap-2">
                  <Loader2 className="h-4 w-4 animate-spin" />
                  <span>Analyse de data/captures/...</span>
                </div>
              ) : previewData ? (
                <>
                  <div className="grid grid-cols-3 gap-3">
                    <div className="rounded-xl bg-rose-500/10 border border-rose-500/25 p-3">
                      <div className="text-[10px] uppercase font-bold text-rose-500">À libérer</div>
                      <div className="text-base font-bold font-mono-tabular text-rose-600 dark:text-rose-300 mt-0.5">
                        {formatBytes(previewData.reclaimable_bytes)}
                      </div>
                      <div className="text-[10px] text-slate-500">{previewData.to_purge_count} chapitre(s)</div>
                    </div>
                    <div className="rounded-xl bg-emerald-500/10 border border-emerald-500/25 p-3">
                      <div className="text-[10px] uppercase font-bold text-emerald-500">Conservé</div>
                      <div className="text-base font-bold font-mono-tabular text-emerald-600 dark:text-emerald-300 mt-0.5">
                        {formatBytes(previewData.kept_bytes)}
                      </div>
                      <div className="text-[10px] text-slate-500">{previewData.to_keep_count} chapitre(s)</div>
                    </div>
                    <div className="rounded-xl bg-slate-100 dark:bg-[#0f131f] border border-slate-200 dark:border-[#23293a] p-3">
                      <div className="text-[10px] uppercase font-bold text-slate-500">Total actuel</div>
                      <div className="text-base font-bold font-mono-tabular text-slate-900 dark:text-white mt-0.5">
                        {formatBytes(previewData.total_bytes)}
                      </div>
                      <div className="text-[10px] text-slate-500">
                        {previewData.to_purge_count + previewData.to_keep_count} chapitre(s)
                      </div>
                    </div>
                  </div>

                  {/* To Purge List */}
                  <div className="space-y-2">
                    <div className="font-bold text-rose-600 dark:text-rose-400">
                      Sera supprimé — images locales ({previewData.to_purge_count})
                    </div>
                    {previewData.to_purge.length === 0 ? (
                      <div className="p-3 rounded-lg bg-slate-50 dark:bg-[#0f131f] text-slate-500">
                        Aucun chapitre éligible à la suppression pour ce délai.
                      </div>
                    ) : (
                      <div className="max-h-44 overflow-y-auto rounded-lg border border-rose-500/25 divide-y divide-slate-200 dark:divide-[#23293a]">
                        {previewData.to_purge.map((item) => (
                          <div key={item.folder} className="px-3 py-2 flex items-center justify-between gap-2">
                            <div className="min-w-0">
                              <div className="font-semibold text-slate-900 dark:text-white truncate">
                                {item.series ? `${item.series} — ` : ''}{item.chapter || item.title}
                              </div>
                              <div className="text-[10px] text-slate-500">
                                Lu il y a {item.age_days.toFixed(1)} j ·{' '}
                                {item.drive_synced ? 'Drive ✓' : 'Non synchronisé Drive'}
                              </div>
                            </div>
                            <span className="font-mono-tabular font-semibold text-rose-600 dark:text-rose-300 shrink-0">
                              -{formatBytes(item.reclaimable_bytes)}
                            </span>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>

                  {/* To Keep List */}
                  <div className="space-y-2">
                    <div className="font-bold text-emerald-600 dark:text-emerald-400">
                      Sera conservé ({previewData.to_keep_count})
                    </div>
                    {previewData.to_keep.length === 0 ? (
                      <div className="p-3 rounded-lg bg-slate-50 dark:bg-[#0f131f] text-slate-500">
                        Aucun chapitre conservé.
                      </div>
                    ) : (
                      <div className="max-h-44 overflow-y-auto rounded-lg border border-slate-200 dark:border-[#23293a] divide-y divide-slate-200 dark:divide-[#23293a]">
                        {previewData.to_keep.slice(0, 50).map((item) => (
                          <div key={item.folder} className="px-3 py-2 flex items-center justify-between gap-2">
                            <div className="min-w-0">
                              <div className="font-medium text-slate-800 dark:text-slate-200 truncate">
                                {item.series ? `${item.series} — ` : ''}{item.chapter || item.title}
                              </div>
                              <div className="text-[10px] text-slate-500">
                                {keepReasonLabel(item.reason, item.days_remaining)}
                              </div>
                            </div>
                            <span className="font-mono-tabular text-slate-500 shrink-0">
                              {formatBytes(item.total_bytes)}
                            </span>
                          </div>
                        ))}
                        {previewData.to_keep.length > 50 && (
                          <div className="px-3 py-2 text-[10px] text-slate-400 text-center">
                            ...et {previewData.to_keep.length - 50} autre(s) chapitre(s) conservé(s).
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                </>
              ) : null}
            </div>

            <div className="px-5 py-3.5 border-t border-slate-200 dark:border-[#23293a] flex items-center justify-end gap-2">
              <button
                type="button"
                onClick={() => setPreviewOpen(false)}
                className="px-3.5 py-2 text-xs font-medium rounded-lg border border-slate-200 dark:border-[#23293a] text-slate-700 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-[#1a2030]"
              >
                Annuler
              </button>
              <button
                type="button"
                disabled={previewLoading || executingPurge || !previewData || previewData.to_purge_count === 0}
                onClick={() => void handleConfirmPurge()}
                className="inline-flex items-center gap-1.5 px-4 py-2 text-xs font-semibold rounded-lg bg-rose-600 hover:bg-rose-500 text-white disabled:opacity-50"
              >
                {executingPurge ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Trash2 className="h-3.5 w-3.5" />}
                <span>
                  {executingPurge
                    ? 'Purge en cours...'
                    : `Confirmer la purge (${previewData?.to_purge_count ?? 0})`}
                </span>
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
