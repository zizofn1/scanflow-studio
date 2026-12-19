export const BRIDGE_BASE =
  location.protocol === "http:" && location.port === "8000"
    ? ""
    : "http://127.0.0.1:8000";

export const AD_ICON_PATTERN =
  /(logo|avatar|icon|favicon|banner|discord|patreon|ko-fi|kofi|paypal|facebook|twitter|instagram|ads|adserver|doubleclick|gravatar|emoji|smiley|spinner|loading|placeholder|bg_transparency|thumb_small|button|badge|watermark|comment|profile|pixel\.gif|spacer\.gif|\.svg(\?|$))/i;

export const FALLBACK_PLACEHOLDER =
  "https://placehold.co/800x1100/1e293b/94a3b8?text=Image+Bloquee";

export const state = {
  images: [],          // { id, url, debugUrl, selected, filteredByHeuristic, width, height, isBlob, isLocalCapture, referer }
  chapterTitle: "Chapitre",
  sourceUrl: "",
  activeCaptureFolder: null,
  captureLang: "korean",
  ocrPages: null,
  translatedPages: null,
  showDebugBoxes: false,
  showTranslated: false,
  autoStitch: true,
  activeSeries: "default",
  activeJobId: null,
  filterFlaggedOnly: false,
  selectedManhwaSeries: null,
  capturesList: [],
  viewMode: "grid",    // 'grid' | 'webtoon' | 'reader' | 'bubbles'
  minWidth: 200,
  showFiltered: false,
  useImageProxy: true,
  bridgeOnline: false,
  llamaOnline: false,
  mdChaptersCache: [],
  logs: [],
  webtoonGap: false,
  webtoonWidth: 80,
  autoScrollActive: false,
  autoScrollRaf: null,
  readerIndex: 0,
  readerZoom: 100,
  lightboxIndex: 0,
  exportFormat: "json",
  history: [],
  confirmCallback: null,
  lang: "fr"
};

export const $ = (id) => document.getElementById(id);

export function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function showToast(message, type = "info") {
  const container = $("toastContainer");
  if (!container) return;
  const styles = {
    success: "bg-emerald-600 text-white border-emerald-500",
    error: "bg-rose-600 text-white border-rose-500",
    warning: "bg-amber-500 text-slate-950 border-amber-400",
    info: "bg-slate-900 dark:bg-indigo-600 text-white border-slate-700 dark:border-indigo-500"
  };
  const toast = document.createElement("div");
  toast.className = `animate-fade-in pointer-events-auto px-4 py-3 rounded-2xl border shadow-xl text-xs font-semibold flex items-center justify-between gap-3 transition-all duration-200 ${styles[type] || styles.info}`;
  toast.innerHTML = `<span class="leading-snug">${escapeHtml(message)}</span>`;
  container.appendChild(toast);
  setTimeout(() => {
    toast.classList.add("opacity-0", "translate-y-1");
    setTimeout(() => toast.remove(), 220);
  }, 4000);
}

export function showConfirm(title, message, onConfirm) {
  $("confirmTitle").textContent = title;
  $("confirmMessage").textContent = message;
  state.confirmCallback = onConfirm;
  $("modalConfirm").classList.remove("hidden");
}

export function copyToClipboard(text, successMsg = "Copié !") {
  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(text).then(
      () => showToast(successMsg, "success"),
      () => fallbackCopy(text, successMsg)
    );
    return;
  }
  fallbackCopy(text, successMsg);
}

function fallbackCopy(text, successMsg) {
  try {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.left = "-9999px";
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(ta);
    showToast(ok ? successMsg : "Impossible de copier.", ok ? "success" : "warning");
  } catch (err) {
    showToast("Erreur copie : " + err.message, "error");
  }
}

export function triggerBlobDownload(blob, filename) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  setTimeout(() => URL.revokeObjectURL(url), 5000);
}

export function addLog(msg, level = "info") {
  const time = new Date().toLocaleTimeString();
  state.logs.push({ time, msg, level });
  if (state.logs.length > 80) state.logs.shift();

  const badge = $("logCountBadge");
  if (badge) {
    badge.textContent = state.logs.length;
    badge.classList.remove("hidden");
  }
  const list = $("diagnosticLogList");
  if (!list) return;
  const colors = {
    info: "text-slate-300",
    success: "text-emerald-400",
    warn: "text-amber-400",
    error: "text-rose-400"
  };
  const row = document.createElement("div");
  row.className = colors[level] || colors.info;
  row.textContent = `[${time}] ${msg}`;
  list.appendChild(row);
  list.scrollTop = list.scrollHeight;
}

function _formatEta(sec) {
  if (sec == null || !Number.isFinite(sec) || sec <= 0) return "";
  if (sec < 60) return `~${Math.round(sec)}s restant`;
  const m = Math.floor(sec / 60);
  const s = Math.round(sec % 60);
  return `~${m}m ${s.toString().padStart(2, "0")}s restant`;
}

export function setLoading(active, text = "Traitement en cours...", sub = "", pct = null, etaSec = null) {
  const banner = $("loadingBanner");
  if (!banner) return;
  banner.classList.toggle("hidden", !active);
  $("loadingText").textContent = text;
  $("loadingSub").textContent = sub || "";

  const pctEl = $("loadingPct");
  const etaEl = $("loadingEta");
  const trackEl = $("loadingBarTrack");
  const fillEl = $("loadingBarFill");
  const hasPct = active && typeof pct === "number" && Number.isFinite(pct);

  if (pctEl) {
    pctEl.classList.toggle("hidden", !hasPct);
    if (hasPct) pctEl.textContent = `${Math.max(0, Math.min(100, Math.round(pct)))}%`;
  }
  if (etaEl) {
    const etaTxt = active ? _formatEta(etaSec) : "";
    etaEl.classList.toggle("hidden", !etaTxt);
    etaEl.textContent = etaTxt;
  }
  if (trackEl && fillEl) {
    trackEl.classList.toggle("hidden", !hasPct);
    if (hasPct) fillEl.style.width = `${Math.max(0, Math.min(100, pct))}%`;
  }

  const btn = $("btnExtractUrl");
  if (btn) {
    btn.disabled = active;
    btn.classList.toggle("opacity-60", active);
  }
}

export function getVisibleImages() {
  if (state.showFiltered) return state.images;
  return state.images.filter((img) => {
    if (img.filteredByHeuristic) return false;
    if (img.width > 0 && img.width < state.minWidth) return false;
    return true;
  });
}

export function loadHistory() {
  try {
    const raw = localStorage.getItem("scanflow_history_v2");
    state.history = raw ? JSON.parse(raw) : [];
  } catch {
    state.history = [];
  }
  updateHistoryBadge();
}

export function saveToHistory(title, url, count) {
  if (!url || url.startsWith("demo://")) return;
  state.history = state.history.filter((h) => h.url !== url);
  state.history.unshift({ title, url, count, date: new Date().toLocaleString() });
  state.history = state.history.slice(0, 25);
  try {
    localStorage.setItem("scanflow_history_v2", JSON.stringify(state.history));
  } catch {}
  updateHistoryBadge();
}

export function updateHistoryBadge() {
  const badge = $("historyBadge");
  if (!badge) return;
  badge.textContent = state.history.length;
  badge.classList.toggle("hidden", state.history.length === 0);
}
