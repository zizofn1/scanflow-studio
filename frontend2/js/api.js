import { BRIDGE_BASE, state, addLog, setLoading, FALLBACK_PLACEHOLDER } from "./state.js";

export function isCloudflareChallenge(html) {
  if (!html || html.length > 90000) return false;
  return /(Just a moment\.\.\.|Checking your browser|cf-browser-verification|challenges\.cloudflare\.com\/turnstile|Attention Required!\s*\|\s*Cloudflare|DDoS-Guard|Enable JavaScript and cookies to continue)/i.test(html);
}

export function buildImageCandidates(rawUrl, isBlob = false, referer = "", isLocalCapture = false) {
  if (isBlob) return [rawUrl];
  if (isLocalCapture || rawUrl.startsWith("/captures/")) {
    return [`${BRIDGE_BASE}${rawUrl.startsWith("/") ? rawUrl : "/" + rawUrl}`];
  }
  const list = [];
  const clean = rawUrl.replace(/^https?:\/\//i, "");
  const wsrv = `https://wsrv.nl/?url=${encodeURIComponent(clean)}&n=-1`;
  const weserv = `https://images.weserv.nl/?url=${encodeURIComponent(clean)}&n=-1`;
  const localProxy = state.bridgeOnline
    ? `${BRIDGE_BASE}/proxy-img?url=${encodeURIComponent(rawUrl)}&referer=${encodeURIComponent(referer || state.sourceUrl || "")}`
    : null;

  if (localProxy) list.push(localProxy);
  if (state.useImageProxy) {
    list.push(wsrv, weserv, rawUrl);
  } else {
    list.push(rawUrl, wsrv, weserv);
  }
  return [...new Set(list)];
}

export function getDisplayUrl(rawUrl, isBlob = false, referer = "", isLocalCapture = false) {
  return buildImageCandidates(rawUrl, isBlob, referer, isLocalCapture)[0] || rawUrl;
}

export function attachImageAutoFallback(imgEl, imgObj) {
  let srcUrl = imgObj.url;
  if (state.showTranslated && imgObj.translatedUrl) srcUrl = imgObj.translatedUrl;
  else if (state.showDebugBoxes && imgObj.debugUrl) srcUrl = imgObj.debugUrl;
  const isLocal = imgObj.isLocalCapture || srcUrl.startsWith("/captures/");
  const candidates = buildImageCandidates(srcUrl, imgObj.isBlob, imgObj.referer, isLocal);
  let attempt = 0;
  imgEl.referrerPolicy = "no-referrer";
  imgEl.src = candidates[0];
  imgEl.onerror = () => {
    attempt += 1;
    if (attempt < candidates.length) {
      imgEl.src = candidates[attempt];
    } else {
      imgEl.onerror = null;
      imgEl.src = FALLBACK_PLACEHOLDER;
    }
  };
}

export async function fetchImageBlob(imgObj) {
  const candidates = buildImageCandidates(imgObj.url, imgObj.isBlob, imgObj.referer, imgObj.isLocalCapture);
  for (const u of candidates) {
    try {
      const resp = await fetch(u, { mode: "cors" });
      if (resp.ok) {
        const blob = await resp.blob();
        if (blob.size > 0) return blob;
      }
    } catch {
      // try next
    }
  }
  throw new Error(`CORS / Anti-hotlink bloqué pour ${imgObj.url.slice(0, 48)}`);
}

export async function checkServerHealth() {
  try {
    const ctrl = new AbortController();
    const tid = setTimeout(() => ctrl.abort(), 1800);
    const resp = await fetch(`${BRIDGE_BASE}/health`, { signal: ctrl.signal });
    clearTimeout(tid);
    if (resp.ok) {
      const data = await resp.json();
      state.bridgeOnline = true;
      state.llamaOnline = Boolean(data.llama_online);
      return data;
    }
  } catch {
    // offline
  }
  state.bridgeOnline = false;
  state.llamaOnline = false;
  return null;
}

export async function fetchCapturesList() {
  const resp = await fetch(`${BRIDGE_BASE}/api/captures`);
  if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
  const data = await resp.json();
  state.capturesList = data.chapters || [];
  return state.capturesList;
}

export async function fetchCaptureDetail(folder) {
  const resp = await fetch(`${BRIDGE_BASE}/api/captures/${encodeURIComponent(folder)}`);
  if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
  return await resp.json();
}

export async function deleteCapture(folder) {
  const resp = await fetch(`${BRIDGE_BASE}/api/captures/${encodeURIComponent(folder)}`, { method: "DELETE" });
  if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
  return await resp.json();
}

export async function runChapterOCR({ folder, lang = "korean", auto_stitch = true, slice_height = 1800, overlap = 250, min_score = 0.65 }) {
  const resp = await fetch(`${BRIDGE_BASE}/api/ocr`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ folder, lang, auto_stitch, slice_height, overlap, min_score })
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(data.detail || `OCR HTTP ${resp.status}`);
  return data;
}

export async function runChapterTranslate({ folder, lang = "korean", series = null, workers = 4, ctx_window = 1 }) {
  const resp = await fetch(`${BRIDGE_BASE}/api/translate`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ folder, lang, series, workers, ctx_window })
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(data.detail || `Translate HTTP ${resp.status}`);
  return data;
}

export async function runChapterTypeset(folder) {
  const resp = await fetch(`${BRIDGE_BASE}/api/typeset`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ folder })
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(data.detail || `Typeset HTTP ${resp.status}`);
  return data;
}

export async function runSinglePageTypeset(folder, pageIdx) {
  const resp = await fetch(`${BRIDGE_BASE}/api/typeset/${encodeURIComponent(folder)}/page/${pageIdx}`, {
    method: "POST"
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(data.detail || `Typeset page HTTP ${resp.status}`);
  return data;
}

export async function saveChapterBubbles(folder, pages) {
  const resp = await fetch(`${BRIDGE_BASE}/api/captures/${encodeURIComponent(folder)}/bubbles`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ pages })
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(data.detail || `Save bubbles HTTP ${resp.status}`);
  return data;
}

export async function importChapterToWorkspace({ title, url, lang, series = "", chapter = "", images }) {
  const resp = await fetch(`${BRIDGE_BASE}/api/chapters/import`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title, url, lang, series, chapter, images })
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(data.detail || `Import HTTP ${resp.status}`);
  return data;
}

export async function startBatchOcrJob({ folders, lang = "auto", auto_stitch = true }) {
  const resp = await fetch(`${BRIDGE_BASE}/api/ocr/batch`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ folders, lang, auto_stitch })
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(data.detail || `Batch OCR HTTP ${resp.status}`);
  return data;
}

export async function searchMangaCatalog(q, source = "all") {
  const resp = await fetch(`${BRIDGE_BASE}/api/manga/search?q=${encodeURIComponent(q)}&source=${encodeURIComponent(source)}`);
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(data.detail || `Search HTTP ${resp.status}`);
  return data;
}

export async function fetchMangaChaptersList(url, maxPages = 30) {
  const resp = await fetch(`${BRIDGE_BASE}/api/manga/chapters?url=${encodeURIComponent(url)}&max_pages=${maxPages}`);
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(data.detail || `Chapters HTTP ${resp.status}`);
  return data;
}

export async function startPipelineJob(payload) {
  const resp = await fetch(`${BRIDGE_BASE}/api/jobs/pipeline`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload)
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(data.detail || `Job HTTP ${resp.status}`);
  return data;
}

export async function cancelPipelineJob(jobId) {
  const resp = await fetch(`${BRIDGE_BASE}/api/jobs/${encodeURIComponent(jobId)}/cancel`, { method: "POST" });
  return await resp.json().catch(() => ({}));
}

export async function listGlossaries() {
  const resp = await fetch(`${BRIDGE_BASE}/api/glossaries`);
  if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
  return await resp.json();
}

export async function getGlossary(series) {
  const resp = await fetch(`${BRIDGE_BASE}/api/glossaries/${encodeURIComponent(series)}`);
  if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
  return await resp.json();
}

export async function saveGlossary(series, entries) {
  const resp = await fetch(`${BRIDGE_BASE}/api/glossaries/${encodeURIComponent(series)}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ entries })
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(data.detail || `Glossary HTTP ${resp.status}`);
  return data;
}

export async function fetchDatasetStats() {
  const resp = await fetch(`${BRIDGE_BASE}/api/dataset/stats`);
  if (!resp.ok) throw new Error(`Dataset HTTP ${resp.status}`);
  return await resp.json();
}

export async function collectDatasetSamples({ folder, page_idx = null, bubble_idx = null, pages = null, auto_ocr = true, lang = "korean", auto_stitch = true }) {
  const resp = await fetch(`${BRIDGE_BASE}/api/dataset/collect`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ folder, page_idx, bubble_idx, pages, auto_ocr, lang, auto_stitch })
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(data.detail || `Collect HTTP ${resp.status}`);
  return data;
}

export async function collectAllChaptersDataset() {
  const resp = await fetch(`${BRIDGE_BASE}/api/dataset/collect-all`, { method: "POST" });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(data.detail || `Collect-all HTTP ${resp.status}`);
  return data;
}

export async function deleteDatasetChapter(folder) {
  const resp = await fetch(`${BRIDGE_BASE}/api/dataset/chapters/${encodeURIComponent(folder)}`, { method: "DELETE" });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(data.detail || `Delete chapter HTTP ${resp.status}`);
  return data;
}

export async function updateDatasetSample(sampleId, { text, translation = null }) {
  const resp = await fetch(`${BRIDGE_BASE}/api/dataset/samples/${encodeURIComponent(sampleId)}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text, translation })
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(data.detail || `Update sample HTTP ${resp.status}`);
  return data;
}

export async function deleteDatasetSample(sampleId) {
  const resp = await fetch(`${BRIDGE_BASE}/api/dataset/samples/${encodeURIComponent(sampleId)}`, {
    method: "DELETE"
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(data.detail || `Delete sample HTTP ${resp.status}`);
  return data;
}

export function getDatasetExportUrl() {
  return `${BRIDGE_BASE}/api/dataset/export`;
}

function fetchChaptersViaExtension(url, timeoutMs = 45000) {
  return new Promise((resolve, reject) => {
    const requestId = `ext_ch_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
    let settled = false;
    const timer = setTimeout(() => {
      if (settled) return;
      settled = true;
      window.removeEventListener("message", onMsg);
      reject(new Error("Extension chapter fetch timed out"));
    }, timeoutMs);

    function onMsg(event) {
      if (event.source !== window || !event.data || typeof event.data !== "object") return;
      if (event.data.type !== "SCANFLOW_EXT_CHAPTERS_RESULT" || event.data.requestId !== requestId) return;
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      window.removeEventListener("message", onMsg);
      if (event.data.ok && Array.isArray(event.data.chapters) && event.data.chapters.length > 0) {
        resolve({ ok: true, title: event.data.title || "", chapters: event.data.chapters });
      } else {
        reject(new Error(event.data.error || "Extension found 0 chapters"));
      }
    }

    window.addEventListener("message", onMsg);
    window.postMessage({ type: "SCANFLOW_EXT_FETCH_CHAPTERS", payload: { url, requestId } }, "*");
  });
}

export async function fetchSeriesChapterList(url) {
  let data = {};
  let serverErr = null;
  try {
    const resp = await fetch(`${BRIDGE_BASE}/api/chapters/list?url=${encodeURIComponent(url)}`);
    data = await resp.json().catch(() => ({}));
    if (resp.ok && Array.isArray(data.chapters) && data.chapters.length > 0) {
      return data;
    }
    if (!resp.ok) serverErr = new Error(data.detail || `Chapter list HTTP ${resp.status}`);
  } catch (err) {
    serverErr = err;
  }

  try {
    return await fetchChaptersViaExtension(url);
  } catch (extErr) {
    if (data && (data.cloudflare || Array.isArray(data.chapters))) return data;
    throw serverErr || extErr;
  }
}

export async function extractViaLocalBridge(targetUrl) {
  setLoading(true, "Extraction via Bridge Python (Playwright + Réseau)...", "127.0.0.1:8000");
  addLog(`Envoi au Bridge Python → ${targetUrl}`, "info");
  const resp = await fetch(`${BRIDGE_BASE}/extract?url=${encodeURIComponent(targetUrl)}`);
  if (!resp.ok) {
    const txt = await resp.text();
    throw new Error(`Bridge HTTP ${resp.status}: ${txt.slice(0, 140)}`);
  }
  return await resp.json();
}

export async function fetchResilient(targetUrl, { engine = "auto", tryDirectFirst = false, expectJson = false } = {}) {
  const proxies = {
    corsproxy: {
      name: "CorsProxy.io",
      fetch: async (u, sig) => {
        const r = await fetch(`https://corsproxy.io/?url=${encodeURIComponent(u)}`, { signal: sig });
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        return await r.text();
      }
    },
    allorigins: {
      name: "AllOrigins JSON",
      fetch: async (u, sig) => {
        const r = await fetch(`https://api.allorigins.win/get?url=${encodeURIComponent(u)}`, { signal: sig });
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        const j = await r.json();
        if (!j || typeof j.contents !== "string" || !j.contents.length) throw new Error("Vide");
        return j.contents;
      }
    },
    corslol: {
      name: "CORS.lol",
      fetch: async (u, sig) => {
        const r = await fetch(`https://api.cors.lol/?url=${encodeURIComponent(u)}`, { signal: sig });
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        return await r.text();
      }
    },
    x2u: {
      name: "X2U Proxy",
      fetch: async (u, sig) => {
        const r = await fetch(`https://cors.x2u.in/${u}`, { signal: sig });
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        return await r.text();
      }
    }
  };

  const chain = [];
  if (tryDirectFirst) {
    chain.push({
      name: "Direct Fetch",
      fetch: async (u, sig) => {
        const r = await fetch(u, { signal: sig });
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        return await r.text();
      }
    });
  }
  if (engine === "auto") {
    chain.push(proxies.corsproxy, proxies.allorigins, proxies.corslol, proxies.x2u);
  } else if (proxies[engine]) {
    chain.push(proxies[engine]);
  } else {
    chain.push(proxies.corsproxy, proxies.allorigins);
  }

  let lastErr = null;
  let sawCloudflare = false;
  for (const step of chain) {
    try {
      setLoading(true, `Requête via ${step.name}...`, targetUrl.slice(0, 46));
      addLog(`Tentative [${step.name}] → ${targetUrl}`, "info");
      const ctrl = new AbortController();
      const tid = setTimeout(() => ctrl.abort(), 14000);
      const text = await step.fetch(targetUrl, ctrl.signal);
      clearTimeout(tid);
      if (expectJson) {
        const parsed = JSON.parse(text);
        addLog(`Succès JSON via ${step.name}`, "success");
        return parsed;
      }
      if (isCloudflareChallenge(text)) {
        sawCloudflare = true;
        addLog(`${step.name} bloqué par Cloudflare`, "warn");
        continue;
      }
      if (text && text.length > 150) {
        addLog(`HTML récupéré via ${step.name} (${(text.length / 1024).toFixed(1)} Ko)`, "success");
        return text;
      }
      throw new Error("Réponse vide");
    } catch (err) {
      lastErr = err;
      addLog(`Échec [${step.name}] : ${err.name === "AbortError" ? "Timeout" : err.message}`, "warn");
    }
  }
  if (sawCloudflare) {
    throw new Error("Site protégé par Cloudflare. Utilisez l'extension WebtoonSnap, Grabber F12 ou Bridge Python.");
  }
  throw lastErr || new Error("Tous les proxys ont échoué.");
}
