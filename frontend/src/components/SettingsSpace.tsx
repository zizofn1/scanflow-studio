import { useCallback, useEffect, useState } from 'react';
import {
  AlertTriangle,
  Archive,
  Check,
  Cloud,
  Cpu,
  Database,
  Download,
  Gauge,
  HardDrive,
  Loader2,
  MemoryStick,
  Play,
  RefreshCw,
  RotateCcw,
  Search,
  ShieldCheck,
  Sparkles,
  Trash2,
  Upload,
  X,
  Zap,
} from 'lucide-react';
import type {
  AppSettings,
  AvailableNerModel,
  BackupVerifyResponse,
  CapturesDiskUsage,
  CompactVaultsResponse,
  LlamaLiveInfo,
  LlmProfileId,
  LlmProfileInfo,
  LlmSlots,
  MemoryStats,
  PruneOvCacheResponse,
  PurgePreviewResponse,
  TmCacheListResponse,
  TmCachePurgeMode,
} from '../types/scanflow';
import {
  cleanChapterDisplayName,
  cleanSeriesDisplayName,
} from '../utils/chapterHelpers';
import {
  authorizeGDrive,
  checkHealth,
  compactVaults,
  deleteTmCacheEntry,
  downloadBackupZip,
  executePurge,
  fetchGDriveStatus,
  fetchMemoryStats,
  fetchPurgePreview,
  fetchSettings,
  fetchStorageStats,
  fetchTmCache,
  freeMemory,
  pruneOvCache,
  purgeTmCache,
  restartSystem,
  restoreBackupZip,
  startLlmServer,
  switchLlmLive,
  updateSettings,
  verifyBackupZip,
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
  const [availableNerModels, setAvailableNerModels] = useState<AvailableNerModel[]>([]);
  const [resolvedNerModel, setResolvedNerModel] = useState<string | null>(null);
  const [savingNerModel, setSavingNerModel] = useState(false);
  const [vlmOcrAvailable, setVlmOcrAvailable] = useState(false);
  const [savingVlmFallback, setSavingVlmFallback] = useState(false);
  const [switchingLlm, setSwitchingLlm] = useState(false);
  const [backupFile, setBackupFile] = useState<File | null>(null);
  const [backupVerify, setBackupVerify] = useState<BackupVerifyResponse | null>(null);
  const [verifyingBackup, setVerifyingBackup] = useState(false);
  const [restoringBackup, setRestoringBackup] = useState(false);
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

  useEffect(() => {
    if (!previewOpen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setPreviewOpen(false);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [previewOpen]);

  // Vault compaction & OpenVINO dead GPU cache prune state
  const [compactBusy, setCompactBusy] = useState(false);
  const [compactPreview, setCompactPreview] = useState<CompactVaultsResponse | null>(null);
  const [pruneOvBusy, setPruneOvBusy] = useState(false);
  const [pruneOvPreview, setPruneOvPreview] = useState<PruneOvCacheResponse | null>(null);

  // Backup ZIP state
  const [downloadingBackup, setDownloadingBackup] = useState(false);

  // TM Cache Manager state
  const [tmLoading, setTmLoading] = useState(false);
  const [tmData, setTmData] = useState<TmCacheListResponse | null>(null);
  const [tmQuery, setTmQuery] = useState('');
  const [tmModelFilter, setTmModelFilter] = useState('');
  const [tmOffset, setTmOffset] = useState(0);
  const [tmDeletingKey, setTmDeletingKey] = useState<string | null>(null);
  const [tmPurgeConfirm, setTmPurgeConfirm] = useState<{ mode: TmCachePurgeMode; model?: string } | null>(null);
  const [tmPurging, setTmPurging] = useState(false);
  const TM_PAGE_SIZE = 50;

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
    setAvailableNerModels(Array.isArray(res.available_ner_models) ? res.available_ner_models : []);
    setResolvedNerModel(res.resolved_ner_model ?? null);
    setVlmOcrAvailable(Boolean(res.vlm_ocr_available));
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

  const loadTmCache = useCallback(
    async (opts?: { q?: string; model?: string; offset?: number }) => {
      setTmLoading(true);
      try {
        const res = await fetchTmCache({
          q: opts?.q ?? tmQuery,
          model: opts?.model ?? tmModelFilter,
          limit: TM_PAGE_SIZE,
          offset: opts?.offset ?? tmOffset,
        });
        setTmData(res);
      } catch (err) {
        onNotify(
          'Erreur chargement TM cache',
          err instanceof Error ? err.message : 'Impossible de lire le cache mémoire.',
          'error'
        );
      } finally {
        setTmLoading(false);
      }
    },
    [onNotify, tmModelFilter, tmOffset, tmQuery]
  );

  const loadAll = useCallback(async () => {
    setLoading(true);
    try {
      const [res, gdrive, mem, storageRes, tmRes] = await Promise.all([
        fetchSettings(),
        fetchGDriveStatus(),
        fetchMemoryStats().catch(() => null),
        fetchStorageStats().catch(() => null),
        fetchTmCache({ limit: TM_PAGE_SIZE, offset: 0 }).catch(() => null),
      ]);
      applySettingsPayload(res);
      if (storageRes) setDiskUsage(storageRes);
      setDriveStatus(gdrive);
      if (mem) setMemoryStats(mem);
      if (tmRes) setTmData(tmRes);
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

  const handlePreviewCompactVaults = async () => {
    if (compactBusy) return;
    setCompactBusy(true);
    try {
      const res = await compactVaults(true);
      setCompactPreview(res);
      if (res.chapters_count === 0) {
        onNotify('Vaults déjà compacts', 'Aucune image brute dupliquée détectée.', 'info');
      }
    } catch (err) {
      onNotify(
        'Erreur analyse vaults',
        err instanceof Error ? err.message : 'Impossible d’analyser les vaults.',
        'error'
      );
    } finally {
      setCompactBusy(false);
    }
  };

  const handleConfirmCompactVaults = async () => {
    if (compactBusy) return;
    setCompactBusy(true);
    try {
      const res = await compactVaults(false);
      setCompactPreview(null);
      const stats = await fetchStorageStats().catch(() => null);
      if (stats) setDiskUsage(stats);
      await onRefreshCaptures?.();
      onLog?.(
        'Stockage',
        `${res.chapters_count} vault(s) compactés (${formatBytes(res.reclaimed_bytes)} libérés).`,
        'success'
      );
      onNotify(
        'Vaults compactés',
        `${res.chapters_count} chapitre(s) traités, ${formatBytes(res.reclaimed_bytes)} libérés.`,
        'success'
      );
    } catch (err) {
      onNotify(
        'Erreur compaction vaults',
        err instanceof Error ? err.message : 'Impossible de compacter les vaults.',
        'error'
      );
    } finally {
      setCompactBusy(false);
    }
  };

  const handlePreviewPruneOvCache = async () => {
    if (pruneOvBusy) return;
    setPruneOvBusy(true);
    try {
      const res = await pruneOvCache(true);
      setPruneOvPreview(res);
      if (res.removed_files === 0) {
        onNotify('Cache GPU déjà propre', 'Aucun fichier .cl_cache mort détecté.', 'info');
      }
    } catch (err) {
      onNotify(
        'Erreur analyse cache OpenVINO',
        err instanceof Error ? err.message : 'Impossible d’analyser models_ov/ov_cache/.',
        'error'
      );
    } finally {
      setPruneOvBusy(false);
    }
  };

  const handleConfirmPruneOvCache = async () => {
    if (pruneOvBusy) return;
    setPruneOvBusy(true);
    try {
      const res = await pruneOvCache(false);
      setPruneOvPreview(null);
      const stats = await fetchStorageStats().catch(() => null);
      if (stats) setDiskUsage(stats);
      onLog?.(
        'Stockage',
        `${res.removed_files} fichier(s) .cl_cache supprimés (${formatBytes(res.freed_bytes)} libérés).`,
        'success'
      );
      onNotify(
        'Cache GPU OpenVINO nettoyé',
        `${res.removed_files} fichier(s) .cl_cache retirés (${formatBytes(res.freed_bytes)} libérés).`,
        'success'
      );
    } catch (err) {
      onNotify(
        'Erreur nettoyage OpenVINO',
        err instanceof Error ? err.message : 'Impossible de nettoyer ov_cache.',
        'error'
      );
    } finally {
      setPruneOvBusy(false);
    }
  };

  const handleDownloadBackup = async () => {
    if (downloadingBackup) return;
    setDownloadingBackup(true);
    try {
      const res = await downloadBackupZip();
      onLog?.('Sauvegarde', `Export ZIP téléchargé : ${res.filename} (${formatBytes(res.size)}).`, 'success');
      onNotify(
        'Sauvegarde téléchargée',
        `${res.filename} (${formatBytes(res.size)}) avec empreintes SHA-256.`,
        'success'
      );
    } catch (err) {
      onNotify(
        'Erreur sauvegarde',
        err instanceof Error ? err.message : 'Impossible de générer la sauvegarde ZIP.',
        'error'
      );
    } finally {
      setDownloadingBackup(false);
    }
  };

  const handleTmSearchSubmit = async () => {
    setTmOffset(0);
    await loadTmCache({ q: tmQuery, model: tmModelFilter, offset: 0 });
  };

  const handleTmModelChange = async (nextModel: string) => {
    setTmModelFilter(nextModel);
    setTmOffset(0);
    await loadTmCache({ q: tmQuery, model: nextModel, offset: 0 });
  };

  const handleTmPageChange = async (nextOffset: number) => {
    const safeOffset = Math.max(0, nextOffset);
    setTmOffset(safeOffset);
    await loadTmCache({ q: tmQuery, model: tmModelFilter, offset: safeOffset });
  };

  const handleDeleteTmEntry = async (key: string) => {
    if (tmDeletingKey) return;
    setTmDeletingKey(key);
    try {
      await deleteTmCacheEntry(key);
      await loadTmCache({ q: tmQuery, model: tmModelFilter, offset: tmOffset });
      const stats = await fetchStorageStats().catch(() => null);
      if (stats) setDiskUsage(stats);
      onNotify('Entrée supprimée', `Clé ${key} retirée du cache TM.`, 'success');
    } catch (err) {
      onNotify(
        'Erreur suppression TM',
        err instanceof Error ? err.message : 'Impossible de supprimer cette entrée.',
        'error'
      );
    } finally {
      setTmDeletingKey(null);
    }
  };

  const handleConfirmTmPurge = async () => {
    if (!tmPurgeConfirm || tmPurging) return;
    setTmPurging(true);
    try {
      const res = await purgeTmCache(tmPurgeConfirm.mode, tmPurgeConfirm.model);
      setTmPurgeConfirm(null);
      setTmOffset(0);
      await loadTmCache({ q: tmQuery, model: tmModelFilter, offset: 0 });
      const stats = await fetchStorageStats().catch(() => null);
      if (stats) setDiskUsage(stats);
      onLog?.('Cache TM', `${res.removed} entrée(s) purgées (mode: ${res.mode}).`, 'success');
      onNotify(
        'Cache TM purgé',
        `${res.removed} entrée(s) supprimée(s) · ${res.remaining} restante(s).`,
        'success'
      );
    } catch (err) {
      onNotify(
        'Erreur purge TM',
        err instanceof Error ? err.message : 'Impossible de purger le cache TM.',
        'error'
      );
    } finally {
      setTmPurging(false);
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
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={switchingLlm || restarting}
              onClick={() => {
                setSwitchingLlm(true);
                void (async () => {
                  try {
                    const res = await switchLlmLive({
                      llm_profile: draftProfile,
                      llm_slots: draftSlots,
                    });
                    setSettings(res.settings);
                    setLlamaLive(res.llama_live);
                    setMemoryStats(res.memory);
                    setRestartRequired(false);
                    onHealthChanged?.();
                    onNotify(
                      'LLM appliqué à chaud',
                      `${profileDisplayName(res.settings.llm_profile)} · x${res.settings.llm_slots} actif.`,
                      'success'
                    );
                  } catch (err) {
                    onNotify(
                      'Échec basculement LLM',
                      err instanceof Error ? err.message : 'Impossible de changer le modèle à chaud.',
                      'error'
                    );
                  } finally {
                    setSwitchingLlm(false);
                  }
                })();
              }}
              className="inline-flex items-center gap-2 px-4 py-2.5 text-xs font-semibold rounded-xl border border-emerald-500/40 bg-emerald-500/10 hover:bg-emerald-500/20 text-emerald-700 dark:text-emerald-300 disabled:opacity-60 transition-colors"
            >
              {switchingLlm ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <Zap className="h-4 w-4" />
              )}
              <span>{switchingLlm ? 'Basculement…' : 'Appliquer LLM (à chaud)'}</span>
            </button>
            <button
              type="button"
              disabled={restarting || switchingLlm}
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
        </div>
      </section>

      {/* Section 1a: OCR VLM Fallback (Qwen3-VL-2B) */}
      <section className="rounded-2xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] p-5 flex flex-wrap items-center justify-between gap-4">
        <div className="space-y-1">
          <div className="flex items-center gap-2">
            <Cpu className="h-4 w-4 text-sky-500" />
            <h2 className="text-sm font-bold text-slate-900 dark:text-white">
              OCR VLM Fallback (Qwen3-VL-2B)
            </h2>
          </div>
          <p className="text-xs text-slate-500 dark:text-slate-400">
            Relit automatiquement les bulles suspectes ou à faible confiance avec Qwen3-VL-2B (max 40 bulles/chapitre).
            {!vlmOcrAvailable && (
              <span className="ml-1 text-amber-600 dark:text-amber-400 font-medium">
                (Modèle Qwen3-VL-2B ou mmproj manquant dans models/ocr_bench/)
              </span>
            )}
          </p>
        </div>
        <button
          type="button"
          disabled={!vlmOcrAvailable || savingVlmFallback}
          onClick={() => {
            const next = !Boolean(settings.vlm_ocr_fallback);
            setSavingVlmFallback(true);
            void (async () => {
              try {
                const res = await updateSettings({ vlm_ocr_fallback: next });
                applySettingsPayload(res);
                onNotify(
                  'OCR VLM Fallback',
                  next ? 'Activé pour les prochains OCR.' : 'Désactivé.',
                  'success'
                );
              } catch (err) {
                onNotify(
                  'Erreur réglage',
                  err instanceof Error ? err.message : 'Impossible de mettre à jour ce réglage.',
                  'error'
                );
              } finally {
                setSavingVlmFallback(false);
              }
            })();
          }}
          className={`inline-flex items-center gap-2 px-4 py-2 rounded-xl text-xs font-semibold border transition-colors disabled:opacity-50 ${
            settings.vlm_ocr_fallback
              ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-700 dark:text-emerald-300'
              : 'border-slate-200 dark:border-[#23293a] bg-slate-100 dark:bg-[#0f131f] text-slate-600 dark:text-slate-300'
          }`}
        >
          {savingVlmFallback && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
          <span>{settings.vlm_ocr_fallback ? 'Activé' : 'Désactivé'}</span>
        </button>
      </section>

      {/* Section 1b: Modèle Glossaire (NER) */}
      <section className="rounded-2xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Sparkles className="h-4 w-4 text-violet-500" />
            <h2 className="text-sm font-bold text-slate-900 dark:text-white">
              Modèle Glossaire (NER)
            </h2>
          </div>
          <span
            className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[11px] font-semibold ${
              resolvedNerModel
                ? 'bg-emerald-500/15 text-emerald-600 dark:text-emerald-300'
                : 'bg-amber-500/15 text-amber-600 dark:text-amber-300'
            }`}
          >
            <span
              className={`h-1.5 w-1.5 rounded-full ${
                resolvedNerModel ? 'bg-emerald-500' : 'bg-amber-500'
              }`}
            />
            {(() => {
              if (!resolvedNerModel) return 'Aucun modèle NER détecté';
              const match = availableNerModels.find((m) => m.filename === resolvedNerModel);
              if (match?.engine === 'gliner') {
                return `Actif · ${match.model_key || resolvedNerModel.replace('gliner:', '')} · 0s swap`;
              }
              return `Actif · ${resolvedNerModel}`;
            })()}
          </span>
        </div>

        <p className="text-xs text-slate-500 dark:text-slate-400">
          GLiNER tourne sur CPU sans décharger Hy-MT3 (0s de swap) avec routage automatique multilingue (KR/ZH → GLiNER Multi). Le changement est immédiat.
        </p>

        {(() => {
          const glinerModels = availableNerModels.filter((m) => m.engine === 'gliner');
          const currentVal = settings.ner_model || 'auto';
          const handleSelectNer = async (nextModel: string) => {
            if (savingNerModel || nextModel === currentVal) return;
            setSavingNerModel(true);
            try {
              const res = await updateSettings({ ner_model: nextModel });
              applySettingsPayload(res);
              onNotify(
                'Modèle NER enregistré',
                nextModel === 'auto'
                  ? `Mode Auto actif (${res.resolved_ner_model || 'aucun modèle détecté'}).`
                  : `Modèle NER défini sur ${nextModel.replace('gliner:', '')}.`,
                'success'
              );
            } catch (err) {
              onNotify(
                'Erreur modèle NER',
                err instanceof Error ? err.message : 'Impossible de sauvegarder le modèle NER.',
                'error'
              );
            } finally {
              setSavingNerModel(false);
            }
          };

          const cardMeta: Record<string, { title: string; subtitle: string; badge: string }> = {
            'gliner_large-v2.1': {
              title: 'GLiNER Large v2.1',
              subtitle: 'Précision max · 89% recall · EN + Auto-Multi',
              badge: 'Recommandé',
            },
            'gliner_medium-v2.1': {
              title: 'GLiNER Medium v2.1',
              subtitle: 'Ultra-rapide · ~4.7s/ch · Léger en RAM',
              badge: 'Rapide',
            },
            'gliner_multi-v2.1': {
              title: 'GLiNER Multi v2.1',
              subtitle: 'Multilingue natif · KR / ZH / EN',
              badge: 'Multi',
            },
          };

          return (
            <div className="space-y-3">
              {glinerModels.length > 0 && (
                <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
                  {glinerModels.map((m) => {
                    const key = m.model_key || m.filename.replace('gliner:', '');
                    const meta = cardMeta[key] || {
                      title: key,
                      subtitle: 'CPU · 0s swap',
                      badge: 'GLiNER',
                    };
                    const isSelected =
                      currentVal === m.filename ||
                      (currentVal === 'auto' && resolvedNerModel === m.filename);
                    return (
                      <button
                        key={m.filename}
                        type="button"
                        disabled={savingNerModel}
                        onClick={() => void handleSelectNer(m.filename)}
                        className={`text-left rounded-xl border p-3.5 transition-all disabled:opacity-60 ${
                          isSelected
                            ? 'border-violet-500 bg-violet-500/10 ring-1 ring-violet-500/30'
                            : 'border-slate-200 dark:border-[#23293a] bg-slate-50/70 dark:bg-[#0f131f] hover:border-violet-400/50'
                        }`}
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="text-xs font-bold text-slate-900 dark:text-white truncate">
                            {meta.title}
                          </span>
                          {isSelected ? (
                            <span className="shrink-0 inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-semibold bg-violet-600 text-white">
                              ✓ Actif
                            </span>
                          ) : (
                            <span className="shrink-0 px-2 py-0.5 rounded-full text-[10px] font-medium bg-slate-200/70 dark:bg-[#1a2030] text-slate-600 dark:text-slate-300">
                              {meta.badge}
                            </span>
                          )}
                        </div>
                        <p className="text-[11px] text-slate-500 dark:text-slate-400 mt-1.5 leading-relaxed">
                          {meta.subtitle}
                        </p>
                        <div className="flex items-center justify-between mt-2.5 text-[11px] font-mono-tabular">
                          <span className="text-emerald-600 dark:text-emerald-400 font-medium">
                            0s swap · CPU
                          </span>
                          <span className="text-slate-500 dark:text-slate-400">
                            {formatMb(m.size_mb)}
                          </span>
                        </div>
                      </button>
                    );
                  })}
                </div>
              )}

              <div className="flex flex-wrap items-center justify-between gap-2 pt-1 border-t border-slate-100 dark:border-[#1d2233]">
                <div className="flex items-center gap-2 text-[11px] text-slate-500 dark:text-slate-400">
                  <span>Mode :</span>
                  <button
                    type="button"
                    disabled={savingNerModel}
                    onClick={() => void handleSelectNer('auto')}
                    className={`px-2.5 py-1 rounded-md text-[11px] font-medium transition-colors ${
                      currentVal === 'auto'
                        ? 'bg-violet-600 text-white'
                        : 'bg-slate-100 dark:bg-[#1a2030] text-slate-600 dark:text-slate-300 hover:bg-slate-200 dark:hover:bg-[#23293a]'
                    }`}
                  >
                    Auto (recommandé)
                  </button>
                </div>
              </div>
            </div>
          );
        })()}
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

        {/* Detailed Storage Breakdown & Safe Disk Reclaim (FEAT-07) */}
        {diskUsage?.breakdown && (
          <div className="pt-3 border-t border-slate-200 dark:border-[#23293a] space-y-3">
            <div className="flex items-center justify-between gap-2">
              <div className="text-xs font-bold text-slate-900 dark:text-white">
                Détail du stockage
              </div>
              <div className="text-[11px] font-mono-tabular text-slate-500 dark:text-slate-400">
                Total suivi : {formatBytes(diskUsage.breakdown.total_tracked_bytes)}
              </div>
            </div>

            <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5 text-[11px]">
              <div className="rounded-lg border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0f131f] p-2.5">
                <div className="text-slate-500 dark:text-slate-400">captures/</div>
                <div className="font-bold font-mono-tabular text-slate-900 dark:text-white mt-0.5">
                  {formatBytes(diskUsage.breakdown.captures.bytes)}
                </div>
                <div className="text-[10px] text-amber-600 dark:text-amber-300 font-mono-tabular">
                  {diskUsage.breakdown.captures.compactable_chapters > 0
                    ? `${formatBytes(diskUsage.breakdown.captures.reclaimable_raw_bytes)} brut récup.`
                    : 'Compact'}
                </div>
              </div>

              <div className="rounded-lg border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0f131f] p-2.5">
                <div className="text-slate-500 dark:text-slate-400">models_ov/ov_cache/</div>
                <div className="font-bold font-mono-tabular text-slate-900 dark:text-white mt-0.5">
                  {formatBytes(diskUsage.breakdown.ov_cache.bytes)}
                </div>
                <div className="text-[10px] text-amber-600 dark:text-amber-300 font-mono-tabular">
                  {diskUsage.breakdown.ov_cache.dead_cl_cache_count} .cl_cache ({formatBytes(diskUsage.breakdown.ov_cache.dead_cl_cache_bytes)})
                </div>
              </div>

              <div className="rounded-lg border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0f131f] p-2.5">
                <div className="text-slate-500 dark:text-slate-400">auto_dataset/</div>
                <div className="font-bold font-mono-tabular text-slate-900 dark:text-white mt-0.5">
                  {formatBytes(diskUsage.breakdown.auto_dataset.bytes)}
                </div>
                <div className="text-[10px] text-slate-400 font-mono-tabular">
                  {diskUsage.breakdown.auto_dataset.files} fichier(s)
                </div>
              </div>

              <div className="rounded-lg border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0f131f] p-2.5">
                <div className="text-slate-500 dark:text-slate-400">training_dataset/</div>
                <div className="font-bold font-mono-tabular text-slate-900 dark:text-white mt-0.5">
                  {formatBytes(diskUsage.breakdown.training_dataset.bytes)}
                </div>
                <div className="text-[10px] text-slate-400 font-mono-tabular">
                  {diskUsage.breakdown.training_dataset.files} fichier(s)
                </div>
              </div>

              <div className="rounded-lg border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0f131f] p-2.5">
                <div className="text-slate-500 dark:text-slate-400">jobs_state.json</div>
                <div className="font-bold font-mono-tabular text-slate-900 dark:text-white mt-0.5">
                  {formatBytes(diskUsage.breakdown.jobs_state.bytes)}
                </div>
                <div className="text-[10px] text-slate-400 font-mono-tabular">
                  {diskUsage.breakdown.jobs_state.exists ? 'Actif' : 'Absent'}
                </div>
              </div>

              <div className="rounded-lg border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0f131f] p-2.5">
                <div className="text-slate-500 dark:text-slate-400">thumbs_cache</div>
                <div className="font-bold font-mono-tabular text-slate-900 dark:text-white mt-0.5">
                  {formatBytes(diskUsage.breakdown.thumbs_cache.bytes)}
                </div>
                <div className="text-[10px] text-slate-400 font-mono-tabular">
                  {diskUsage.breakdown.thumbs_cache.files} miniature(s)
                </div>
              </div>

              <div className="rounded-lg border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0f131f] p-2.5 col-span-2">
                <div className="text-slate-500 dark:text-slate-400">tm_cache.json</div>
                <div className="font-bold font-mono-tabular text-slate-900 dark:text-white mt-0.5">
                  {formatBytes(diskUsage.breakdown.tm_cache.bytes)}
                </div>
                <div className="text-[10px] text-slate-400 font-mono-tabular">
                  {diskUsage.breakdown.tm_cache.entries} entrée(s) · modèles FP16 &amp; .blob préservés
                </div>
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                disabled={compactBusy}
                onClick={() => void handlePreviewCompactVaults()}
                className="inline-flex items-center gap-1.5 px-3 py-2 text-xs font-semibold rounded-lg border border-sky-500/40 bg-sky-500/10 text-sky-700 dark:text-sky-300 hover:bg-sky-500/20 disabled:opacity-50"
              >
                {compactBusy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Archive className="h-3.5 w-3.5" />}
                <span>Compacter les vaults</span>
              </button>

              <button
                type="button"
                disabled={pruneOvBusy}
                onClick={() => void handlePreviewPruneOvCache()}
                className="inline-flex items-center gap-1.5 px-3 py-2 text-xs font-semibold rounded-lg border border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-300 hover:bg-amber-500/20 disabled:opacity-50"
              >
                {pruneOvBusy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Trash2 className="h-3.5 w-3.5" />}
                <span>Nettoyer cache GPU OpenVINO mort</span>
              </button>
            </div>

            {compactPreview && (
              <div className="rounded-xl border border-sky-500/35 bg-sky-500/10 p-3 text-xs flex flex-wrap items-center justify-between gap-2">
                <div className="text-sky-900 dark:text-sky-100">
                  <strong>Aperçu compaction :</strong> {compactPreview.chapters_count} chapitre(s) avec{' '}
                  {compactPreview.redundant_files ?? 0} image(s) brute(s) dupliquée(s) (~
                  {formatBytes(compactPreview.reclaimable_bytes)} récupérables).{' '}
                  <span className="opacity-80">Préserve cover.*, prepared/, translated/.</span>
                </div>
                <div className="flex items-center gap-2 shrink-0">
                  <button
                    type="button"
                    onClick={() => setCompactPreview(null)}
                    className="px-2.5 py-1 rounded-md border border-slate-300 dark:border-[#2a3146] text-slate-700 dark:text-slate-200 hover:bg-white/60 dark:hover:bg-[#1a2030]"
                  >
                    Annuler
                  </button>
                  <button
                    type="button"
                    disabled={compactBusy || compactPreview.chapters_count === 0}
                    onClick={() => void handleConfirmCompactVaults()}
                    className="px-3 py-1 rounded-md bg-sky-600 hover:bg-sky-500 text-white font-semibold disabled:opacity-50"
                  >
                    Confirmer
                  </button>
                </div>
              </div>
            )}

            {pruneOvPreview && (
              <div className="rounded-xl border border-amber-500/35 bg-amber-500/10 p-3 text-xs flex flex-wrap items-center justify-between gap-2">
                <div className="text-amber-900 dark:text-amber-100">
                  <strong>Aperçu cache OpenVINO :</strong> {pruneOvPreview.removed_files} fichier(s){' '}
                  <code className="font-mono-tabular">.cl_cache</code> morts (
                  {formatBytes(pruneOvPreview.freed_bytes)}).{' '}
                  <span className="opacity-80">Ne touche ni .xml, ni .bin, ni .blob.</span>
                </div>
                <div className="flex items-center gap-2 shrink-0">
                  <button
                    type="button"
                    onClick={() => setPruneOvPreview(null)}
                    className="px-2.5 py-1 rounded-md border border-slate-300 dark:border-[#2a3146] text-slate-700 dark:text-slate-200 hover:bg-white/60 dark:hover:bg-[#1a2030]"
                  >
                    Annuler
                  </button>
                  <button
                    type="button"
                    disabled={pruneOvBusy || pruneOvPreview.removed_files === 0}
                    onClick={() => void handleConfirmPruneOvCache()}
                    className="px-3 py-1 rounded-md bg-amber-600 hover:bg-amber-500 text-white font-semibold disabled:opacity-50"
                  >
                    Confirmer
                  </button>
                </div>
              </div>
            )}
          </div>
        )}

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

      {/* Section 4: Sauvegarde (Backup ZIP) */}
      <section className="rounded-2xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] p-5 space-y-4">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
          <div className="space-y-1.5">
            <div className="flex items-center gap-2">
              <Archive className="h-4 w-4 text-indigo-400" />
              <h2 className="text-sm font-bold text-slate-900 dark:text-white">
                Sauvegarde
              </h2>
            </div>
            <p className="text-xs text-slate-500 dark:text-slate-400">
              Archive ZIP légère avec empreintes SHA-256 (<code className="font-mono-tabular">manifest.json</code>).
            </p>
            <div className="text-[11px] text-slate-500 dark:text-slate-400 space-y-0.5">
              <div>
                <span className="font-semibold text-emerald-600 dark:text-emerald-400">Inclus :</span>{' '}
                <code className="font-mono-tabular">.vault_key</code>,{' '}
                <code className="font-mono-tabular">settings.json</code>,{' '}
                <code className="font-mono-tabular">glossary.json</code>,{' '}
                <code className="font-mono-tabular">glossaries/</code> (public + privé),{' '}
                <code className="font-mono-tabular">catalog_tags.json</code>,{' '}
                <code className="font-mono-tabular">discover_sources.json</code>,{' '}
                <code className="font-mono-tabular">chapters_index.json</code>,{' '}
                <code className="font-mono-tabular">library_series.json</code>,{' '}
                <code className="font-mono-tabular">reading_state.json</code>.
              </div>
              <div>
                <span className="font-semibold text-rose-500">Exclus :</span>{' '}
                captures (<code className="font-mono-tabular">data/captures/</code>), datasets et modèles (<code className="font-mono-tabular">models/</code>, <code className="font-mono-tabular">models_ov/</code>).
              </div>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2 shrink-0">
            <button
              type="button"
              disabled={downloadingBackup}
              onClick={() => void handleDownloadBackup()}
              className="inline-flex items-center justify-center gap-2 px-4 py-2.5 text-xs font-semibold rounded-xl bg-indigo-600 hover:bg-indigo-500 text-white shadow-xs disabled:opacity-60 whitespace-nowrap"
            >
              {downloadingBackup ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <Download className="h-4 w-4" />
              )}
              <span>{downloadingBackup ? 'Préparation…' : 'Télécharger la sauvegarde (.zip)'}</span>
            </button>
            <label className="inline-flex items-center justify-center gap-2 px-4 py-2.5 text-xs font-semibold rounded-xl border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0f131f] text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-[#1a2030] cursor-pointer whitespace-nowrap">
              {verifyingBackup ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <Upload className="h-4 w-4" />
              )}
              <span>{verifyingBackup ? 'Vérification…' : 'Restaurer une sauvegarde (.zip)'}</span>
              <input
                type="file"
                accept=".zip,application/zip"
                className="hidden"
                onChange={(e) => {
                  const file = e.target.files?.[0];
                  e.target.value = '';
                  if (!file) return;
                  setVerifyingBackup(true);
                  setBackupVerify(null);
                  setBackupFile(file);
                  void (async () => {
                    try {
                      const res = await verifyBackupZip(file);
                      setBackupVerify(res);
                      onNotify(
                        'Sauvegarde vérifiée',
                        `${res.file_count} fichier(s) prêts à restaurer.`,
                        'info'
                      );
                    } catch (err) {
                      setBackupFile(null);
                      onNotify(
                        'Archive invalide',
                        err instanceof Error ? err.message : 'Vérification échouée.',
                        'error'
                      );
                    } finally {
                      setVerifyingBackup(false);
                    }
                  })();
                }}
              />
            </label>
          </div>
        </div>
        {backupVerify && backupFile && (
          <div className="rounded-xl border border-emerald-500/30 bg-emerald-500/10 p-3 flex flex-wrap items-center justify-between gap-3 text-xs">
            <div className="text-emerald-800 dark:text-emerald-200">
              <strong>{backupFile.name}</strong> — {backupVerify.file_count} fichier(s) vérifié(s). Confirmer la restauration ?
            </div>
            <div className="flex items-center gap-2">
              <button
                type="button"
                disabled={restoringBackup}
                onClick={() => {
                  setRestoringBackup(true);
                  void (async () => {
                    try {
                      const res = await restoreBackupZip(backupFile);
                      setBackupVerify(null);
                      setBackupFile(null);
                      onNotify(
                        'Restauration terminée',
                        `${res.restored_count} fichier(s) restauré(s).`,
                        'success'
                      );
                      await loadAll();
                    } catch (err) {
                      onNotify(
                        'Erreur restauration',
                        err instanceof Error ? err.message : 'Restauration échouée.',
                        'error'
                      );
                    } finally {
                      setRestoringBackup(false);
                    }
                  })();
                }}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white font-semibold disabled:opacity-60"
              >
                {restoringBackup ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Check className="h-3.5 w-3.5" />}
                <span>Confirmer la restauration</span>
              </button>
              <button
                type="button"
                onClick={() => {
                  setBackupVerify(null);
                  setBackupFile(null);
                }}
                className="px-2.5 py-1.5 rounded-lg border border-slate-300 dark:border-[#23293a] text-slate-600 dark:text-slate-300 hover:bg-black/5"
              >
                Annuler
              </button>
            </div>
          </div>
        )}
      </section>

      {/* Section 5: Cache Mémoire de Traduction (TM Cache Manager) */}
      <section className="rounded-2xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Database className="h-4 w-4 text-violet-500" />
            <h2 className="text-sm font-bold text-slate-900 dark:text-white">
              Cache Mémoire de Traduction
            </h2>
          </div>
          <button
            type="button"
            disabled={tmLoading}
            onClick={() => void loadTmCache()}
            className="inline-flex items-center gap-1.5 px-2.5 py-1.5 text-[11px] font-medium rounded-lg border border-slate-200 dark:border-[#23293a] text-slate-600 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-[#1a2030] disabled:opacity-50"
          >
            <RefreshCw className={`h-3 w-3 ${tmLoading ? 'animate-spin' : ''}`} />
            <span>Actualiser</span>
          </button>
        </div>

        <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5 text-[11px]">
          <div className="rounded-lg border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0f131f] p-2.5">
            <div className="text-slate-500 dark:text-slate-400">Entrées</div>
            <div className="text-base font-bold font-mono-tabular text-slate-900 dark:text-white mt-0.5">
              {tmData?.total ?? 0}
            </div>
          </div>
          <div className="rounded-lg border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0f131f] p-2.5">
            <div className="text-slate-500 dark:text-slate-400">Taille</div>
            <div className="text-base font-bold font-mono-tabular text-slate-900 dark:text-white mt-0.5">
              {formatBytes(tmData?.size_bytes ?? 0)}
            </div>
          </div>
          <div className="rounded-lg border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0f131f] p-2.5">
            <div className="text-slate-500 dark:text-slate-400">Legacy (non tagué)</div>
            <div className="text-base font-bold font-mono-tabular text-amber-600 dark:text-amber-300 mt-0.5">
              {tmData?.legacy_untagged_count ?? 0}
            </div>
          </div>
          <div className="rounded-lg border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0f131f] p-2.5">
            <div className="text-slate-500 dark:text-slate-400">Modèles</div>
            <div className="text-base font-bold font-mono-tabular text-slate-900 dark:text-white mt-0.5">
              {tmData ? Object.keys(tmData.models).length : 0}
            </div>
          </div>
        </div>

        {/* Search & Model Filter & Purge Controls */}
        <div className="flex flex-col sm:flex-row gap-2">
          <div className="relative flex-1">
            <Search className="h-3.5 w-3.5 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
            <input
              type="text"
              value={tmQuery}
              onChange={(e) => setTmQuery(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') void handleTmSearchSubmit();
              }}
              placeholder="Rechercher clé, texte source ou traduction arabe…"
              className="w-full pl-8 pr-3 py-2 text-xs rounded-lg border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0f131f] text-slate-900 dark:text-white"
            />
          </div>
          <select
            value={tmModelFilter}
            onChange={(e) => void handleTmModelChange(e.target.value)}
            className="px-2.5 py-2 text-xs rounded-lg border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0f131f] text-slate-900 dark:text-white"
          >
            <option value="">Tous les modèles</option>
            <option value="__legacy__">
              Legacy ({tmData?.legacy_untagged_count ?? 0})
            </option>
            {tmData &&
              Object.entries(tmData.models).map(([m, count]) => (
                <option key={m} value={m}>
                  {m} ({count})
                </option>
              ))}
          </select>
          <button
            type="button"
            disabled={tmLoading}
            onClick={() => void handleTmSearchSubmit()}
            className="px-3 py-2 text-xs font-semibold rounded-lg bg-slate-900 dark:bg-slate-100 text-white dark:text-slate-900 hover:opacity-90 disabled:opacity-50"
          >
            Filtrer
          </button>
        </div>

        <div className="flex flex-wrap items-center gap-2 text-[11px]">
          {tmModelFilter && tmModelFilter !== '__legacy__' && (
            <button
              type="button"
              disabled={tmPurging}
              onClick={() => setTmPurgeConfirm({ mode: 'model', model: tmModelFilter })}
              className="px-2.5 py-1.5 rounded-lg border border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-300 font-semibold hover:bg-amber-500/20 disabled:opacity-50"
            >
              Purger ce modèle ({tmModelFilter})
            </button>
          )}
          <button
            type="button"
            disabled={tmPurging || (tmData?.legacy_untagged_count ?? 0) === 0}
            onClick={() => setTmPurgeConfirm({ mode: 'legacy' })}
            className="px-2.5 py-1.5 rounded-lg border border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-300 font-semibold hover:bg-amber-500/20 disabled:opacity-50"
          >
            Purger legacy ({tmData?.legacy_untagged_count ?? 0})
          </button>
          <button
            type="button"
            disabled={tmPurging || (tmData?.total ?? 0) === 0}
            onClick={() => setTmPurgeConfirm({ mode: 'all' })}
            className="px-2.5 py-1.5 rounded-lg border border-rose-500/40 bg-rose-500/10 text-rose-600 dark:text-rose-300 font-semibold hover:bg-rose-500/20 disabled:opacity-50"
          >
            Tout vider
          </button>
        </div>

        {tmPurgeConfirm && (
          <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-3 text-xs flex flex-wrap items-center justify-between gap-2">
            <div className="text-rose-900 dark:text-rose-100">
              {tmPurgeConfirm.mode === 'all'
                ? `Supprimer toutes les ${tmData?.total ?? 0} entrées du cache TM ?`
                : tmPurgeConfirm.mode === 'legacy'
                  ? `Supprimer toutes les ${tmData?.legacy_untagged_count ?? 0} entrées legacy (non taguées) ?`
                  : `Supprimer toutes les entrées du modèle "${tmPurgeConfirm.model}" ?`}
            </div>
            <div className="flex items-center gap-2 shrink-0">
              <button
                type="button"
                onClick={() => setTmPurgeConfirm(null)}
                className="px-2.5 py-1 rounded-md border border-slate-300 dark:border-[#2a3146] text-slate-700 dark:text-slate-200 hover:bg-white/60 dark:hover:bg-[#1a2030]"
              >
                Annuler
              </button>
              <button
                type="button"
                disabled={tmPurging}
                onClick={() => void handleConfirmTmPurge()}
                className="inline-flex items-center gap-1 px-3 py-1 rounded-md bg-rose-600 hover:bg-rose-500 text-white font-semibold disabled:opacity-50"
              >
                {tmPurging && <Loader2 className="h-3 w-3 animate-spin" />}
                <span>Confirmer</span>
              </button>
            </div>
          </div>
        )}

        {/* Paginated Entry List */}
        <div className="rounded-xl border border-slate-200 dark:border-[#23293a] divide-y divide-slate-200 dark:divide-[#23293a] max-h-96 overflow-y-auto text-xs">
          {tmLoading && !tmData ? (
            <div className="flex items-center justify-center py-8 text-slate-400 gap-2">
              <Loader2 className="h-4 w-4 animate-spin" />
              <span>Chargement du cache…</span>
            </div>
          ) : !tmData || tmData.entries.length === 0 ? (
            <div className="py-8 text-center text-slate-400">
              Aucune entrée trouvée.
            </div>
          ) : (
            tmData.entries.map((entry) => (
              <div
                key={entry.key}
                className="p-3 flex items-start justify-between gap-3 hover:bg-slate-50 dark:hover:bg-[#0f131f]"
              >
                <div className="min-w-0 flex-1 space-y-1">
                  <div className="flex flex-wrap items-center gap-1.5 text-[10px]">
                    <span className="font-mono-tabular px-1.5 py-0.5 rounded bg-slate-200/70 dark:bg-[#1a2030] text-slate-600 dark:text-slate-300">
                      {entry.key}
                    </span>
                    {entry.legacy ? (
                      <span className="px-1.5 py-0.5 rounded bg-amber-500/15 text-amber-700 dark:text-amber-300 font-semibold">
                        Legacy
                      </span>
                    ) : (
                      <span className="px-1.5 py-0.5 rounded bg-violet-500/15 text-violet-700 dark:text-violet-300 font-semibold">
                        {entry.model}
                      </span>
                    )}
                    {entry.lang && (
                      <span className="uppercase font-mono-tabular px-1.5 py-0.5 rounded bg-slate-200/70 dark:bg-[#1a2030] text-slate-500">
                        {entry.lang}
                      </span>
                    )}
                    {entry.updated_at && (
                      <span className="font-mono-tabular text-slate-400">{entry.updated_at}</span>
                    )}
                  </div>
                  {entry.src && (
                    <div className="text-slate-600 dark:text-slate-300 truncate">{entry.src}</div>
                  )}
                  <div dir="rtl" className="text-right font-medium text-slate-900 dark:text-white break-words">
                    {entry.ar}
                  </div>
                </div>
                <button
                  type="button"
                  title="Supprimer cette entrée"
                  disabled={tmDeletingKey === entry.key}
                  onClick={() => void handleDeleteTmEntry(entry.key)}
                  className="p-1.5 rounded-lg text-slate-400 hover:text-rose-500 hover:bg-rose-500/10 disabled:opacity-50 shrink-0"
                >
                  {tmDeletingKey === entry.key ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <Trash2 className="h-3.5 w-3.5" />
                  )}
                </button>
              </div>
            ))
          )}
        </div>

        {/* Pagination Controls */}
        {tmData && tmData.filtered_total > TM_PAGE_SIZE && (
          <div className="flex items-center justify-between text-[11px] text-slate-500 dark:text-slate-400 font-mono-tabular">
            <span>
              {tmOffset + 1}–{Math.min(tmOffset + TM_PAGE_SIZE, tmData.filtered_total)} sur{' '}
              {tmData.filtered_total}
            </span>
            <div className="flex items-center gap-2">
              <button
                type="button"
                disabled={tmLoading || tmOffset === 0}
                onClick={() => void handleTmPageChange(tmOffset - TM_PAGE_SIZE)}
                className="px-2.5 py-1 rounded border border-slate-200 dark:border-[#23293a] hover:bg-slate-50 dark:hover:bg-[#1a2030] disabled:opacity-40"
              >
                Précédent
              </button>
              <button
                type="button"
                disabled={tmLoading || tmOffset + TM_PAGE_SIZE >= tmData.filtered_total}
                onClick={() => void handleTmPageChange(tmOffset + TM_PAGE_SIZE)}
                className="px-2.5 py-1 rounded border border-slate-200 dark:border-[#23293a] hover:bg-slate-50 dark:hover:bg-[#1a2030] disabled:opacity-40"
              >
                Suivant
              </button>
            </div>
          </div>
        )}
      </section>

      {/* Section 6: Google Drive */}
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
          onClick={() => setPreviewOpen(false)}
          className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/60 backdrop-blur-xs"
        >
          <div
            onClick={(e) => e.stopPropagation()}
            className="w-full max-w-2xl max-h-[85vh] flex flex-col rounded-2xl border border-slate-200 dark:border-[#2a3146] bg-white dark:bg-[#131722] shadow-2xl overflow-hidden"
          >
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
                                {item.series ? `${cleanSeriesDisplayName(item.series)} — ` : ''}{cleanChapterDisplayName(item.chapter || item.title)}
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
                                {item.series ? `${cleanSeriesDisplayName(item.series)} — ` : ''}{cleanChapterDisplayName(item.chapter || item.title)}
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
