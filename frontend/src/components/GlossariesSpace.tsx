import { useEffect, useMemo, useRef, useState } from 'react';
import {
  BookMarked,
  Download,
  Loader2,
  Plus,
  Save,
  Search,
  Trash2,
  Upload,
} from 'lucide-react';
import type { GlossaryEntryValue, GlossaryGender } from '../types/scanflow';
import { fetchGlossary, saveGlossary } from '../services/api';

interface GlossariesSpaceProps {
  seriesList: string[];
  onRefreshSeriesList: () => Promise<void>;
  onNotify: (title: string, description: string, variant?: 'info' | 'success' | 'warning' | 'error') => void;
  onLog: (source: string, message: string, level?: 'info' | 'success' | 'warn' | 'error') => void;
}

interface EditableRow {
  id: string;
  source: string;
  ar: string;
  gender: GlossaryGender | 'simple';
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
      gender: value.gender || 'neutral',
    };
  });
}

function rowsToEntries(rows: EditableRow[]): Record<string, GlossaryEntryValue> {
  const out: Record<string, GlossaryEntryValue> = {};
  for (const row of rows) {
    const key = row.source.trim();
    const ar = row.ar.trim();
    if (!key || !ar) continue;
    if (row.gender === 'simple') {
      out[key] = ar;
    } else {
      out[key] = { ar, gender: row.gender };
    }
  }
  return out;
}

export function GlossariesSpace({
  seriesList,
  onRefreshSeriesList,
  onNotify,
  onLog,
}: GlossariesSpaceProps) {
  const [selectedSeries, setSelectedSeries] = useState<string>(seriesList[0] || '');
  const [rows, setRows] = useState<EditableRow[]>([]);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [search, setSearch] = useState('');

  // Quick-add form
  const [newSource, setNewSource] = useState('');
  const [newArabic, setNewArabic] = useState('');
  const [newGender, setNewGender] = useState<GlossaryGender | 'simple'>('male');

  // New series creation
  const [newSeriesName, setNewSeriesName] = useState('');
  const fileInputRef = useRef<HTMLInputElement | null>(null);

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
      try {
        const data = await fetchGlossary(selectedSeries);
        if (active) setRows(entriesToRows(data.entries || {}));
      } finally {
        if (active) setLoading(false);
      }
    })();
    return () => {
      active = false;
    };
  }, [selectedSeries]);

  const filteredRows = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return rows;
    return rows.filter(
      (r) => r.source.toLowerCase().includes(q) || r.ar.toLowerCase().includes(q)
    );
  }, [rows, search]);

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
    await saveGlossary(name, {});
    await onRefreshSeriesList();
    setSelectedSeries(name);
    setRows([]);
    setNewSeriesName('');
    onNotify('Glossary created', `New dictionary initialized for ${name}.`, 'success');
  };

  const handleExportJson = () => {
    const payload = JSON.stringify(rowsToEntries(rows), null, 2);
    const blob = new Blob([payload], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `${selectedSeries.replace(/\s+/g, '_').toLowerCase()}_glossary.json`;
    a.click();
    URL.revokeObjectURL(url);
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
            disabled={saving || !selectedSeries}
            onClick={handleSave}
            className="inline-flex items-center gap-1.5 px-4 py-2 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-semibold disabled:opacity-50"
          >
            {saving ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Save className="h-3.5 w-3.5" />}
            <span>Save Glossary</span>
          </button>
        </div>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-5 items-start">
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
                onChange={(e) => setNewGender(e.target.value as GlossaryGender | 'simple')}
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
                                  ? { ...r, gender: e.target.value as GlossaryGender | 'simple' }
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
    </div>
  );
}
