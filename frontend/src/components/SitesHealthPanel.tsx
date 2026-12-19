import { useCallback, useEffect, useState } from 'react';
import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  Clock,
  HelpCircle,
  RefreshCw,
  ShieldAlert,
  XCircle,
} from 'lucide-react';
import type {
  SiteHealthEntry,
  SiteHealthStatus,
  SiteStageResult,
  SiteStageStatus,
  SitesHealthResponse,
} from '../types/scanflow';
import { fetchSitesHealth, triggerSitesHealthCheck } from '../services/api';

interface SitesHealthPanelProps {
  onNotify?: (
    title: string,
    message: string,
    tone?: 'info' | 'success' | 'warning' | 'error'
  ) => void;
}

const STAGE_ORDER: Array<{ key: keyof SiteHealthEntry['stages']; label: string }> = [
  { key: 'browse', label: 'Browse' },
  { key: 'chapters', label: 'Chapters' },
  { key: 'extract', label: 'Extract' },
  { key: 'download', label: 'Image' },
];

function formatLatency(ms: number): string {
  if (!ms || ms <= 0) return '-';
  return ms >= 1000 ? `${(ms / 1000).toFixed(1)}s` : `${ms}ms`;
}

function overallBadgeClass(status: SiteHealthStatus): string {
  switch (status) {
    case 'ok':
      return 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border-emerald-500/30';
    case 'cf':
      return 'bg-amber-500/15 text-amber-700 dark:text-amber-300 border-amber-500/30';
    case 'fail':
      return 'bg-rose-500/15 text-rose-700 dark:text-rose-300 border-rose-500/30';
    default:
      return 'bg-slate-500/10 text-slate-600 dark:text-slate-400 border-slate-500/20';
  }
}

function overallLabel(status: SiteHealthStatus): string {
  switch (status) {
    case 'ok':
      return 'OK';
    case 'cf':
      return 'CF';
    case 'fail':
      return 'FAIL';
    default:
      return 'Non testé';
  }
}

function OverallIcon({ status }: { status: SiteHealthStatus }) {
  switch (status) {
    case 'ok':
      return <CheckCircle2 className="h-3.5 w-3.5" />;
    case 'cf':
      return <ShieldAlert className="h-3.5 w-3.5" />;
    case 'fail':
      return <XCircle className="h-3.5 w-3.5" />;
    default:
      return <HelpCircle className="h-3.5 w-3.5" />;
  }
}

function stagePillClass(status: SiteStageStatus): string {
  switch (status) {
    case 'ok':
      return 'bg-emerald-500/12 text-emerald-700 dark:text-emerald-300 border-emerald-500/25';
    case 'cf':
      return 'bg-amber-500/15 text-amber-700 dark:text-amber-300 border-amber-500/30';
    case 'fail':
      return 'bg-rose-500/15 text-rose-700 dark:text-rose-300 border-rose-500/30';
    case 'skipped':
      return 'bg-slate-200/60 dark:bg-slate-800/60 text-slate-400 border-slate-300/40 dark:border-slate-700/40';
    default:
      return 'bg-slate-500/10 text-slate-500 dark:text-slate-400 border-slate-500/20';
  }
}

function StagePill({ label, stage }: { label: string; stage: SiteStageResult }) {
  const countText = stage.status === 'ok' && stage.count > 0 ? ` (${stage.count})` : '';
  const statusText =
    stage.status === 'ok'
      ? `OK${countText}`
      : stage.status === 'cf'
        ? 'CF'
        : stage.status === 'fail'
          ? 'FAIL'
          : stage.status === 'skipped'
            ? '—'
            : '?';
  return (
    <span
      title={`${label}: ${stage.reason} • ${formatLatency(stage.latency_ms)}`}
      className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-md border text-[10px] font-medium whitespace-nowrap ${stagePillClass(stage.status)}`}
    >
      <span className="opacity-75">{label}</span>
      <span className="font-semibold font-mono-tabular">{statusText}</span>
    </span>
  );
}

export function SitesHealthPanel({ onNotify }: SitesHealthPanelProps) {
  const [report, setReport] = useState<SitesHealthResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [retestingAll, setRetestingAll] = useState(false);
  const [retestingKey, setRetestingKey] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const loadHealth = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await fetchSitesHealth();
      setReport(data);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Impossible de charger Sites Health');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadHealth();
  }, [loadHealth]);

  const handleRetestAll = async () => {
    if (retestingAll || retestingKey) return;
    setRetestingAll(true);
    setError(null);
    try {
      const data = await triggerSitesHealthCheck();
      setReport(data);
      const s = data.summary;
      onNotify?.(
        'Sites Health mis à jour',
        `${s.ok} OK • ${s.cf} CF • ${s.fail} FAIL`,
        s.fail > 0 ? 'warning' : 'success'
      );
    } catch (e) {
      const msg = e instanceof Error ? e.message : 'Erreur lors du test des sites';
      setError(msg);
      onNotify?.('Échec Sites Health', msg, 'error');
    } finally {
      setRetestingAll(false);
    }
  };

  const handleRetestOne = async (siteKey: string) => {
    if (retestingAll || retestingKey) return;
    setRetestingKey(siteKey);
    setError(null);
    try {
      const data = await triggerSitesHealthCheck([siteKey]);
      setReport(data);
      const entry = data.sites.find((s) => s.key === siteKey);
      if (entry) {
        onNotify?.(
          entry.label,
          `${overallLabel(entry.status)} — ${entry.reason}`,
          entry.status === 'ok' ? 'success' : entry.status === 'cf' ? 'warning' : 'error'
        );
      }
    } catch (e) {
      const msg = e instanceof Error ? e.message : `Erreur lors du test de ${siteKey}`;
      setError(msg);
      onNotify?.('Échec test site', msg, 'error');
    } finally {
      setRetestingKey(null);
    }
  };

  const summary = report?.summary || { total: 0, ok: 0, cf: 0, fail: 0, unknown: 0 };
  const sites = report?.sites || [];

  return (
    <div className="rounded-xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] overflow-hidden">
      {/* Compact Header */}
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 px-4 py-3 border-b border-slate-200 dark:border-[#23293a] bg-slate-50/70 dark:bg-[#10141f]">
        <div className="flex flex-wrap items-center gap-2.5">
          <div className="inline-flex items-center gap-1.5 text-sm font-semibold text-slate-900 dark:text-white">
            <Activity className="h-4 w-4 text-indigo-500" />
            <span>Sites Health</span>
          </div>

          <div className="flex items-center gap-1.5 text-[11px] font-mono-tabular">
            <span className="px-2 py-0.5 rounded-full bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 font-semibold">
              {summary.ok} OK
            </span>
            <span className="px-2 py-0.5 rounded-full bg-amber-500/15 text-amber-700 dark:text-amber-300 font-semibold">
              {summary.cf} CF
            </span>
            <span className="px-2 py-0.5 rounded-full bg-rose-500/15 text-rose-700 dark:text-rose-300 font-semibold">
              {summary.fail} Fail
            </span>
            {summary.unknown > 0 && (
              <span className="px-2 py-0.5 rounded-full bg-slate-500/15 text-slate-600 dark:text-slate-400 font-semibold">
                {summary.unknown} ?
              </span>
            )}
          </div>

          {report?.updated_at && (
            <span className="inline-flex items-center gap-1 text-[11px] text-slate-500 dark:text-slate-400">
              <Clock className="h-3 w-3" />
              <span>{report.updated_at}</span>
            </span>
          )}
        </div>

        <button
          type="button"
          onClick={handleRetestAll}
          disabled={retestingAll || Boolean(retestingKey) || loading}
          className="inline-flex items-center justify-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold bg-indigo-600 hover:bg-indigo-500 text-white disabled:opacity-50 transition-colors cursor-pointer"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${retestingAll ? 'animate-spin' : ''}`} />
          <span>{retestingAll ? 'Test en cours...' : 'Re-tester'}</span>
        </button>
      </div>

      {error && (
        <div className="flex items-center gap-2 px-4 py-2.5 text-xs text-rose-700 dark:text-rose-300 bg-rose-500/10 border-b border-rose-500/20">
          <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
          <span>{error}</span>
        </div>
      )}

      {loading ? (
        <div className="px-4 py-8 text-center text-xs text-slate-500 dark:text-slate-400">
          Chargement du statut des sites...
        </div>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-left border-collapse">
            <thead>
              <tr className="border-b border-slate-200 dark:border-[#23293a] text-[10px] uppercase tracking-wider text-slate-500 dark:text-slate-400 bg-slate-50/40 dark:bg-[#0e121b]">
                <th className="py-2 px-3 font-semibold">Site</th>
                <th className="py-2 px-2 font-semibold">Statut</th>
                <th className="py-2 px-2 font-semibold">4 Étapes (Browse → Chapters → Extract → Image)</th>
                <th className="py-2 px-2 font-semibold text-right">Temps</th>
                <th className="py-2 px-2 font-semibold">Raison</th>
                <th className="py-2 px-3 font-semibold text-right">Test</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-200/70 dark:divide-[#1f2536] text-xs">
              {sites.map((site) => {
                const isRowTesting = retestingKey === site.key || retestingAll;
                return (
                  <tr
                    key={site.key}
                    className="hover:bg-slate-50/80 dark:hover:bg-[#171d2c]/70 transition-colors"
                  >
                    <td className="py-2.5 px-3 align-middle">
                      <div className="flex items-center gap-1.5">
                        <span className="font-semibold text-slate-900 dark:text-slate-100 whitespace-nowrap">
                          {site.label}
                        </span>
                        {site.needs_browser_session && (
                          <span
                            title="Nécessite une session navigateur / extension pour contourner Cloudflare"
                            className="px-1.5 py-0.5 rounded text-[9px] font-semibold bg-amber-500/15 text-amber-700 dark:text-amber-300 border border-amber-500/25 whitespace-nowrap"
                          >
                            CF / Ext
                          </span>
                        )}
                      </div>
                      <div className="text-[10px] text-slate-400 font-mono-tabular truncate max-w-[180px]">
                        {site.host}
                      </div>
                    </td>

                    <td className="py-2.5 px-2 align-middle">
                      <span
                        className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full border text-[10px] font-semibold whitespace-nowrap ${overallBadgeClass(site.status)}`}
                      >
                        <OverallIcon status={site.status} />
                        <span>{overallLabel(site.status)}</span>
                      </span>
                    </td>

                    <td className="py-2.5 px-2 align-middle">
                      <div className="flex flex-wrap items-center gap-1">
                        {STAGE_ORDER.map(({ key, label }) => (
                          <StagePill key={key} label={label} stage={site.stages[key]} />
                        ))}
                      </div>
                    </td>

                    <td className="py-2.5 px-2 align-middle text-right font-mono-tabular text-[11px] text-slate-600 dark:text-slate-300 whitespace-nowrap">
                      {formatLatency(site.latency_ms)}
                    </td>

                    <td className="py-2.5 px-2 align-middle max-w-[220px]">
                      <span
                        title={site.reason}
                        className="block truncate text-[11px] text-slate-500 dark:text-slate-400"
                      >
                        {site.reason}
                      </span>
                    </td>

                    <td className="py-2.5 px-3 align-middle text-right">
                      <button
                        type="button"
                        onClick={() => handleRetestOne(site.key)}
                        disabled={retestingAll || Boolean(retestingKey)}
                        title={`Re-tester ${site.label}`}
                        className="inline-flex items-center justify-center p-1.5 rounded-lg border border-slate-200 dark:border-[#23293a] text-slate-500 dark:text-slate-400 hover:text-indigo-600 dark:hover:text-indigo-400 hover:bg-slate-100 dark:hover:bg-[#1e2538] disabled:opacity-40 transition-colors cursor-pointer"
                      >
                        <RefreshCw className={`h-3.5 w-3.5 ${isRowTesting ? 'animate-spin' : ''}`} />
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
