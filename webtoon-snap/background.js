const REFERER_RULE_ID = 9001;

let state = {
  running: false,
  stopRequested: false,
  queueIndex: 0,
  queueTotal: 0,
  progress: 0,
  totalSaved: 0,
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
  if (activeChaptersFetch && activeChaptersFetch.tabId === tabId) {
    activeChaptersFetch.cancelled = true;
  }
  chrome.storage.local.get('wsManualCrop', (data) => {
    if (data?.wsManualCrop?.tabId === tabId) {
      chrome.storage.local.remove('wsManualCrop');
    }
  });
});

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
  if (!config.sendToLocal || !config.localEndpoint) return true;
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
      return true;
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
  return false;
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

    await sendToLocalServer(this.config, {
      chapter_folder: this.folder,
      title: this.meta.title,
      url: this.meta.url,
      lang: this.config.lang,
      slice_index: this.sliceIndex,
      filename: filenameOnly,
      width: this.outW,
      height,
      image_data_url: dataUrl
    });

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

          await sendToLocalServer(config, {
            chapter_folder: folder,
            title: scan.title,
            url: scan.url,
            lang: config.lang,
            slice_index: i + 1,
            filename: filenameOnly,
            image_data_url: dataUrl
          });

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

// --- Process One Tab (Smart Auto / Direct / BG Screenshot) ---
async function waitPastCloudflare(tabId, timeoutMs = 45000) {
  const start = Date.now();
  let cfSince = null;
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

    if (isCf) {
      if (!cfSince) cfSince = Date.now();
      // If Cloudflare stalls in background for >4s, bring tab to front so Turnstile/JS can run
      if (!focusedForCf && Date.now() - cfSince > 4000) {
        focusedForCf = true;
        try { await chrome.tabs.update(tabId, { active: true }); } catch {}
      }
    }

    if (tab.status === 'complete' && !isCf) {
      try {
        await ensureContentScript(tabId);
        const scan = await chrome.tabs.sendMessage(tabId, { type: 'SCAN_PAGE' });
        if (scan && scan.ok && (scan.imgCount >= 2 || scan.canvasCount >= 1)) {
          return { ready: true, isCf: false, stopped: false };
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

  const scan = await chrome.tabs.sendMessage(tabId, { type: 'SCAN_PAGE' });
  const title = scan?.title || tab.title || 'chapter';
  const url = scan?.url || tab.url || '';
  const timestamp = new Date().toISOString().slice(0, 16).replace(/[:T]/g, '-');
  const folder = `${sanitizeFolderName(title)}_${timestamp}`;
  state.lastFolder = folder;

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
      state.statusText = 'Direct blocked -> Switching to BG Snap...';
      const snapRes = await captureBackgroundScreenshot(tabId, `${folder}_snap`, config);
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
    await saveMetadataFile(folder, {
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
    queueIndex: 0,
    queueTotal: tabIds.length,
    progress: 0,
    totalSaved: 0,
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

    state.progress = 100;
    state.statusText = state.stopRequested
      ? `Stopped. Saved ${state.totalSaved} files.`
      : `Done! Saved ${state.totalSaved} files (${state.queueIndex}/${state.queueTotal} tabs).`;
    state.subStatus = 'Saved in Downloads/WebtoonSnap/';
    setBadge('OK', '#059669');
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
      if (!targetUrl || !/^https?:\/\//i.test(targetUrl)) {
        sendResponse({ ok: false, error: 'Invalid URL.' });
        return;
      }
      state = {
        running: true,
        stopRequested: false,
        queueIndex: 1,
        queueTotal: 1,
        progress: 5,
        totalSaved: 0,
        lastFolder: null,
        statusText: 'Opening chapter tab...',
        subStatus: targetUrl.slice(0, 48),
        error: null
      };
      sendResponse({ ok: true, started: true });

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
          if (!cfRes.ready && !state.stopRequested) {
            state.statusText = 'Proceeding with page capture...';
          }
          const config = {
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
        }
      })();
      return;
    }

    if (msg.type === 'EXT_CANCEL_FETCH_CHAPTERS') {
      const targetReqId = msg.requestId || '';
      if (activeChaptersFetch && (!targetReqId || activeChaptersFetch.requestId === targetReqId)) {
        activeChaptersFetch.cancelled = true;
        const tabToClose = activeChaptersFetch.tabId;
        if (tabToClose) {
          try { await chrome.tabs.remove(tabToClose); } catch {}
        }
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
        if (activeChaptersFetch.tabId) {
          try { await chrome.tabs.remove(activeChaptersFetch.tabId); } catch {}
        }
      }

      const fetchState = { requestId, tabId: null, cancelled: false };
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
      let newTab = null;
      let promotedToVisible = false;
      let captchaDetected = false;
      let pagesScanned = 1;
      let cached = false;
      let resolvedSeriesUrl = targetUrl;

      (async () => {
        try {
          // Open in background tab by default; promote to visible ONLY if Cloudflare/CAPTCHA is detected
          newTab = await chrome.tabs.create({ url: targetUrl, active: false });
          fetchState.tabId = newTab.id;
          await notifyFetchStatus({
            phase: 'background',
            captchaDetected: false,
            message: 'Récupération des chapitres en arrière-plan...'
          });

          const deadline = Date.now() + 90000;
          let finalResult = null;

          while (Date.now() < deadline && !fetchState.cancelled) {
            await sleep(1200);
            if (fetchState.cancelled) break;
            let tabInfo;
            try {
              tabInfo = await chrome.tabs.get(newTab.id);
              if (!tabInfo) break;
            } catch {
              break;
            }

            const isCfTitle = CF_TITLE_RE.test(tabInfo.title || '');
            if (isCfTitle && !promotedToVisible) {
              promotedToVisible = true;
              captchaDetected = true;
              try { await chrome.tabs.update(newTab.id, { active: true }); } catch {}
              await notifyFetchStatus({
                phase: 'captcha',
                captchaDetected: true,
                message: 'CAPTCHA / Cloudflare détecté — onglet ouvert pour validation...'
              });
            }

            if (tabInfo.status !== 'complete') continue;

            try {
              const [{ result }] = await chrome.scripting.executeScript({
                target: { tabId: newTab.id },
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
                          return { ready: true, isChallenge: false, title, chapters: out, hasPagination: false };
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
                    out.push({
                      chapter: chNum || String(out.length + 1),
                      title: text || href,
                      url: href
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

                  const hasPageLinks = Array.from(
                    document.querySelectorAll('a[href*="?page="], a[href*="&page="], .pagination a, nav[aria-label*="pagination" i] a, .pagination button')
                  ).some((el) => {
                    const h = el.getAttribute('href') || '';
                    const t = (el.textContent || '').trim();
                    return /[?&]page=2\b/i.test(h) || /^(2|next|suivant|»|›)$/i.test(t);
                  });

                  return { ready: out.length > 0, isChallenge, title, chapters: out, hasPagination: hasPageLinks };
                }
              });

              if (result?.isChallenge && !promotedToVisible) {
                promotedToVisible = true;
                captchaDetected = true;
                try { await chrome.tabs.update(newTab.id, { active: true }); } catch {}
                await notifyFetchStatus({
                  phase: 'captcha',
                  captchaDetected: true,
                  message: 'CAPTCHA / Cloudflare détecté — onglet ouvert pour validation...'
                });
              }

              if (result && result.ready && Array.isArray(result.chapters) && result.chapters.length > 0) {
                resolvedSeriesUrl = tabInfo.url || targetUrl;
                finalResult = result;
                // Generalized ?page=N pagination across ANY site with pagination inside the verified tab
                if (result.hasPagination) {
                  const allCh = [...result.chapters];
                  const seenU = new Set(allCh.map((c) => c.url));
                  for (let pNum = 2; pNum <= 30; pNum++) {
                    if (fetchState.cancelled) break;
                    try {
                      const nextUrl = new URL(resolvedSeriesUrl);
                      nextUrl.searchParams.set('page', String(pNum));
                      await notifyFetchStatus({
                        phase: 'paginating',
                        captchaDetected,
                        pagesScanned: pNum,
                        message: `Pagination page ${pNum} (${allCh.length} chapitres)...`
                      });
                      await chrome.tabs.update(newTab.id, { url: nextUrl.toString() });

                      let pageAdded = 0;
                      const pDeadline = Date.now() + 7000;
                      while (Date.now() < pDeadline && !fetchState.cancelled) {
                        await sleep(700);
                        if (fetchState.cancelled) break;
                        const tInfo = await chrome.tabs.get(newTab.id);
                        if (!tInfo || tInfo.status !== 'complete') continue;

                        if (CF_TITLE_RE.test(tInfo.title || '')) {
                          captchaDetected = true;
                          if (!promotedToVisible) {
                            promotedToVisible = true;
                            try { await chrome.tabs.update(newTab.id, { active: true }); } catch {}
                          }
                          await notifyFetchStatus({
                            phase: 'captcha',
                            captchaDetected: true,
                            message: `CAPTCHA / Cloudflare détecté sur la page ${pNum}...`
                          });
                          continue;
                        }

                        const [{ result: pRes }] = await chrome.scripting.executeScript({
                          target: { tabId: newTab.id },
                          func: () => {
                            const hasChallengeDom = Boolean(
                              document.querySelector(
                                '#challenge-form, #cf-challenge-running, .cf-turnstile, iframe[src*="challenges.cloudflare.com"], iframe[src*="turnstile"], iframe[src*="hcaptcha"], iframe[src*="recaptcha"]'
                              )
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
                            const items = links.map((a) => {
                              const href = a.href;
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
                              return { chapter: chNum, title: text || href, url: href };
                            });
                            return {
                              isChallenge: items.length === 0 && hasChallengeDom,
                              linksCount: items.length,
                              items
                            };
                          }
                        });

                        if (pRes?.isChallenge) {
                          captchaDetected = true;
                          if (!promotedToVisible) {
                            promotedToVisible = true;
                            try { await chrome.tabs.update(newTab.id, { active: true }); } catch {}
                          }
                          await notifyFetchStatus({
                            phase: 'captcha',
                            captchaDetected: true,
                            message: `CAPTCHA / Cloudflare détecté sur la page ${pNum}...`
                          });
                          continue;
                        }

                        if (pRes && Array.isArray(pRes.items) && pRes.items.length > 0) {
                          for (const ch of pRes.items) {
                            if (ch.url && !seenU.has(ch.url)) {
                              seenU.add(ch.url);
                              allCh.push({
                                chapter: ch.chapter || String(allCh.length + 1),
                                title: ch.title,
                                url: ch.url
                              });
                              pageAdded += 1;
                            }
                          }
                          if (pageAdded > 0) {
                            pagesScanned = pNum;
                          }
                          // Page finished loading and returned links (even if all duplicates) -> break immediately
                          break;
                        }
                      }
                      if (pageAdded === 0) break;
                    } catch {
                      break;
                    }
                  }
                  finalResult = { title: result.title, chapters: allCh };
                }
                break;
              }
            } catch {
              // Page may still be navigating/reloading after Cloudflare check
            }
          }

          if (fetchState.cancelled) {
            return;
          }

          if (finalResult && finalResult.chapters.length > 0) {
            // Persist chapters into backend 6-hour cache so reopening avoids re-triggering CAPTCHA
            try {
              const cacheResp = await fetch(cacheEndpoint, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                  url: resolvedSeriesUrl || targetUrl,
                  title: finalResult.title || '',
                  chapters: finalResult.chapters,
                  source: 'extension',
                  pages_scanned: pagesScanned
                })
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
          if (newTab && newTab.id) {
            try { await chrome.tabs.remove(newTab.id); } catch {}
          }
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