const REFERER_RULE_ID = 9001;

let state = {
  running: false,
  stopRequested: false,
  requestId: '',
  urlsOnly: false,
  images: [],
  referer: '',
  queueIndex: 0,
  queueTotal: 0,
  progress: 0,
  totalSaved: 0,
  folder: null,
  lastFolder: null,
  captchaDetected: false,
  statusText: '',
  subStatus: '',
  error: null
};

let activeDebugTabId = null;
let activeChaptersFetch = null;

chrome.debugger.onDetach.addListener((source) => {
  if (source.tabId === activeDebugTabId) {
    activeDebugTabId = null;
  }
});

chrome.tabs.onRemoved.addListener((tabId) => {
  if (activeChaptersFetch) {
    if (activeChaptersFetch.closingTabIds && activeChaptersFetch.closingTabIds.has(tabId)) {
      activeChaptersFetch.closingTabIds.delete(tabId);
      activeChaptersFetch.tabIds?.delete(tabId);
    } else if (activeChaptersFetch.tabIds && activeChaptersFetch.tabIds.has(tabId)) {
      activeChaptersFetch.cancelled = true;
      activeChaptersFetch.tabIds.delete(tabId);
    }
  }
  chrome.storage.local.get('wsManualCrop', (data) => {
    if (data?.wsManualCrop?.tabId === tabId) {
      chrome.storage.local.remove('wsManualCrop');
    }
  });
});

function normalizeChapterNumber(raw) {
  if (raw === null || raw === undefined || typeof raw === 'boolean') return null;
  const cleaned = String(raw)
    .trim()
    .replace(/^(?:ch(?:apter)?|chapitre|ep(?:isode)?)\s*\.?\s*/i, '')
    .trim();
  if (!cleaned || !/^\d+(?:\.\d+)?$/.test(cleaned)) return null;
  const [intPartRaw, fracPartRaw] = cleaned.split('.');
  const intPart = intPartRaw.replace(/^0+(?=\d)/, '') || '0';
  if (!fracPartRaw) return intPart;
  const fracPart = fracPartRaw.replace(/0+$/, '');
  return fracPart ? `${intPart}.${fracPart}` : intPart;
}

function parseDateSortKey(raw) {
  if (raw === null || raw === undefined) return { has: 0, ts: 0, str: '' };
  if (typeof raw === 'number' && Number.isFinite(raw)) return { has: 1, ts: raw, str: '' };
  const txt = String(raw).trim();
  if (!txt) return { has: 0, ts: 0, str: '' };
  if (/^\d+(?:\.\d+)?$/.test(txt)) {
    const n = Number(txt);
    if (Number.isFinite(n)) return { has: 1, ts: n, str: '' };
  }
  const parsed = Date.parse(txt);
  if (!Number.isNaN(parsed)) return { has: 1, ts: parsed / 1000, str: txt };
  return { has: 1, ts: 0, str: txt };
}

function extractChapterSubtitle(item) {
  const explicit = String(item?.subtitle || '').trim();
  if (explicit) return explicit;
  const title = String(item?.title || '').trim();
  for (const sep of ['—', '–', ':']) {
    const idx = title.indexOf(sep);
    if (idx !== -1) {
      const tail = title.slice(idx + 1).trim();
      if (tail) return tail;
    }
  }
  return '';
}

function normalizeChapterUrlKey(raw) {
  return String(raw || '').trim().toLowerCase().replace(/\/+$/, '');
}

function dedupeChapters(items) {
  if (!Array.isArray(items) || items.length === 0) return [];
  const buckets = new Map();
  const bucketOrder = [];

  for (let idx = 0; idx < items.length; idx++) {
    const it = items[idx];
    if (!it || typeof it !== 'object') continue;
    const canon = normalizeChapterNumber(it.chapter);
    let bkey;
    if (canon !== null) {
      bkey = `num:${canon}`;
    } else {
      const normTitle = String(it.title || '').trim().toLowerCase().replace(/\s+/g, ' ');
      const normUrl = normalizeChapterUrlKey(it.url);
      bkey = `nonnum:${normTitle}|${normUrl}`;
    }
    if (!buckets.has(bkey)) {
      buckets.set(bkey, []);
      bucketOrder.push(bkey);
    }
    buckets.get(bkey).push({ idx, it, canon });
  }

  const groupCounts = new Map();
  const groupFirstSeen = new Map();
  for (const bkey of bucketOrder) {
    const seenInBucket = new Set();
    for (const entry of buckets.get(bkey)) {
      const g = String(entry.it.group || '').trim().toLowerCase();
      if (!g) continue;
      if (!groupFirstSeen.has(g)) groupFirstSeen.set(g, entry.idx);
      if (!seenInBucket.has(g)) {
        seenInBucket.add(g);
        groupCounts.set(g, (groupCounts.get(g) || 0) + 1);
      }
    }
  }

  let dominantGroup = '';
  if (groupCounts.size > 0) {
    dominantGroup = Array.from(groupCounts.keys()).sort((a, b) => {
      const diff = (groupCounts.get(b) || 0) - (groupCounts.get(a) || 0);
      if (diff !== 0) return diff;
      return (groupFirstSeen.get(a) || 0) - (groupFirstSeen.get(b) || 0);
    })[0];
  }

  const cmpEntries = (a, b) => {
    const ga = String(a.it.group || '').trim().toLowerCase();
    const gb = String(b.it.group || '').trim().toLowerCase();
    const oa = (a.it.is_official || ga === 'official') ? 1 : 0;
    const ob = (b.it.is_official || gb === 'official') ? 1 : 0;
    if (oa !== ob) return ob - oa;

    const da = (dominantGroup && ga === dominantGroup) ? 1 : 0;
    const db = (dominantGroup && gb === dominantGroup) ? 1 : 0;
    if (da !== db) return db - da;

    const va = Number.isFinite(Number(a.it.votes)) ? parseInt(a.it.votes, 10) : 0;
    const vb = Number.isFinite(Number(b.it.votes)) ? parseInt(b.it.votes, 10) : 0;
    if (va !== vb) return vb - va;

    const sa = extractChapterSubtitle(a.it) ? 1 : 0;
    const sb = extractChapterSubtitle(b.it) ? 1 : 0;
    if (sa !== sb) return sb - sa;

    const dka = parseDateSortKey(a.it.date);
    const dkb = parseDateSortKey(b.it.date);
    if (dka.has !== dkb.has) return dkb.has - dka.has;
    if (dka.ts !== dkb.ts) return dkb.ts - dka.ts;
    if (dka.str !== dkb.str) return dka.str < dkb.str ? -1 : 1;

    return a.idx - b.idx;
  };

  const out = [];
  for (const bkey of bucketOrder) {
    const entries = buckets.get(bkey).slice().sort(cmpEntries);
    const winner = entries[0].it;
    const wCanon = entries[0].canon;
    const wGroup = String(winner.group || '').trim();
    const wOfficial = Boolean(winner.is_official || wGroup.toLowerCase() === 'official');
    const wVotes = Number.isFinite(Number(winner.votes)) ? parseInt(winner.votes, 10) : 0;
    const wDate = String(winner.date || '').trim();

    const chObj = {
      url: winner.url || '',
      title: winner.title || '',
      chapter: wCanon !== null ? wCanon : String(winner.chapter || '')
    };
    if (wGroup) chObj.group = wGroup;
    if (wOfficial) chObj.is_official = true;
    if (wVotes) chObj.votes = wVotes;
    if (wDate) chObj.date = wDate;

    const seenUrls = new Set();
    const winKey = normalizeChapterUrlKey(chObj.url);
    if (winKey) seenUrls.add(winKey);
    const alternates = [];
    for (let i = 1; i < entries.length; i++) {
      const alt = entries[i].it;
      const altUrl = String(alt.url || '').trim();
      const altKey = normalizeChapterUrlKey(altUrl);
      if (!altUrl || seenUrls.has(altKey)) continue;
      seenUrls.add(altKey);
      const altGroup = String(alt.group || '').trim();
      alternates.push({
        url: altUrl,
        title: alt.title || '',
        group: altGroup,
        date: String(alt.date || '').trim(),
        is_official: Boolean(alt.is_official || altGroup.toLowerCase() === 'official')
      });
      if (alternates.length >= 5) break;
    }
    if (alternates.length > 0) chObj.alternates = alternates;
    out.push(chObj);
  }
  return out;
}

async function safeCloseTab(fetchState, tabId) {
  if (typeof tabId !== 'number' || tabId < 0) return;
  if (fetchState) {
    fetchState.closingTabIds?.add(tabId);
    fetchState.tabIds?.delete(tabId);
  }
  try {
    await chrome.tabs.remove(tabId);
  } catch {
    fetchState?.closingTabIds?.delete(tabId);
  }
}

async function closeAllFetchTabs(fetchState) {
  if (!fetchState || !fetchState.tabIds) return;
  const ids = Array.from(fetchState.tabIds);
  await Promise.all(ids.map((id) => safeCloseTab(fetchState, id)));
}

async function createTrackedTab(fetchState, createProps) {
  const tab = await chrome.tabs.create(createProps);
  if (fetchState.cancelled) {
    await safeCloseTab(fetchState, tab.id);
    return null;
  }
  fetchState.tabIds.add(tab.id);
  return tab;
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function setBadge(text, color = '#0284c7') {
  chrome.action.setBadgeText({ text });
  chrome.action.setBadgeBackgroundColor({ color });
}

function sanitizeFolderName(name) {
  return (name || 'chapter')
    .replace(/[<>:"/\\|?*\x00-\x1F]/g, '_')
    .replace(/\s+/g, '_')
    .replace(/_+/g, '_')
    .replace(/^\.+|\.+$/g, '')
    .slice(0, 60) || 'chapter';
}

function mimeToExt(mime, fallbackUrl = '') {
  if (mime) {
    if (mime.includes('webp')) return 'webp';
    if (mime.includes('png')) return 'png';
    if (mime.includes('jpeg') || mime.includes('jpg')) return 'jpg';
    if (mime.includes('avif')) return 'avif';
    if (mime.includes('gif')) return 'gif';
  }
  const m = fallbackUrl.match(/\.(jpg|jpeg|png|webp|avif)(\?|$)/i);
  return m ? m[1].toLowerCase().replace('jpeg', 'jpg') : 'png';
}

async function blobToDataUrl(blob) {
  const buffer = await blob.arrayBuffer();
  const bytes = new Uint8Array(buffer);
  let binary = '';
  const chunkSize = 8192;
  for (let i = 0; i < bytes.length; i += chunkSize) {
    binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunkSize));
  }
  return `data:${blob.type || 'image/png'};base64,${btoa(binary)}`;
}

async function base64PngToBitmap(b64) {
  const resp = await fetch(`data:image/png;base64,${b64}`);
  const blob = await resp.blob();
  return createImageBitmap(blob);
}

async function setRefererRule(refererUrl, imageUrls = [], tabId = null) {
  let cleanOrigin = refererUrl;
  let originHeader = '';
  try {
    const u = new URL(refererUrl);
    cleanOrigin = `${u.protocol}//${u.host}/`;
    originHeader = `${u.protocol}//${u.host}`;
  } catch {}

  const domains = Array.from(
    new Set(
      (imageUrls || [])
        .map((u) => {
          try { return new URL(u).hostname; } catch { return null; }
        })
        .filter(Boolean)
    )
  );

  const requestHeaders = [
    { header: 'Referer', operation: 'set', value: cleanOrigin }
  ];
  if (originHeader) {
    requestHeaders.push({ header: 'Origin', operation: 'set', value: originHeader });
  }

  const condition = {
    resourceTypes: ['xmlhttprequest', 'other', 'image', 'main_frame', 'sub_frame'],
    excludedRequestDomains: ['127.0.0.1', 'localhost']
  };
  if (domains.length > 0) {
    condition.requestDomains = domains;
  } else {
    condition.urlFilter = '*';
  }
  if (typeof tabId === 'number' && tabId >= 0) {
    condition.tabIds = [-1, tabId];
  }

  await chrome.declarativeNetRequest.updateSessionRules({
    removeRuleIds: [REFERER_RULE_ID],
    addRules: [
      {
        id: REFERER_RULE_ID,
        priority: 1,
        action: {
          type: 'modifyHeaders',
          requestHeaders
        },
        condition
      }
    ]
  });
}

async function clearRefererRule() {
  try {
    await chrome.declarativeNetRequest.updateSessionRules({ removeRuleIds: [REFERER_RULE_ID] });
  } catch {}
}

async function waitForTabReady(tabId, timeoutMs = 15000) {
  let tab = await chrome.tabs.get(tabId);
  if (tab.discarded) {
    await chrome.tabs.reload(tabId);
  }
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    tab = await chrome.tabs.get(tabId);
    if (tab.status === 'complete') return tab;
    await sleep(300);
  }
  return tab;
}

async function ensureContentScript(tabId) {
  try {
    await chrome.tabs.sendMessage(tabId, { type: 'PING' });
  } catch {
    await chrome.scripting.executeScript({ target: { tabId }, files: ['content.js'] });
  }
}

async function sendToLocalServer(config, payload) {
  if (!config.sendToLocal || !config.localEndpoint) {
    return { ok: true, folder: payload.chapter_folder };
  }
  for (let attempt = 0; attempt < 2; attempt++) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 30000);
    try {
      const resp = await fetch(config.localEndpoint, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
        signal: controller.signal
      });
      if (!resp.ok) {
        const txt = await resp.text().catch(() => '');
        throw new Error(`HTTP ${resp.status} ${txt.slice(0, 120)}`);
      }
      const data = await resp.json().catch(() => ({}));
      const savedFolder = data.folder || payload.chapter_folder;
      return { ok: true, folder: savedFolder, ...data };
    } catch (err) {
      console.warn(`Local server POST attempt ${attempt + 1} failed:`, err);
      if (attempt === 1) {
        throw new Error(`Local server upload failed: ${err.message || err}`);
      }
      await sleep(300);
    } finally {
      clearTimeout(timer);
    }
  }
  return { ok: false, folder: payload.chapter_folder };
}

async function saveMetadataFile(folder, metaObj) {
  const blob = new Blob([JSON.stringify(metaObj, null, 2)], { type: 'application/json' });
  const dataUrl = await blobToDataUrl(blob);
  await chrome.downloads.download({
    url: dataUrl,
    filename: `WebtoonSnap/${folder}/chapter_info.json`,
    saveAs: false,
    conflictAction: 'overwrite'
  });
}

// --- Smart SliceWriter (used by both Screenshot mode and Direct+OCR-Slice mode) ---
class SliceWriter {
  constructor({ outW, sliceHeight, overlap, format, folder, config, meta }) {
    this.outW = outW;
    this.sliceHeight = sliceHeight;
    this.overlap = Math.min(overlap, Math.floor(sliceHeight / 2));
    this.format = format === 'webp' ? 'webp' : 'png';
    this.mime = this.format === 'webp' ? 'image/webp' : 'image/png';
    this.folder = folder;
    this.config = config;
    this.meta = meta;

    this.canvas = new OffscreenCanvas(this.outW, this.sliceHeight);
    this.ctx = this.canvas.getContext('2d');
    this.filledY = 0;
    this.sliceIndex = 0;
    this.savedFiles = [];
  }

  async ensureWidth(newW) {
    if (Math.abs(newW - this.outW) <= 4) return;
    // Flush current slice before switching canvas width
    await this.finish();
    this.outW = newW;
    this.canvas = new OffscreenCanvas(this.outW, this.sliceHeight);
    this.ctx = this.canvas.getContext('2d');
    this.filledY = 0;
  }

  async append(bitmap, sx, sy, sw, sh) {
    let offset = 0;
    while (offset < sh) {
      const space = this.sliceHeight - this.filledY;
      const take = Math.min(space, sh - offset);

      this.ctx.drawImage(bitmap, sx, sy + offset, sw, take, 0, this.filledY, this.outW, take);
      this.filledY += take;
      offset += take;

      if (this.filledY >= this.sliceHeight) {
        await this.exportCanvas(this.canvas, this.sliceHeight);
        const nextCanvas = new OffscreenCanvas(this.outW, this.sliceHeight);
        const nextCtx = nextCanvas.getContext('2d');
        if (this.overlap > 0) {
          nextCtx.drawImage(
            this.canvas,
            0, this.sliceHeight - this.overlap, this.outW, this.overlap,
            0, 0, this.outW, this.overlap
          );
          this.filledY = this.overlap;
        } else {
          this.filledY = 0;
        }
        this.canvas = nextCanvas;
        this.ctx = nextCtx;
      }
    }
  }

  async finish() {
    const hasNewContent =
      (this.sliceIndex === 0 && this.filledY > 0) ||
      (this.sliceIndex > 0 && this.filledY > this.overlap + 5);

    if (hasNewContent) {
      const finalCanvas = new OffscreenCanvas(this.outW, this.filledY);
      const finalCtx = finalCanvas.getContext('2d');
      finalCtx.drawImage(this.canvas, 0, 0, this.outW, this.filledY, 0, 0, this.outW, this.filledY);
      await this.exportCanvas(finalCanvas, this.filledY);
      this.filledY = 0;
    }
    return this.savedFiles;
  }

  async exportCanvas(canvas, height) {
    this.sliceIndex += 1;
    const num = String(this.sliceIndex).padStart(3, '0');
    let outFormat = this.format;
    let blob = await canvas.convertToBlob({
      type: this.mime,
      quality: this.format === 'webp' ? 0.92 : undefined
    });
    // Chrome MV3 data: URLs over ~1.8MB can fail in chrome.downloads.download -> auto-switch heavy PNG slices to WEBP
    if (blob.size > 1_400_000 && outFormat === 'png') {
      blob = await canvas.convertToBlob({ type: 'image/webp', quality: 0.92 });
      outFormat = 'webp';
    }
    const filenameOnly = `${num}.${outFormat}`;
    const fullPath = `WebtoonSnap/${this.folder}/${filenameOnly}`;
    const dataUrl = await blobToDataUrl(blob);

    if (!this.config.skipBrowserDownload) {
      await chrome.downloads.download({
        url: dataUrl,
        filename: fullPath,
        saveAs: false,
        conflictAction: 'overwrite'
      });
    }

    const localRes = await sendToLocalServer(this.config, {
      chapter_folder: this.folder,
      title: this.meta.title,
      url: this.meta.url,
      series: this.config.series || '',
      chapter: this.config.chapter || '',
      cover_url: this.config.coverUrl || '',
      lang: this.config.lang,
      slice_index: this.sliceIndex,
      filename: filenameOnly,
      width: this.outW,
      height,
      image_data_url: dataUrl
    });
    if (localRes?.folder) {
      state.lastFolder = localRes.folder;
      state.folder = localRes.folder;
    }

    this.savedFiles.push({ file: filenameOnly, width: this.outW, height });
    state.totalSaved += 1;
  }
}

// --- Fetch single image with Referer + Tab fallback ---
async function fetchImageBlobSafe(url, tabId) {
  // 1. Service Worker fetch (uses declarativeNetRequest Referer header)
  try {
    const resp = await fetch(url, { credentials: 'include' });
    if (resp.ok) {
      const blob = await resp.blob();
      if (blob.size > 1500 && (!blob.type || blob.type.startsWith('image/'))) {
        return blob;
      }
      console.warn('[WebtoonSnap] SW fetch returned non-image/small blob:', url, blob.type, blob.size);
    } else {
      console.warn('[WebtoonSnap] SW fetch HTTP error:', resp.status, url);
    }
  } catch (err) {
    console.warn('[WebtoonSnap] SW fetch threw:', err?.message || err, url);
  }

  // 2. Fallback: fetch inside the target tab (inherits exact page cookies/Cloudflare token)
  try {
    const res = await chrome.tabs.sendMessage(tabId, { type: 'FETCH_IMAGE_IN_TAB', url });
    if (res && res.ok && res.dataUrl) {
      const resp = await fetch(res.dataUrl);
      const blob = await resp.blob();
      if (blob.size > 1500) return blob;
    }
  } catch (err) {
    console.warn('[WebtoonSnap] Tab fetch failed:', err?.message || err, url);
  }

  return null;
}

// --- MODE 1: Direct Image Download (100% Silent Background) ---
async function downloadDirectImages(tabId, scan, folder, config) {
  const urls = scan.images;
  const wantSlices = config.outputMode !== 'original';
  const savedFiles = [];
  let failedCount = 0;

  await setRefererRule(scan.url, urls, tabId);

  try {
    if (!wantSlices) {
      // Download each image individually in parallel batches of 3 (preserving exact order)
      const concurrency = 3;
      let completed = 0;

      const worker = async (indices) => {
        for (const i of indices) {
          if (state.stopRequested) return;
          const imgUrl = urls[i];
          const blob = await fetchImageBlobSafe(imgUrl, tabId);
          completed += 1;

          const pct = Math.min(99, Math.round((completed / urls.length) * 100));
          state.progress = pct;
          state.statusText = `Direct: ${completed}/${urls.length} images`;
          setBadge(`${pct}%`);

          if (!blob) {
            failedCount += 1;
            continue;
          }

          const ext = mimeToExt(blob.type, imgUrl);
          const num = String(i + 1).padStart(3, '0');
          const filenameOnly = `${num}.${ext}`;
          const dataUrl = (blob.size <= 1_400_000 || config.sendToLocal) ? await blobToDataUrl(blob) : null;

          // If image > 1.4MB, download directly by imgUrl (DNR Referer rule is active!) to avoid Chrome's 2MB data: URL cap
          if (!config.skipBrowserDownload) {
            await chrome.downloads.download({
              url: (dataUrl && dataUrl.length <= 1_900_000) ? dataUrl : imgUrl,
              filename: `WebtoonSnap/${folder}/${filenameOnly}`,
              saveAs: false,
              conflictAction: 'overwrite'
            });
          }

          const localRes = await sendToLocalServer(config, {
            chapter_folder: folder,
            title: scan.title,
            url: scan.url,
            series: config.series || '',
            chapter: config.chapter || '',
            cover_url: config.coverUrl || '',
            lang: config.lang,
            slice_index: i + 1,
            filename: filenameOnly,
            image_data_url: dataUrl
          });
          if (localRes?.folder) {
            state.lastFolder = localRes.folder;
            state.folder = localRes.folder;
          }

          savedFiles.push({ index: i + 1, file: filenameOnly, source_url: imgUrl });
          state.totalSaved += 1;
        }
      };

      const buckets = Array.from({ length: concurrency }, () => []);
      urls.forEach((_, idx) => buckets[idx % concurrency].push(idx));
      await Promise.all(buckets.map(worker));
      savedFiles.sort((a, b) => a.index - b.index);
    } else {
      // Download images sequentially & stitch/slice for OCR
      let writer = null;
      for (let i = 0; i < urls.length; i++) {
        if (state.stopRequested) break;
        const pct = Math.min(99, Math.round(((i + 1) / urls.length) * 100));
        state.progress = pct;
        state.statusText = `Direct+Slice: ${i + 1}/${urls.length}`;
        setBadge(`${pct}%`);

        const blob = await fetchImageBlobSafe(urls[i], tabId);
        if (!blob) {
          failedCount += 1;
          continue;
        }

        const bitmap = await createImageBitmap(blob);
        if (!writer) {
          writer = new SliceWriter({
            outW: bitmap.width,
            sliceHeight: config.sliceHeight,
            overlap: config.overlap,
            format: config.format,
            folder,
            config,
            meta: { title: scan.title, url: scan.url }
          });
        } else {
          await writer.ensureWidth(bitmap.width);
        }
        await writer.append(bitmap, 0, 0, bitmap.width, bitmap.height);
        bitmap.close();
      }

      if (writer) {
        const sliced = await writer.finish();
        savedFiles.push(...sliced);
      }
    }
  } finally {
    await clearRefererRule();
  }

  return { savedFiles, failedCount, totalAttempted: urls.length };
}

// --- CDP Helper for Background Tab Screenshots ---
async function cdp(tabId, method, params = {}) {
  return chrome.debugger.sendCommand({ tabId }, method, params);
}

async function cdpScreenshotWithTimeout(tabId, timeoutMs = 10000) {
  return Promise.race([
    cdp(tabId, 'Page.captureScreenshot', { format: 'png', fromSurface: true }),
    new Promise((_, reject) => setTimeout(() => reject(new Error('Background screenshot timed out')), timeoutMs))
  ]);
}

async function waitForTabImagesFromSW(tabId, maxWaitMs = 2200) {
  const start = Date.now();
  while (Date.now() - start < maxWaitMs) {
    try {
      const res = await chrome.tabs.sendMessage(tabId, { type: 'CHECK_VISIBLE_IMAGES' });
      if (res && res.ready) return;
    } catch {
      return;
    }
    await sleep(150);
  }
}

// --- MODE 2: Background Tab Screenshot via Chrome Debugger (Works on Inactive Tabs!) ---
async function captureBackgroundScreenshot(tabId, folder, config) {
  const prep = await chrome.tabs.sendMessage(tabId, {
    type: 'PREPARE_CAPTURE',
    options: {
      hideSticky: config.hideSticky,
      cropMode: config.cropMode,
      manualCrop: config.manualCrop
    }
  });

  if (!prep || !prep.ok) throw new Error('Could not prepare tab for BG screenshot.');

  const vw = Math.max(400, prep.vw || 1280);
  const vh = Math.max(400, prep.vh || 900);

  await chrome.debugger.attach({ tabId }, '1.3');
  activeDebugTabId = tabId;

  try {
    await cdp(tabId, 'Page.enable');
    // Force live offscreen rendering surface even when tab is hidden in the background!
    await cdp(tabId, 'Emulation.setFocusEmulationEnabled', { enabled: true });
    await cdp(tabId, 'Emulation.setDeviceMetricsOverride', {
      width: vw,
      height: vh,
      deviceScaleFactor: 1,
      mobile: false
    });

    await sleep(300);
    await waitForTabImagesFromSW(tabId, 2500);

    // Frame 0
    const shot0 = await cdpScreenshotWithTimeout(tabId);
    let bitmap = await base64PngToBitmap(shot0.data);

    const scaleX = bitmap.width / vw;
    const srcX = Math.max(0, Math.round(prep.crop.x * scaleX));
    const srcW = Math.max(50, Math.min(bitmap.width - srcX, Math.round(prep.crop.width * scaleX)));

    const writer = new SliceWriter({
      outW: srcW,
      sliceHeight: config.sliceHeight,
      overlap: config.overlap,
      format: config.format,
      folder,
      config,
      meta: { title: prep.title, url: prep.url }
    });

    await writer.append(bitmap, srcX, 0, srcW, bitmap.height);
    bitmap.close();

    let frames = 1;
    let currentScrollY = prep.scrollY;
    let totalHeight = prep.scrollHeight;

    while (!state.stopRequested && frames < config.maxFrames && activeDebugTabId === tabId) {
      const pct = Math.min(99, Math.round(((currentScrollY + vh) / Math.max(1, totalHeight)) * 100));
      state.progress = pct;
      state.statusText = `BG Snap: frame ${frames} (${writer.sliceIndex} slices)`;
      setBadge(`${pct}%`);

      const stepRes = await chrome.tabs.sendMessage(tabId, { type: 'SCROLL_NEXT', stepRatio: 1.0 });
      if (!stepRes || !stepRes.ok || stepRes.done) break;

      // Wait driven by Service Worker (never throttled by background tab!)
      await sleep(config.delayMs);
      await waitForTabImagesFromSW(tabId, 2200);

      currentScrollY = stepRes.scrollY;
      totalHeight = stepRes.scrollHeight;

      const shot = await cdpScreenshotWithTimeout(tabId);
      const nextBitmap = await base64PngToBitmap(shot.data);

      const fScaleY = nextBitmap.height / (stepRes.vh || vh);
      const skipCss = Math.max(0, (stepRes.vh || vh) - stepRes.deltaCss);
      const copySrcY = Math.round(skipCss * fScaleY);
      const copySrcH = nextBitmap.height - copySrcY;

      if (copySrcH > 2) {
        await writer.append(nextBitmap, srcX, copySrcY, srcW, copySrcH);
      }
      nextBitmap.close();
      frames += 1;
    }

    const savedFiles = await writer.finish();
    return { savedFiles, title: prep.title, url: prep.url, width: srcW };
  } finally {
    if (activeDebugTabId === tabId) {
      try { await cdp(tabId, 'Emulation.clearDeviceMetricsOverride'); } catch {}
      try { await cdp(tabId, 'Emulation.setFocusEmulationEnabled', { enabled: false }); } catch {}
      try { await chrome.debugger.detach({ tabId }); } catch {}
      activeDebugTabId = null;
    }
    try { await chrome.tabs.sendMessage(tabId, { type: 'CLEANUP_CAPTURE' }); } catch {}
  }
}

// --- MAIN-world React Reader Extractor & SW-Driven Scroll ---
function extractMainWorldReaderImagesFunc() {
  const IMG_EXT_RE = /\.(webp|jpg|jpeg|png|avif|gif)(\?|#|$)/i;
  // Chapter page URLs from .rpage-page fibers / curChId-matched QueryCache are guaranteed chapter pages
  // (opaque base64/alphanumeric tokens can accidentally contain substrings like "1x1", "icon", "logo").
  const resolveUrl = (raw) => {
    if (!raw || typeof raw !== 'string') return null;
    const t = raw.trim();
    if (!t || !/^https?:\/\//i.test(t)) return null;
    return t;
  };
  const pickUrlFromPageObj = (obj) => {
    if (!obj || typeof obj !== 'object' || Array.isArray(obj)) return null;
    let fallback = null;
    const vals = Object.values(obj);
    for (let i = 0; i < vals.length; i++) {
      const u = resolveUrl(vals[i]);
      if (!u) continue;
      if (IMG_EXT_RE.test(u)) return u;
      if (!fallback) fallback = u;
    }
    return fallback;
  };
  const isDomOrGlobal = (v) => {
    if (!v || typeof v !== 'object') return false;
    if (typeof window !== 'undefined' && v === window) return true;
    if (typeof document !== 'undefined' && v === document) return true;
    if (typeof Node !== 'undefined' && v instanceof Node) return true;
    if (typeof v.nodeType === 'number' && typeof v.nodeName === 'string') return true;
    return false;
  };
  const getFiber = (el) => {
    if (!el || typeof el !== 'object') return null;
    const key = Object.keys(el).find(
      (k) => k.startsWith('__reactFiber$') || k.startsWith('__reactInternalInstance$')
    );
    return key ? el[key] : null;
  };
  const findPageInFiber = (el) => {
    let fiber = getFiber(el);
    for (let depth = 0; fiber && depth < 6; depth++) {
      const pageProp = fiber.memoizedProps && fiber.memoizedProps.page;
      if (pageProp && typeof pageProp === 'object') {
        const u = pickUrlFromPageObj(pageProp);
        if (u) return u;
      }
      fiber = fiber.return;
    }
    return null;
  };
  const dedupe = (arr) => {
    const out = [];
    const seen = new Set();
    for (let i = 0; i < arr.length; i++) {
      const u = arr[i];
      if (u && !seen.has(u)) {
        seen.add(u);
        out.push(u);
      }
    }
    return out;
  };

  // Require .rpage-page to be mounted before scanning QueryCache or fibers
  // (avoids short-circuiting on manga metadata / cover URLs while /api/v1/chapters/{id} is still loading)
  const containers = Array.from(document.querySelectorAll('.rpage-page:not(.rpage-page--empty)'));
  if (containers.length === 0) {
    return {
      ok: false,
      totalContainers: 0,
      images: [],
      source: 'waiting-rpage',
      title: document.title || 'chapter',
      url: location.href
    };
  }

  // Strict chapter-page shape check matching comix.li ZD(H): { Bz, uu, D8, ... }
  // Always requires a valid non-junk https?:// URL AND at least 2 positive finite numbers >= 100 (width & height)
  const pickChapterPageUrl = (obj) => {
    if (!obj || typeof obj !== 'object' || Array.isArray(obj)) return null;
    let url = null;
    let fallback = null;
    let dimCount = 0;
    const vals = Object.values(obj);
    for (let i = 0; i < vals.length; i++) {
      const v = vals[i];
      if (typeof v === 'number' && Number.isFinite(v) && v >= 100) {
        dimCount += 1;
      } else if (typeof v === 'string') {
        const u = resolveUrl(v);
        if (u) {
          if (IMG_EXT_RE.test(u)) url = url || u;
          else if (!fallback) fallback = u;
        }
      }
    }
    const chosen = url || fallback;
    return (chosen && dimCount >= 2) ? chosen : null;
  };

  // Extract flat page URL array from either s/ya ([pageObj, ...]) or ua ([{ Hh:'pages', P6:[pageObj,...] }, ...])
  const tryExtractFromArray = (arr) => {
    if (!Array.isArray(arr) || arr.length < 2) return null;
    const direct = [];
    for (let i = 0; i < arr.length; i++) {
      const item = arr[i];
      if (item && typeof item === 'object' && !Array.isArray(item)) {
        const u = pickChapterPageUrl(item);
        if (u) direct.push(u);
      }
    }
    if (direct.length >= 2) {
      const uDirect = dedupe(direct);
      if (uDirect.length >= 2) return uDirect;
    }
    // Check nested slide/view objects (e.g. ua = [{ Hh: 'pages', P6: [pageObj, ...] }, ...])
    const flattened = [];
    for (let i = 0; i < arr.length; i++) {
      const item = arr[i];
      if (!item || typeof item !== 'object' || Array.isArray(item)) continue;
      const vals = Object.values(item);
      for (let j = 0; j < vals.length; j++) {
        const sub = vals[j];
        if (!Array.isArray(sub) || sub.length === 0) continue;
        for (let k = 0; k < sub.length; k++) {
          const u = pickChapterPageUrl(sub[k]);
          if (u) flattened.push(u);
        }
      }
    }
    if (flattened.length >= 2) {
      const uFlat = dedupe(flattened);
      if (uFlat.length >= 2) return uFlat;
    }
    return null;
  };

  const chIdMatch = (typeof location !== 'undefined' && location.pathname || '').match(/\/(\d+)-chapter/i);
  const curChId = chIdMatch ? chIdMatch[1] : null;

  let bestFiberUrls = [];
  let bestMatchedQueryUrls = [];
  let foundQueryClient = false;
  const seenClients = new WeakSet();

  const considerUrls = (urls, target) => {
    if (!urls || urls.length < 2) return;
    if (target === 'matchedQuery') {
      if (urls.length > bestMatchedQueryUrls.length) bestMatchedQueryUrls = urls;
    } else if (target === 'fiber') {
      if (urls.length > bestFiberUrls.length) bestFiberUrls = urls;
    }
  };

  const scanValue = (val, depth, visited, target = 'fiber') => {
    if (depth > 6 || !val || typeof val !== 'object') return;
    if (typeof val === 'function' || isDomOrGlobal(val)) return;
    if (typeof val.getQueryCache === 'function') {
      extractFromQueryClient(val);
      return;
    }
    if (visited.has(val)) return;
    visited.add(val);

    if (Array.isArray(val)) {
      considerUrls(tryExtractFromArray(val), target);
      // Unwrap React useMemo tuples [memoValue, deps] and short wrapper arrays
      if (val.length <= 25) {
        for (let i = 0; i < val.length; i++) {
          scanValue(val[i], depth + 1, visited, target);
        }
      }
      return;
    }

    const keys = Object.keys(val);
    const limit = Math.min(keys.length, 80);
    for (let i = 0; i < limit; i++) {
      const k = keys[i];
      // Skip fiber links to avoid walking the entire React tree
      if (k === 'return' || k === 'child' || k === 'sibling' || k === 'alternate' || k === 'stateNode' || k === '_owner' || k === 'children') {
        continue;
      }
      scanValue(val[k], depth + 1, visited, target);
    }
  };

  const extractFromQueryClient = (client) => {
    if (!client || typeof client !== 'object' || typeof client.getQueryCache !== 'function') return;
    if (seenClients.has(client)) return;
    seenClients.add(client);
    foundQueryClient = true;
    try {
      const cache = client.getQueryCache();
      if (!cache || typeof cache.getAll !== 'function') return;
      const queries = cache.getAll();
      if (!Array.isArray(queries)) return;
      for (let i = 0; i < queries.length; i++) {
        const q = queries[i];
        const data = q && q.state && q.state.data;
        if (!data || typeof data !== 'object') continue;
        let keyStr = '';
        try { keyStr = JSON.stringify(q.queryKey || ''); } catch {}
        if (!curChId || !keyStr.includes(curChId)) continue;
        const qVisited = new WeakSet();
        scanValue(data, 0, qVisited, 'matchedQuery');
      }
    } catch {}
  };

  // 1. Detect expectedTotal from mounted .rpage-page / .rpage-slide fiber props
  const slides = Array.from(document.querySelectorAll('.rpage-slide'));
  let expectedTotal = containers.length;

  const totalProbeEls = [...containers.slice(0, 3), ...slides.slice(0, 3)];
  for (let i = 0; i < totalProbeEls.length; i++) {
    let fiber = getFiber(totalProbeEls[i]);
    for (let depth = 0; fiber && depth < 6; depth++) {
      const p = fiber.memoizedProps;
      if (p && typeof p === 'object') {
        const t = Number(p.total || p.totalPages || 0);
        if (Number.isFinite(t) && t > expectedTotal) expectedTotal = t;
      }
      fiber = fiber.return;
    }
  }

  // 2. Scan reader root fibers (.rpage-main, .rpage-swiper, .rpage-main__inner, first .rpage-page, #root/#app/main)
  const rootCandidates = [
    document.querySelector('.rpage-main'),
    document.querySelector('.rpage-swiper'),
    document.querySelector('.rpage-main__inner'),
    containers[0] || null,
    document.querySelector('#root, #app, main')
  ].filter(Boolean);

  const visited = new WeakSet();
  const seenFibers = new WeakSet();
  for (let r = 0; r < rootCandidates.length; r++) {
    let fiber = getFiber(rootCandidates[r]);
    for (let depth = 0; fiber && depth < 80; depth++) {
      if (seenFibers.has(fiber)) break;
      seenFibers.add(fiber);

      const mp = fiber.memoizedProps;
      if (mp && typeof mp === 'object') {
        if (mp.client && typeof mp.client.getQueryCache === 'function') {
          extractFromQueryClient(mp.client);
        }
        if (mp.value && typeof mp.value.getQueryCache === 'function') {
          extractFromQueryClient(mp.value);
        }
        scanValue(mp, 0, visited, 'fiber');
      }

      let st = fiber.memoizedState;
      for (let sDepth = 0; st && sDepth < 400; sDepth++) {
        if (st.memoizedState !== undefined) {
          scanValue(st.memoizedState, 0, visited, 'fiber');
        }
        st = st.next;
      }

      fiber = fiber.return;
    }
  }

  // 3. Also collect URLs from mounted .rpage-page elements sorted by data-page
  let rpageUrls = [];
  let resolvedContainerCount = 0;
  if (containers.length >= 1) {
    const indexed = containers.map((el, idx) => ({
      el,
      order: Number(el.getAttribute('data-page')) || (idx + 1)
    }));
    indexed.sort((a, b) => a.order - b.order);

    const raw = [];
    for (let i = 0; i < indexed.length; i++) {
      const el = indexed[i].el;
      let url = null;
      const img = el.querySelector('img.rpage-page__img, img');
      if (img) {
        url = resolveUrl(img.currentSrc || img.getAttribute('src'));
      }
      if (!url) {
        url = findPageInFiber(el);
      }
      if (url) {
        resolvedContainerCount += 1;
        raw.push(url);
      }
    }
    rpageUrls = dedupe(raw);
  }

  // 4. Priority: matchedQuery (exact chapter from QueryCache) -> longest of fiber / rpage
  let bestImages = [];
  let source = 'none';
  if (bestMatchedQueryUrls.length >= 2) {
    bestImages = bestMatchedQueryUrls;
    source = 'main-world-query-cache-matched';
  } else {
    const candidates = [
      { urls: bestFiberUrls, name: 'main-world-reader-fiber' },
      { urls: rpageUrls, name: 'main-world-rpage' }
    ];
    for (let i = 0; i < candidates.length; i++) {
      if (candidates[i].urls.length > bestImages.length) {
        bestImages = candidates[i].urls;
        source = candidates[i].name;
      }
    }
  }

  const complete = Boolean(
    (source === 'main-world-query-cache-matched' && bestImages.length >= 2) ||
    (containers.length >= 2 && resolvedContainerCount >= containers.length && containers.length >= expectedTotal) ||
    (expectedTotal > 0 && bestImages.length >= expectedTotal)
  );

  try {
    console.log('[WebtoonSnap] MAIN-world extract:', {
      source,
      complete,
      count: bestImages.length,
      resolvedContainerCount,
      expectedTotal,
      rpageCount: rpageUrls.length,
      foundQueryClient
    });
  } catch {}

  return {
    ok: bestImages.length > 0,
    complete,
    resolvedContainerCount,
    totalContainers: Math.max(expectedTotal, bestImages.length),
    images: bestImages,
    source,
    title: document.title || 'chapter',
    url: location.href
  };
}

async function extractMainWorldReaderImages(tabId) {
  try {
    const results = await chrome.scripting.executeScript({
      target: { tabId },
      world: 'MAIN',
      func: extractMainWorldReaderImagesFunc
    });
    const res = results && results[0] && results[0].result;
    if (res && typeof res === 'object') return res;
  } catch (err) {
    console.warn('[WebtoonSnap] MAIN-world extractor failed:', err?.message || err);
  }
  return { ok: false, totalContainers: 0, images: [], source: 'error' };
}

async function scrollAndLoadImagesFromSW(tabId) {
  const initRes = await chrome.tabs.sendMessage(tabId, {
    type: 'SCROLL_STEP_AND_SCAN',
    phase: 'init'
  });
  if (!initRes || !initRes.ok) {
    return await chrome.tabs.sendMessage(tabId, { type: 'SCAN_PAGE' });
  }
  if (initRes.fastPath && initRes.scan) {
    return initRes.scan;
  }

  const collectedUrls = new Set();
  const collect = (scan) => {
    if (Array.isArray(scan?.images)) {
      for (const u of scan.images) {
        if (u && typeof u === 'string') collectedUrls.add(u);
      }
    }
  };
  collect(initRes.scan);

  const maxSteps = 250;
  const maxTotalMs = 35000;
  const started = Date.now();
  let lastScrollHeight = initRes.scrollHeight || 0;
  let stableBottomCount = 0;

  for (let step = 0; step < maxSteps; step++) {
    if (state.stopRequested || Date.now() - started > maxTotalMs) break;
    let stepRes;
    try {
      stepRes = await chrome.tabs.sendMessage(tabId, {
        type: 'SCROLL_STEP_AND_SCAN',
        phase: 'step'
      });
    } catch {
      break;
    }
    if (!stepRes || !stepRes.ok) break;
    collect(stepRes.scan);

    const vh = stepRes.vh || 900;
    const scrollY = stepRes.scrollY || 0;
    const scrollHeight = stepRes.scrollHeight || 0;
    const atBottom = scrollY + vh >= scrollHeight - 50;

    if (atBottom) {
      await sleep(280);
      if (Math.abs(scrollHeight - lastScrollHeight) <= 10) {
        stableBottomCount += 1;
      } else {
        stableBottomCount = 0;
      }
      if (stableBottomCount >= 3) break;
    } else {
      stableBottomCount = 0;
      await sleep(140);
    }
    lastScrollHeight = scrollHeight;
  }

  let finishScan = null;
  try {
    const finishRes = await chrome.tabs.sendMessage(tabId, {
      type: 'SCROLL_STEP_AND_SCAN',
      phase: 'finish'
    });
    finishScan = finishRes?.scan || null;
  } catch {
    try {
      finishScan = await chrome.tabs.sendMessage(tabId, { type: 'SCAN_PAGE' });
    } catch {}
  }
  collect(finishScan);

  const merged = Array.from(collectedUrls);
  const canvasCount = finishScan?.canvasCount ?? initRes.scan?.canvasCount ?? 0;
  return {
    ...(finishScan || initRes.scan || { ok: true }),
    ok: true,
    images: merged,
    imgCount: merged.length,
    canvasCount,
    recommended:
      canvasCount >= 2 && merged.length < canvasCount
        ? 'screenshot'
        : merged.length >= 2
          ? 'direct'
          : 'screenshot'
  };
}

async function extractChapterImagesFromTab(tabId, { scrollBeforeScan = true, senderTabId = null } = {}) {
  let tabUrl = '';
  try {
    const t = await chrome.tabs.get(tabId);
    tabUrl = t?.url || '';
  } catch {}
  const isComix = /comix\.li/i.test(tabUrl);

  // 1. Fast silent MAIN-world extraction (handles comix.li React fiber lazy-mounted pages in background tabs)
  const mainWorldRes = await extractMainWorldReaderImages(tabId);
  if (
    mainWorldRes.ok &&
    mainWorldRes.complete &&
    (mainWorldRes.images.length >= 6 ||
      (mainWorldRes.totalContainers > 0 && mainWorldRes.totalContainers <= 5 && mainWorldRes.images.length >= 2))
  ) {
    return {
      ok: true,
      images: mainWorldRes.images,
      imgCount: mainWorldRes.images.length,
      canvasCount: 0,
      recommended: 'direct',
      source: mainWorldRes.source,
      title: mainWorldRes.title || 'chapter',
      url: mainWorldRes.url || tabUrl
    };
  }

  // 2. Service-Worker-driven scroll (not throttled by background tabs) or single scan
  let scan = null;
  if (scrollBeforeScan) {
    try {
      scan = await scrollAndLoadImagesFromSW(tabId);
    } catch {}
  }
  if (!scan || !scan.ok) {
    scan = await chrome.tabs.sendMessage(tabId, { type: 'SCAN_PAGE' });
  }

  const mergedSet = new Set();
  for (const u of mainWorldRes.images || []) {
    if (u && typeof u === 'string') mergedSet.add(u);
  }
  for (const u of scan?.images || []) {
    if (u && typeof u === 'string') mergedSet.add(u);
  }
  let mergedImages = Array.from(mergedSet);

  // 3. Automatic focus-and-scroll fallback: only if MAIN-world extraction was NOT complete
  if (
    !mainWorldRes.complete &&
    (mainWorldRes.totalContainers > mergedImages.length || (isComix && mergedImages.length < 6)) &&
    !state.stopRequested
  ) {
    try {
      await chrome.tabs.update(tabId, { active: true });
      await sleep(600);
      const retryScan = await scrollAndLoadImagesFromSW(tabId);
      const retryMain = await extractMainWorldReaderImages(tabId);
      for (const u of retryMain.images || []) {
        if (u && typeof u === 'string') mergedSet.add(u);
      }
      for (const u of retryScan?.images || []) {
        if (u && typeof u === 'string') mergedSet.add(u);
      }
      mergedImages = Array.from(mergedSet);
      if (retryScan && retryScan.ok) scan = retryScan;
    } catch {} finally {
      if (senderTabId) {
        try { await chrome.tabs.update(senderTabId, { active: true }); } catch {}
      }
    }
  }

  const canvasCount = scan?.canvasCount ?? 0;
  return {
    ...(scan || {}),
    ok: true,
    images: mergedImages,
    imgCount: mergedImages.length,
    canvasCount,
    recommended:
      canvasCount >= 2 && mergedImages.length < canvasCount
        ? 'screenshot'
        : mergedImages.length >= 2
          ? 'direct'
          : 'screenshot'
  };
}

// --- Process One Tab (Smart Auto / Direct / BG Screenshot) ---
async function waitPastCloudflare(tabId, timeoutMs = 45000) {
  const start = Date.now();
  let cfSince = null;
  let completeSince = null;
  let triedScrollHydrate = false;
  let focusedForCf = false;
  while (Date.now() - start < timeoutMs) {
    if (state.stopRequested) return { ready: false, isCf: false, stopped: true };
    let tab;
    try {
      tab = await chrome.tabs.get(tabId);
    } catch {
      return { ready: false, isCf: false, stopped: state.stopRequested };
    }
    const title = (tab.title || '').toLowerCase();
    const isCfTitle =
      title.includes('just a moment') ||
      title.includes('attention required') ||
      title.includes('checking your browser') ||
      title.includes('cloudflare');

    let isCfDom = false;
    if (tab.status === 'complete' && !isCfTitle) {
      try {
        const [{ result: cfCheck }] = await chrome.scripting.executeScript({
          target: { tabId },
          func: () => Boolean(
            document.querySelector(
              '#challenge-form, #cf-challenge-running, .cf-turnstile, iframe[src*="challenges.cloudflare.com"], iframe[src*="turnstile"], iframe[src*="hcaptcha"], iframe[src*="recaptcha"]'
            )
          )
        });
        isCfDom = Boolean(cfCheck);
      } catch {}
    }
    const isCf = isCfTitle || isCfDom;
    state.captchaDetected = isCf || state.captchaDetected;

    if (isCf) {
      completeSince = null;
      if (!cfSince) cfSince = Date.now();
      // If Cloudflare stalls in background for >4s, bring tab to front so Turnstile/JS can run
      if (!focusedForCf && Date.now() - cfSince > 4000) {
        focusedForCf = true;
        try { await chrome.tabs.update(tabId, { active: true }); } catch {}
      }
    }

    if (tab.status === 'complete' && !isCf) {
      if (!completeSince) completeSince = Date.now();
      const isComix = /comix\.li/i.test(tab.url || '');
      try {
        if (isComix) {
          const mw = await extractMainWorldReaderImages(tabId);
          if (
            mw.ok &&
            mw.complete &&
            (mw.images.length >= 6 || (mw.images.length >= 2 && Date.now() - completeSince >= 3500))
          ) {
            return { ready: true, isCf: false, stopped: false };
          }
          if (Date.now() - completeSince < 15000) {
            state.statusText = 'Waiting for comix.li chapter reader...';
            await sleep(700);
            continue;
          }
        }
        await ensureContentScript(tabId);
        const scan = await chrome.tabs.sendMessage(tabId, { type: 'SCAN_PAGE' });
        if (scan && scan.ok && (scan.imgCount >= 2 || scan.canvasCount >= 1)) {
          return { ready: true, isCf: false, stopped: false };
        }
        if (!triedScrollHydrate && Date.now() - completeSince >= 3000) {
          triedScrollHydrate = true;
          const hydrated = await scrollAndLoadImagesFromSW(tabId);
          if (hydrated && hydrated.ok && (hydrated.imgCount >= 2 || hydrated.canvasCount >= 1)) {
            return { ready: true, isCf: false, stopped: false };
          }
        }
      } catch {}
    }
    state.statusText = isCf
      ? 'Cloudflare detected — complete check in opened tab...'
      : 'Waiting for chapter page to load...';
    await sleep(1000);
  }
  return { ready: false, isCf: Boolean(cfSince), stopped: state.stopRequested };
}

async function processSingleTab(tabId, config) {
  const tab = await waitForTabReady(tabId);
  await ensureContentScript(tabId);

  const scan = await extractChapterImagesFromTab(tabId, {
    scrollBeforeScan: Boolean(config.scrollBeforeScan),
    senderTabId: config.senderTabId || null
  });
  const title = config.title || scan?.title || tab.title || 'chapter';
  const url = scan?.url || tab.url || '';
  const timestamp = new Date().toISOString().slice(0, 16).replace(/[:T]/g, '-');
  const folder = `${sanitizeFolderName(title)}_${timestamp}`;
  state.lastFolder = folder;
  state.folder = folder;

  state.subStatus = `${title.slice(0, 44)}`;

  let useDirect = false;
  if (config.strategy === 'direct') {
    useDirect = true;
  } else if (config.strategy === 'auto') {
    useDirect = Boolean(scan && scan.recommended === 'direct' && scan.imgCount >= 2);
  }

  let methodUsed = 'direct_images';
  let savedFiles = [];

  if (useDirect && scan && scan.imgCount > 0) {
    const directRes = await downloadDirectImages(tabId, scan, folder, config);
    savedFiles = directRes.savedFiles;

    // Auto fallback to BG Screenshot if direct download mostly failed
    if (
      config.strategy === 'auto' &&
      !state.stopRequested &&
      (savedFiles.length === 0 || directRes.failedCount > directRes.totalAttempted * 0.5)
    ) {
      const snapFolder = `${folder}_snap`;
      state.lastFolder = snapFolder;
      state.folder = snapFolder;
      state.statusText = 'Direct blocked -> Switching to BG Snap...';
      const snapRes = await captureBackgroundScreenshot(tabId, snapFolder, config);
      savedFiles = snapRes.savedFiles;
      methodUsed = 'bg_screenshot_fallback';
    }
  } else if (config.strategy === 'direct') {
    throw new Error(`No downloadable image links found on "${title.slice(0, 30)}". Try Auto or BG Screenshot.`);
  } else {
    methodUsed = 'bg_screenshot';
    const snapRes = await captureBackgroundScreenshot(tabId, folder, config);
    savedFiles = snapRes.savedFiles;
  }

  if (config.saveMetadata && savedFiles.length > 0) {
    await saveMetadataFile(state.folder || folder, {
      title,
      url,
      lang: config.lang,
      method: methodUsed,
      output_mode: config.outputMode,
      captured_at: new Date().toISOString(),
      total_files: savedFiles.length,
      files: savedFiles
    });
  }
}

async function runQueue(tabIds, config) {
  state = {
    running: true,
    stopRequested: false,
    requestId: config.requestId || state.requestId || '',
    urlsOnly: false,
    images: [],
    referer: '',
    queueIndex: 0,
    queueTotal: tabIds.length,
    progress: 0,
    totalSaved: 0,
    folder: null,
    lastFolder: null,
    captchaDetected: Boolean(state.captchaDetected),
    statusText: 'Starting queue...',
    subStatus: '',
    error: null
  };
  setBadge('...');

  try {
    for (let i = 0; i < tabIds.length; i++) {
      if (state.stopRequested) break;
      state.queueIndex = i + 1;
      state.progress = 0;
      await processSingleTab(tabIds[i], config);
    }

    if (state.totalSaved === 0 && !state.error && !state.stopRequested) {
      state.error = 'Aucune image extraite par WebtoonSnap.';
      setBadge('ERR', '#dc2626');
    } else {
      state.progress = 100;
      state.statusText = state.stopRequested
        ? `Stopped. Saved ${state.totalSaved} files.`
        : `Done! Saved ${state.totalSaved} files (${state.queueIndex}/${state.queueTotal} tabs).`;
      state.subStatus = 'Saved in Downloads/WebtoonSnap/';
      setBadge('OK', '#059669');
    }
  } catch (err) {
    state.error = err.message || String(err);
    setBadge('ERR', '#dc2626');
  } finally {
    state.running = false;
    setTimeout(() => setBadge(''), 4500);
  }
}

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  (async () => {
    if (msg.type === 'GET_STATUS') {
      sendResponse(state);
      return;
    }

    if (msg.type === 'STOP_CAPTURE') {
      state.stopRequested = true;
      state.statusText = 'Stopping...';
      sendResponse({ ok: true });
      return;
    }

    if (msg.type === 'SCAN_TAB') {
      try {
        await waitForTabReady(msg.tabId, 8000);
        await ensureContentScript(msg.tabId);
        const res = await chrome.tabs.sendMessage(msg.tabId, { type: 'SCAN_PAGE' });
        sendResponse(res);
      } catch (err) {
        sendResponse({ ok: false, error: err.message });
      }
      return;
    }

    if (msg.type === 'START_QUEUE') {
      if (state.running) {
        sendResponse({ ok: false, error: 'Already running.' });
        return;
      }
      const cfg = { ...msg.config };
      if (cfg.sendToLocal) {
        // Prevent double-slicing: backend smart_stitcher.py is the single source of truth
        if (cfg.outputMode === 'ocr') cfg.outputMode = 'clean';
        cfg.overlap = 0;
      }
      runQueue(msg.tabIds, cfg);
      sendResponse({ ok: true });
      return;
    }

    if (msg.type === 'EXT_EXTRACT_URL') {
      if (state.running) {
        sendResponse({ ok: false, error: 'Extension capture already running.' });
        return;
      }
      const targetUrl = msg.url;
      const senderTabId = sender?.tab?.id || null;
      const requestId = msg.requestId || '';
      const urlsOnly = Boolean(msg.urlsOnly);
      if (!targetUrl || !/^https?:\/\//i.test(targetUrl)) {
        sendResponse({ ok: false, error: 'Invalid URL.' });
        return;
      }
      state = {
        running: true,
        stopRequested: false,
        requestId,
        urlsOnly,
        images: [],
        referer: '',
        queueIndex: 1,
        queueTotal: 1,
        progress: 5,
        totalSaved: 0,
        folder: null,
        lastFolder: null,
        captchaDetected: false,
        statusText: urlsOnly ? 'Extraction des URLs via WebtoonSnap…' : 'Opening chapter tab...',
        subStatus: targetUrl.slice(0, 48),
        error: null
      };
      sendResponse({ ok: true, started: true, requestId });

      (async () => {
        let newTab = null;
        try {
          newTab = await chrome.tabs.create({ url: targetUrl, active: false });
          const cfRes = await waitPastCloudflare(newTab.id, 45000);
          if (state.stopRequested || cfRes.stopped) {
            state.running = false;
            state.statusText = 'Stopped.';
            return;
          }
          if (!cfRes.ready && cfRes.isCf) {
            throw new Error('Cloudflare challenge timed out. Complete the check in the tab and retry.');
          }
          if (urlsOnly) {
            state.progress = 60;
            state.statusText = 'Extraction des URLs via WebtoonSnap…';
            await waitForTabReady(newTab.id, 10000);
            await ensureContentScript(newTab.id);
            const scan = await extractChapterImagesFromTab(newTab.id, {
              scrollBeforeScan: true,
              senderTabId
            });
            const images = Array.isArray(scan?.images)
              ? scan.images.filter((u) => typeof u === 'string' && /^https?:\/\//i.test(u))
              : [];
            const tabInfo = await chrome.tabs.get(newTab.id).catch(() => null);
            const referer = scan?.url || tabInfo?.url || targetUrl;
            state.images = images;
            state.referer = referer;
            if (images.length > 0) {
              state.totalSaved = images.length;
              state.progress = 100;
              state.statusText = `${images.length} URLs extraites.`;
              setBadge('OK', '#059669');
              setTimeout(() => setBadge(''), 3000);
            } else {
              state.error = 'Aucune URL extraite par WebtoonSnap.';
            }
            state.running = false;
            return;
          }
          if (!cfRes.ready && !state.stopRequested) {
            state.statusText = 'Proceeding with page capture...';
          }
          const config = {
            requestId,
            senderTabId,
            title: msg.title || '',
            series: msg.series || '',
            chapter: msg.chapter || '',
            coverUrl: msg.coverUrl || msg.cover_url || '',
            scrollBeforeScan: true,
            strategy: msg.strategy || 'auto',
            outputMode: msg.outputMode || 'original',
            sliceHeight: 1800,
            overlap: 0,
            format: 'png',
            lang: msg.lang || 'korean',
            delayMs: 550,
            maxFrames: 140,
            hideSticky: true,
            saveMetadata: false,
            sendToLocal: msg.autoSendLocal !== false,
            skipBrowserDownload: true,
            localEndpoint: msg.localEndpoint || 'http://127.0.0.1:8000/api/capture',
            cropMode: 'auto',
            manualCrop: null
          };
          await runQueue([newTab.id], config);
        } catch (err) {
          state.error = err.message || String(err);
          state.running = false;
        } finally {
          if (newTab && newTab.id) {
            try { await chrome.tabs.remove(newTab.id); } catch {}
          }
          if (state.captchaDetected && senderTabId) {
            try { await chrome.tabs.update(senderTabId, { active: true }); } catch {}
          }
        }
      })();
      return;
    }

    if (msg.type === 'EXT_CANCEL_FETCH_CHAPTERS') {
      const targetReqId = msg.requestId || '';
      if (activeChaptersFetch && (!targetReqId || activeChaptersFetch.requestId === targetReqId)) {
        activeChaptersFetch.cancelled = true;
        await closeAllFetchTabs(activeChaptersFetch);
      }
      sendResponse({ ok: true });
      return;
    }

    if (msg.type === 'EXT_FETCH_CHAPTERS') {
      const targetUrl = msg.url;
      const requestId = msg.requestId || `req_${Date.now()}`;
      const senderTabId = sender?.tab?.id || null;
      const cacheEndpoint = msg.cacheEndpoint || 'http://127.0.0.1:8000/api/manga/chapters/cache';
      if (!targetUrl || !/^https?:\/\//i.test(targetUrl)) {
        sendResponse({ ok: false, error: 'Invalid URL.', chapters: [] });
        return;
      }

      // Cancel any prior in-flight chapter fetch before starting a new one
      if (activeChaptersFetch && !activeChaptersFetch.cancelled) {
        activeChaptersFetch.cancelled = true;
        await closeAllFetchTabs(activeChaptersFetch);
      }

      const fetchState = {
        requestId,
        tabIds: new Set(),
        closingTabIds: new Set(),
        cancelled: false
      };
      activeChaptersFetch = fetchState;

      // Ack immediately so MV3 never drops a long-lived sendResponse channel
      sendResponse({ ok: true, accepted: true, requestId });

      const notifyFetchStatus = async (payload) => {
        if (!senderTabId || fetchState.cancelled) return;
        try {
          await chrome.tabs.sendMessage(senderTabId, {
            type: 'EXT_FETCH_CHAPTERS_STATUS',
            requestId,
            ...payload
          });
        } catch {}
      };

      const sendFetchDone = async (payload) => {
        if (!senderTabId) return;
        try {
          await chrome.tabs.sendMessage(senderTabId, {
            type: 'EXT_FETCH_CHAPTERS_DONE',
            requestId,
            ...payload
          });
        } catch {}
      };

      const CF_TITLE_RE = /(just a moment|attention required|checking your browser|cloudflare|verify you are human|ddos-guard)/i;
      let tab1 = null;
      let promotedToVisible = false;
      let captchaDetected = false;
      let pagesScanned = 1;
      let cached = false;
      let resolvedSeriesUrl = targetUrl;

      const scrapeChapterPageFn = () => {
        const hasChallengeDom = Boolean(
          document.querySelector(
            '#challenge-form, #cf-challenge-running, .cf-turnstile, iframe[src*="challenges.cloudflare.com"], iframe[src*="turnstile"], iframe[src*="hcaptcha"], iframe[src*="recaptcha"]'
          )
        );
        const bodyText = (document.body?.innerText || '').slice(0, 1200);
        const title = (document.title || '').trim();
        const isRateLimit = /\b(429 too many requests|503 service unavailable|error 1015|rate limited)\b/i.test(`${title} ${bodyText}`);
        const hasChallengeText = /(just a moment|checking your browser|verify you are human|attention required)/i.test(
          `${title} ${bodyText}`
        );
        const selectors = [
          'a[href*="/webtoon/detail"]',
          'li.wp-manga-chapter a',
          '#chapterlist li a',
          '.eplister li a',
          '#_listUl li a',
          'a[href*="episode_no="]',
          'a[href*="chapter-"]',
          'a[href*="chapter"]',
          'a[href*="/ch-"]',
          'a[href*="/ep-"]'
        ];
        let links = [];
        for (const sel of selectors) {
          const found = Array.from(document.querySelectorAll(sel));
          if (found.length >= 2) {
            links = found;
            break;
          }
        }
        if (links.length === 0) {
          for (const sel of selectors) {
            const found = Array.from(document.querySelectorAll(sel));
            if (found.length >= 1) {
              links = found;
              break;
            }
          }
        }
        const seen = new Set();
        const items = [];
        for (const a of links) {
          const href = a.href;
          if (!href || !/^https?:/i.test(href) || seen.has(href)) continue;
          seen.add(href);
          const text = (a.textContent || '').replace(/\s+/g, ' ').trim();
          const mExplicit =
            text.match(/(?:第|제)\s*(\d+(?:\.\d+)?)\s*[話话回화회]?/i) ||
            text.match(/(\d+(?:\.\d+)?)\s*[話话回화회]/i) ||
            text.match(/(?:ch(?:apter)?|chapitre|ep(?:isode)?|#)\s*\.?\s*(\d+(?:\.\d+)?)/i) ||
            href.match(/(?:chapter|chapitre|ch|ep|episode|episode_no=|no=)[-_\/]?(\d+(?:\.\d+)?)/i);
          let chNum = mExplicit ? mExplicit[1] : '';
          if (!chNum) {
            const mAny = text.match(/\b(\d{1,4}(?:\.\d+)?)\b/);
            if (mAny) chNum = mAny[1];
          }
          let group = '';
          const row = a.closest('li, tr, [class*="chapter"], [class*="row"]');
          if (row) {
            const gEl = row.querySelector('[class*="group"], [class*="scan"], [class*="team"]');
            if (gEl) group = (gEl.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 60);
          }
          items.push({
            chapter: chNum || String(items.length + 1),
            title: text || href,
            url: href,
            group,
            is_official: group.toLowerCase() === 'official'
          });
        }
        return {
          isChallenge: items.length === 0 && (hasChallengeDom || hasChallengeText),
          isRateLimit: items.length === 0 && isRateLimit,
          linksCount: items.length,
          items
        };
      };

      (async () => {
        try {
          const overallDeadline = Date.now() + 85000;

          // Phase 1: Serial Page 1 in 1 background tab (promote ONLY if CF/CAPTCHA triggers)
          tab1 = await createTrackedTab(fetchState, { url: targetUrl, active: false });
          if (!tab1 || fetchState.cancelled) return;

          await notifyFetchStatus({
            phase: 'background',
            captchaDetected: false,
            message: 'Récupération des chapitres en arrière-plan...'
          });

          let finalResult = null;
          let phase1Result = null;

          while (Date.now() < overallDeadline && !fetchState.cancelled) {
            await sleep(1200);
            if (fetchState.cancelled) break;
            let tabInfo;
            try {
              tabInfo = await chrome.tabs.get(tab1.id);
              if (!tabInfo) break;
            } catch {
              break;
            }

            const isCfTitle = CF_TITLE_RE.test(tabInfo.title || '');
            if (isCfTitle && !promotedToVisible) {
              promotedToVisible = true;
              captchaDetected = true;
              try { await chrome.tabs.update(tab1.id, { active: true }); } catch {}
              await notifyFetchStatus({
                phase: 'captcha',
                captchaDetected: true,
                message: 'CAPTCHA / Cloudflare détecté — onglet ouvert pour validation...'
              });
            }

            if (tabInfo.status !== 'complete') continue;

            try {
              const [{ result }] = await chrome.scripting.executeScript({
                target: { tabId: tab1.id },
                func: async () => {
                  const title = (document.title || '').trim();
                  const out = [];
                  const seen = new Set();

                  // Fast same-origin API for Naver Webtoon (gets all pages)
                  if (location.hostname.includes('comic.naver.com')) {
                    const titleId = new URLSearchParams(location.search).get('titleId');
                    if (titleId) {
                      try {
                        let totalPages = 1;
                        for (let p = 1; p <= Math.min(totalPages, 30); p++) {
                          const r = await fetch(`/api/article/list?titleId=${encodeURIComponent(titleId)}&page=${p}`);
                          if (!r.ok) break;
                          const data = await r.json();
                          totalPages = (data.pageInfo && data.pageInfo.totalPages) || 1;
                          const articles = data.articleList || [];
                          if (!articles.length) break;
                          for (const art of articles) {
                            if (art.charge) continue;
                            const no = String(art.no || '').trim();
                            if (!no || seen.has(no)) continue;
                            seen.add(no);
                            out.push({
                              chapter: no,
                              title: art.subtitle || `${no}화`,
                              url: `https://comic.naver.com/webtoon/detail?titleId=${titleId}&no=${no}`
                            });
                          }
                        }
                        if (out.length > 0) {
                          return { ready: true, isChallenge: false, title, chapters: out, hasPagination: false, lastPage: 1, apiDone: true };
                        }
                      } catch {}
                    }
                  }

                  const selectors = [
                    'a[href*="/webtoon/detail"]',
                    'li.wp-manga-chapter a',
                    '#chapterlist li a',
                    '.eplister li a',
                    '#_listUl li a',
                    'a[href*="episode_no="]',
                    'a[href*="chapter-"]',
                    'a[href*="chapter"]',
                    'a[href*="/ch-"]',
                    'a[href*="/ep-"]'
                  ];
                  let links = [];
                  for (const sel of selectors) {
                    const found = Array.from(document.querySelectorAll(sel));
                    if (found.length >= 2) {
                      links = found;
                      break;
                    }
                  }
                  if (links.length === 0) {
                    for (const sel of selectors) {
                      const found = Array.from(document.querySelectorAll(sel));
                      if (found.length >= 1) {
                        links = found;
                        break;
                      }
                    }
                  }

                  for (const a of links) {
                    const href = a.href;
                    if (!href || !/^https?:/i.test(href) || seen.has(href)) continue;
                    seen.add(href);
                    const text = (a.textContent || '').replace(/\s+/g, ' ').trim();
                    let chNum = null;
                    const mExplicit =
                      text.match(/(?:第|제)\s*(\d+(?:\.\d+)?)\s*[話话回화회]?/i) ||
                      text.match(/(\d+(?:\.\d+)?)\s*[話话回화회]/i) ||
                      text.match(/(?:ch(?:apter)?|chapitre|ep(?:isode)?|#)\s*\.?\s*(\d+(?:\.\d+)?)/i) ||
                      href.match(/(?:chapter|chapitre|ch|ep|episode|episode_no=|no=)[-_\/]?(\d+(?:\.\d+)?)/i);
                    if (mExplicit) chNum = mExplicit[1];
                    else {
                      const mAny = text.match(/\b(\d{1,4}(?:\.\d+)?)\b/);
                      if (mAny) chNum = mAny[1];
                    }
                    let group = '';
                    const row = a.closest('li, tr, [class*="chapter"], [class*="row"]');
                    if (row) {
                      const gEl = row.querySelector('[class*="group"], [class*="scan"], [class*="team"]');
                      if (gEl) group = (gEl.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 60);
                    }
                    out.push({
                      chapter: chNum || String(out.length + 1),
                      title: text || href,
                      url: href,
                      group,
                      is_official: group.toLowerCase() === 'official'
                    });
                  }

                  const hasChallengeDom = Boolean(
                    document.querySelector(
                      '#challenge-form, #cf-challenge-running, .cf-turnstile, iframe[src*="challenges.cloudflare.com"], iframe[src*="turnstile"], iframe[src*="hcaptcha"], iframe[src*="recaptcha"]'
                    )
                  );
                  const bodyText = (document.body?.innerText || '').slice(0, 1200);
                  const hasChallengeText = /(just a moment|checking your browser|verify you are human|attention required)/i.test(
                    `${title} ${bodyText}`
                  );
                  const isChallenge = out.length === 0 && (hasChallengeDom || hasChallengeText);

                  let lastPage = 1;
                  let hasPageLinks = false;
                  const pageNodes = Array.from(
                    document.querySelectorAll('a[href*="?page="], a[href*="&page="], .pagination a, nav[aria-label*="pagination" i] a, .pagination button, nav[aria-label*="pagination" i] button, .npager button, button[aria-label*="next" i]')
                  );
                  for (const el of pageNodes) {
                    const h = el.getAttribute('href') || '';
                    const t = (el.textContent || '').trim();
                    const aria = (el.getAttribute('aria-label') || '').trim();
                    const mHref = h.match(/[?&]page=(\d+)/i);
                    if (mHref) {
                      const n = parseInt(mHref[1], 10);
                      if (n > lastPage) lastPage = n;
                      if (n >= 2) hasPageLinks = true;
                    }
                    if (/^\d{1,3}$/.test(t)) {
                      const n = parseInt(t, 10);
                      if (n > lastPage) lastPage = n;
                      if (n >= 2) hasPageLinks = true;
                    }
                    if (/^(next|suivant|»|›)$/i.test(t) || /next/i.test(aria)) {
                      hasPageLinks = true;
                    }
                  }
                  lastPage = Math.min(Math.max(lastPage, 1), 60);

                  return {
                    ready: out.length > 0,
                    isChallenge,
                    title,
                    chapters: out,
                    hasPagination: hasPageLinks,
                    lastPage,
                    apiDone: false
                  };
                }
              });

              if (result?.isChallenge && !promotedToVisible) {
                promotedToVisible = true;
                captchaDetected = true;
                try { await chrome.tabs.update(tab1.id, { active: true }); } catch {}
                await notifyFetchStatus({
                  phase: 'captcha',
                  captchaDetected: true,
                  message: 'CAPTCHA / Cloudflare détecté — onglet ouvert pour validation...'
                });
              }

              if (result && result.ready && Array.isArray(result.chapters) && result.chapters.length > 0) {
                resolvedSeriesUrl = tabInfo.url || targetUrl;
                phase1Result = result;
                break;
              }
            } catch {
              // Page may still be navigating/reloading after Cloudflare check
            }
          }

          if (fetchState.cancelled || !phase1Result) {
            return;
          }

          let rawChapters = phase1Result.chapters;
          let apiCompleted = Boolean(phase1Result.apiDone);

          // Fast path: comix.li in-page SPA pagination inside verified Tab 1 (bypasses per-request signed _ token & obfuscated API body)
          if (!apiCompleted && /comix\.li/i.test(resolvedSeriesUrl) && !fetchState.cancelled) {
            await notifyFetchStatus({
              phase: 'paginating',
              captchaDetected,
              pagesScanned: 1,
              message: 'Pagination SPA comix.li — récupération des chapitres...'
            });
            try {
              const extractComixPageInTab = () => {
                const hasChallengeDom = Boolean(
                  document.querySelector(
                    '#challenge-form, #cf-challenge-running, .cf-turnstile, iframe[src*="challenges.cloudflare.com"], iframe[src*="turnstile"]'
                  )
                );
                const links = Array.from(document.querySelectorAll('a[href*="chapter-"]'));
                const items = [];
                for (const a of links) {
                  const href = (a.href || '').split('#')[0];
                  if (!href || !/^https?:/i.test(href)) continue;
                  const row = a.closest('.mchap-row, li, tr, [class*="row"]');
                  const chEl = a.querySelector('.mchap-row__ch');
                  const titleEl = a.querySelector('.mchap-row__title');
                  const grpEl = row ? row.querySelector('[class*="group"], [class*="scan"], [class*="team"]') : null;
                  const dateEl = row ? row.querySelector('time, [class*="date"], [class*="time"], [class*="ago"]') : null;
                  const rawCh = chEl ? (chEl.textContent || '').trim() : '';
                  const rawSub = titleEl ? (titleEl.textContent || '').trim() : '';
                  const rawText = (a.textContent || '').replace(/\s+/g, ' ').trim();
                  const mCh = rawCh.replace(/^ch\.?\s*/i, '').trim() ||
                    (rawText.match(/(?:ch(?:apter)?|chapitre|ep(?:isode)?|#)\s*\.?\s*(\d+(?:\.\d+)?)/i)?.[1]) ||
                    (href.match(/chapter[-_/]?(\d+(?:\.\d+)?)/i)?.[1]) || '';
                  const group = grpEl ? (grpEl.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 60) : '';
                  const date = dateEl ? (dateEl.getAttribute('datetime') || dateEl.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 60) : '';
                  items.push({
                    url: href,
                    chapter: mCh,
                    title: mCh ? (rawSub ? `Ch.${mCh} — ${rawSub}` : `Ch.${mCh}`) : (rawText || href),
                    subtitle: rawSub,
                    group,
                    is_official: group.toLowerCase() === 'official',
                    date
                  });
                }
                const isBtnDisabled = (btn) => !btn || Boolean(
                  btn.disabled || btn.getAttribute('aria-disabled') === 'true' || btn.classList.contains('is-disabled')
                );
                const findNextBtn = () => {
                  const direct = document.querySelector(
                    '.npager button[aria-label="Next page"], nav[aria-label*="pagination" i] button[aria-label*="next" i], .npager__nav[aria-label*="next" i]'
                  );
                  if (direct) return isBtnDisabled(direct) ? null : direct;
                  const active = document.querySelector('.npager__num.is-active, .npager [aria-current="page"]');
                  const activeNum = active ? parseInt((active.textContent || '').trim(), 10) : NaN;
                  if (Number.isFinite(activeNum)) {
                    const target = String(activeNum + 1);
                    for (const b of document.querySelectorAll('.npager__num')) {
                      if ((b.textContent || '').trim() === target && !isBtnDisabled(b)) return b;
                    }
                  }
                  return null;
                };
                let estimatedLastPage = 1;
                const hint = (document.querySelector('.mchap-foot__hint')?.textContent || '').trim();
                const mHint = hint.match(/showing\s+(\d+)\s+to\s+(\d+)\s+of\s+(\d+)/i);
                if (mHint) {
                  const perPage = Math.max(1, (parseInt(mHint[2], 10) - parseInt(mHint[1], 10)) + 1);
                  const totalItems = parseInt(mHint[3], 10);
                  if (totalItems > 0) estimatedLastPage = Math.ceil(totalItems / perPage);
                }
                return {
                  items,
                  hasNext: Boolean(findNextBtn()),
                  estimatedLastPage,
                  isChallenge: hasChallengeDom
                };
              };

              const [{ result: initComix }] = await chrome.scripting.executeScript({
                target: { tabId: tab1.id },
                func: extractComixPageInTab
              });

              if (initComix && Array.isArray(initComix.items) && initComix.items.length > 0) {
                const seenComix = new Set();
                const allComix = [];
                for (const it of initComix.items) {
                  const key = (it.url || '').split('#')[0].replace(/\/+$/, '');
                  if (!key || seenComix.has(key)) continue;
                  seenComix.add(key);
                  allComix.push(it);
                }
                let comixPagesScanned = 1;
                let hasNext = Boolean(initComix.hasNext);
                const estLast = Math.min(Math.max(Number(initComix.estimatedLastPage) || 1, 1), 60);

                while (hasNext && comixPagesScanned < 60 && !fetchState.cancelled && Date.now() < overallDeadline) {
                  await notifyFetchStatus({
                    phase: 'paginating',
                    captchaDetected,
                    pagesScanned: comixPagesScanned,
                    message: estLast > 1
                      ? `comix.li — page ${comixPagesScanned + 1}/${estLast}...`
                      : `comix.li — page ${comixPagesScanned + 1}...`
                  });

                  const [{ result: stepRes }] = await chrome.scripting.executeScript({
                    target: { tabId: tab1.id },
                    func: async () => {
                      const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
                      const hasChallengeDom = () => Boolean(
                        document.querySelector(
                          '#challenge-form, #cf-challenge-running, .cf-turnstile, iframe[src*="challenges.cloudflare.com"], iframe[src*="turnstile"]'
                        )
                      );
                      const isBtnDisabled = (btn) => !btn || Boolean(
                        btn.disabled || btn.getAttribute('aria-disabled') === 'true' || btn.classList.contains('is-disabled')
                      );
                      const findNextBtn = () => {
                        const direct = document.querySelector(
                          '.npager button[aria-label="Next page"], nav[aria-label*="pagination" i] button[aria-label*="next" i], .npager__nav[aria-label*="next" i]'
                        );
                        if (direct) return isBtnDisabled(direct) ? null : direct;
                        const active = document.querySelector('.npager__num.is-active, .npager [aria-current="page"]');
                        const activeNum = active ? parseInt((active.textContent || '').trim(), 10) : NaN;
                        if (Number.isFinite(activeNum)) {
                          const target = String(activeNum + 1);
                          for (const b of document.querySelectorAll('.npager__num')) {
                            if ((b.textContent || '').trim() === target && !isBtnDisabled(b)) return b;
                          }
                        }
                        return null;
                      };
                      if (hasChallengeDom()) return { items: [], hasNext: false, changed: false, isChallenge: true };
                      const firstBefore = document.querySelector('a[href*="chapter-"]');
                      const prevFirst = firstBefore && firstBefore.href ? firstBefore.href.split('#')[0] : '';
                      const nextBtn = findNextBtn();
                      if (!nextBtn) return { items: [], hasNext: false, changed: false, isChallenge: false };
                      nextBtn.click();

                      const deadline = Date.now() + 6000;
                      let changed = false;
                      while (Date.now() < deadline) {
                        await sleep(80);
                        if (hasChallengeDom()) return { items: [], hasNext: false, changed: false, isChallenge: true };
                        const firstNow = document.querySelector('a[href*="chapter-"]');
                        const curFirst = firstNow && firstNow.href ? firstNow.href.split('#')[0] : '';
                        if (curFirst && curFirst !== prevFirst) {
                          changed = true;
                          break;
                        }
                      }
                      if (!changed) return { items: [], hasNext: false, changed: false, isChallenge: false };
                      await sleep(80);

                      const links = Array.from(document.querySelectorAll('a[href*="chapter-"]'));
                      const items = [];
                      for (const a of links) {
                        const href = (a.href || '').split('#')[0];
                        if (!href || !/^https?:/i.test(href)) continue;
                        const row = a.closest('.mchap-row, li, tr, [class*="row"]');
                        const chEl = a.querySelector('.mchap-row__ch');
                        const titleEl = a.querySelector('.mchap-row__title');
                        const grpEl = row ? row.querySelector('[class*="group"], [class*="scan"], [class*="team"]') : null;
                        const dateEl = row ? row.querySelector('time, [class*="date"], [class*="time"], [class*="ago"]') : null;
                        const rawCh = chEl ? (chEl.textContent || '').trim() : '';
                        const rawSub = titleEl ? (titleEl.textContent || '').trim() : '';
                        const rawText = (a.textContent || '').replace(/\s+/g, ' ').trim();
                        const mCh = rawCh.replace(/^ch\.?\s*/i, '').trim() ||
                          (rawText.match(/(?:ch(?:apter)?|chapitre|ep(?:isode)?|#)\s*\.?\s*(\d+(?:\.\d+)?)/i)?.[1]) ||
                          (href.match(/chapter[-_/]?(\d+(?:\.\d+)?)/i)?.[1]) || '';
                        const group = grpEl ? (grpEl.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 60) : '';
                        const date = dateEl ? (dateEl.getAttribute('datetime') || dateEl.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 60) : '';
                        items.push({
                          url: href,
                          chapter: mCh,
                          title: mCh ? (rawSub ? `Ch.${mCh} — ${rawSub}` : `Ch.${mCh}`) : (rawText || href),
                          subtitle: rawSub,
                          group,
                          is_official: group.toLowerCase() === 'official',
                          date
                        });
                      }
                      return {
                        items,
                        hasNext: Boolean(findNextBtn()),
                        changed: true,
                        isChallenge: false
                      };
                    }
                  });

                  if (stepRes?.isChallenge) {
                    if (!promotedToVisible) {
                      promotedToVisible = true;
                      captchaDetected = true;
                      try { await chrome.tabs.update(tab1.id, { active: true }); } catch {}
                      await notifyFetchStatus({
                        phase: 'captcha',
                        captchaDetected: true,
                        pagesScanned: comixPagesScanned,
                        message: 'CAPTCHA / Cloudflare détecté pendant la pagination comix.li.'
                      });
                    }
                    break;
                  }
                  if (!stepRes?.changed || !Array.isArray(stepRes.items) || stepRes.items.length === 0) {
                    break;
                  }
                  let added = 0;
                  for (const it of stepRes.items) {
                    const key = (it.url || '').split('#')[0].replace(/\/+$/, '');
                    if (!key || seenComix.has(key)) continue;
                    seenComix.add(key);
                    allComix.push(it);
                    added += 1;
                  }
                  if (added === 0) break;
                  comixPagesScanned += 1;
                  hasNext = Boolean(stepRes.hasNext);
                  await sleep(120);
                }

                if (allComix.length > 0) {
                  rawChapters = allComix;
                  pagesScanned = comixPagesScanned;
                  apiCompleted = true;
                }
              }
            } catch {
              // Fall through to Phase 2 DOM pagination
            }
          }

          // Phase 2: Bounded 2-tab parallel pagination (generic HTML sites & comix.li DOM fallback)
          if (!apiCompleted && phase1Result.hasPagination && !fetchState.cancelled && Date.now() < overallDeadline) {
            const maxPage = Math.min(Math.max(Number(phase1Result.lastPage) || 30, 2), 60);
            const effectiveMaxPage = (Number(phase1Result.lastPage) || 1) >= 2 ? maxPage : 30;
            const pageResults = new Map([[1, phase1Result.chapters]]);
            let nextPageToFetch = 2;
            let stopAfterPage = effectiveMaxPage + 1;
            let cfTriggered = captchaDetected;
            let promotedWorkerTabId = captchaDetected ? tab1.id : null;
            const workerTabIds = [tab1.id];

            // Spawn at most 1 extra background worker tab when concurrency = 2 is useful
            if (!cfTriggered && effectiveMaxPage >= 3 && !fetchState.cancelled) {
              const worker2 = await createTrackedTab(fetchState, { url: 'about:blank', active: false });
              if (worker2 && !fetchState.cancelled) {
                workerTabIds.push(worker2.id);
              }
            }

            const fetchDomPageInTab = async (wTabId, pNum) => {
              const nextUrl = new URL(resolvedSeriesUrl);
              nextUrl.searchParams.set('page', String(pNum));
              await chrome.tabs.update(wTabId, { url: nextUrl.toString() });

              const pDeadline = Math.min(overallDeadline, Date.now() + 7000);
              while (Date.now() < pDeadline && !fetchState.cancelled) {
                await sleep(700);
                if (fetchState.cancelled) return { items: [], cf: false };
                let tInfo;
                try {
                  tInfo = await chrome.tabs.get(wTabId);
                  if (!tInfo) return { items: [], cf: false };
                } catch {
                  return { items: [], cf: false };
                }
                if (tInfo.status !== 'complete') continue;

                if (CF_TITLE_RE.test(tInfo.title || '')) {
                  return { items: [], cf: true };
                }

                let pRes;
                try {
                  [{ result: pRes }] = await chrome.scripting.executeScript({
                    target: { tabId: wTabId },
                    func: scrapeChapterPageFn
                  });
                } catch {
                  continue;
                }

                if (pRes?.isChallenge || pRes?.isRateLimit) {
                  return { items: [], cf: true };
                }

                if (pRes && Array.isArray(pRes.items) && pRes.items.length > 0) {
                  return { items: pRes.items, cf: false };
                }
              }
              return { items: [], cf: false };
            };

            const runWorker = async (wTabId) => {
              while (!fetchState.cancelled && Date.now() < overallDeadline) {
                // CF circuit-breaker: only the promoted tab continues sequentially
                if (cfTriggered && promotedWorkerTabId !== null && wTabId !== promotedWorkerTabId) {
                  await safeCloseTab(fetchState, wTabId);
                  return;
                }
                if (nextPageToFetch >= stopAfterPage || nextPageToFetch > effectiveMaxPage) {
                  return;
                }
                const pNum = nextPageToFetch;
                nextPageToFetch += 1;

                await notifyFetchStatus({
                  phase: cfTriggered ? 'captcha' : 'paginating',
                  captchaDetected: cfTriggered,
                  pagesScanned: pageResults.size,
                  message: `Pagination page ${pNum}/${effectiveMaxPage}...`
                });

                if (cfTriggered) {
                  await sleep(600);
                }

                const { items, cf } = await fetchDomPageInTab(wTabId, pNum);
                if (fetchState.cancelled) return;

                if (cf) {
                  if (!cfTriggered) {
                    cfTriggered = true;
                    captchaDetected = true;
                    promotedToVisible = true;
                    promotedWorkerTabId = wTabId;
                    try { await chrome.tabs.update(wTabId, { active: true }); } catch {}
                    for (const otherId of workerTabIds) {
                      if (otherId !== wTabId) {
                        await safeCloseTab(fetchState, otherId);
                      }
                    }
                    await notifyFetchStatus({
                      phase: 'captcha',
                      captchaDetected: true,
                      message: `CAPTCHA / Cloudflare détecté sur la page ${pNum} — passage en 1 onglet...`
                    });
                  }
                  // Re-queue page pNum to retry sequentially on the promoted tab
                  const retryRes = await (async () => {
                    await sleep(600);
                    return fetchDomPageInTab(wTabId, pNum);
                  })();
                  if (retryRes.items.length > 0) {
                    pageResults.set(pNum, retryRes.items);
                  } else {
                    stopAfterPage = Math.min(stopAfterPage, pNum);
                  }
                  continue;
                }

                if (items.length > 0) {
                  pageResults.set(pNum, items);
                } else {
                  stopAfterPage = Math.min(stopAfterPage, pNum);
                }
              }
            };

            await Promise.all(workerTabIds.map((wId) => runWorker(wId)));

            // Merge strictly in pNum = 1..maxPage order
            const allCh = [];
            const seenU = new Set();
            let lastMergedPage = 1;
            const mergeLimit = Math.min(effectiveMaxPage, stopAfterPage - 1);
            for (let pNum = 1; pNum <= mergeLimit; pNum++) {
              const items = pageResults.get(pNum);
              if (!items || items.length === 0) break;
              let added = 0;
              for (const ch of items) {
                if (ch.url && !seenU.has(ch.url)) {
                  seenU.add(ch.url);
                  allCh.push(ch);
                  added += 1;
                }
              }
              if (pNum > 1 && added === 0) break;
              lastMergedPage = pNum;
            }
            rawChapters = allCh;
            pagesScanned = lastMergedPage;
          }

          if (fetchState.cancelled) {
            return;
          }

          const dedupedChapters = dedupeChapters(rawChapters);
          finalResult = { title: phase1Result.title, chapters: dedupedChapters };

          if (finalResult && finalResult.chapters.length > 0) {
            // Persist chapters into backend 6-hour cache (store both resolved URL and redirect alias)
            const aliasUrl =
              resolvedSeriesUrl && resolvedSeriesUrl !== targetUrl ? targetUrl : '';
            try {
              const cacheBody = {
                url: resolvedSeriesUrl || targetUrl,
                title: finalResult.title || '',
                chapters: finalResult.chapters,
                source: 'extension',
                pages_scanned: pagesScanned
              };
              if (aliasUrl) cacheBody.alias_url = aliasUrl;
              const cacheResp = await fetch(cacheEndpoint, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(cacheBody)
              });
              cached = cacheResp.ok;
            } catch {}

            await sendFetchDone({
              ok: true,
              title: finalResult.title || '',
              chapters: finalResult.chapters,
              cached,
              captchaDetected,
              pagesScanned
            });
          } else {
            await sendFetchDone({
              ok: false,
              error: captchaDetected
                ? 'CAPTCHA non validé ou délai dépassé.'
                : 'Aucun chapitre récupéré sur cette page.',
              chapters: [],
              cached: false,
              captchaDetected,
              pagesScanned
            });
          }
        } catch (err) {
          if (!fetchState.cancelled) {
            await sendFetchDone({
              ok: false,
              error: err?.message || String(err),
              chapters: [],
              cached: false,
              captchaDetected,
              pagesScanned
            });
          }
        } finally {
          await closeAllFetchTabs(fetchState);
          if (promotedToVisible && senderTabId) {
            try { await chrome.tabs.update(senderTabId, { active: true }); } catch {}
          }
          if (activeChaptersFetch === fetchState) {
            activeChaptersFetch = null;
          }
        }
      })();
      return;
    }
  })();
  return true;
});