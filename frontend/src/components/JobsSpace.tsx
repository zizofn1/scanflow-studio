import { useEffect, useMemo, useState } from 'react';
import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  Clock,
  Download,
  Languages,
  Pause,
  Play,
  Square,
  Trash2,
  XCircle,
} from 'lucide-react';
import {
  cancelPipelineJob,
  clearDoneJobs,
  pausePipelineJob,
  resumePipelineJob,
} from '../services/api';
import { cleanChapterDisplayName } from '../utils/chapterHelpers';

interface JobsSpaceProps {
  jobs: Array<Record<string, unknown>>;
  onRefreshJobs: () => Promise<void>;
  onNotify: (title: string, message: string, tone?: 'info' | 'success' | 'warning' | 'error') => void;
}

const ACTIVE_STATUSES = new Set(['running', 'paused', 'interrupted', 'queued']);

const STEP_LABELS: Record<string, string> = {
  download: 'DL',
  ocr: 'OCR',
  glossary: 'Glossaire',
  translate: 'Trad',
  typeset: 'Typeset',
};
const STEP_ORDER = ['download', 'ocr', 'glossary', 'translate', 'typeset'];

function formatJobElapsed(totalSeconds: number): string {
  const s = Math.max(0, Math.floor(totalSeconds));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const rem = s % 60;
  if (h > 0) {
    return `${h}h ${String(m).padStart(2, '0')}m ${String(rem).padStart(2, '0')}s`;
  }
  return `${String(m).padStart(2, '0')}:${String(rem).padStart(2, '0')}`;
}

function formatCompactStepTime(seconds: number): string {
  const s = Math.max(0, seconds);
  if (s >= 60) {
    const m = Math.floor(s / 60);
    const rem = Math.round(s % 60);
    return rem > 0 ? `${m}m ${rem}s` : `${m}m`;
  }
  return `${Math.round(s)}s`;
}

function getOrderedStepTimings(raw: unknown): Array<[string, number]> {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return [];
  const entries = Object.entries(raw as Record<string, unknown>)
    .map(([k, v]) => [k, Number(v)] as [string, number])
    .filter(([, v]) => Number.isFinite(v) && v >= 0);
  entries.sort(([a], [b]) => {
    const ia = STEP_ORDER.indexOf(a);
    const ib = STEP_ORDER.indexOf(b);
    if (ia === -1 && ib === -1) return a.localeCompare(b);
    if (ia === -1) return 1;
    if (ib === -1) return -1;
    return ia - ib;
  });
  return entries;
}

function getFrozenElapsed(j: Record<string, unknown>): number {
  const e1 = Number(j.elapsed_s);
  if (Number.isFinite(e1) && e1 > 0) return e1;
  const e2 = Number(j.elapsed_sec);
  if (Number.isFinite(e2) && e2 > 0) return e2;
  const s = Number(j.started_at);
  const f = Number(j.finished_at);
  if (Number.isFinite(s) && Number.isFinite(f) && s > 0 && f >= s) {
    return Math.round((f - s) * 10) / 10;
  }
  return 0;
}

export function JobsSpace({ jobs, onRefreshJobs, onNotify }: JobsSpaceProps) {
  const [subTab, setSubTab] = useState<'translation' | 'download'>('translation');
  const [busyId, setBusyId] = useState<string | null>(null);
  const [nowSec, setNowSec] = useState<number>(() => Date.now() / 1000);

  const hasRunning = useMemo(
    () => jobs.some((j) => String(j.status || '') === 'running'),
    [jobs]
  );

  useEffect(() => {
    if (!hasRunning) return;
    setNowSec(Date.now() / 1000);
    const id = setInterval(() => {
      setNowSec(Date.now() / 1000);
    }, 1000);
    return () => clearInterval(id);
  }, [hasRunning]);

  const { downloadJobs, translationJobs, activeCount } = useMemo(() => {
    const dl: Array<Record<string, unknown>> = [];
    const tr: Array<Record<string, unknown>> = [];
    let active = 0;
    for (const j of jobs) {
      const cat = String(j.category || (j.kind === 'download' ? 'download' : 'translation'));
      if (ACTIVE_STATUSES.has(String(j.status || ''))) active += 1;
      if (cat === 'download') dl.push(j);
      else tr.push(j);
    }
    return { downloadJobs: dl, translationJobs: tr, activeCount: active };
  }, [jobs]);

  const currentList = subTab === 'download' ? downloadJobs : translationJobs;
  const activeJobs = currentList.filter((j) => ACTIVE_STATUSES.has(String(j.status || '')));
  const finishedJobs = currentList.filter((j) => !ACTIVE_STATUSES.has(String(j.status || '')));

  const handleAction = async (jid: string, action: 'pause' | 'resume' | 'cancel') => {
    setBusyId(jid);
    try {
      if (action === 'pause') await pausePipelineJob(jid);
      else if (action === 'resume') await resumePipelineJob(jid);
      else await cancelPipelineJob(jid);
      await onRefreshJobs();
    } catch (err) {
      onNotify('Action impossible', err instanceof Error ? err.message : 'Erreur', 'error');
    } finally {
      setBusyId(null);
    }
  };

  const renderStatusBadge = (status: string) => {
    if (status === 'running') {
      return (
        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-emerald-500/15 text-emerald-400 text-[10px] font-bold">
          <span className="h-1.5 w-1.5 rounded-full bg-emerald-400 animate-pulse" />
          En cours
        </span>
      );
    }
    if (status === 'paused') {
      return (
        <span className="px-2 py-0.5 rounded-full bg-amber-500/15 text-amber-400 text-[10px] font-bold">
          En pause
        </span>
      );
    }
    if (status === 'interrupted') {
      return (
        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-orange-500/15 text-orange-400 text-[10px] font-bold">
          <AlertTriangle className="h-3 w-3" />
          Interrompu
        </span>
      );
    }
    if (status === 'queued') {
      return (
        <span className="px-2 py-0.5 rounded-full bg-sky-500/15 text-sky-400 text-[10px] font-bold">
          En file
        </span>
      );
    }
    if (status === 'done') {
      return (
        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-indigo-500/15 text-indigo-400 text-[10px] font-bold">
          <CheckCircle2 className="h-3 w-3" />
          Terminé
        </span>
      );
    }
    if (status === 'cancelled') {
      return (
        <span className="px-2 py-0.5 rounded-full bg-slate-500/15 text-slate-400 text-[10px] font-bold">
          Annulé
        </span>
      );
    }
    return (
      <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-rose-500/15 text-rose-400 text-[10px] font-bold">
        <XCircle className="h-3 w-3" />
        Erreur
      </span>
    );
  };

  return (
    <div className="space-y-6">
      {/* Header + 2 Onglets */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div>
          <h1 className="text-xl sm:text-2xl font-bold tracking-tight text-slate-900 dark:text-white flex items-center gap-2">
            <Activity className="h-5 w-5 text-indigo-500" aria-hidden="true" />
            <span>Suivi &amp; Contrôle (Persistant)</span>
            {activeCount > 0 && (
              <span className="px-2 py-0.5 rounded-full text-xs font-mono-tabular bg-emerald-500/15 text-emerald-400">
                {activeCount} actif(s)
              </span>
            )}
          </h1>
          <p className="text-xs sm:text-sm text-slate-500 dark:text-slate-400 mt-0.5">
            Sauvegardé dans <code className="font-mono-tabular">data/jobs_state.json</code> — survit aux coupures et redémarrages.
          </p>
        </div>

        <div
          role="tablist"
          aria-label="Onglets Suivi"
          className="inline-flex p-1 rounded-xl bg-slate-200/75 dark:bg-[#131722] border border-slate-200 dark:border-[#23293a] self-start sm:self-auto"
        >
          <button
            type="button"
            role="tab"
            aria-selected={subTab === 'download'}
            onClick={() => setSubTab('download')}
            className={`inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg text-xs font-semibold transition-colors ${
              subTab === 'download'
                ? 'bg-white dark:bg-[#1f263b] text-slate-900 dark:text-white shadow-xs'
                : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white'
            }`}
          >
            <Download className="h-3.5 w-3.5 text-emerald-500" />
            <span>Installation ({downloadJobs.length})</span>
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={subTab === 'translation'}
            onClick={() => setSubTab('translation')}
            className={`inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg text-xs font-semibold transition-colors ${
              subTab === 'translation'
                ? 'bg-indigo-600 text-white shadow-xs'
                : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white'
            }`}
          >
            <Languages className="h-3.5 w-3.5" />
            <span>Traduction Auto All ({translationJobs.length})</span>
          </button>
        </div>
      </div>

      {/* Active / Paused / Interrupted Section */}
      <section className="space-y-3">
        <h2 className="text-xs font-bold uppercase tracking-wider text-slate-500 dark:text-slate-400">
          En cours / En pause / Interrompus ({activeJobs.length})
        </h2>
        {activeJobs.length === 0 ? (
          <div className="rounded-xl border border-dashed border-slate-300 dark:border-[#23293a] p-8 text-center text-xs text-slate-500">
            {subTab === 'download'
              ? 'Aucune installation / téléchargement en cours.'
              : 'Aucune traduction Auto All en cours ou en pause.'}
          </div>
        ) : (
          <div className="space-y-3">
            {activeJobs.map((j) => {
              const jid = String(j.job_id || '');
              const status = String(j.status || '');
              const pct = Number(j.pct || 0);
              const seriesLabel = cleanChapterDisplayName(String(j.series || j.folder || jid));
              const stageLabel = String(j.stage || status);
              const msg = String(j.message || '');
              const qTot = Number(j.queue_total || 0);
              const qIdx = Number(j.queue_index || 0);
              const busy = busyId === jid;
              const startedAt = Number(j.started_at || 0);
              const liveElapsed =
                status === 'running' && startedAt > 0
                  ? Math.max(0, nowSec - startedAt)
                  : getFrozenElapsed(j);
              const stepTimings = getOrderedStepTimings(j.step_timings);
              return (
                <div
                  key={jid}
                  className="rounded-xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] p-4 space-y-2.5"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2 min-w-0">
                      <span className="font-bold text-sm text-slate-900 dark:text-white truncate">
                        {seriesLabel}
                      </span>
                      {renderStatusBadge(status)}
                      {qTot > 1 && (
                        <span className="px-2 py-0.5 rounded bg-indigo-500/15 text-indigo-400 font-mono-tabular text-[11px] font-semibold">
                          Ch {qIdx}/{qTot}
                        </span>
                      )}
                    </div>

                    <div className="flex items-center gap-1.5 shrink-0">
                      {liveElapsed > 0 && (
                        <span
                          className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-slate-100 dark:bg-[#1c2233] font-mono-tabular text-[11px] font-semibold text-slate-600 dark:text-slate-300"
                          title="Durée écoulée"
                        >
                          <Clock className="h-3 w-3 text-indigo-400" aria-hidden="true" />
                          {formatJobElapsed(liveElapsed)}
                        </span>
                      )}
                      <span className="font-mono-tabular text-xs font-bold text-slate-700 dark:text-slate-200 mr-1">
                        {pct}%
                      </span>
                      {subTab === 'translation' && (status === 'running' || status === 'queued') && (
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => handleAction(jid, 'pause')}
                          className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-amber-500/15 hover:bg-amber-500/25 text-amber-500 text-xs font-semibold disabled:opacity-50"
                        >
                          <Pause className="h-3.5 w-3.5" />
                          <span>Pause</span>
                        </button>
                      )}
                      {subTab === 'translation' && (status === 'paused' || status === 'interrupted') && (
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => handleAction(jid, 'resume')}
                          className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white text-xs font-semibold disabled:opacity-50"
                        >
                          <Play className="h-3.5 w-3.5 fill-current" />
                          <span>Resume</span>
                        </button>
                      )}
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => handleAction(jid, 'cancel')}
                        className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-rose-600/85 hover:bg-rose-500 text-white text-xs font-semibold disabled:opacity-50"
                      >
                        <Square className="h-3 w-3 fill-current" />
                        <span>Annuler</span>
                      </button>
                    </div>
                  </div>

                  <div className="text-xs text-slate-500 dark:text-slate-400 truncate">
                    <span className="font-semibold text-indigo-400">{stageLabel}</span> — {msg}
                  </div>

                  {stepTimings.length > 0 && (
                    <div className="flex flex-wrap items-center gap-1.5 text-[10px] font-mono-tabular text-slate-500 dark:text-slate-400">
                      {stepTimings.map(([k, v]) => (
                        <span
                          key={k}
                          className="px-1.5 py-0.5 rounded bg-slate-100 dark:bg-[#1c2233] text-slate-600 dark:text-slate-300"
                        >
                          {STEP_LABELS[k] || k} {formatCompactStepTime(v)}
                        </span>
                      ))}
                    </div>
                  )}

                  <div className="h-2 w-full rounded-full bg-slate-200 dark:bg-[#1e2436] overflow-hidden">
                    <div
                      className={`h-full transition-all duration-300 ${
                        status === 'paused' || status === 'interrupted'
                          ? 'bg-amber-500'
                          : 'bg-indigo-500'
                      }`}
                      style={{ width: `${Math.max(3, pct)}%` }}
                    />
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </section>

      {/* Dashboard (Terminés) */}
      <section className="space-y-3">
        <div className="flex items-center justify-between">
          <h2 className="text-xs font-bold uppercase tracking-wider text-slate-500 dark:text-slate-400">
            Dashboard — Terminés ({finishedJobs.length})
          </h2>
          {finishedJobs.length > 0 && (
            <button
              type="button"
              onClick={async () => {
                try {
                  await clearDoneJobs();
                  await onRefreshJobs();
                  onNotify('Historique vidé', 'Les tâches terminées ont été supprimées.', 'info');
                } catch (err) {
                  onNotify(
                    'Erreur',
                    err instanceof Error ? err.message : 'Impossible de vider l\u2019historique.',
                    'error'
                  );
                }
              }}
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-slate-200 dark:border-[#23293a] text-[11px] font-semibold text-slate-500 hover:text-rose-500"
            >
              <Trash2 className="h-3 w-3" />
              <span>Vider l&apos;historique</span>
            </button>
          )}
        </div>

        {finishedJobs.length === 0 ? (
          <div className="rounded-xl border border-dashed border-slate-300 dark:border-[#23293a] p-8 text-center text-xs text-slate-500">
            Aucun historique terminé pour le moment.
          </div>
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            {finishedJobs.map((j) => {
              const jid = String(j.job_id || '');
              const status = String(j.status || '');
              const seriesLabel = cleanChapterDisplayName(String(j.series || j.folder || jid));
              const msg = String(j.message || '');
              const updatedAt = String(j.updated_at || '');
              const elapsed = getFrozenElapsed(j);
              const stepTimings = getOrderedStepTimings(j.step_timings);
              return (
                <div
                  key={jid}
                  className="rounded-xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] p-3.5 space-y-1.5"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-bold text-xs text-slate-900 dark:text-white truncate">
                      {seriesLabel}
                    </span>
                    {renderStatusBadge(status)}
                  </div>
                  <p className="text-[11px] text-slate-500 dark:text-slate-400 truncate">{msg}</p>
                  {stepTimings.length > 0 && (
                    <div className="flex flex-wrap items-center gap-1 text-[10px] font-mono-tabular text-slate-500 dark:text-slate-400">
                      {stepTimings.map(([k, v], i) => (
                        <span key={k}>
                          {i > 0 && <span className="mr-1 opacity-50">·</span>}
                          <span>
                            {STEP_LABELS[k] || k} {formatCompactStepTime(v)}
                          </span>
                        </span>
                      ))}
                    </div>
                  )}
                  <div className="flex items-center justify-between text-[10px] font-mono-tabular text-slate-400">
                    <span>{updatedAt}</span>
                    {elapsed > 0 && (
                      <span className="inline-flex items-center gap-1 text-slate-600 dark:text-slate-300 font-semibold">
                        <Clock className="h-3 w-3 text-indigo-400" aria-hidden="true" />
                        {formatJobElapsed(elapsed)}
                      </span>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </section>
    </div>
  );
}
