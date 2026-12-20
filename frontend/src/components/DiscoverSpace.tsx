import { useEffect, useMemo, useRef, useState } from 'react';
import {
  CheckCircle2,
  Chrome,
  Download,
  FileCode2,
  FolderPlus,
  Link2,
  Loader2,
  ShieldAlert,
  Upload,
} from 'lucide-react';
import type { CaptureSummary } from '../types/scanflow';
import { extractChapterUrl, importChapterToWorkspace } from '../services/api';
import { parseChapterRange } from '../utils/grouping';
import { inferPipelineLangFromUrl } from '../utils/lang';

interface DiscoverSpaceProps {
  onImportedChapter: (capture: CaptureSummary, openNow: boolean) => void;
  onNotify: (title: string, description: string, variant?: 'info' | 'success' | 'warning' | 'error') => void;
  onLog: (source: string, message: string, level?: 'info' | 'success' | 'warn' | 'error') => void;
  embedded?: boolean;
}

const MAX_LOCAL_IMAGES = 40;

export function DiscoverSpace({ onImportedChapter, onNotify, onLog, embedded = false }: DiscoverSpaceProps) {
  // Direct URL / HTML / Drop Extractor state
  const [extractMode, setExtractMode] = useState<'url' | 'html' | 'local'>('url');
  const [directUrl, setDirectUrl] = useState('');
  const [chapterRange, setChapterRange] = useState('');
  const [rawHtmlInput, setRawHtmlInput] = useState('');
  const [extractedPreview, setExtractedPreview] = useState<{
    title: string;
    series: string;
    chapter: string;
    url: string;
    lang: string;
    warning?: string;
    images: Array<{ url?: string; data_url?: string }>;
  } | null>(null);
  const [extractingDirect, setExtractingDirect] = useState(false);
  const [savingWorkspace, setSavingWorkspace] = useState(false);
  const [cloudflareWarning, setCloudflareWarning] = useState(false);

  // Chrome Extension (WebtoonSnap) bridge state
  const [extConnected, setExtConnected] = useState(false);
  const [extStatusMsg, setExtStatusMsg] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  // Listen for WebtoonSnap Chrome Extension postMessage events
  useEffect(() => {
    const onMessage = (event: MessageEvent) => {
      const data = event.data;
      if (!data || typeof data !== 'object') return;
      if (data.type === 'SCANFLOW_PONG') {
        setExtConnected(true);
        onLog('WebtoonSnap', 'Extension Chrome détectée et prête pour le bypass Cloudflare.', 'success');
      } else if (data.type === 'SCANFLOW_EXT_STATUS') {
        const st = data.status && typeof data.status === 'object' ? data.status : data;
        const msg =
          String(
            st.error ||
              st.statusText ||
              data.message ||
              (typeof data.status === 'string' ? data.status : '') ||
              'Capture en cours via WebtoonSnap...'
          );
        setExtStatusMsg(msg);
        onLog('WebtoonSnap', msg, st.error || data.error ? 'error' : 'info');
        if (data.done && Array.isArray(data.images)) {
          setExtractedPreview({
            title: data.title || 'WebtoonSnap Capture',
            series: data.series || data.title || 'Captured Series',
            chapter: data.chapter || '1',
            url: data.url || directUrl,
            lang: 'kr',
            images: data.images.map((u: string) => ({ url: u })),
          });
          setCloudflareWarning(false);
          onNotify('Capture WebtoonSnap terminée', `${data.images.length} images prêtes à être importées.`, 'success');
        } else if (
          data.status &&
          typeof data.status === 'object' &&
          !st.running &&
          !st.error &&
          (Number(st.totalSaved || 0) > 0 || Boolean(st.lastFolder))
        ) {
          setCloudflareWarning(false);
          onNotify(
            'Capture WebtoonSnap terminée',
            st.statusText || `${Number(st.totalSaved || 0)} fichiers envoyés vers ScanFlow Studio.`,
            'success'
          );
        }
      }
    };
    window.addEventListener('message', onMessage);
    window.postMessage({ type: 'SCANFLOW_PING' }, '*');
    return () => window.removeEventListener('message', onMessage);
  }, [directUrl, onLog, onNotify]);

  const handleDirectExtract = async (e: React.FormEvent) => {
    e.preventDefault();
    setCloudflareWarning(false);

    if (extractMode === 'url') {
      if (!directUrl.trim()) {
        onNotify('URL required', 'Paste a chapter or series URL to extract.', 'warning');
        return;
      }
      setExtractingDirect(true);
      try {
        const rangeNums = parseChapterRange(chapterRange);
        const ext = await extractChapterUrl(directUrl.trim());
        if (ext.cloudflare_blocked) {
          setCloudflareWarning(true);
          onNotify('Cloudflare detected', 'Trigger WebtoonSnap Extension to bypass protection.', 'warning');
          return;
        }
        const inferredChapter = rangeNums.length > 0 ? rangeNums.join(',') : '1';
        setExtractedPreview({
          title: ext.title || 'Extracted Chapter',
          series: ext.title.replace(/[-_]\d+$/, '') || 'Direct Extract',
          chapter: inferredChapter,
          url: directUrl.trim(),
          lang: inferPipelineLangFromUrl(directUrl),
          images: ext.images.map((u) => ({ url: u })),
        });
        onLog('Extractor', `${ext.images.length} planches extraites depuis ${directUrl.trim()}`, 'success');
      } catch (err) {
        onNotify('Extraction error', err instanceof Error ? err.message : 'Unable to extract URL.', 'error');
      } finally {
        setExtractingDirect(false);
      }
      return;
    }

    if (extractMode === 'html') {
      const matches = Array.from(
        rawHtmlInput.matchAll(/https?:\/\/[^\s"'<>]+\.(?:jpg|jpeg|png|webp)(?:\?[^\s"'<>]*)?/gi)
      ).map((m) => m[0]);
      const unique = Array.from(new Set(matches));
      if (unique.length === 0) {
        onNotify('No image URLs found', 'Paste HTML or direct image links ending in .jpg, .png, or .webp.', 'warning');
        return;
      }
      setExtractedPreview({
        title: 'HTML Batch Import',
        series: 'Custom HTML Import',
        chapter: '1',
        url: '',
        lang: 'kr',
        images: unique.map((u) => ({ url: u })),
      });
      onNotify('Parsed image links', `Found ${unique.length} unique images ready to save to workspace.`, 'success');
    }
  };

  const handleLocalFiles = async (files: FileList | null) => {
    if (!files || files.length === 0) return;
    const imageFiles = Array.from(files).filter((f) => f.type.startsWith('image/'));
    if (imageFiles.length === 0) {
      onNotify('Supported files', 'Drop PNG, JPG, or WebP chapter pages (or a local ZIP in local bridge mode).', 'warning');
      return;
    }

    const truncated = imageFiles.length > MAX_LOCAL_IMAGES;
    const selectedFiles = imageFiles.slice(0, MAX_LOCAL_IMAGES);
    const dataUrls = await Promise.all(
      selectedFiles.map(
        (file) =>
          new Promise<string>((resolve) => {
            const reader = new FileReader();
            reader.onload = () => resolve(String(reader.result || ''));
            reader.readAsDataURL(file);
          })
      )
    );

    const warning = truncated
      ? `Import limité à ${MAX_LOCAL_IMAGES} images sur ${imageFiles.length} sélectionnées (${imageFiles.length - MAX_LOCAL_IMAGES} ignorée(s)).`
      : undefined;

    const baseName = imageFiles[0].name.replace(/\.[^.]+$/, '').replace(/[_-]?\d+$/, '') || 'Local Upload';
    setExtractedPreview({
      title: `${baseName} (Local Import)`,
      series: baseName,
      chapter: '1',
      url: '',
      lang: 'kr',
      warning,
      images: dataUrls.filter(Boolean).map((data_url) => ({ data_url })),
    });
    if (warning) {
      onNotify('Limite de 40 images', warning, 'warning');
      onLog('Extractor', warning, 'warn');
    } else {
      onNotify('Local images loaded', `${dataUrls.length} pages ready to save to workspace.`, 'success');
    }
  };

  const handleTriggerExtension = () => {
    const target = directUrl.trim() || 'https://comic.naver.com/';
    window.postMessage({ type: 'SCANFLOW_PING' }, '*');
    window.postMessage(
      { type: 'SCANFLOW_EXT_EXTRACT', payload: { url: target, autoSendLocal: true } },
      '*'
    );
    setExtStatusMsg(
      extConnected
        ? `WebtoonSnap capturing ${target} in background tab...`
        : 'Signal SCANFLOW_EXT_EXTRACT envoyé — installez ou activez WebtoonSnap Chrome Extension.'
    );
    onLog('WebtoonSnap', `POST_MESSAGE SCANFLOW_EXT_EXTRACT -> ${target}`, 'info');
  };

  const handleSaveToWorkspace = async (openNow: boolean) => {
    if (!extractedPreview) return;
    setSavingWorkspace(true);
    try {
      const res = await importChapterToWorkspace(extractedPreview);
      onLog('Workspace', `Chapitre importé dans data/captures/${res.folder}`, 'success');
      onNotify('Saved to Workspace', `${res.capture.title} added to data/captures/`, 'success');
      setExtractedPreview(null);
      setDirectUrl('');
      setChapterRange('');
      onImportedChapter(res.capture, openNow);
    } catch (err) {
      onNotify('Import failed', err instanceof Error ? err.message : 'Unable to save to workspace.', 'error');
    } finally {
      setSavingWorkspace(false);
    }
  };

  const parsedRangePreview = useMemo(() => parseChapterRange(chapterRange), [chapterRange]);

  return (
    <div className="space-y-8">
      {/* Header */}
      <section className="space-y-4">
        <div>
          {!embedded && (
            <h1 className="text-xl sm:text-2xl font-bold tracking-tight text-slate-900 dark:text-white">
              Rechercher & Extraire
            </h1>
          )}
          <p className={`text-xs sm:text-sm text-slate-500 dark:text-slate-400 ${embedded ? '' : 'mt-0.5'}`}>
            Extract chapters directly by URL, HTML source, local files, or from the Browser Extension inbox.
          </p>
        </div>
      </section>

      {/* Direct URL / Multi-Chapter / HTML / Local Drop & WebtoonSnap Extension */}
      <section className="rounded-xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] p-5 space-y-5">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
          <div>
            <h2 className="text-sm font-bold text-slate-900 dark:text-white">
              Direct URL, Multi-Chapter & Local Import
            </h2>
            <p className="text-xs text-slate-500 dark:text-slate-400">
              Extract single or batch chapter ranges, paste raw HTML links, drop local pages, or bypass Cloudflare with WebtoonSnap.
            </p>
          </div>

          {/* Mode tabs */}
          <div className="inline-flex p-1 rounded-lg bg-slate-100 dark:bg-[#0b0d14] border border-slate-200 dark:border-[#23293a] self-start">
            {[
              { id: 'url' as const, label: 'URL & Range', icon: Link2 },
              { id: 'html' as const, label: 'Raw HTML', icon: FileCode2 },
              { id: 'local' as const, label: 'Local Drop', icon: Upload },
            ].map((tab) => {
              const Icon = tab.icon;
              return (
                <button
                  key={tab.id}
                  type="button"
                  onClick={() => setExtractMode(tab.id)}
                  className={`inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold rounded-md transition-colors whitespace-nowrap ${
                    extractMode === tab.id
                      ? 'bg-white dark:bg-[#1f263b] text-slate-900 dark:text-white shadow-xs'
                      : 'text-slate-500 dark:text-slate-400 hover:text-slate-800 dark:hover:text-slate-200'
                  }`}
                >
                  <Icon className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>{tab.label}</span>
                </button>
              );
            })}
          </div>
        </div>

        {extractMode === 'url' && (
          <form onSubmit={handleDirectExtract} className="space-y-3">
            <div className="grid grid-cols-1 md:grid-cols-12 gap-3">
              <div className="md:col-span-7">
                <label className="block text-[11px] font-semibold text-slate-600 dark:text-slate-400 mb-1">
                  Chapter or Series URL
                </label>
                <input
                  type="url"
                  value={directUrl}
                  onChange={(e) => setDirectUrl(e.target.value)}
                  placeholder="https://comic.naver.com/webtoon/detail?titleId=... or https://www.webtoons.com/..."
                  className="w-full px-3.5 py-2 text-xs rounded-lg border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0b0d14] text-slate-900 dark:text-white"
                />
              </div>

              <div className="md:col-span-3">
                <label className="block text-[11px] font-semibold text-slate-600 dark:text-slate-400 mb-1">
                  Chapter Range (optional)
                </label>
                <input
                  type="text"
                  value={chapterRange}
                  onChange={(e) => setChapterRange(e.target.value)}
                  placeholder="42, 1-5, 1,3,7, or +5"
                  className="w-full px-3.5 py-2 text-xs font-mono-tabular rounded-lg border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0b0d14] text-slate-900 dark:text-white"
                />
              </div>

              <div className="md:col-span-2 flex items-end">
                <button
                  type="submit"
                  disabled={extractingDirect}
                  className="w-full inline-flex items-center justify-center gap-1.5 px-4 py-2 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-semibold transition-colors disabled:opacity-50 whitespace-nowrap"
                >
                  {extractingDirect ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Download className="h-3.5 w-3.5" />}
                  <span>Extract</span>
                </button>
              </div>
            </div>

            {parsedRangePreview.length > 0 && (
              <div className="text-xs text-slate-500 dark:text-slate-400 font-mono-tabular">
                Target chapters: {parsedRangePreview.slice(0, 12).join(', ')}
                {parsedRangePreview.length > 12 ? ` (+${parsedRangePreview.length - 12} more)` : ''}
              </div>
            )}
          </form>
        )}

        {extractMode === 'html' && (
          <form onSubmit={handleDirectExtract} className="space-y-3">
            <textarea
              rows={4}
              value={rawHtmlInput}
              onChange={(e) => setRawHtmlInput(e.target.value)}
              placeholder="Paste raw page HTML or newline-separated image URLs (.jpg, .png, .webp)..."
              className="w-full p-3 text-xs font-mono rounded-lg border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0b0d14] text-slate-900 dark:text-slate-100"
            />
            <button
              type="submit"
              className="inline-flex items-center gap-1.5 px-4 py-2 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-semibold"
            >
              <FileCode2 className="h-3.5 w-3.5" />
              <span>Parse Image Links</span>
            </button>
          </form>
        )}

        {extractMode === 'local' && (
          <div
            onDragOver={(e) => e.preventDefault()}
            onDrop={(e) => {
              e.preventDefault();
              handleLocalFiles(e.dataTransfer.files);
            }}
            className="rounded-xl border-2 border-dashed border-slate-300 dark:border-[#2a3146] bg-slate-50/70 dark:bg-[#0b0d14]/60 p-8 text-center"
          >
            <Upload className="h-7 w-7 mx-auto text-indigo-500 mb-2" aria-hidden="true" />
            <p className="text-xs font-semibold text-slate-800 dark:text-slate-200">
              Drag & drop chapter images (PNG, JPG, WebP) or select from disk
            </p>
            <p className="text-[11px] text-slate-500 dark:text-slate-400 mt-1">
              Pages are ordered automatically and prepared for Smart Stitch & OCR.
            </p>
            <input
              ref={fileInputRef}
              type="file"
              accept="image/*"
              multiple
              onChange={(e) => handleLocalFiles(e.target.files)}
              className="hidden"
            />
            <button
              type="button"
              onClick={() => fileInputRef.current?.click()}
              className="mt-4 inline-flex items-center gap-1.5 px-4 py-2 rounded-lg border border-slate-300 dark:border-[#2a3146] bg-white dark:bg-[#131722] text-xs font-semibold text-slate-800 dark:text-slate-100 hover:bg-slate-100 dark:hover:bg-[#1a2030]"
            >
              <span>Browse Local Files</span>
            </button>
          </div>
        )}

        {/* Cloudflare Bypass / WebtoonSnap Chrome Extension Bar */}
        <div
          className={`flex flex-col sm:flex-row sm:items-center justify-between gap-3 rounded-lg border p-3.5 ${
            cloudflareWarning
              ? 'border-amber-500/40 bg-amber-500/10'
              : 'border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0f131f]'
          }`}
        >
          <div className="flex items-start gap-2.5">
            {cloudflareWarning ? (
              <ShieldAlert className="h-4 w-4 text-amber-500 shrink-0 mt-0.5" aria-hidden="true" />
            ) : (
              <Chrome className="h-4 w-4 text-indigo-500 shrink-0 mt-0.5" aria-hidden="true" />
            )}
            <div className="text-xs">
              <div className="font-semibold text-slate-900 dark:text-slate-100">
                WebtoonSnap Chrome Extension · {extConnected ? 'Connected' : 'Ready via postMessage'}
              </div>
              <p className="text-slate-500 dark:text-slate-400 mt-0.5">
                {extStatusMsg ||
                  'Bypass Cloudflare challenges automatically by capturing chapter pages inside a background browser tab.'}
              </p>
            </div>
          </div>

          <button
            type="button"
            onClick={handleTriggerExtension}
            className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg border border-indigo-500/35 bg-indigo-600/10 hover:bg-indigo-600/20 text-indigo-700 dark:text-indigo-300 text-xs font-semibold transition-colors whitespace-nowrap shrink-0"
          >
            <Chrome className="h-3.5 w-3.5" aria-hidden="true" />
            <span>Capture via Extension</span>
          </button>
        </div>

        {/* Extracted Preview & Save to Workspace CTA */}
        {extractedPreview && (
          <div className="rounded-xl border border-emerald-500/30 bg-emerald-500/5 p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-4">
            <div className="flex items-center gap-3 min-w-0">
              <CheckCircle2 className="h-5 w-5 text-emerald-500 shrink-0" aria-hidden="true" />
              <div className="min-w-0">
                <div className="text-xs font-bold text-slate-900 dark:text-white truncate">
                  {extractedPreview.title}
                </div>
                <div className="text-[11px] text-slate-500 dark:text-slate-400 font-mono-tabular">
                  {extractedPreview.images.length} images ready · Series: {extractedPreview.series} · Ch. {extractedPreview.chapter}
                </div>
                {extractedPreview.warning && (
                  <div className="mt-1 inline-flex items-center gap-1.5 text-[11px] font-semibold text-amber-600 dark:text-amber-400">
                    <ShieldAlert className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                    <span>{extractedPreview.warning}</span>
                  </div>
                )}
              </div>
            </div>

            <div className="flex items-center gap-2 shrink-0">
              <button
                type="button"
                disabled={savingWorkspace}
                onClick={() => handleSaveToWorkspace(false)}
                className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg border border-slate-300 dark:border-[#2a3146] bg-white dark:bg-[#131722] text-xs font-semibold text-slate-800 dark:text-slate-100 hover:bg-slate-50 dark:hover:bg-[#1a2030] whitespace-nowrap"
              >
                <FolderPlus className="h-3.5 w-3.5" aria-hidden="true" />
                <span>Save to Workspace</span>
              </button>
              <button
                type="button"
                disabled={savingWorkspace}
                onClick={() => handleSaveToWorkspace(true)}
                className="inline-flex items-center gap-1.5 px-4 py-2 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white text-xs font-semibold whitespace-nowrap"
              >
                {savingWorkspace ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <FolderPlus className="h-3.5 w-3.5" />}
                <span>Save & Open Studio</span>
              </button>
            </div>
          </div>
        )}
      </section>
    </div>
  );
}
