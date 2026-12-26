if (!window.__WEBTOON_SNAP_V2__) {
  window.__WEBTOON_SNAP_V2__ = true;

  let hiddenStickyElements = [];
  let scrollbarStyleEl = null;
  let activeScrollContainer = null;
  let pickerCleanup = null;
  let scrollAbortRequested = false;

  const JUNK_URL_RE = /(logo|avatar|icon|favicon|banner|discord|patreon|ko-fi|kofi|paypal|facebook|twitter|(?:^|[/?._-])ads(?:[/?._-]|$)|doubleclick|googlesyndication|gravatar|emoji|spinner|loading|loader|placeholder|bg_transparency|blank\.gif|pixel\.gif|1x1|comment|\/covers?\/|cover\.mihumh\.top)/i;

  const READER_SELECTORS = [
    '.rpage-page__img',                  // comix.li React reader
    '.rpage-main__inner img',            // comix.li long-strip reader
    '.reading-content img',              // Madara WP
    '#readerarea img',                   // MangaThemesia
    '.container-chapter-reader img',     // MangaBox / MangaKakalot
    '#_imageList img',                   // Webtoons
    '.chapter-content img',
    '.reader-content img',
    'div.reader img',
    'div.chapter-images img',
    '.vung-doc img',
    '.page-break img',
    '#chapter-content img',
    '.comic-page img',
    '[data-chapter-pages] img',
    '.viewer_lst img',
    '#__nuxt main img',
    '[class*="chapter-images"] img'
  ];

  function resolveUrl(raw) {
    if (!raw || typeof raw !== 'string') return null;
    const trimmed = raw.trim();
    if (!trimmed || trimmed.startsWith('data:image/svg') || trimmed.startsWith('data:image/gif') || trimmed.startsWith('javascript:')) {
      return null;
    }
    try {
      const u = new URL(trimmed, location.href);
      if (u.protocol !== 'http:' && u.protocol !== 'https:') return null;
      return u.href;
    } catch {
      return null;
    }
  }

  function extractBestImgUrl(img) {
    const attrs = [
      'data-src', 'data-original', 'data-lazy-src', 'data-url',
      'data-cfsrc', 'data-img', 'data-full-url', 'data-actualsrc',
      'data-echo', 'data-lazyload'
    ];
    for (const a of attrs) {
      const val = img.getAttribute(a);
      const u = resolveUrl(val);
      if (u && !JUNK_URL_RE.test(u)) return u;
    }

    // Check srcset highest resolution
    const srcset = img.getAttribute('data-srcset') || img.getAttribute('srcset');
    if (srcset) {
      const parts = srcset.split(',').map((s) => s.trim().split(/\s+/)[0]).filter(Boolean);
      const last = resolveUrl(parts[parts.length - 1]);
      if (last && !JUNK_URL_RE.test(last)) return last;
    }

    const direct = resolveUrl(img.currentSrc || img.getAttribute('src'));
    if (direct && !JUNK_URL_RE.test(direct)) return direct;
    return null;
  }

  function extractFromScripts() {
    const urls = [];
    const scripts = Array.from(document.querySelectorAll('script'));

    for (const sc of scripts) {
      const text = sc.textContent || '';
      if (!text || text.length < 40) continue;

      // 1. MangaThemesia: ts_reader.run({...})
      if (text.includes('ts_reader.run')) {
        const m = text.match(/ts_reader\.run\s*\(\s*(\{[\s\S]*?\})\s*\)/);
        if (m) {
          try {
            const obj = JSON.parse(m[1]);
            const imgs = obj?.sources?.[0]?.images;
            if (Array.isArray(imgs)) {
              for (const u of imgs) {
                const resolved = resolveUrl(u);
                if (resolved) urls.push(resolved);
              }
            }
          } catch {}
        }
      }

      // 2. Bato.to: imgHttps = [...]
      if (text.includes('imgHttps')) {
        const m = text.match(/imgHttps\s*=\s*(\[[\s\S]*?\])/);
        if (m) {
          try {
            const arr = JSON.parse(m[1]);
            if (Array.isArray(arr)) {
              for (const u of arr) {
                const resolved = resolveUrl(u);
                if (resolved) urls.push(resolved);
              }
            }
          } catch {}
        }
      }

      // 3. Next.js __NEXT_DATA__ / Nuxt __NUXT_DATA__
      if (sc.id === '__NEXT_DATA__' || sc.id === '__NUXT_DATA__') {
        try {
          const data = JSON.parse(text);
          const found = [];
          const walk = (node) => {
            if (!node) return;
            if (Array.isArray(node)) {
              const imgStrings = node.filter(
                (x) =>
                  typeof x === 'string' &&
                  /^https?:\/\/.+\.(jpg|jpeg|png|webp|avif)(\?|$)/i.test(x) &&
                  !JUNK_URL_RE.test(x)
              );
              if (imgStrings.length >= 3 && imgStrings.length > found.length) {
                found.length = 0;
                found.push(...imgStrings);
              }
              for (const item of node) walk(item);
            } else if (typeof node === 'object') {
              for (const v of Object.values(node)) walk(v);
            }
          };
          walk(data);
          for (const u of found) {
            const resolved = resolveUrl(u);
            if (resolved) urls.push(resolved);
          }
        } catch {}
      }
    }

    return Array.from(new Set(urls));
  }

  function scanChapterMedia() {
    // Count large canvases (DRM / scrambled webtoon readers)
    const canvases = Array.from(document.querySelectorAll('canvas')).filter((cv) => {
      const r = cv.getBoundingClientRect();
      return Math.max(cv.width, r.width) >= 280 && Math.max(cv.height, r.height) >= 180;
    });

    // 1. Try known reader containers first (highest precision)
    for (const sel of READER_SELECTORS) {
      const nodes = Array.from(document.querySelectorAll(sel));
      if (nodes.length >= 2) {
        const urls = [];
        for (const img of nodes) {
          const u = extractBestImgUrl(img);
          if (u) urls.push(u);
        }
        const unique = Array.from(new Set(urls));
        if (unique.length >= 2) {
          return buildScanResult(unique, canvases.length, `selector:${sel}`);
        }
      }
    }

    // 2. Try embedded CMS JSON scripts
    const scriptUrls = extractFromScripts();
    if (scriptUrls.length >= 2) {
      return buildScanResult(scriptUrls, canvases.length, 'script-json');
    }

    // 3. Heuristic scan of all <img> tags, keeping dominant chapter-width images
    const allImgs = Array.from(document.querySelectorAll('img'));
    const candidates = [];

    for (const img of allImgs) {
      // Skip nav/header/footer/aside icons and ad/recommendation widgets
      if (img.closest('header, nav, footer, aside, .comments, #comments, #disqus_thread, [class*="recommend"], [class*="related"], [class*="sidebar"], [class*="ad-"], [class*="banner"]')) {
        continue;
      }
      const url = extractBestImgUrl(img);
      if (!url) continue;

      const r = img.getBoundingClientRect();
      const w = img.naturalWidth || Math.round(r.width) || Number(img.getAttribute('width')) || 0;
      const h = img.naturalHeight || Math.round(r.height) || Number(img.getAttribute('height')) || 0;

      // Keep loaded large images OR unloaded lazy/decoding images (naturalWidth === 0)
      // Only reject known tiny icons whose natural dimensions are already loaded.
      const natW = img.naturalWidth || 0;
      const natH = img.naturalHeight || 0;
      const isKnownTiny = (natW > 0 && natW < 320) || (natH > 0 && natH < 180);
      if (isKnownTiny) continue;

      const hasLazyAttr = Boolean(
        img.getAttribute('data-src') ||
        img.getAttribute('data-original') ||
        img.getAttribute('data-lazy-src') ||
        img.getAttribute('data-url')
      );
      if ((w >= 320 && h >= 180) || natW === 0 || hasLazyAttr) {
        candidates.push({ url, w, h });
      }
    }

    // Filter out outliers using dominant width bucket when dimensions are known
    const sized = candidates.filter((c) => c.w >= 320);
    let filtered = candidates;
    if (sized.length >= 3) {
      const widths = sized.map((c) => c.w).sort((a, b) => a - b);
      const medianW = widths[Math.floor(widths.length / 2)];
      filtered = candidates.filter((c) => c.w === 0 || (c.w >= medianW * 0.65 && c.w <= medianW * 1.45));
    }

    const unique = Array.from(new Set(filtered.map((c) => c.url)));
    return buildScanResult(unique, canvases.length, 'heuristic');
  }

  function buildScanResult(images, canvasCount, source) {
    const recommended =
      canvasCount >= 2 && images.length < canvasCount
        ? 'screenshot'
        : images.length >= 2
          ? 'direct'
          : 'screenshot';

    return {
      ok: true,
      images,
      imgCount: images.length,
      canvasCount,
      recommended,
      source,
      title: document.title || 'chapter',
      url: location.href
    };
  }

  function forceEagerLoadImages() {
    const imgs = document.querySelectorAll('img');
    for (const img of imgs) {
      if (img.loading === 'lazy') img.loading = 'eager';
      const lazy =
        img.getAttribute('data-url') ||
        img.getAttribute('data-src') ||
        img.getAttribute('data-original') ||
        img.getAttribute('data-lazy-src') ||
        img.getAttribute('data-actualsrc') ||
        img.getAttribute('data-cfsrc');
      if (lazy && (!img.src || img.src.startsWith('data:') || JUNK_URL_RE.test(img.src))) {
        const resolved = resolveUrl(lazy);
        if (resolved && !JUNK_URL_RE.test(resolved)) {
          img.src = resolved;
        }
      }
    }
  }

  function findScrollContainer() {
    const docEl = document.scrollingElement || document.documentElement;
    if (docEl.scrollHeight > window.innerHeight + 80) return null;
    let best = null;
    let bestHeight = 0;
    for (const el of document.querySelectorAll('div, main, section')) {
      const oy = getComputedStyle(el).overflowY;
      if ((oy === 'auto' || oy === 'scroll') && el.scrollHeight > el.clientHeight + 200) {
        if (el.scrollHeight > bestHeight) {
          bestHeight = el.scrollHeight;
          best = el;
        }
      }
    }
    return best;
  }

  function getScrollMetrics() {
    const vw = window.innerWidth || document.documentElement.clientWidth || 1280;
    const vh = window.innerHeight || document.documentElement.clientHeight || 900;
    if (activeScrollContainer) {
      return {
        scrollY: activeScrollContainer.scrollTop,
        scrollHeight: activeScrollContainer.scrollHeight,
        vh,
        vw
      };
    }
    const docEl = document.scrollingElement || document.documentElement;
    return {
      scrollY: window.scrollY || docEl.scrollTop || 0,
      scrollHeight: docEl.scrollHeight || document.body.scrollHeight || vh,
      vh,
      vw
    };
  }

  function scrollToY(y) {
    if (activeScrollContainer) {
      activeScrollContainer.scrollTop = y;
    } else {
      window.scrollTo({ top: y, left: 0, behavior: 'instant' });
    }
  }

  function autoDetectCrop() {
    const vw = window.innerWidth || 1280;
    const candidates = Array.from(document.querySelectorAll('img, canvas')).filter((el) => {
      const r = el.getBoundingClientRect();
      return r.width >= 300 && r.height >= 160 && r.width <= vw + 2;
    });
    if (candidates.length === 0) return { crop: { x: 0, width: vw, vw }, count: 0 };

    const buckets = new Map();
    for (const el of candidates) {
      const r = el.getBoundingClientRect();
      const key = `${Math.round(r.left / 12) * 12}_${Math.round(r.width / 12) * 12}`;
      if (!buckets.has(key)) buckets.set(key, { count: 0, lefts: [], rights: [] });
      const b = buckets.get(key);
      b.count++;
      b.lefts.push(Math.max(0, r.left));
      b.rights.push(Math.min(vw, r.right));
    }

    let best = null;
    for (const b of buckets.values()) {
      if (!best || b.count > best.count) best = b;
    }

    const avgL = best.lefts.reduce((a, c) => a + c, 0) / best.lefts.length;
    const avgR = best.rights.reduce((a, c) => a + c, 0) / best.rights.length;
    const x = Math.max(0, Math.floor(avgL));
    const width = Math.max(200, Math.min(vw - x, Math.ceil(avgR - avgL)));
    return { crop: { x, width, vw }, count: candidates.length };
  }

  function hideStickyUI() {
    hiddenStickyElements = [];
    for (const el of document.querySelectorAll('*')) {
      if (el.id === '__ws_picker_overlay__' || el.id === '__ws_toast__') continue;
      const st = getComputedStyle(el);
      if ((st.position === 'fixed' || st.position === 'sticky') && st.display !== 'none' && st.visibility !== 'hidden') {
        const r = el.getBoundingClientRect();
        if (r.height > window.innerHeight * 0.7 && r.width > window.innerWidth * 0.7) continue;
        hiddenStickyElements.push({
          el,
          prevVis: el.style.getPropertyValue('visibility'),
          prevPrio: el.style.getPropertyPriority('visibility')
        });
        el.style.setProperty('visibility', 'hidden', 'important');
      }
    }
  }

  function restoreStickyUI() {
    for (const item of hiddenStickyElements) {
      if (item.prevVis) item.el.style.setProperty('visibility', item.prevVis, item.prevPrio);
      else item.el.style.removeProperty('visibility');
    }
    hiddenStickyElements = [];
  }

  function hideScrollbar() {
    if (scrollbarStyleEl) return;
    scrollbarStyleEl = document.createElement('style');
    scrollbarStyleEl.textContent = `
      html, body, * { scrollbar-width: none !important; }
      ::-webkit-scrollbar { display: none !important; width: 0 !important; height: 0 !important; }
    `;
    document.head.appendChild(scrollbarStyleEl);
  }

  function restoreScrollbar() {
    if (scrollbarStyleEl) {
      scrollbarStyleEl.remove();
      scrollbarStyleEl = null;
    }
  }

  function areVisibleImagesReady() {
    forceEagerLoadImages();
    const imgs = Array.from(document.querySelectorAll('img')).filter((img) => {
      const r = img.getBoundingClientRect();
      return r.bottom > -100 && r.top < window.innerHeight + 350;
    });
    return !imgs.some((img) => {
      if (!img.src) return false;
      if (JUNK_URL_RE.test(img.src) && (img.getAttribute('data-url') || img.getAttribute('data-src'))) {
        return true;
      }
      return !img.complete || img.naturalWidth === 0;
    });
  }

  function showToast(msg) {
    let toast = document.getElementById('__ws_toast__');
    if (toast) toast.remove();
    toast = document.createElement('div');
    toast.id = '__ws_toast__';
    toast.textContent = msg;
    Object.assign(toast.style, {
      position: 'fixed', top: '16px', right: '16px', zIndex: '2147483647',
      background: '#0f172a', color: '#38bdf8', border: '1px solid #38bdf8',
      padding: '10px 14px', borderRadius: '8px', fontFamily: 'sans-serif',
      fontSize: '13px', fontWeight: '600', boxShadow: '0 6px 20px rgba(0,0,0,0.4)'
    });
    document.body.appendChild(toast);
    setTimeout(() => toast.remove(), 2500);
  }

  function startPicker(tabId) {
    if (pickerCleanup) pickerCleanup();
    const overlay = document.createElement('div');
    overlay.id = '__ws_picker_overlay__';
    Object.assign(overlay.style, {
      position: 'fixed', pointerEvents: 'none', border: '2px solid #38bdf8',
      background: 'rgba(56, 189, 248, 0.15)', zIndex: '2147483646'
    });
    document.body.appendChild(overlay);
    showToast('Click chapter column to lock crop (ESC to cancel)');

    let hoveredRect = null;
    const onMove = (e) => {
      const target = document.elementFromPoint(e.clientX, e.clientY);
      if (!target || target === overlay) return;
      hoveredRect = target.getBoundingClientRect();
      overlay.style.left = `${hoveredRect.left}px`;
      overlay.style.top = `${hoveredRect.top}px`;
      overlay.style.width = `${hoveredRect.width}px`;
      overlay.style.height = `${hoveredRect.height}px`;
    };
    const onClick = async (e) => {
      e.preventDefault();
      e.stopPropagation();
      if (hoveredRect && hoveredRect.width >= 150) {
        const vw = window.innerWidth;
        const crop = { tabId, x: Math.max(0, Math.floor(hoveredRect.left)), width: Math.min(vw, Math.ceil(hoveredRect.width)), vw };
        await chrome.storage.local.set({ wsManualCrop: crop });
        showToast(`Crop locked (${crop.width}px). Open WebtoonSnap to start.`);
      }
      cleanup();
    };
    const onKey = (e) => { if (e.key === 'Escape') cleanup(); };
    const cleanup = () => {
      document.removeEventListener('mousemove', onMove, true);
      document.removeEventListener('click', onClick, true);
      document.removeEventListener('keydown', onKey, true);
      overlay.remove();
      pickerCleanup = null;
    };
    pickerCleanup = cleanup;
    document.addEventListener('mousemove', onMove, true);
    document.addEventListener('click', onClick, true);
    document.addEventListener('keydown', onKey, true);
  }

  async function blobToDataUrlLocal(blob) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onloadend = () => resolve(reader.result);
      reader.onerror = reject;
      reader.readAsDataURL(blob);
    });
  }

  const HANDLED_CONTENT_TYPES = new Set([
    'PING',
    'STOP_CAPTURE',
    'SCAN_PAGE',
    'SCROLL_STEP_AND_SCAN',
    'SCROLL_AND_LOAD_IMAGES',
    'START_PICKER',
    'FETCH_IMAGE_IN_TAB',
    'PREPARE_CAPTURE',
    'SCROLL_NEXT',
    'CHECK_VISIBLE_IMAGES',
    'CLEANUP_CAPTURE'
  ]);

  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (!msg || !HANDLED_CONTENT_TYPES.has(msg.type)) {
      return false;
    }
    (async () => {
      if (msg.type === 'PING') {
        sendResponse({ ok: true });
        return;
      }

      if (msg.type === 'STOP_CAPTURE') {
        scrollAbortRequested = true;
        sendResponse({ ok: true });
        return;
      }

      if (msg.type === 'SCAN_PAGE') {
        sendResponse(scanChapterMedia());
        return;
      }

      if (msg.type === 'SCROLL_STEP_AND_SCAN') {
        const phase = msg.phase || 'step';
        if (phase === 'init') {
          scrollAbortRequested = false;
          forceEagerLoadImages();
          const scriptUrls = extractFromScripts().filter((u) => !JUNK_URL_RE.test(u));
          if (scriptUrls.length >= 3) {
            const canvases = Array.from(document.querySelectorAll('canvas')).filter((cv) => {
              const r = cv.getBoundingClientRect();
              return Math.max(cv.width, r.width) >= 280 && Math.max(cv.height, r.height) >= 180;
            });
            sendResponse({
              ok: true,
              fastPath: true,
              scan: buildScanResult(scriptUrls, canvases.length, 'script-json')
            });
            return;
          }
          activeScrollContainer = findScrollContainer();
          sendResponse({
            ok: true,
            fastPath: false,
            ...getScrollMetrics(),
            scan: scanChapterMedia()
          });
          return;
        }
        if (phase === 'step') {
          const m = getScrollMetrics();
          const inc = Math.max(Math.floor(m.vh * 1.5), 1400);
          const nextY = Math.min(m.scrollY + inc, Math.max(0, m.scrollHeight - m.vh));
          scrollToY(nextY);
          forceEagerLoadImages();
          try {
            (activeScrollContainer || window).dispatchEvent(new Event('scroll', { bubbles: true }));
          } catch {}
          sendResponse({
            ok: true,
            ...getScrollMetrics(),
            scan: scanChapterMedia()
          });
          return;
        }
        if (phase === 'finish') {
          forceEagerLoadImages();
          const finalScan = scanChapterMedia();
          scrollToY(0);
          activeScrollContainer = null;
          sendResponse({ ok: true, scan: finalScan });
          return;
        }
        sendResponse({ ok: false, error: `Unknown phase: ${phase}` });
        return;
      }

      if (msg.type === 'SCROLL_AND_LOAD_IMAGES') {
        const waitMs = (ms) => new Promise((r) => setTimeout(r, ms));
        scrollAbortRequested = false;
        forceEagerLoadImages();

        // Fast-path: if embedded scripts (e.g., __NUXT_DATA__, __NEXT_DATA__, ts_reader, imgHttps)
        // already expose a complete chapter image array, collect it immediately.
        const scriptUrls = extractFromScripts().filter((u) => !JUNK_URL_RE.test(u));
        if (scriptUrls.length >= 3) {
          const canvases = Array.from(document.querySelectorAll('canvas')).filter((cv) => {
            const r = cv.getBoundingClientRect();
            return Math.max(cv.width, r.width) >= 280 && Math.max(cv.height, r.height) >= 180;
          });
          sendResponse(buildScanResult(scriptUrls, canvases.length, 'script-json'));
          return;
        }

        const prevContainer = activeScrollContainer;
        activeScrollContainer = findScrollContainer();
        const collectedUrls = new Set();
        const collectCurrent = () => {
          const partial = scanChapterMedia();
          if (Array.isArray(partial?.images)) {
            for (const u of partial.images) {
              if (u && !JUNK_URL_RE.test(u)) collectedUrls.add(u);
            }
          }
        };

        collectCurrent();

        const maxSteps = 250;
        const maxTotalMs = 35000;
        const started = Date.now();
        let lastScrollHeight = getScrollMetrics().scrollHeight;
        let stableBottomCount = 0;

        for (let step = 0; step < maxSteps; step++) {
          if (scrollAbortRequested || Date.now() - started > maxTotalMs) break;
          const m = getScrollMetrics();
          const inc = Math.max(Math.floor(m.vh * 1.5), 1400);
          const nextY = Math.min(m.scrollY + inc, Math.max(0, m.scrollHeight - m.vh));
          scrollToY(nextY);
          forceEagerLoadImages();
          await waitMs(120);
          collectCurrent();

          const after = getScrollMetrics();
          const atBottom = after.scrollY + after.vh >= after.scrollHeight - 50;
          if (atBottom) {
            if (Math.abs(after.scrollHeight - lastScrollHeight) <= 10) {
              stableBottomCount += 1;
            } else {
              stableBottomCount = 0;
            }
            if (stableBottomCount >= 2) break;
          } else {
            stableBottomCount = 0;
          }
          lastScrollHeight = after.scrollHeight;
        }

        await waitMs(400);
        forceEagerLoadImages();
        collectCurrent();
        scrollToY(0);
        activeScrollContainer = prevContainer;

        const finalScan = scanChapterMedia();
        const merged = Array.from(new Set([...collectedUrls, ...(finalScan.images || [])]));
        sendResponse({
          ...finalScan,
          images: merged,
          imgCount: merged.length,
          recommended:
            finalScan.canvasCount >= 2 && merged.length < finalScan.canvasCount
              ? 'screenshot'
              : merged.length >= 2
                ? 'direct'
                : 'screenshot'
        });
        return;
      }

      if (msg.type === 'START_PICKER') {
        startPicker(msg.tabId);
        sendResponse({ ok: true });
        return;
      }

      if (msg.type === 'FETCH_IMAGE_IN_TAB') {
        try {
          const resp = await fetch(msg.url, { credentials: 'include' });
          if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
          const blob = await resp.blob();
          const dataUrl = await blobToDataUrlLocal(blob);
          sendResponse({ ok: true, dataUrl, mime: blob.type });
        } catch (err) {
          sendResponse({ ok: false, error: err.message });
        }
        return;
      }

      if (msg.type === 'PREPARE_CAPTURE') {
        forceEagerLoadImages();
        activeScrollContainer = findScrollContainer();
        const opts = msg.options || {};
        scrollToY(0);

        let crop;
        if (opts.cropMode === 'full') {
          const vw = window.innerWidth || 1280;
          crop = { x: 0, width: vw, vw };
        } else if (opts.cropMode === 'manual' && opts.manualCrop) {
          crop = opts.manualCrop;
        } else {
          crop = autoDetectCrop().crop;
        }

        hideScrollbar();
        if (opts.hideSticky) hideStickyUI();

        const m = getScrollMetrics();
        sendResponse({ ok: true, ...m, crop, title: document.title || 'chapter', url: location.href });
        return;
      }

      if (msg.type === 'SCROLL_NEXT') {
        const before = getScrollMetrics();
        const step = Math.max(100, Math.floor(before.vh * (msg.stepRatio || 1.0)));
        scrollToY(before.scrollY + step);
        const after = getScrollMetrics();
        const deltaCss = after.scrollY - before.scrollY;
        sendResponse({
          ok: true,
          scrollY: after.scrollY,
          deltaCss,
          vh: after.vh,
          vw: after.vw,
          scrollHeight: after.scrollHeight,
          done: deltaCss <= 2
        });
        return;
      }

      if (msg.type === 'CHECK_VISIBLE_IMAGES') {
        sendResponse({ ok: true, ready: areVisibleImagesReady() });
        return;
      }

      if (msg.type === 'CLEANUP_CAPTURE') {
        restoreStickyUI();
        restoreScrollbar();
        sendResponse({ ok: true });
        return;
      }
    })();
    return true;
  });

  // --- Bridge relay ONLY for local ScanFlow Studio (127.0.0.1 / localhost on 8000 or 3000) ---
  const isScanFlowOrigin =
    (location.hostname === '127.0.0.1' || location.hostname === 'localhost') &&
    (location.port === '8000' || location.port === '3000');

  if (isScanFlowOrigin) {
    const EXT_VERSION = (chrome.runtime.getManifest && chrome.runtime.getManifest().version) || '2.1';
    document.documentElement.dataset.webtoonsnapInstalled = EXT_VERSION;
    let extractPollTimer = null;

    const clearExtractPoll = () => {
      if (extractPollTimer) {
        clearInterval(extractPollTimer);
        extractPollTimer = null;
      }
    };
    window.addEventListener('beforeunload', clearExtractPoll);

    chrome.runtime.onMessage.addListener((msg) => {
      if (!msg) return;
      if (msg.type === 'EXT_FETCH_CHAPTERS_STATUS') {
        window.postMessage({
          type: 'SCANFLOW_EXT_CHAPTERS_STATUS',
          requestId: msg.requestId || '',
          phase: msg.phase || '',
          message: msg.message || '',
          captchaDetected: Boolean(msg.captchaDetected),
          pagesScanned: msg.pagesScanned || 0
        }, '*');
      } else if (msg.type === 'EXT_FETCH_CHAPTERS_DONE') {
        window.postMessage({
          type: 'SCANFLOW_EXT_CHAPTERS_RESULT',
          requestId: msg.requestId || '',
          ok: Boolean(msg.ok),
          title: msg.title || '',
          chapters: msg.chapters || [],
          cached: Boolean(msg.cached),
          captchaDetected: Boolean(msg.captchaDetected),
          pagesScanned: msg.pagesScanned || 1,
          error: msg.error || ''
        }, '*');
      }
    });

    window.addEventListener('message', async (event) => {
      if (event.source !== window || !event.data || typeof event.data !== 'object') return;
      const { type, payload } = event.data;

      if (type === 'SCANFLOW_PING') {
        window.postMessage({ type: 'SCANFLOW_PONG', version: EXT_VERSION }, '*');
        return;
      }

      if (type === 'SCANFLOW_EXT_CANCEL_FETCH_CHAPTERS') {
        try {
          await chrome.runtime.sendMessage({
            type: 'EXT_CANCEL_FETCH_CHAPTERS',
            requestId: payload?.requestId || event.data.requestId || ''
          });
        } catch {}
        return;
      }

      if (type === 'SCANFLOW_EXT_FETCH_CHAPTERS' && payload?.url) {
        const requestId = payload.requestId || '';
        try {
          const res = await chrome.runtime.sendMessage({
            type: 'EXT_FETCH_CHAPTERS',
            url: payload.url,
            requestId,
            refresh: Boolean(payload.refresh),
            cacheEndpoint: payload.cacheEndpoint || `${location.origin}/api/manga/chapters/cache`
          });
          if (!res || !res.ok) {
            window.postMessage({
              type: 'SCANFLOW_EXT_CHAPTERS_RESULT',
              requestId,
              ok: false,
              chapters: [],
              cached: false,
              captchaDetected: false,
              pagesScanned: 0,
              error: res?.error || 'Failed to start chapter fetch.'
            }, '*');
          }
        } catch (err) {
          window.postMessage({
            type: 'SCANFLOW_EXT_CHAPTERS_RESULT',
            requestId,
            ok: false,
            chapters: [],
            cached: false,
            captchaDetected: false,
            pagesScanned: 0,
            error: err?.message || String(err)
          }, '*');
        }
        return;
      }

      const extractUrl = payload?.url || event.data.url;
      if (type === 'SCANFLOW_EXT_EXTRACT' && extractUrl) {
        const requestId = payload?.requestId || event.data.requestId || '';
        const title = payload?.title || '';
        const series = payload?.series || '';
        const chapter = payload?.chapter || '';
        const urlsOnly = Boolean(payload?.urlsOnly);
        try {
          const autoSendLocal = urlsOnly
            ? false
            : payload?.autoSendLocal !== undefined
              ? Boolean(payload.autoSendLocal)
              : event.data.autoSendLocal !== false;
          const res = await chrome.runtime.sendMessage({
            type: 'EXT_EXTRACT_URL',
            url: extractUrl,
            requestId,
            title,
            series,
            chapter,
            coverUrl: payload?.coverUrl || payload?.cover_url || '',
            lang: payload?.lang || 'korean',
            strategy: payload?.strategy || 'auto',
            outputMode: payload?.outputMode || 'original',
            urlsOnly,
            autoSendLocal,
            localEndpoint: `${location.origin}/api/capture`
          });
          if (!res || !res.ok) {
            window.postMessage({ type: 'SCANFLOW_EXT_STATUS', requestId, status: { running: false, requestId, error: res?.error || 'Failed to start extension capture.' } }, '*');
            return;
          }
          window.postMessage({
            type: 'SCANFLOW_EXT_STATUS',
            requestId,
            status: {
              running: true,
              requestId,
              urlsOnly,
              progress: 5,
              statusText: urlsOnly ? 'Extraction des URLs via WebtoonSnap…' : 'Opening chapter tab...'
            }
          }, '*');
          clearExtractPoll();
          const pollStarted = Date.now();
          extractPollTimer = setInterval(async () => {
            if (Date.now() - pollStarted > 5 * 60 * 1000) {
              clearExtractPoll();
              return;
            }
            try {
              const st = await chrome.runtime.sendMessage({ type: 'GET_STATUS' });
              window.postMessage({ type: 'SCANFLOW_EXT_STATUS', requestId: st?.requestId || requestId, status: st }, '*');
              if (!st || !st.running) clearExtractPoll();
            } catch {
              clearExtractPoll();
            }
          }, 700);
        } catch (err) {
          window.postMessage({ type: 'SCANFLOW_EXT_STATUS', requestId, status: { running: false, requestId, error: err?.message || String(err) } }, '*');
        }
      }
    });

    // Announce presence immediately (solves DOMContentLoaded vs document_idle race!)
    window.postMessage({ type: 'SCANFLOW_PONG', version: EXT_VERSION }, '*');
  }
}