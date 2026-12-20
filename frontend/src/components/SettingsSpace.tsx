import { useCallback, useEffect, useState } from 'react';
import {
  AlertTriangle,
  Check,
  Cloud,
  Cpu,
  Gauge,
  HardDrive,
  Loader2,
  MemoryStick,
  Play,
  RefreshCw,
  RotateCcw,
  ShieldCheck,
  Sparkles,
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
  LlmSlots,
  MemoryStats,
  PurgePreviewResponse,
} from '../types/scanflow';
import {
  authorizeGDrive,
  checkHealth,
  executePurge,
  fetchGDriveStatus,
  fetchMemoryStats,
  fetchPurgePreview,
  fetchSettings,
  fetchStorageStats,
  freeMemory,
  restartSystem,
  startLlmServer,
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
  onHealthChanged?: () => void | Promise<void>;
}

const MODEL_CARDS: Array<{
  id: LlmProfileId;
  title: string;
  badge: string;
  defaultDesc: string;
}> = [
  {
    id: 'turbo',
    title: 'Turbo',
    badge: '1.8B Q4',
    defaultDesc: 'Rapide · Léger en RAM · 1.8B Q4_K_M',
  },
  {
    id: 'q8',
    title: 'Équilibré',
    badge: '1.8B Q8',
    defaultDesc: 'Précision améliorée · 1.8B Q8_0',
  },
  {
    id: 'quality',
    title: 'Qualité',
    badge: '7B Q4',
    defaultDesc: 'Qualité supérieure · Plus lourd en RAM · 7B Q4_K_M',
  },
];

const SPEED_OPTIONS: Array<{ slots: LlmSlots; label: string; sub: string }> = [
  { slots: 2, label: 'x2', sub: 'Éco / Stable' },
  { slots: 4, label: 'x4', sub: 'Rapide' },
  { slots: 6, label: 'x6', sub: 'Max' },
];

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

function formatMb(mb: number): string {
  if (!Number.isFinite(mb) || mb <= 0) return '0 Mo';
  if (mb >= 1024) return `${(mb / 1024).toFixed(2)} Go`;
  return `${Math.round(mb)} Mo`;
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

function profileDisplayName(id: LlmProfileId | null | undefined): string {
  if (id === 'quality') return 'Qualité (7B Q4)';
  if (id === 'q8') return 'Équilibré (1.8B Q8)';
  return 'Turbo (1.8B Q4)';
}

export function SettingsSpace({
  onNotify,
  onLog,
  onRefreshCaptures,
  onHealthChanged,
}: SettingsSpaceProps) {
  const [loading, setLoading] = useState(true);
  const [savingPurge, setSavingPurge] = useState(false);
  const [refreshingStorage, setRefreshingStorage] = useState(false);
  const [refreshingMemory, setRefreshingMemory] = useState(false);
  const [freeingRam, setFreeingRam] = useState(false);
  const [startingLlm, setStartingLlm] = useState(false);
  const [restarting, setRestarting] = useState(false);
  const [restartPhase, setRestartPhase] = useState<string>('');

  const [settings, setSettings] = useState<AppSettings>({
    llm_profile: 'turbo',
    llm_slots: 2,
    auto_purge_enabled: false,
    purge_after_days: 3,
  });
  const [draftProfile, setDraftProfile] = useState<LlmProfileId>('turbo');
  const [draftSlots, setDraftSlots] = useState<LlmSlots>(2);

  const [profiles, setProfiles] = useState<Record<LlmProfileId, LlmProfileInfo> | null>(null);
  const [llamaLive, setLlamaLive] = useState<LlamaLiveInfo | null>(null);
  const [memoryStats, setMemoryStats] = useState<MemoryStats | null>(null);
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

  const applySettingsPayload = useCallback((res: Awaited<ReturnType<typeof fetchSettings>>) => {
    setSettings(res.settings);
    setDraftProfile(res.settings.llm_profile);
    setDraftSlots(res.settings.llm_slots || 2);
    setPurgeDaysInput(res.settings.purge_after_days);
    setProfiles(res.profiles);
    setLlamaLive(res.llama_live);
    setDiskUsage(res.disk_usage);
    const liveMismatch = Boolean(
      res.llama_live.online &&
        ((res.llama_live.detected_profile &&
          res.llama_live.detected_profile !== res.settings.llm_profile) ||
          (res.llama_live.total_slots > 0 &&
            res.llama_live.total_slots !== (res.settings.llm_slots || 2)))
    );
    setRestartRequired(Boolean(res.restart_required ?? liveMismatch));
  }, []);

  const loadAll = useCallback(async () => {
    setLoading(true);
    try {
      const [res, gdrive, mem] = await Promise.all([
        fetchSettings(),
        fetchGDriveStatus(),
        fetchMemoryStats().catch(() => null),
      ]);
      applySettingsPayload(res);
      setDriveStatus(gdrive);
      if (mem) setMemoryStats(mem);
    } catch (err) {
      onNotify(
        'Erreur chargement paramètres',
        err instanceof Error ? err.message : 'Impossible de joindre le backend.',
        'error'
      );
    } finally {
      setLoading(false);
    }
  }, [applySettingsPayload, onNotify]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const handleRefreshMemory = async () => {
    setRefreshingMemory(true);
    try {
      const mem = await fetchMemoryStats();
      setMemoryStats(mem);
    } catch (err) {
      onNotify('Erreur lecture RAM', err instanceof Error ? err.message : 'Échec lecture.', 'error');
    } finally {
      setRefreshingMemory(false);
    }
  };

  const handleFreeRam = async () => {
    if (freeingRam) return;
    setFreeingRam(true);
    try {
      const res = await freeMemory();
      setMemoryStats(res.memory);
      const llmNote = res.llm_stopped ? 'LLM mis en veille (auto-réveil à la prochaine traduction).' : 'LLM déjà en veille.';
      const ocrNote = res.ocr_unloaded > 0 ? ` ${res.ocr_unloaded} moteur(s) OCR déchargé(s).` : '';
      onLog?.('Mémoire', `RAM libérée : ${formatMb(res.freed_mb)} (${llmNote}${ocrNote})`, 'success');
      onNotify(
        `RAM libérée (${formatMb(res.freed_mb)})`,
        `${llmNote}${ocrNote}`,
        'success'
      );
      await onHealthChanged?.();
      const settingsRes = await fetchSettings().catch(() => null);
      if (settingsRes) applySettingsPayload(settingsRes);
    } catch (err) {
      onNotify(
        'Impossible de libérer la RAM',
        err instanceof Error ? err.message : 'Une tâche est peut-être en cours.',
        'error'
      );
    } finally {
      setFreeingRam(false);
    }
  };

  const handleStartLlm = async () => {
    if (startingLlm) return;
    setStartingLlm(true);
    try {
      const res = await startLlmServer();
      if (res.memory) setMemoryStats(res.memory);
      onLog?.('LLM', `llama-server prêt (${profileDisplayName(res.profile)} · x${res.total_slots || res.slots || settings.llm_slots}).`, 'success');
      onNotify(
        'LLM démarré',
        `${profileDisplayName(res.profile)} actif (${res.total_slots || res.slots || settings.llm_slots} slots).`,
        'success'
      );
      await onHealthChanged?.();
      const settingsRes = await fetchSettings().catch(() => null);
      if (settingsRes) applySettingsPayload(settingsRes);
    } catch (err) {
      onNotify(
        'Erreur démarrage LLM',
        err instanceof Error ? err.message : 'Impossible de démarrer llama-server.',
        'error'
      );
    } finally {
      setStartingLlm(false);
    }
  };

  const handleSaveAndRestart = async () => {
    if (restarting) return;
    setRestarting(true);
    setRestartPhase('Arrêt du serveur et du LLM…');
    try {
      await restartSystem({
        llm_profile: draftProfile,
        llm_slots: draftSlots,
      });
      onLog?.(
        'Système',
        `Redémarrage demandé (${profileDisplayName(draftProfile)} · x${draftSlots})…`,
        'info'
      );
      setRestartPhase('Redémarrage…');
      await new Promise((resolve) => setTimeout(resolve, 1400));

      const deadline = Date.now() + 60000;
      let backOnline = false;
      while (Date.now() < deadline) {
        const h = await checkHealth();
        if (h.bridgeOnline) {
          backOnline = true;
          break;
        }
        await new Promise((resolve) => setTimeout(resolve, 800));
      }

      if (!backOnline) {
        setRestartPhase('');
        onNotify(
          'Redémarrage lent',
          'Le serveur met plus de 60 s à répondre. Vérifiez la fenêtre start_studio.bat.',
          'warning'
        );
        return;
      }

      setRestartPhase('En ligne ✓');
      const [settingsRes, memRes] = await Promise.all([
        fetchSettings().catch(() => null),
        fetchMemoryStats().catch(() => null),
      ]);
      if (settingsRes) applySettingsPayload(settingsRes);
      if (memRes) setMemoryStats(memRes);
      await onHealthChanged?.();
      onLog?.('Système', `Serveur en ligne (${profileDisplayName(draftProfile)} · x${draftSlots}).`, 'success');
      onNotify(
        'Serveur + LLM redémarrés',
        `Configuration appliquée : ${profileDisplayName(draftProfile)} · x${draftSlots}.`,
        'success'
      );
      setTimeout(() => setRestartPhase(''), 2500);
    } catch (err) {
      setRestartPhase('');
      onNotify(
        'Redémarrage refusé',
        err instanceof Error ? err.message : 'Échec du redémarrage.',
        'error'
      );
    } finally {
      setRestarting(false);
    }
  };

  const handleToggleAutoPurge = async () => {
    const nextVal = !settings.auto_purge_enabled;
    setSavingPurge(true);
    try {
      const res = await updateSettings({ auto_purge_enabled: nextVal });
      applySettingsPayload(res);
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
      applySettingsPayload(res);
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

  const hasUnsavedModelChanges =
    draftProfile !== settings.llm_profile || draftSlots !== settings.llm_slots;
  const llmIsRunning = Boolean(memoryStats?.llm_running || llamaLive?.online);

  return (
    <div className="max-w-4xl mx-auto space-y-6">
      <div className="flex items-center justify-between gap-4">
        <div>
          <h1 className="text-xl sm:text-2xl font-bold tracking-tight text-slate-900 dark:text-white">
            Paramètres
          </h1>
          <p className="text-xs sm:text-sm text-slate-500 dark:text-slate-400 mt-0.5">
            Modèle &amp; vitesse LLM, contrôle RAM, purge de <code className="font-mono-tabular">data/captures/</code> et Google Drive.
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

      {/* Section 1: LLM Model & Speed Selector */}
      <section className="rounded-2xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] p-5 space-y-5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Cpu className="h-4 w-4 text-indigo-500" />
            <h2 className="text-sm font-bold text-slate-900 dark:text-white">
              Modèle &amp; Vitesse LLM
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
                ? `Actif · ${profileDisplayName(llamaLive.detected_profile)} · x${llamaLive.total_slots || '?'}`
                : 'En veille / hors ligne'}
            </span>
          )}
        </div>

        {/* 3 Model Cards */}
        <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
          {MODEL_CARDS.map((card) => {
            const prof = profiles?.[card.id];
            const selected = draftProfile === card.id;
            const isSaved = settings.llm_profile === card.id;
            return (
              <button
                key={card.id}
                type="button"
                disabled={restarting}
                onClick={() => setDraftProfile(card.id)}
                className={`text-left rounded-xl border p-4 transition-all disabled:opacity-60 ${
                  selected
                    ? 'border-indigo-500 bg-indigo-500/10 ring-1 ring-indigo-500/40'
                    : 'border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0f131f] hover:border-indigo-500/40'
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5 font-bold text-sm text-slate-900 dark:text-white">
                    {card.id === 'turbo' ? (
                      <Zap className="h-4 w-4 text-amber-500 shrink-0" />
                    ) : card.id === 'q8' ? (
                      <Sparkles className="h-4 w-4 text-sky-400 shrink-0" />
                    ) : (
                      <ShieldCheck className="h-4 w-4 text-indigo-400 shrink-0" />
                    )}
                    <span>{card.title}</span>
                  </div>
                  {selected ? (
                    <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-indigo-600 text-white text-[10px] font-bold">
                      <Check className="h-3 w-3" /> {isSaved ? 'Actif' : 'Choisi'}
                    </span>
                  ) : isSaved ? (
                    <span className="px-2 py-0.5 rounded-full bg-slate-200 dark:bg-slate-700 text-slate-600 dark:text-slate-300 text-[10px] font-semibold">
                      Sauvé
                    </span>
                  ) : null}
                </div>
                <div className="text-[11px] font-mono-tabular text-indigo-500 dark:text-indigo-300 mt-1">
                  {card.badge}
                </div>
                <p className="text-[11px] text-slate-500 dark:text-slate-400 mt-1.5">
                  {prof?.description || card.defaultDesc}
                </p>
                <div className="mt-3 text-[11px] font-mono-tabular">
                  <span
                    className={
                      prof?.available
                        ? 'text-emerald-600 dark:text-emerald-400'
                        : 'text-rose-500'
                    }
                  >
                    {prof?.available
                      ? `Disponible (${formatBytes(prof.size_bytes)})`
                      : 'Absent de models/'}
                  </span>
                </div>
              </button>
            );
          })}
        </div>

        {/* Speed Selector (x2 / x4 / x6) */}
        <div className="pt-3 border-t border-slate-200 dark:border-[#23293a] flex flex-col sm:flex-row sm:items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <Gauge className="h-4 w-4 text-amber-500" />
            <div>
              <div className="text-xs font-bold text-slate-900 dark:text-white">
                Vitesse (slots parallèles)
              </div>
              <div className="text-[11px] text-slate-500 dark:text-slate-400">
                Nombre de bulles traduites simultanément par <code className="font-mono-tabular">llama-server</code>.
              </div>
            </div>
          </div>

          <div className="inline-flex items-center gap-1.5 p-1 rounded-xl bg-slate-100 dark:bg-[#0b0d14] border border-slate-200 dark:border-[#23293a]">
            {SPEED_OPTIONS.map((opt) => {
              const active = draftSlots === opt.slots;
              return (
                <button
                  key={opt.slots}
                  type="button"
                  disabled={restarting}
                  onClick={() => setDraftSlots(opt.slots)}
                  className={`px-3.5 py-2 rounded-lg text-xs transition-all text-center ${
                    active
                      ? 'bg-indigo-600 text-white shadow-xs'
                      : 'text-slate-600 dark:text-slate-300 hover:bg-white dark:hover:bg-[#1a2030]'
                  }`}
                >
                  <div className="font-bold font-mono-tabular leading-tight">{opt.label}</div>
                  <div
                    className={`text-[10px] leading-tight mt-0.5 ${
                      active ? 'text-indigo-100' : 'text-slate-400'
                    }`}
                  >
                    {opt.sub}
                  </div>
                </button>
              );
            })}
          </div>
        </div>

        {draftProfile === 'quality' && draftSlots === 6 && (
          <div className="flex items-start gap-2.5 rounded-xl border border-amber-500/40 bg-amber-500/10 p-3 text-xs text-amber-800 dark:text-amber-200">
            <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5 text-amber-500" />
            <div>
              <strong>Attention RAM / iGPU :</strong> Le modèle <strong>Qualité (7B)</strong> en mode <strong>x6</strong> peut saturer la mémoire partagée Intel Graphics. Préférez <strong>x2</strong> ou <strong>x4</strong> pour plus de stabilité.
            </div>
          </div>
        )}

        {(restartRequired || hasUnsavedModelChanges) && !restarting && (
          <div className="flex items-start gap-2.5 rounded-xl border border-indigo-500/35 bg-indigo-500/10 p-3 text-xs text-indigo-800 dark:text-indigo-200">
            <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5 text-indigo-400" />
            <div>
              {hasUnsavedModelChanges
                ? 'Modifications non appliquées. Cliquez ci-dessous pour enregistrer et redémarrer le serveur et le LLM.'
                : 'Le serveur llama-server actif diffère des paramètres enregistrés. Redémarrez pour appliquer.'}
            </div>
          </div>
        )}

        <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
          <div className="text-[11px] text-slate-500 dark:text-slate-400 font-mono-tabular">
            {restartPhase ? (
              <span className="inline-flex items-center gap-1.5 font-semibold text-indigo-500 dark:text-indigo-300">
                {restarting && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                {restartPhase}
              </span>
            ) : (
              <span>
                Sauvé : {profileDisplayName(settings.llm_profile)} · x{settings.llm_slots}
              </span>
            )}
          </div>
          <button
            type="button"
            disabled={restarting}
            onClick={() => void handleSaveAndRestart()}
            className="inline-flex items-center gap-2 px-4 py-2.5 text-xs font-semibold rounded-xl bg-indigo-600 hover:bg-indigo-500 text-white shadow-xs disabled:opacity-60 transition-colors"
          >
            {restarting ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : (
              <RotateCcw className="h-4 w-4" />
            )}
            <span>
              {restarting
                ? restartPhase || 'Redémarrage…'
                : 'Enregistrer & Redémarrer (Serveur + LLM)'}
            </span>
          </button>
        </div>
      </section>

      {/* Section 2: RAM & Mémoire */}
      <section className="rounded-2xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <MemoryStick className="h-4 w-4 text-emerald-500" />
            <h2 className="text-sm font-bold text-slate-900 dark:text-white">
              RAM &amp; Mémoire
            </h2>
          </div>
          <button
            type="button"
            disabled={refreshingMemory}
            onClick={() => void handleRefreshMemory()}
            className="inline-flex items-center gap-1.5 px-2.5 py-1.5 text-[11px] font-medium rounded-lg border border-slate-200 dark:border-[#23293a] text-slate-600 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-[#1a2030] disabled:opacity-50"
          >
            <RefreshCw className={`h-3 w-3 ${refreshingMemory ? 'animate-spin' : ''}`} />
            <span>Actualiser</span>
          </button>
        </div>

        <div className="grid grid-cols-2 sm:grid-cols-3 gap-3">
          <div className="rounded-xl border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0f131f] p-3">
            <div className="text-[11px] text-slate-500 dark:text-slate-400">Backend Python</div>
            <div className="text-lg font-bold font-mono-tabular text-slate-900 dark:text-white mt-0.5">
              {formatMb(memoryStats?.backend_ram_mb || 0)}
            </div>
            <div className="text-[10px] text-slate-400 font-mono-tabular">FastAPI / uvicorn</div>
          </div>

          <div className="rounded-xl border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0f131f] p-3">
            <div className="flex items-center justify-between gap-1">
              <span className="text-[11px] text-slate-500 dark:text-slate-400">LLM (llama-server)</span>
              <span
                className={`px-1.5 py-0.5 rounded-full text-[9px] font-bold ${
                  llmIsRunning
                    ? 'bg-emerald-500/15 text-emerald-600 dark:text-emerald-300'
                    : 'bg-slate-500/15 text-slate-500 dark:text-slate-400'
                }`}
              >
                {llmIsRunning ? 'Actif' : 'En veille'}
              </span>
            </div>
            <div className="text-lg font-bold font-mono-tabular text-slate-900 dark:text-white mt-0.5">
              {formatMb(memoryStats?.llm_ram_mb || 0)}
            </div>
            <div className="text-[10px] text-slate-400 font-mono-tabular">
              {memoryStats?.llm_pid ? `PID ${memoryStats.llm_pid}` : 'Réveil auto à la demande'}
            </div>
          </div>

          <div className="rounded-xl border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0f131f] p-3 col-span-2 sm:col-span-1">
            <div className="text-[11px] text-slate-500 dark:text-slate-400">Moteurs OCR</div>
            <div className="text-lg font-bold font-mono-tabular text-slate-900 dark:text-white mt-0.5">
              {memoryStats?.ocr_loaded_count ?? 0}
            </div>
            <div className="text-[10px] text-slate-400 font-mono-tabular">Chargé(s) en RAM</div>
          </div>
        </div>

        {/* System RAM Progress Bar */}
        {memoryStats && memoryStats.system_total_mb > 0 && (
          <div className="space-y-1.5">
            <div className="flex items-center justify-between text-[11px] text-slate-500 dark:text-slate-400 font-mono-tabular">
              <span>RAM Système</span>
              <span>
                {formatMb(memoryStats.system_used_mb)} / {formatMb(memoryStats.system_total_mb)} ({memoryStats.system_percent}%)
              </span>
            </div>
            <div className="h-2 w-full rounded-full bg-slate-200 dark:bg-[#0b0d14] overflow-hidden">
              <div
                className={`h-full rounded-full transition-all duration-300 ${
                  memoryStats.system_percent >= 85
                    ? 'bg-rose-500'
                    : memoryStats.system_percent >= 70
                      ? 'bg-amber-500'
                      : 'bg-emerald-500'
                }`}
                style={{ width: `${Math.min(100, Math.max(2, memoryStats.system_percent))}%` }}
              />
            </div>
          </div>
        )}

        <div className="flex flex-wrap items-center justify-between gap-3 pt-2 border-t border-slate-200 dark:border-[#23293a]">
          <p className="text-[11px] text-slate-500 dark:text-slate-400">
            Décharge <code className="font-mono-tabular">llama-server</code> et les moteurs OCR. Le LLM redémarre automatiquement dès la prochaine traduction.
          </p>
          <div className="flex items-center gap-2">
            {!llmIsRunning && (
              <button
                type="button"
                disabled={startingLlm || restarting}
                onClick={() => void handleStartLlm()}
                className="inline-flex items-center gap-1.5 px-3.5 py-2 text-xs font-semibold rounded-lg border border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300 hover:bg-emerald-500/20 disabled:opacity-50"
              >
                {startingLlm ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Play className="h-3.5 w-3.5" />}
                <span>{startingLlm ? 'Démarrage…' : 'Démarrer LLM'}</span>
              </button>
            )}
            <button
              type="button"
              disabled={freeingRam || restarting}
              onClick={() => void handleFreeRam()}
              className="inline-flex items-center gap-1.5 px-4 py-2 text-xs font-semibold rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white disabled:opacity-50"
            >
              {freeingRam ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <MemoryStick className="h-3.5 w-3.5" />}
              <span>{freeingRam ? 'Libération…' : 'Libérer la RAM'}</span>
            </button>
          </div>
        </div>
      </section>

      {/* Section 3: Storage & Auto-Purge */}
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

      {/* Section 4: Google Drive */}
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
