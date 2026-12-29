import { useEffect, useMemo, useRef, useState } from 'react';
import {
  BookMarked,
  Check,
  Download,
  Loader2,
  Plus,
  Save,
  Search,
  Sparkles,
  Trash2,
  Upload,
  X,
} from 'lucide-react';
import type {
  CaptureSummary,
  GlossaryAuditResponse,
  GlossaryEntryValue,
  GlossaryGender,
  PendingGlossaryDraft,
} from '../types/scanflow';
import {
  API_BASE,
  auditGlossary,
  autoGenerateGlossary,
  deleteGlossary,
  fetchGlossary,
  saveGlossary,
  startSeriesGlossaryJob,
} from '../services/api';
import { cleanChapterDisplayName, cleanSeriesDisplayName } from '../utils/chapterHelpers';
import { parseChapterNumber } from '../utils/grouping';
import { ConfirmDialog } from './ConfirmDialog';

interface GlossariesSpaceProps {
  seriesList: string[];
  captures?: CaptureSummary[];
  pendingDraft?: PendingGlossaryDraft | null;
  onClearPendingDraft?: () => void;
  onRefreshSeriesList: () => Promise<void>;
  onRefreshJobs?: () => Promise<void> | void;
  onNotify: (title: string, description: string, variant?: 'info' | 'success' | 'warning' | 'error') => void;
  onLog: (source: string, message: string, level?: 'info' | 'success' | 'warn' | 'error') => void;
}

interface EditableRow {
  id: string;
  source: string;
  ar: string;
  gender: 'male' | 'female' | 'neutral' | 'simple';
  type?: string;
  aliases?: string[];
  hits?: number;
  context_sentence?: string;
}

interface DraftReviewItem extends EditableRow {
  status: 'pending' | 'accepted' | 'rejected';
}

function normalizeGlossaryGender(raw: GlossaryGender | undefined): 'male' | 'female' | 'neutral' {
  const g = String(raw || '').trim().toLowerCase();
  if (g === 'm' || g === 'male') return 'male';
  if (g === 'f' || g === 'female') return 'female';
  return 'neutral';
}

function entriesToRows(entries: Record<string, GlossaryEntryValue>): EditableRow[] {
  return Object.entries(entries).map(([source, value], idx) => {
    if (typeof value === 'string') {
      return { id: `row-${idx}-${source}`, source, ar: value, gender: 'simple' };
    }
    return {
      id: `row-${idx}-${source}`,
      source,
      ar: value.ar || '',
      gender: normalizeGlossaryGender(value.gender),
      type: value.type,
      aliases: Array.isArray(value.aliases) ? value.aliases : undefined,
      hits: value.hits,
      context_sentence: value.context_sentence,
    };
  });
}

function rowsToEntries(rows: EditableRow[]): Record<string, GlossaryEntryValue> {
  const out: Record<string, GlossaryEntryValue> = {};
  for (const row of rows) {
    const key = row.source.trim();
    const ar = row.ar.trim();
    if (!key || !ar) continue;
    const hasMeta = Boolean(row.type || (row.aliases && row.aliases.length > 0));
    if (row.gender === 'simple' && !hasMeta) {
      out[key] = ar;
    } else {
      const obj: { ar: string; gender: GlossaryGender; type?: string; aliases?: string[] } = {
        ar,
        gender: row.gender === 'simple' ? 'neutral' : row.gender,
      };
      if (row.type) obj.type = row.type;
      if (row.aliases && row.aliases.length > 0) obj.aliases = row.aliases;
      out[key] = obj;
    }
  }
  return out;
}

export function GlossariesSpace({
  seriesList,
  captures = [],
  pendingDraft = null,
  onClearPendingDraft,
  onRefreshSeriesList,
  onRefreshJobs,
  onNotify,
  onLog,
}: GlossariesSpaceProps) {
  const [selectedSeries, setSelectedSeries] = useState<string>(seriesList[0] || '');
  const [rows, setRows] = useState<EditableRow[]>([]);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [reloadNonce, setReloadNonce] = useState(0);
  const [saving, setSaving] = useState(false);
  const [search, setSearch] = useState('');
  const [auditing, setAuditing] = useState(false);
  const [auditResult, setAuditResult] = useState<GlossaryAuditResponse | null>(null);
  const [confirmDeleteGlossary, setConfirmDeleteGlossary] = useState(false);
  const [deletingGlossary, setDeletingGlossary] = useState(false);

  // Auto-glossary draft review state (TR-05)
  const ocrCaptures = useMemo(() => captures.filter((c) => c.has_ocr || c.has_translation), [captures]);
  const [selectedAutoFolder, setSelectedAutoFolder] = useState<string>('');
  const [generatingDraft, setGeneratingDraft] = useState(false);
  const [confirmSeriesGlossary, setConfirmSeriesGlossary] = useState(false);
  const [seriesGlossaryBusy, setSeriesGlossaryBusy] = useState(false);
  const seriesGlossaryStreamRef = useRef<EventSource | null>(null);
  const [draftItems, setDraftItems] = useState<DraftReviewItem[]>([]);

  useEffect(() => {
    return () => {
      seriesGlossaryStreamRef.current?.close();
      seriesGlossaryStreamRef.current = null;
    };
  }, []);

  const activeSeriesEligibleChapters = useMemo(() => {
    const rawTarget = selectedSeries.replace(/^private:/, '').trim().toLowerCase();
    if (!rawTarget || rawTarget === 'default') return [];
    const norm = (s: string) => s.toLowerCase().replace(/[^a-z0-9]+/g, '');
    const targetNorm = norm(rawTarget);
    if (!targetNorm) return [];
    return ocrCaptures
      .filter((c) => {
        const sNorm = norm(c.series || '');
        const fNorm = norm(c.folder || '');
        return sNorm === targetNorm || (sNorm && sNorm.includes(targetNorm)) || fNorm.startsWith(targetNorm);
      })
      .sort((a, b) => parseChapterNumber(a.chapter, a.title) - parseChapterNumber(b.chapter, b.title));
  }, [ocrCaptures, selectedSeries]);
  const [draftTargetSeries, setDraftTargetSeries] = useState<string>('');
  const [draftPrivate, setDraftPrivate] = useState<boolean>(false);
  const [draftSourceFolder, setDraftSourceFolder] = useState<string>('');
  const [applyingDraft, setApplyingDraft] = useState(false);

  // Quick-add form
  const [newSource, setNewSource] = useState('');
  const [newArabic, setNewArabic] = useState('');
  const [newGender, setNewGender] = useState<'male' | 'female' | 'neutral' | 'simple'>('male');

  // New series creation
  const [newSeriesName, setNewSeriesName] = useState('');
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (!selectedAutoFolder && ocrCaptures.length > 0) {
      setSelectedAutoFolder(ocrCaptures[0].folder);
    }
  }, [ocrCaptures, selectedAutoFolder]);

  useEffect(() => {
    if (!pendingDraft) return;
    const nextDraft = entriesToRows(pendingDraft.entries || {}).map((r, i) => ({
      ...r,
      id: `draft-${Date.now()}-${i}`,
      status: 'pending' as const,
    }));
    setDraftItems(nextDraft);
    setDraftTargetSeries(pendingDraft.series);
    setDraftPrivate(Boolean(pendingDraft.private));
    setDraftSourceFolder(pendingDraft.folder || '');
    if (pendingDraft.series) {
      setSelectedSeries(pendingDraft.series);
    }
  }, [pendingDraft]);

  useEffect(() => {
    if (!selectedSeries && seriesList.length > 0) {
      setSelectedSeries(seriesList[0]);
    }
  }, [selectedSeries, seriesList]);

  useEffect(() => {
    if (!selectedSeries) return;
    let active = true;
    (async () => {
      setLoading(true);
      setLoadError(null);
      try {
        const data = await fetchGlossary(selectedSeries);
        if (active) setRows(entriesToRows(data.entries || {}));
      } catch (err) {
        if (!active) return;
        const msg = err instanceof Error ? err.message : 'Unable to load glossary from server.';
        setLoadError(msg);
        onLog('Glossary', msg, 'error');
        onNotify('Glossary load failed', msg, 'error');
      } finally {
        if (active) setLoading(false);
      }
    })();
    return () => {
      active = false;
    };
  }, [selectedSeries, reloadNonce, onLog, onNotify]);

  const filteredRows = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return rows;
    return rows.filter(
      (r) => r.source.toLowerCase().includes(q) || r.ar.toLowerCase().includes(q)
    );
  }, [rows, search]);

  const draftCounts = useMemo(() => {
    let pending = 0;
    let accepted = 0;
    let rejected = 0;
    for (const item of draftItems) {
      if (item.status === 'accepted') accepted += 1;
      else if (item.status === 'rejected') rejected += 1;
      else pending += 1;
    }
    return { pending, accepted, rejected };
  }, [draftItems]);

  const handleGenerateDraft = async () => {
    const folder = selectedAutoFolder || ocrCaptures[0]?.folder;
    if (!folder) {
      onNotify('No OCR chapter', 'Run OCR on at least one chapter first.', 'warning');
      return;
    }
    const targetSeries = selectedSeries || 'default';
    setGeneratingDraft(true);
    try {
      const res = await autoGenerateGlossary(targetSeries, folder);
      const nextDraft = entriesToRows(res.draft_entries || {}).map((r, i) => ({
        ...r,
        id: `draft-${Date.now()}-${i}`,
        status: 'pending' as const,
      }));
      if (nextDraft.length === 0) {
        onNotify('Auto Glossary', 'No new terms found to suggest for this chapter.', 'info');
        return;
      }
      setDraftItems(nextDraft);
      setDraftTargetSeries(res.series);
      setDraftPrivate(Boolean(res.private));
      setDraftSourceFolder(folder);
      onLog('Glossary', `Brouillon GLiNER généré: ${nextDraft.length} terme(s) à valider pour "${res.series}".`, 'info');
      onNotify('Draft ready', `Review ${nextDraft.length} suggested terms before saving.`, 'info');
    } catch (err) {
      onNotify('Auto Glossary Error', err instanceof Error ? err.message : 'NER error', 'error');
    } finally {
      setGeneratingDraft(false);
    }
  };

  const handleDiscardDraft = () => {
    setDraftItems([]);
    setDraftTargetSeries('');
    setDraftPrivate(false);
    setDraftSourceFolder('');
    onClearPendingDraft?.();
  };

  const handleApplyDraft = async () => {
    const acceptedRows = draftItems.filter((item) => item.status === 'accepted');
    if (acceptedRows.length === 0) {
      onNotify('No terms accepted', 'Accept at least one draft term before saving.', 'warning');
      return;
    }
    const acceptedEntries = rowsToEntries(acceptedRows);
    const addedCount = Object.keys(acceptedEntries).length;
    if (addedCount === 0) {
      onNotify('No valid terms', 'Accepted entries need both a source term and Arabic translation.', 'warning');
      return;
    }
    const targetSeries = draftTargetSeries || selectedSeries;
    if (!targetSeries) return;
    setApplyingDraft(true);
    try {
      const baseEntries =
        targetSeries === selectedSeries && !loading && !loadError
          ? rowsToEntries(rows)
          : (await fetchGlossary(targetSeries)).entries || {};
      const merged = { ...baseEntries, ...acceptedEntries };
      await saveGlossary(targetSeries, merged, draftPrivate || undefined);
      await onRefreshSeriesList();
      setSelectedSeries(targetSeries);
      setRows(entriesToRows(merged));
      setAuditResult(null);
      onLog('Glossary', `${addedCount} terme(s) du brouillon validés et sauvegardés dans "${targetSeries}".`, 'success');
      onNotify('Draft Applied', `Saved ${addedCount} accepted term(s) to ${targetSeries}.`, 'success');
      handleDiscardDraft();
    } catch (err) {
      onNotify('Save failed', err instanceof Error ? err.message : 'Unable to apply glossary draft.', 'error');
    } finally {
      setApplyingDraft(false);
    }
  };

  const handleAddTerm = (e: React.FormEvent) => {
    e.preventDefault();
    if (!newSource.trim() || !newArabic.trim()) {
      onNotify('Fields required', 'Provide both source term and Arabic translation.', 'warning');
      return;
    }
    const row: EditableRow = {
      id: `row-${Date.now()}`,
      source: newSource.trim(),
      ar: newArabic.trim(),
      gender: newGender,
    };
    setRows((prev) => [row, ...prev]);
    setNewSource('');
    setNewArabic('');
  };

  const handleSave = async () => {
    if (!selectedSeries) return;
    setSaving(true);
    try {
      const entries = rowsToEntries(rows);
      await saveGlossary(selectedSeries, entries);
      await onRefreshSeriesList();
      onLog('Glossary', `Glossaire "${selectedSeries}" sauvegardé (${Object.keys(entries).length} termes).`, 'success');
      onNotify('Glossary Saved', `${Object.keys(entries).length} terms saved for ${selectedSeries}.`, 'success');
    } catch (err) {
      onNotify('Save failed', err instanceof Error ? err.message : 'Unable to save glossary.', 'error');
    } finally {
      setSaving(false);
    }
  };

  const handleCreateSeries = async (e: React.FormEvent) => {
    e.preventDefault();
    const name = newSeriesName.trim();
    if (!name) return;
    try {
      await saveGlossary(name, {});
      await onRefreshSeriesList();
      setSelectedSeries(name);
      setRows([]);
      setNewSeriesName('');
      onNotify('Glossary created', `New dictionary initialized for ${name}.`, 'success');
    } catch (err) {
      onNotify('Create failed', err instanceof Error ? err.message : 'Unable to create glossary.', 'error');
    }
  };

  const handleExportJson = () => {
    const payload = JSON.stringify(rowsToEntries(rows), null, 2);
    const blob = new Blob([payload], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `${selectedSeries.replace(/\s+/g, '_').toLowerCase()}_glossary.json`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };

  const handleImportJson = async (file: File | undefined) => {
    if (!file) return;
    try {
      const text = await file.text();
      const parsed = JSON.parse(text);
      const entries = parsed.entries && typeof parsed.entries === 'object' ? parsed.entries : parsed;
      const importedRows = entriesToRows(entries);
      setRows((prev) => [...importedRows, ...prev]);
      onNotify('JSON Imported', `Loaded ${importedRows.length} glossary entries. Click Save to persist.`, 'info');
    } catch {
      onNotify('Invalid JSON', 'Please select a valid ScanFlow glossary JSON file.', 'error');
    }
  };

  const handleAuditGlossary = async () => {
    if (!selectedSeries) return;
    setAuditing(true);
    try {
      const res = await auditGlossary(selectedSeries);
      setAuditResult(res);
      if (res.issue_count === 0) {
        onNotify('Qualité OK', `${res.total} terme(s) vérifié(s) sans anomalie.`, 'success');
      } else {
        onNotify('Anomalies détectées', `${res.issue_count} problème(s) trouvé(s) sur ${res.total} terme(s).`, 'warning');
      }
    } catch (err) {
      onNotify('Erreur audit', err instanceof Error ? err.message : 'Impossible de vérifier le glossaire.', 'error');
    } finally {
      setAuditing(false);
    }
  };

  const handleConfirmDeleteGlossary = async () => {
    if (!selectedSeries || selectedSeries === 'default') return;
    setDeletingGlossary(true);
    try {
      await deleteGlossary(selectedSeries);
      onLog('Glossary', `Glossaire "${selectedSeries}" supprimé.`, 'warn');
      onNotify('Glossaire supprimé', `"${selectedSeries}" a été supprimé.`, 'success');
      setConfirmDeleteGlossary(false);
      setAuditResult(null);
      setRows([]);
      await onRefreshSeriesList();
      const remaining = seriesList.filter((s) => s !== selectedSeries);
      setSelectedSeries(remaining[0] || '');
    } catch (err) {
      onNotify('Erreur suppression', err instanceof Error ? err.message : 'Impossible de supprimer ce glossaire.', 'error');
    } finally {
      setDeletingGlossary(false);
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
        <div>
          <h1 className="text-xl sm:text-2xl font-bold tracking-tight text-slate-900 dark:text-white">
            Series Glossaries
          </h1>
          <p className="text-xs sm:text-sm text-slate-500 dark:text-slate-400 mt-0.5">
            Enforce consistent Arabic names, honorifics, martial arts terms, and character genders across chapters.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <input
            ref={fileInputRef}
            type="file"
            accept=".json,application/json"
            onChange={(e) => handleImportJson(e.target.files?.[0])}
            className="hidden"
          />
          <button
            type="button"
            disabled={auditing || loading || !selectedSeries}
            onClick={() => void handleAuditGlossary()}
            className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg border border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-300 text-xs font-medium hover:bg-amber-500/20 disabled:opacity-50"
          >
            {auditing ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Sparkles className="h-3.5 w-3.5" aria-hidden="true" />}
            <span>Vérifier qualité</span>
          </button>
          {selectedSeries && selectedSeries !== 'default' && (
            <button
              type="button"
              disabled={deletingGlossary || loading}
              onClick={() => setConfirmDeleteGlossary(true)}
              className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg border border-rose-500/40 bg-rose-500/10 text-rose-600 dark:text-rose-400 text-xs font-medium hover:bg-rose-500/20 disabled:opacity-50"
            >
              <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
              <span>Supprimer</span>
            </button>
          )}
          <button
            type="button"
            onClick={() => fileInputRef.current?.click()}
            className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] text-xs font-medium text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-[#1a2030]"
          >
            <Upload className="h-3.5 w-3.5" aria-hidden="true" />
            <span>Import JSON</span>
          </button>
          <button
            type="button"
            onClick={handleExportJson}
            className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] text-xs font-medium text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-[#1a2030]"
          >
            <Download className="h-3.5 w-3.5" aria-hidden="true" />
            <span>Export JSON</span>
          </button>
          <button
            type="button"
            disabled={saving || loading || Boolean(loadError) || !selectedSeries}
            onClick={handleSave}
            className="inline-flex items-center gap-1.5 px-4 py-2 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-semibold disabled:opacity-50"
          >
            {saving ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Save className="h-3.5 w-3.5" />}
            <span>Save Glossary</span>
          </button>
        </div>
      </div>

      {auditResult && (
        <div
          className={`rounded-xl border px-4 py-3 text-xs space-y-2 ${
            auditResult.issue_count === 0
              ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300'
              : 'border-amber-500/40 bg-amber-500/10 text-amber-800 dark:text-amber-200'
          }`}
        >
          <div className="flex items-center justify-between gap-2">
            <span className="font-semibold">
              {auditResult.issue_count === 0
                ? `Audit qualité : ${auditResult.total} terme(s) valides ✓`
                : `Audit qualité : ${auditResult.issue_count} anomalie(s) sur ${auditResult.total} terme(s)`}
            </span>
            <button
              type="button"
              onClick={() => setAuditResult(null)}
              className="p-0.5 rounded hover:bg-black/10"
              aria-label="Fermer l'audit"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
          {auditResult.issue_count > 0 && (
            <ul className="max-h-36 overflow-y-auto space-y-1 text-[11px] font-mono-tabular">
              {auditResult.issues.slice(0, 30).map((iss, idx) => (
                <li key={`${iss.key}-${iss.code}-${idx}`} className="flex items-center justify-between gap-2">
                  <span>
                    <strong>{iss.key}</strong> — {iss.message}
                  </span>
                  <span className="px-1.5 py-0.5 rounded bg-amber-500/20 text-[10px] uppercase">{iss.code}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-5 items-start">
        {/* Auto-Generate Draft (GLiNER NER) Bar */}
        {ocrCaptures.length > 0 && (
          <div className="lg:col-span-12 rounded-xl border border-indigo-500/25 bg-indigo-500/[0.04] dark:bg-indigo-500/[0.07] px-4 py-3 flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2 text-xs text-indigo-700 dark:text-indigo-300 font-semibold">
              <Sparkles className="h-4 w-4 shrink-0" aria-hidden="true" />
              <span>Auto-Glossary Draft (GLiNER NER — review before saving)</span>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <select
                aria-label="Chapter for auto-glossary draft"
                value={selectedAutoFolder}
                onChange={(e) => setSelectedAutoFolder(e.target.value)}
                className="px-2.5 py-1.5 text-xs rounded-lg border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#0b0d14] text-slate-800 dark:text-slate-100 max-w-[260px]"
              >
                {ocrCaptures.map((c) => (
                  <option key={c.folder} value={c.folder}>
                    {c.series ? `${cleanSeriesDisplayName(c.series)} — ` : ''}{cleanChapterDisplayName(c.title || c.folder)}
                  </option>
                ))}
              </select>
              <button
                type="button"
                disabled={generatingDraft}
                onClick={handleGenerateDraft}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-semibold disabled:opacity-50 whitespace-nowrap"
              >
                {generatingDraft ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Sparkles className="h-3.5 w-3.5" />}
                <span>{generatingDraft ? 'Generating...' : 'Generate Draft'}</span>
              </button>
              {activeSeriesEligibleChapters.length > 0 && (
                <button
                  type="button"
                  disabled={seriesGlossaryBusy}
                  onClick={() => setConfirmSeriesGlossary(true)}
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border border-amber-500/40 bg-amber-500/10 hover:bg-amber-500/20 text-amber-700 dark:text-amber-300 text-xs font-semibold disabled:opacity-50 whitespace-nowrap"
                >
                  {seriesGlossaryBusy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Sparkles className="h-3.5 w-3.5" />}
                  <span>Générer sur toute la série ({activeSeriesEligibleChapters.length} ch.)</span>
                </button>
              )}
            </div>
          </div>
        )}

        <ConfirmDialog
          open={confirmSeriesGlossary}
          title="Auto-Glossaire (Toute la série)"
          description={`Analyser ${activeSeriesEligibleChapters.length} chapitre(s) déjà OCR'd/traduits de "${selectedSeries}" en un seul swap modèle. Les entrées existantes seront strictement préservées.`}
          confirmLabel={`Lancer (${activeSeriesEligibleChapters.length} ch.)`}
          variant="default"
          busy={seriesGlossaryBusy}
          onConfirm={() => {
            setSeriesGlossaryBusy(true);
            void (async () => {
              try {
                const res = await startSeriesGlossaryJob({
                  series: selectedSeries,
                  folders: activeSeriesEligibleChapters.map((c) => c.folder),
                  auto_merge: true,
                });
                setConfirmSeriesGlossary(false);
                void onRefreshJobs?.();
                onNotify(
                  'Auto-Glossaire Série lancé',
                  `${selectedSeries} — ${res.eligible_chapters} chapitre(s) en cours.`,
                  'info'
                );
                seriesGlossaryStreamRef.current?.close();
                const es = new EventSource(`${API_BASE}/api/jobs/${encodeURIComponent(res.job_id)}/stream`);
                seriesGlossaryStreamRef.current = es;
                es.onmessage = (evt) => {
                  try {
                    const data = JSON.parse(evt.data) as { status?: string; message?: string };
                    if (data.status === 'done' || data.status === 'error' || data.status === 'cancelled') {
                      es.close();
                      if (seriesGlossaryStreamRef.current === es) {
                        seriesGlossaryStreamRef.current = null;
                      }
                      void onRefreshJobs?.();
                      if (data.status === 'done') {
                        void onRefreshSeriesList();
                        setReloadNonce((n) => n + 1);
                        onNotify('Auto-Glossaire terminé', data.message || 'Glossaire mis à jour.', 'success');
                      } else if (data.status === 'error') {
                        onNotify('Erreur Auto-Glossaire', data.message || 'Échec du job.', 'error');
                      }
                    }
                  } catch {
                    // ignore malformed SSE heartbeat
                  }
                };
                es.onerror = () => {
                  es.close();
                  if (seriesGlossaryStreamRef.current === es) {
                    seriesGlossaryStreamRef.current = null;
                  }
                };
              } catch (err) {
                onNotify(
                  'Erreur Auto-Glossaire',
                  err instanceof Error ? err.message : 'Impossible de lancer le job de glossaire.',
                  'error'
                );
              } finally {
                setSeriesGlossaryBusy(false);
              }
            })();
          }}
          onCancel={() => setConfirmSeriesGlossary(false)}
        />

        {/* Draft Review Panel (TR-05) */}
        {draftItems.length > 0 && (
          <div className="lg:col-span-12 rounded-xl border border-amber-500/40 bg-white dark:bg-[#131722] overflow-hidden shadow-sm">
            <div className="px-4 py-3 border-b border-amber-500/25 bg-amber-500/10 flex flex-wrap items-center justify-between gap-3">
              <div className="space-y-0.5">
                <div className="flex items-center gap-2 text-sm font-bold text-slate-900 dark:text-white">
                  <Sparkles className="h-4 w-4 text-amber-500" aria-hidden="true" />
                  <span>Auto-Glossary Draft Review</span>
                  <span className="text-xs font-semibold text-amber-700 dark:text-amber-300">
                    ({draftTargetSeries || selectedSeries})
                  </span>
                </div>
                <p className="text-[11px] text-slate-600 dark:text-slate-300">
                  {draftSourceFolder ? `Source: ${cleanChapterDisplayName(draftSourceFolder)} · ` : ''}
                  {draftCounts.pending} pending · {draftCounts.accepted} accepted · {draftCounts.rejected} rejected — nothing is saved until you click Apply.
                </p>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  onClick={() => setDraftItems((prev) => prev.map((it) => ({ ...it, status: 'accepted' })))}
                  className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-emerald-500/40 bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 text-xs font-semibold hover:bg-emerald-500/25 whitespace-nowrap"
                >
                  <Check className="h-3.5 w-3.5" />
                  <span>Accept All</span>
                </button>
                <button
                  type="button"
                  onClick={() => setDraftItems((prev) => prev.map((it) => ({ ...it, status: 'rejected' })))}
                  className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-rose-500/40 bg-rose-500/10 text-rose-700 dark:text-rose-300 text-xs font-semibold hover:bg-rose-500/20 whitespace-nowrap"
                >
                  <X className="h-3.5 w-3.5" />
                  <span>Reject All</span>
                </button>
                <button
                  type="button"
                  disabled={applyingDraft || draftCounts.accepted === 0}
                  onClick={handleApplyDraft}
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white text-xs font-semibold disabled:opacity-50 whitespace-nowrap"
                >
                  {applyingDraft ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Save className="h-3.5 w-3.5" />}
                  <span>Apply Accepted ({draftCounts.accepted}) & Save</span>
                </button>
                <button
                  type="button"
                  onClick={handleDiscardDraft}
                  className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-[#23293a] text-slate-600 dark:text-slate-300 text-xs font-medium hover:bg-slate-100 dark:hover:bg-[#1a2030] whitespace-nowrap"
                >
                  <span>Discard Draft</span>
                </button>
              </div>
            </div>

            <div className="overflow-x-auto max-h-80 overflow-y-auto">
              <table className="w-full text-left border-collapse">
                <thead>
                  <tr className="border-b border-slate-200 dark:border-[#23293a] text-[11px] font-semibold text-slate-500 dark:text-slate-400">
                    <th className="py-2 px-4">Source Term</th>
                    <th className="py-2 px-4 text-right">Arabic Suggestion (RTL)</th>
                    <th className="py-2 px-4 w-32">Gender</th>
                    <th className="py-2 px-4 w-36 text-right">Decision</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-200/70 dark:divide-[#1f2536]">
                  {draftItems.map((item) => {
                    const isAccepted = item.status === 'accepted';
                    const isRejected = item.status === 'rejected';
                    return (
                      <tr
                        key={item.id}
                        className={`transition-colors ${
                          isAccepted
                            ? 'bg-emerald-500/[0.06]'
                            : isRejected
                              ? 'bg-slate-100/60 dark:bg-[#0d1019] opacity-60'
                              : 'hover:bg-slate-50/80 dark:hover:bg-[#181d2b]'
                        }`}
                      >
                        <td className="py-2 px-4">
                          <input
                            type="text"
                            value={item.source}
                            onChange={(e) =>
                              setDraftItems((prev) =>
                                prev.map((d) => (d.id === item.id ? { ...d, source: e.target.value } : d))
                              )
                            }
                            aria-label={`Draft source ${item.source}`}
                            className={`w-full bg-transparent text-xs font-semibold text-slate-900 dark:text-slate-100 focus:outline-none focus:ring-1 focus:ring-indigo-500 rounded px-1.5 py-1 ${
                              isRejected ? 'line-through' : ''
                            }`}
                          />
                          {(item.type || (item.aliases && item.aliases.length > 0)) && (
                            <div className="flex flex-wrap items-center gap-1 px-1.5 mt-0.5 text-[10px] text-slate-500 dark:text-slate-400">
                              {item.type && (
                                <span className="px-1.5 py-0.5 rounded bg-indigo-500/10 text-indigo-600 dark:text-indigo-300 font-semibold uppercase">
                                  {item.type}
                                </span>
                              )}
                              {item.aliases && item.aliases.length > 0 && (
                                <span className="truncate">aliases: {item.aliases.join(', ')}</span>
                              )}
                            </div>
                          )}
                        </td>
                        <td className="py-2 px-4">
                          <input
                            type="text"
                            dir="rtl"
                            value={item.ar}
                            onChange={(e) =>
                              setDraftItems((prev) =>
                                prev.map((d) => (d.id === item.id ? { ...d, ar: e.target.value } : d))
                              )
                            }
                            aria-label={`Draft Arabic for ${item.source}`}
                            className={`w-full bg-transparent text-sm font-arabic font-semibold text-slate-900 dark:text-white focus:outline-none focus:ring-1 focus:ring-violet-500 rounded px-1.5 py-1 ${
                              isRejected ? 'line-through' : ''
                            }`}
                          />
                        </td>
                        <td className="py-2 px-4">
                          <select
                            aria-label={`Draft gender for ${item.source}`}
                            value={item.gender}
                            onChange={(e) =>
                              setDraftItems((prev) =>
                                prev.map((d) =>
                                  d.id === item.id
                                    ? { ...d, gender: e.target.value as 'male' | 'female' | 'neutral' | 'simple' }
                                    : d
                                )
                              )
                            }
                            className="w-full px-2 py-1 text-xs rounded-md border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0b0d14] text-slate-700 dark:text-slate-200"
                          >
                            <option value="simple">Simple</option>
                            <option value="male">Male</option>
                            <option value="female">Female</option>
                            <option value="neutral">Neutral</option>
                          </select>
                        </td>
                        <td className="py-2 px-4 text-right">
                          <div className="inline-flex items-center gap-1">
                            <button
                              type="button"
                              onClick={() =>
                                setDraftItems((prev) =>
                                  prev.map((d) =>
                                    d.id === item.id
                                      ? { ...d, status: d.status === 'accepted' ? 'pending' : 'accepted' }
                                      : d
                                  )
                                )
                              }
                              aria-label={`Accept draft term ${item.source}`}
                              className={`inline-flex items-center gap-1 px-2 py-1 rounded-md text-[11px] font-semibold border transition-colors ${
                                isAccepted
                                  ? 'border-emerald-500 bg-emerald-600 text-white'
                                  : 'border-slate-200 dark:border-[#23293a] text-emerald-600 dark:text-emerald-400 hover:bg-emerald-500/10'
                              }`}
                            >
                              <Check className="h-3 w-3" />
                              <span>Accept</span>
                            </button>
                            <button
                              type="button"
                              onClick={() =>
                                setDraftItems((prev) =>
                                  prev.map((d) =>
                                    d.id === item.id
                                      ? { ...d, status: d.status === 'rejected' ? 'pending' : 'rejected' }
                                      : d
                                  )
                                )
                              }
                              aria-label={`Reject draft term ${item.source}`}
                              className={`p-1.5 rounded-md border transition-colors ${
                                isRejected
                                  ? 'border-rose-500 bg-rose-600 text-white'
                                  : 'border-slate-200 dark:border-[#23293a] text-rose-500 hover:bg-rose-500/10'
                              }`}
                            >
                              <X className="h-3 w-3" />
                            </button>
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
        )}
        {/* Left: Series Directory */}
        <aside className="lg:col-span-4 xl:col-span-3 rounded-xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] p-3.5 space-y-3">
          <div className="text-xs font-semibold text-slate-600 dark:text-slate-400 px-1">
            Dictionaries ({seriesList.length})
          </div>

          <div className="space-y-1">
            {seriesList.map((series) => (
              <button
                key={series}
                type="button"
                onClick={() => setSelectedSeries(series)}
                className={`w-full flex items-center gap-2.5 px-3 py-2 rounded-lg text-left text-xs font-semibold transition-colors ${
                  selectedSeries === series
                    ? 'bg-indigo-600 text-white'
                    : 'text-slate-700 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-[#1a2030]'
                }`}
              >
                <BookMarked className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                <span className="truncate">{series}</span>
              </button>
            ))}
          </div>

          <form onSubmit={handleCreateSeries} className="pt-3 border-t border-slate-200 dark:border-[#1f2536] flex gap-1.5">
            <input
              type="text"
              value={newSeriesName}
              onChange={(e) => setNewSeriesName(e.target.value)}
              placeholder="New series name..."
              aria-label="New glossary series name"
              className="flex-1 min-w-0 px-2.5 py-1.5 text-xs rounded-lg border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0b0d14] text-slate-900 dark:text-white"
            />
            <button
              type="submit"
              aria-label="Create new series glossary"
              className="p-2 rounded-lg bg-slate-900 dark:bg-[#22293e] hover:bg-indigo-600 text-white transition-colors"
            >
              <Plus className="h-3.5 w-3.5" />
            </button>
          </form>
        </aside>

        {/* Right: Glossary Table Editor */}
        <section className="lg:col-span-8 xl:col-span-9 rounded-xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] overflow-hidden">
          {/* Quick Add Entry Bar */}
          <form
            onSubmit={handleAddTerm}
            className="p-4 border-b border-slate-200 dark:border-[#23293a] bg-slate-50/70 dark:bg-[#0f131f] grid grid-cols-1 sm:grid-cols-12 gap-2.5"
          >
            <div className="sm:col-span-4">
              <input
                type="text"
                value={newSource}
                onChange={(e) => setNewSource(e.target.value)}
                placeholder="Source term (KR / ZH / EN)..."
                aria-label="Source term"
                className="w-full px-3 py-2 text-xs rounded-lg border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#0b0d14] text-slate-900 dark:text-white"
              />
            </div>
            <div className="sm:col-span-4">
              <input
                type="text"
                dir="rtl"
                value={newArabic}
                onChange={(e) => setNewArabic(e.target.value)}
                placeholder="المقابل بالعربية..."
                aria-label="Arabic glossary translation"
                className="w-full px-3 py-2 text-xs font-arabic rounded-lg border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#0b0d14] text-slate-900 dark:text-white"
              />
            </div>
            <div className="sm:col-span-2">
              <select
                aria-label="Term gender metadata"
                value={newGender}
                onChange={(e) => setNewGender(e.target.value as 'male' | 'female' | 'neutral' | 'simple')}
                className="w-full px-2.5 py-2 text-xs rounded-lg border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#0b0d14] text-slate-800 dark:text-slate-100"
              >
                <option value="simple">Simple</option>
                <option value="male">Male</option>
                <option value="female">Female</option>
                <option value="neutral">Neutral</option>
              </select>
            </div>
            <div className="sm:col-span-2">
              <button
                type="submit"
                className="w-full inline-flex items-center justify-center gap-1.5 px-3 py-2 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-semibold whitespace-nowrap"
              >
                <Plus className="h-3.5 w-3.5" />
                <span>Add Term</span>
              </button>
            </div>
          </form>

          {/* Search bar */}
          <div className="px-4 py-2.5 border-b border-slate-200 dark:border-[#23293a] flex items-center justify-between gap-3">
            <div className="relative flex-1 max-w-xs">
              <Search className="h-3.5 w-3.5 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2" />
              <input
                type="search"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="Search terms..."
                aria-label="Search glossary terms"
                className="w-full pl-8 pr-3 py-1.5 text-xs rounded-lg border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0b0d14] text-slate-900 dark:text-white"
              />
            </div>
            <span className="text-xs font-mono-tabular text-slate-500 dark:text-slate-400">
              {filteredRows.length} entries
            </span>
          </div>

          {loading ? (
            <div className="p-10 text-center text-xs text-slate-500">Loading glossary...</div>
          ) : loadError ? (
            <div className="p-10 text-center space-y-3">
              <p className="text-xs text-rose-500 font-medium">
                Impossible de charger le glossaire : {loadError}
              </p>
              <button
                type="button"
                onClick={() => setReloadNonce((n) => n + 1)}
                className="px-3.5 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-semibold"
              >
                Réessayer
              </button>
            </div>
          ) : filteredRows.length === 0 ? (
            <div className="p-12 text-center text-xs text-slate-500 dark:text-slate-400">
              No glossary terms yet. Add character names or sects above so the LLM translates them consistently.
            </div>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left border-collapse">
                <thead>
                  <tr className="border-b border-slate-200 dark:border-[#23293a] text-[11px] font-semibold text-slate-500 dark:text-slate-400">
                    <th className="py-2.5 px-4">Source Term</th>
                    <th className="py-2.5 px-4 text-right">Arabic Translation (RTL)</th>
                    <th className="py-2.5 px-4 w-36">Gender / Mode</th>
                    <th className="py-2.5 px-4 w-14 text-right">Action</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-200/70 dark:divide-[#1f2536]">
                  {filteredRows.map((row) => (
                    <tr
                      key={row.id}
                      className="hover:bg-slate-50/80 dark:hover:bg-[#181d2b] transition-colors"
                    >
                      <td className="py-2 px-4">
                        <input
                          type="text"
                          value={row.source}
                          onChange={(e) =>
                            setRows((prev) =>
                              prev.map((r) => (r.id === row.id ? { ...r, source: e.target.value } : r))
                            )
                          }
                          aria-label={`Source term ${row.source}`}
                          className="w-full bg-transparent text-xs font-semibold text-slate-900 dark:text-slate-100 focus:outline-none focus:ring-1 focus:ring-indigo-500 rounded px-1.5 py-1"
                        />
                        {(row.type || (row.aliases && row.aliases.length > 0)) && (
                          <div className="flex flex-wrap items-center gap-1 px-1.5 mt-0.5 text-[10px] text-slate-500 dark:text-slate-400">
                            {row.type && (
                              <span className="px-1.5 py-0.5 rounded bg-indigo-500/10 text-indigo-600 dark:text-indigo-300 font-semibold uppercase">
                                {row.type}
                              </span>
                            )}
                            {row.aliases && row.aliases.length > 0 && (
                              <span className="truncate">aliases: {row.aliases.join(', ')}</span>
                            )}
                          </div>
                        )}
                      </td>
                      <td className="py-2 px-4">
                        <input
                          type="text"
                          dir="rtl"
                          value={row.ar}
                          onChange={(e) =>
                            setRows((prev) =>
                              prev.map((r) => (r.id === row.id ? { ...r, ar: e.target.value } : r))
                            )
                          }
                          aria-label={`Arabic value for ${row.source}`}
                          className="w-full bg-transparent text-sm font-arabic font-semibold text-slate-900 dark:text-white focus:outline-none focus:ring-1 focus:ring-violet-500 rounded px-1.5 py-1"
                        />
                      </td>
                      <td className="py-2 px-4">
                        <select
                          aria-label={`Gender for ${row.source}`}
                          value={row.gender}
                          onChange={(e) =>
                            setRows((prev) =>
                              prev.map((r) =>
                                r.id === row.id
                                  ? { ...r, gender: e.target.value as 'male' | 'female' | 'neutral' | 'simple' }
                                  : r
                              )
                            )
                          }
                          className="w-full px-2 py-1 text-xs rounded-md border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0b0d14] text-slate-700 dark:text-slate-200"
                        >
                          <option value="simple">Simple string</option>
                          <option value="male">Male (ذكر)</option>
                          <option value="female">Female (أنثى)</option>
                          <option value="neutral">Neutral (محايد)</option>
                        </select>
                      </td>
                      <td className="py-2 px-4 text-right">
                        <button
                          type="button"
                          onClick={() => setRows((prev) => prev.filter((r) => r.id !== row.id))}
                          aria-label={`Delete term ${row.source}`}
                          className="p-1.5 rounded-md text-slate-400 hover:text-rose-500 hover:bg-rose-500/10 transition-colors"
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      </div>
      <ConfirmDialog
        open={confirmDeleteGlossary}
        title="Supprimer le glossaire"
        description={`Supprimer définitivement le glossaire "${selectedSeries}" ? Cette action est irréversible.`}
        confirmLabel="Supprimer"
        variant="danger"
        busy={deletingGlossary}
        onConfirm={() => void handleConfirmDeleteGlossary()}
        onCancel={() => setConfirmDeleteGlossary(false)}
      />
    </div>
  );
}
