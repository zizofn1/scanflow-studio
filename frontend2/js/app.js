import { I18N } from "./i18n.js";
import {
  BRIDGE_BASE, AD_ICON_PATTERN, state, $, escapeHtml, showToast, showConfirm, copyToClipboard,
  triggerBlobDownload, addLog, setLoading, getVisibleImages, loadHistory, saveToHistory
} from "./state.js";
import {
  checkServerHealth, fetchCapturesList, fetchCaptureDetail, deleteCapture,
  runChapterOCR, runChapterTranslate, runChapterTypeset, runSinglePageTypeset,
  saveChapterBubbles, importChapterToWorkspace, startPipelineJob, startBatchOcrJob, cancelPipelineJob,
  searchMangaCatalog, fetchMangaChaptersList,
  listGlossaries, getGlossary, saveGlossary,
  fetchDatasetStats, collectDatasetSamples, collectAllChaptersDataset, deleteDatasetChapter,
  updateDatasetSample, deleteDatasetSample, getDatasetExportUrl,
  fetchSeriesChapterList, extractViaLocalBridge, fetchResilient, getDisplayUrl, isCloudflareChallenge
} from "./api.js";
import {
  CONSOLE_GRABBER_SNIPPET, parseImagesFromSource, resolveTargetUrl,
  parseChapterSpec, detectMangaAndChapter,
  extractMangaDexChapterById, extractMangaDexFromTitleUrl, generateDemoWebtoon
} from "./extractor.js";
import {
  updateStatusBadges, renderCapturesInbox, renderWorkspace, renderReaderView,
  startAutoScroll, stopAutoScroll, openLightbox, updateLightboxUI, renderHistoryModal,
  renderDatasetPanel
} from "./views.js";
import { downloadSingleImage, downloadSelectedAsZip, runStitchAndSlice, updateExportTextarea } from "./export.js";

function loadExtractedImages(items, title, sourceUrl = "", isBlobList = false, meta = {}) {
  state.images.forEach((img) => {
    if (img.isBlob && img.url.startsWith("blob:")) {
      try { URL.revokeObjectURL(img.url); } catch {}
    }
  });
  state.chapterTitle = title || "Chapitre";
  state.sourceUrl = sourceUrl;
  state.activeCaptureFolder = meta.folder || null;
  state.captureLang = meta.lang || "korean";
  state.ocrPages = meta.ocrPages || null;
  state.translatedPages = meta.translatedPages || null;
  state.showDebugBoxes = false;
  state.readerIndex = 0;

  if (meta.lang && $("ocrLangSelect")) {
    $("ocrLangSelect").value = meta.lang === "ch" || meta.lang === "cn" ? "ch" : "korean";
  }

  state.images = items.map((item, idx) => {
    const url = typeof item === "string" ? item : item.url;
    const isBlob = isBlobList || url.startsWith("blob:");
    const isLocalCapture = Boolean(item.isLocalCapture) || url.startsWith("/captures/");
    const filteredByHeuristic = !isBlob && !isLocalCapture && AD_ICON_PATTERN.test(url);
    return {
      id: `img_${Date.now()}_${idx}`,
      url,
      debugUrl: item.debugUrl || null,
      translatedUrl: item.translatedUrl || null,
      referer: sourceUrl,
      displayUrl: getDisplayUrl(url, isBlob, sourceUrl, isLocalCapture),
      selected: !filteredByHeuristic,
      filteredByHeuristic,
      width: typeof item === "object" && item.width ? item.width : 0,
      height: typeof item === "object" && item.height ? item.height : 0,
      isBlob,
      isLocalCapture
    };
  });

  renderWorkspace();
}

function applyLanguage(lang) {
  state.lang = I18N[lang] ? lang : "fr";
  document.documentElement.lang = state.lang;
  document.documentElement.dir = state.lang === "ar" ? "rtl" : "ltr";
  const dict = I18N[state.lang];
  document.querySelectorAll("[data-i18n]").forEach((el) => {
    const key = el.getAttribute("data-i18n");
    if (dict[key]) el.textContent = dict[key];
  });
}

function switchTab(target) {
  document.querySelectorAll(".tab-btn").forEach((b) => {
    const active = b.getAttribute("data-tab") === target;
    b.className = `tab-btn inline-flex items-center gap-2 px-3.5 py-2 rounded-xl text-xs sm:text-sm font-semibold transition cursor-pointer shrink-0 ${
      active
        ? "bg-indigo-600 text-white shadow-md shadow-indigo-500/25"
        : "text-slate-600 dark:text-slate-300 hover:bg-slate-200/70 dark:hover:bg-slate-800"
    }`;
  });
  document.querySelectorAll(".tab-panel").forEach((p) => {
    p.classList.toggle("hidden", p.id !== `panel-${target}`);
  });
  if (target === "captures") refreshCaptures();
  if (target === "dataset") refreshDataset();
}

async function refreshDataset(toast = false) {
  if (!state.bridgeOnline) {
    renderDatasetPanel(null);
    return;
  }
  try {
    const summary = await fetchDatasetStats();
    renderDatasetPanel(summary);
    if (toast) showToast(`Dataset : ${summary.rec_samples} crops OCR`, "info");
  } catch (err) {
    addLog(`Dataset stats err: ${err.message}`, "warn");
  }
}

function switchView(mode) {
  state.viewMode = mode;
  document.querySelectorAll(".view-btn").forEach((b) => {
    const active = b.getAttribute("data-view") === mode;
    b.className = `view-btn inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-xs font-semibold transition cursor-pointer ${
      active ? "bg-white dark:bg-slate-700 text-indigo-600 dark:text-white shadow-sm" : "text-slate-600 dark:text-slate-300"
    }`;
  });
  renderWorkspace();
}

async function refreshHealthAndCaptures() {
  const health = await checkServerHealth();
  updateStatusBadges();
  if (health) {
    await refreshCaptures(false);
    await refreshDataset(false);
  } else {
    renderCapturesInbox();
  }
}

async function refreshCaptures(toastOnSuccess = false) {
  if (!state.bridgeOnline) {
    renderCapturesInbox();
    return;
  }
  try {
    await fetchCapturesList();
    renderCapturesInbox();
    if (toastOnSuccess) showToast(`${state.capturesList.length} captures trouvées.`, "info");
  } catch (err) {
    addLog(`Erreur captures: ${err.message}`, "warn");
  }
}

async function openCaptureFolder(folder, { silent = false, targetView = null } = {}) {
  if (!silent) setLoading(true, "Chargement du chapitre...", folder);
  try {
    const detail = await fetchCaptureDetail(folder);
    const bust = Date.now();
    const items = (detail.images || []).map((im) => ({
      url: im.url,
      debugUrl: im.debug_url ? `${im.debug_url}?t=${bust}` : null,
      translatedUrl: im.translated_url ? `${im.translated_url}?t=${bust}` : null,
      isLocalCapture: true
    }));
    const hasTr = items.some((i) => Boolean(i.translatedUrl));
    loadExtractedImages(items, detail.title || folder, detail.url || "", false, {
      folder: detail.folder,
      lang: detail.lang,
      ocrPages: detail.ocr_pages,
      translatedPages: detail.translated_pages
    });
    state.showTranslated = hasTr;
    renderWorkspace();
    renderCapturesInbox();
    switchView(targetView || (hasTr ? "webtoon" : detail.ocr_pages ? "bubbles" : "grid"));
    if (!silent) showToast(`${items.length} images chargées depuis "${detail.title}".`, "success");
  } catch (err) {
    if (!silent) showToast("Impossible d'ouvrir la capture : " + err.message, "error");
  } finally {
    if (!silent) setLoading(false);
  }
}

async function _runJobWithSSE(payload, { startText, buttonEl = null, onCompletedPages = null, onDone = null } = {}) {
  if (buttonEl) buttonEl.disabled = true;
  setLoading(true, startText || "Démarrage...", "", 0, null);
  $("btnCancelJob").classList.remove("hidden");
  let seenPages = 0;

  try {
    const { job_id } = await startPipelineJob(payload);
    state.activeJobId = job_id;
    const es = new EventSource(`${BRIDGE_BASE}/api/jobs/${encodeURIComponent(job_id)}/stream`);

    es.onmessage = async (ev) => {
      const job = JSON.parse(ev.data);
      const pct = typeof job.pct === "number"
        ? job.pct
        : Math.round(((job.current || 0) / Math.max(1, job.total || 1)) * 100);
      setLoading(true, job.message || job.stage, "", pct, job.eta_sec ?? null);

      if (onCompletedPages && Array.isArray(job.completed_pages) && job.completed_pages.length > seenPages) {
        const newlyDone = job.completed_pages.slice(seenPages);
        seenPages = job.completed_pages.length;
        try {
          await onCompletedPages(newlyDone, job.completed_pages);
        } catch {}
      }

      if (job.status === "done" || job.status === "error" || job.status === "cancelled") {
        es.close();
        state.activeJobId = null;
        $("btnCancelJob").classList.add("hidden");
        if (buttonEl) buttonEl.disabled = false;
        setLoading(false);

        if (job.status === "done") {
          if (onDone) await onDone(job);
        } else if (job.status === "cancelled") {
          showToast("Traitement annulé.", "warning");
          if (seenPages > 0) {
            await refreshCaptures(false);
            await openCaptureFolder(state.activeCaptureFolder);
          }
        } else {
          addLog(`ERREUR : ${job.error || "Erreur pipeline"}`, "error");
          showToast(job.error || "Erreur pipeline", "error");
        }
      }
    };

    es.onerror = () => {
      es.close();
      state.activeJobId = null;
      $("btnCancelJob").classList.add("hidden");
      if (buttonEl) buttonEl.disabled = false;
      setLoading(false);
    };
  } catch (err) {
    $("btnCancelJob").classList.add("hidden");
    if (buttonEl) buttonEl.disabled = false;
    setLoading(false);
    addLog(`ERREUR : ${err.message}`, "error");
    showToast(err.message, "error");
  }
}

async function handleRunOCR() {
  if (!state.activeCaptureFolder) {
    showToast("Cliquez d'abord sur 'Save to Workspace' ou ouvrez une capture.", "warning");
    return;
  }
  const lang = $("ocrLangSelect").value || "korean";
  const autoStitch = $("chkAutoStitch") ? $("chkAutoStitch").checked : true;
  addLog(`Lancement OCR (${lang}, auto_stitch=${autoStitch}) sur ${state.activeCaptureFolder}`, "info");
  await _runJobWithSSE(
    {
      folder: state.activeCaptureFolder,
      lang,
      auto_stitch: autoStitch,
      run_ocr: true,
      run_translate: false,
      run_typeset: false,
      stream_pages: false
    },
    {
      startText: `${autoStitch ? "Smart Stitch + " : ""}OCR OpenVINO (${lang})...`,
      buttonEl: $("btnRunOcr"),
      onDone: async () => {
        addLog(`OCR terminé sur ${state.activeCaptureFolder}`, "success");
        showToast("OCR terminé !", "success");
        await refreshCaptures(false);
        state.showDebugBoxes = true;
        await openCaptureFolder(state.activeCaptureFolder, { silent: true, targetView: "bubbles" });
      }
    }
  );
}

async function handleRunTranslate() {
  if (!state.activeCaptureFolder) {
    showToast("Ouvrez d'abord une capture.", "warning");
    return;
  }
  if (!state.ocrPages) {
    showToast("Lancez d'abord l'OCR sur ce chapitre.", "warning");
    return;
  }
  const lang = $("ocrLangSelect").value || "korean";
  addLog(`Lancement traduction (${lang}) sur ${state.activeCaptureFolder}`, "info");
  await _runJobWithSSE(
    {
      folder: state.activeCaptureFolder,
      lang,
      series: state.activeSeries !== "default" ? state.activeSeries : null,
      auto_stitch: false,
      run_ocr: false,
      run_translate: true,
      run_typeset: false,
      stream_pages: false,
      workers: 4
    },
    {
      startText: "Traduction arabe via llama-server...",
      buttonEl: $("btnTranslateChapter"),
      onDone: async () => {
        addLog(`Traduction terminée sur ${state.activeCaptureFolder}`, "success");
        showToast("Traduction arabe terminée !", "success");
        await refreshCaptures(false);
        await openCaptureFolder(state.activeCaptureFolder, { silent: true, targetView: "bubbles" });
      }
    }
  );
}

async function handleRunTypeset() {
  if (!state.activeCaptureFolder) return showToast("Ouvrez d'abord une capture.", "warning");
  await _runJobWithSSE(
    {
      folder: state.activeCaptureFolder,
      auto_stitch: false,
      run_ocr: false,
      run_translate: false,
      run_typeset: true,
      stream_pages: false
    },
    {
      startText: "Typesetting arabe (OpenCV + Pillow)...",
      buttonEl: $("btnTypesetChapter"),
      onDone: async () => {
        addLog(`Typeset terminé sur ${state.activeCaptureFolder}`, "success");
        showToast("Typeset arabe terminé !", "success");
        await refreshCaptures(false);
        state.showTranslated = true;
        await openCaptureFolder(state.activeCaptureFolder, { silent: true, targetView: "webtoon" });
      }
    }
  );
}

async function handleRunPipelineSSE() {
  if (!state.activeCaptureFolder) return showToast("Ouvrez d'abord une capture.", "warning");
  const lang = $("ocrLangSelect").value || "korean";
  const autoStitch = $("chkAutoStitch") ? $("chkAutoStitch").checked : true;
  let switchedToLiveView = false;

  addLog(`Auto All (streaming page-par-page, ${lang}) sur ${state.activeCaptureFolder}`, "info");
  await _runJobWithSSE(
    {
      folder: state.activeCaptureFolder,
      lang,
      series: state.activeSeries !== "default" ? state.activeSeries : null,
      auto_stitch: autoStitch,
      run_ocr: true,
      run_translate: true,
      run_typeset: true,
      stream_pages: true,
      workers: 4
    },
    {
      startText: "Auto All — Stitch → OCR → Traduction → Typeset en direct...",
      buttonEl: $("btnRunPipeline"),
      onCompletedPages: async (newlyDone) => {
        // On first finished page, refresh capture structure (in case Smart Stitch changed page count) and show AR live
        if (!switchedToLiveView) {
          switchedToLiveView = true;
          await openCaptureFolder(state.activeCaptureFolder, { silent: true, targetView: "webtoon" });
          showToast("Page 1 traduite et prête ! Les suivantes arrivent en direct...", "success");
          return;
        }
        // Live-update newly completed pages across Webtoon, Grid, Reader & Bubbles views without reload
        const webtoonImgs = document.querySelectorAll("#webtoonContainer img");
        const gridImgs = document.querySelectorAll("#gridContainer img");
        for (const p of newlyDone) {
          const bustUrl = `${p.url}?t=${Date.now()}`;
          if (state.images[p.page_idx]) {
            state.images[p.page_idx].translatedUrl = bustUrl;
          }
          const fullSrc = `${BRIDGE_BASE}${bustUrl}`;
          if (webtoonImgs[p.page_idx]) webtoonImgs[p.page_idx].src = fullSrc;
          if (gridImgs[p.page_idx]) gridImgs[p.page_idx].src = fullSrc;
          const bubblePreview = $(`bubblePageImg_${p.page_idx}`);
          if (bubblePreview) bubblePreview.src = fullSrc;
        }
      },
      onDone: async () => {
        addLog(`Pipeline Auto All terminé sur ${state.activeCaptureFolder}`, "success");
        showToast("Chapitre complet traduit & typesetté !", "success");
        await refreshCaptures(false);
        await openCaptureFolder(state.activeCaptureFolder, { silent: true, targetView: "webtoon" });
      }
    }
  );
}

async function handleSaveToWorkspace() {
  const targets = getVisibleImages().filter((i) => i.selected);
  if (!targets.length) return showToast("Aucune image sélectionnée.", "warning");
  if (!state.bridgeOnline) return showToast("Bridge Python hors ligne.", "error");
  setLoading(true, `Import de ${targets.length} images dans le workspace...`, "data/captures/");
  try {
    const payloadImages = [];
    for (const img of targets) {
      if (img.isBlob) {
        const blob = await fetch(img.url).then((r) => r.blob());
        const dataUrl = await new Promise((resolve) => {
          const reader = new FileReader();
          reader.onloadend = () => resolve(reader.result);
          reader.readAsDataURL(blob);
        });
        payloadImages.push({ url: "", data_url: dataUrl });
      } else {
        payloadImages.push({ url: img.url });
      }
    }
    const res = await importChapterToWorkspace({
      title: state.chapterTitle || "Chapitre",
      url: state.sourceUrl || "",
      lang: state.captureLang || "korean",
      images: payloadImages
    });
    showToast(`Sauvegardé (${res.saved_count} images) → prêt pour OCR/Traduction !`, "success");
    await refreshCaptures(false);
    await openCaptureFolder(res.folder);
  } catch (err) {
    showToast("Erreur import : " + err.message, "error");
  } finally {
    setLoading(false);
  }
}

async function openGlossaryModal() {
  $("modalGlossary").classList.remove("hidden");
  try {
    const info = await listGlossaries();
    const sel = $("selectGlossarySeries");
    const names = ["default", ...(info.series || [])];
    sel.innerHTML = names.map((s) => `<option value="${s}">${s}</option>`).join("");
    sel.value = names.includes(state.activeSeries) ? state.activeSeries : "default";
    await loadSelectedGlossary();
  } catch (err) {
    showToast("Erreur glossaires : " + err.message, "error");
  }
}

async function loadSelectedGlossary() {
  const series = $("selectGlossarySeries").value || "default";
  state.activeSeries = series;
  const data = await getGlossary(series);
  $("glossaryTextarea").value = JSON.stringify(data.entries || {}, null, 2);
}

let extensionInstalled = false;
let extAckReceived = false;

function markExtensionOnline() {
  extensionInstalled = true;
  const pill = $("extStatusPill");
  const dot = $("extStatusDot");
  if (pill && dot) {
    dot.className = "w-2 h-2 rounded-full bg-emerald-400 animate-pulse";
    pill.className = "status-pill bg-emerald-500/10 text-emerald-500 border-emerald-500/25";
  }
}

function setupExtensionBridge() {
  if (document.documentElement.dataset.webtoonsnapInstalled) {
    markExtensionOnline();
  }
  window.addEventListener("message", async (event) => {
    if (event.source !== window || !event.data || typeof event.data !== "object") return;
    if (event.data.type === "SCANFLOW_PONG") {
      markExtensionOnline();
      return;
    }
    if (event.data.type === "SCANFLOW_EXT_STATUS") {
      extAckReceived = true;
      markExtensionOnline();
      const st = event.data.status;
      if (!st) return;
      if (st.running) {
        setLoading(true, st.statusText || "Capture via Extension...", `${st.progress || 0}%`);
      } else {
        setLoading(false);
        if (st.error) {
          showToast("Extension : " + st.error, "error");
          addLog(`Extension ERREUR: ${st.error}`, "error");
        } else {
          $("cloudflareExtBanner").classList.add("hidden");
          addLog(`Extension terminée : ${st.totalSaved} fichiers sauvegardés`, "success");
          showToast(`Capture Extension terminée (${st.totalSaved} fichiers) !`, "success");
          await refreshCaptures(false);
          if (st.lastFolder) {
            await openCaptureFolder(st.lastFolder);
          } else if (state.capturesList.length) {
            await openCaptureFolder(state.capturesList[0].folder);
          }
        }
      }
    }
  });
  // Retry ping to cover DOMContentLoaded vs document_idle timing
  [0, 400, 1200, 2500].forEach((ms) => {
    setTimeout(() => {
      if (!extensionInstalled) window.postMessage({ type: "SCANFLOW_PING" }, "*");
    }, ms);
  });
}

function showCloudflareFallback(reason = "") {
  const banner = $("cloudflareExtBanner");
  if (!banner) return;
  if (reason) $("cfBannerTitle").textContent = reason;
  banner.classList.remove("hidden");
}

function triggerExtensionCapture() {
  const targetUrl = resolveTargetUrl();
  if (!targetUrl) {
    showToast("Veuillez saisir un lien.", "warning");
    return;
  }
  extAckReceived = false;
  setLoading(true, "Ouverture du chapitre dans l'extension WebtoonSnap...", targetUrl.slice(0, 48));
  addLog(`Délégation Cloudflare → Extension WebtoonSnap : ${targetUrl}`, "info");
  window.postMessage({
    type: "SCANFLOW_EXT_EXTRACT",
    payload: { url: targetUrl, lang: state.captureLang || "korean", strategy: "auto", outputMode: "original" }
  }, "*");

  setTimeout(() => {
    if (!extAckReceived) {
      setLoading(false);
      showToast("Extension WebtoonSnap n'a pas répondu. Faites Reload (🔄) dans chrome://extensions puis F5 ici.", "warning");
    }
  }, 2000);
}

let seriesChaptersCache = [];

function renderSeriesChapters() {
  const list = $("seriesChapterList");
  const q = ($("seriesChSearch").value || "").trim().toLowerCase();
  const filtered = seriesChaptersCache.filter((c) => !q || c.title.toLowerCase().includes(q) || (c.chapter || "").includes(q));
  $("seriesPickerCount").textContent = `${filtered.length}/${seriesChaptersCache.length}`;
  list.innerHTML = filtered.map((c, idx) => `
    <label class="flex items-center gap-2 p-2 rounded-xl bg-slate-950 border border-slate-800 hover:border-indigo-500/50 cursor-pointer">
      <input type="checkbox" class="series-ch-cb w-3.5 h-3.5 accent-indigo-500 shrink-0" value="${idx}" data-url="${c.url.replace(/"/g, "&quot;")}" data-ch="${(c.chapter || "").replace(/"/g, "&quot;")}" data-title="${c.title.replace(/"/g, "&quot;")}" />
      <span class="truncate" title="${c.title.replace(/"/g, "&quot;")}">${c.chapter ? `<strong class="text-indigo-400">Ch.${c.chapter}</strong> — ` : ""}${c.title}</span>
    </label>
  `).join("");
}

async function handleListSeriesChapters() {
  const url = $("inputSiteUrl").value.trim();
  if (!url) return showToast("Collez d'abord le lien de la page du Manga / Webtoon.", "warning");
  const fullUrl = /^https?:\/\//i.test(url) ? url : `https://${url}`;
  setLoading(true, "Récupération de la liste des chapitres...", fullUrl.slice(0, 48));
  try {
    const res = await fetchSeriesChapterList(fullUrl);
    if (res.cloudflare) {
      showCloudflareFallback("Page du manga protégée par Cloudflare.");
      return showToast("Cloudflare détecté sur la page du manga.", "warning");
    }
    seriesChaptersCache = res.chapters || [];
    if (!seriesChaptersCache.length) {
      return showToast("Aucun lien de chapitre trouvé sur cette page.", "warning");
    }
    $("seriesPickerTitle").textContent = res.title || "Chapitres trouvés";
    $("seriesChapterPicker").classList.remove("hidden");
    renderSeriesChapters();
    showToast(`${seriesChaptersCache.length} chapitres trouvés ! Cochez ceux que vous voulez.`, "success");
  } catch (err) {
    showToast("Erreur liste chapitres : " + err.message, "error");
  } finally {
    setLoading(false);
  }
}

async function extractSelectedSeriesChapters(useExtension = false) {
  const checked = Array.from(document.querySelectorAll(".series-ch-cb:checked")).map((cb) => ({
    url: cb.getAttribute("data-url"),
    chapter: cb.getAttribute("data-ch"),
    title: cb.getAttribute("data-title"),
  }));
  if (!checked.length) return showToast("Cochez au moins un chapitre.", "warning");

  if (useExtension) {
    if (!extensionInstalled) return showToast("Extension WebtoonSnap non détectée.", "warning");
    // Run first selected via extension (or queue sequentially)
    for (let i = 0; i < checked.length; i++) {
      const item = checked[i];
      setLoading(true, `Extension ${i + 1}/${checked.length}: ${item.title.slice(0, 35)}`, item.url.slice(0, 42));
      await new Promise((resolve) => {
        const handler = (ev) => {
          if (ev.source === window && ev.data?.type === "SCANFLOW_EXT_STATUS" && ev.data.status && !ev.data.status.running) {
            window.removeEventListener("message", handler);
            resolve();
          }
        };
        window.addEventListener("message", handler);
        window.postMessage({
          type: "SCANFLOW_EXT_EXTRACT",
          payload: { url: item.url, lang: state.captureLang || "korean", strategy: "auto", outputMode: "original" }
        }, "*");
      });
    }
    setLoading(false);
    await refreshCaptures(false);
    showToast(`${checked.length} chapitre(s) capturé(s) via Extension !`, "success");
    return;
  }

  // Direct / Bridge extraction for selected URLs
  const detected = detectMangaAndChapter($("inputSiteUrl").value.trim());
  const seriesLabel = detected.series || $("seriesPickerTitle").textContent || "Manga";
  let okCount = 0;
  let lastFolder = null;
  for (let i = 0; i < checked.length; i++) {
    const item = checked[i];
    setLoading(true, `Extraction ${i + 1}/${checked.length} (${item.title.slice(0, 32)})...`, item.url.slice(0, 44));
    try {
      const data = await extractViaLocalBridge(item.url);
      if (data.cloudflare || isCloudflareChallenge(data.html)) {
        addLog(`${item.title} bloqué par Cloudflare`, "warn");
        continue;
      }
      let urls = [];
      if (Array.isArray(data.dom_images) && data.dom_images.length >= 2) urls = data.dom_images.map((im) => im.url);
      else if (Array.isArray(data.intercepted_images) && data.intercepted_images.length >= 2) urls = data.intercepted_images;
      else urls = parseImagesFromSource(data.html || "", data.url || item.url).urls;

      if (urls.length) {
        const imp = await importChapterToWorkspace({
          title: item.title || data.title,
          url: item.url,
          lang: state.captureLang || "korean",
          series: seriesLabel,
          chapter: item.chapter,
          images: urls.map((u) => ({ url: typeof u === "string" ? u : u.url }))
        });
        okCount++;
        lastFolder = imp.folder;
      }
    } catch (err) {
      addLog(`Échec ${item.title}: ${err.message}`, "warn");
    }
  }
  setLoading(false);
  await refreshCaptures(false);
  if (lastFolder) await openCaptureFolder(lastFolder);
  showToast(`${okCount}/${checked.length} chapitre(s) extraits !`, okCount ? "success" : "warning");
}

async function extractBatchChapters(chList) {
  const engine = $("selectEngine").value;
  const rawInputUrl = $("inputSiteUrl").value.trim();
  const detected = detectMangaAndChapter(rawInputUrl);
  const seriesLabel = detected.series || "Manga";

  if (!state.bridgeOnline) {
    showToast("Bridge Python requis pour extraire et sauvegarder plusieurs chapitres.", "warning");
    return;
  }

  $("cloudflareExtBanner").classList.add("hidden");
  let okCount = 0;
  let lastFolder = null;

  for (let i = 0; i < chList.length; i++) {
    const ch = chList[i];
    const targetUrl = resolveTargetUrl(ch);
    setLoading(true, `Extraction batch ${i + 1}/${chList.length} (${seriesLabel} Ch.${ch})...`, targetUrl.slice(0, 44));
    addLog(`[Batch ${i + 1}/${chList.length}] Ch.${ch} → ${targetUrl}`, "info");
    try {
      let urls = [];
      let title = `${seriesLabel} Ch.${ch}`;
      const mdTitleMatch = rawInputUrl.match(/mangadex\.org\/title\/([a-f0-9-]{36})/i);
      if (mdTitleMatch) {
        const md = await extractMangaDexFromTitleUrl(mdTitleMatch[1], ch, engine === "local" ? "auto" : engine);
        urls = md.urls;
        title = md.title;
      } else if (engine === "local" || (engine === "auto" && state.bridgeOnline)) {
        const data = await extractViaLocalBridge(targetUrl);
        if (data.cloudflare || isCloudflareChallenge(data.html)) {
          addLog(`Ch.${ch} bloqué par Cloudflare`, "warn");
          continue;
        }
        if (Array.isArray(data.dom_images) && data.dom_images.length >= 2) {
          urls = data.dom_images.map((im) => im.url);
        } else if (Array.isArray(data.intercepted_images) && data.intercepted_images.length >= 2) {
          urls = data.intercepted_images;
        } else {
          urls = parseImagesFromSource(data.html || "", data.url || targetUrl).urls;
        }
        if (data.title) title = data.title;
      } else {
        const html = await fetchResilient(targetUrl, { engine });
        const parsed = parseImagesFromSource(html, targetUrl);
        urls = parsed.urls;
        if (parsed.title) title = parsed.title;
      }

      if (urls.length) {
        const imp = await importChapterToWorkspace({
          title,
          url: targetUrl,
          lang: state.captureLang || "korean",
          series: seriesLabel,
          chapter: ch,
          images: urls.map((u) => ({ url: typeof u === "string" ? u : u.url }))
        });
        okCount++;
        lastFolder = imp.folder;
        addLog(`Ch.${ch} sauvegardé (${imp.saved_count} imgs)`, "success");
      }
    } catch (err) {
      addLog(`Ch.${ch} échec : ${err.message}`, "warn");
    }
  }

  setLoading(false);
  await refreshCaptures(false);
  if (lastFolder) {
    await openCaptureFolder(lastFolder);
  }
  showToast(`Batch terminé : ${okCount}/${chList.length} chapitres sauvegardés !`, okCount ? "success" : "warning");
}

async function extractFromUrl() {
  const rawInputUrl = $("inputSiteUrl").value.trim();
  const chInput = $("inputChapter").value.trim();
  const detected = detectMangaAndChapter(rawInputUrl);
  const chList = parseChapterSpec(chInput, detected.chapter ? parseInt(detected.chapter, 10) : 1);
  if (chList.length > 1) {
    return await extractBatchChapters(chList);
  }
  const targetUrl = resolveTargetUrl(chList.length === 1 ? chList[0] : null);
  if (!targetUrl) {
    showToast("Veuillez saisir un lien.", "warning");
    return;
  }
  $("mdChapterPickerBar").classList.add("hidden");
  $("cloudflareExtBanner").classList.add("hidden");
  const engine = $("selectEngine").value;
  setLoading(true, "Analyse du lien...", "");
  addLog(`=== Extraction : ${targetUrl} (${engine}) ===`, "info");

  try {
    const mdChapMatch = rawInputUrl.match(/mangadex\.org\/chapter\/([a-f0-9-]{36})/i);
    if (mdChapMatch) {
      const md = await extractMangaDexChapterById(mdChapMatch[1], engine === "local" ? "auto" : engine);
      loadExtractedImages(md.urls, md.title, targetUrl);
      saveToHistory(md.title, targetUrl, md.urls.length);
      showToast(`${md.urls.length} pages MangaDex extraites !`, "success");
      return;
    }
    const mdTitleMatch = rawInputUrl.match(/mangadex\.org\/title\/([a-f0-9-]{36})/i);
    if (mdTitleMatch) {
      const md = await extractMangaDexFromTitleUrl(mdTitleMatch[1], chInput, engine === "local" ? "auto" : engine);
      loadExtractedImages(md.urls, md.title, rawInputUrl);
      saveToHistory(md.title, rawInputUrl, md.urls.length);
      showToast(`${md.urls.length} pages MangaDex extraites !`, "success");
      return;
    }
    if (engine === "local" || (engine === "auto" && state.bridgeOnline)) {
      try {
        const data = await extractViaLocalBridge(targetUrl);
        if (data.cloudflare || isCloudflareChallenge(data.html)) {
          addLog("Bridge bloqué par Cloudflare → bouton Extension affiché", "warn");
          showCloudflareFallback("Cloudflare détecté sur ce site — utilisez l'extension !");
          showToast("Cloudflare détecté ! Cliquez sur 'Ouvrir & Capturer via Extension'.", "warning");
          return;
        }
        let urls = [];
        if (Array.isArray(data.dom_images) && data.dom_images.length >= 2) {
          urls = data.dom_images.map((i) => ({ url: i.url, width: i.w, height: i.h }));
        } else if (Array.isArray(data.intercepted_images) && data.intercepted_images.length >= 2) {
          urls = data.intercepted_images;
        } else {
          urls = parseImagesFromSource(data.html || "", data.url || targetUrl).urls;
        }
        if (urls.length) {
          loadExtractedImages(urls, data.title || "Chapitre (Bridge)", data.url || targetUrl);
          saveToHistory(data.title || "Chapitre", targetUrl, urls.length);
          if (urls.length <= 3) {
            showCloudflareFallback(`Seulement ${urls.length} image(s) trouvée(s) — réessayez via l'extension !`);
          }
          showToast(`${urls.length} images extraites via Bridge Python !`, "success");
          return;
        }
      } catch (bridgeErr) {
        if (engine === "local" || /Cloudflare/i.test(bridgeErr.message)) throw bridgeErr;
        addLog(`Bridge indisponible, bascule proxy... (${bridgeErr.message})`, "warn");
      }
    }

    const html = await fetchResilient(targetUrl, { engine });
    const parsed = parseImagesFromSource(html, targetUrl);
    if (!parsed.urls.length) {
      $("diagnosticPanel").classList.remove("hidden");
      showCloudflareFallback("0 image trouvée (Cloudflare / JS ?) — essayez l'extension !");
      showToast("0 image trouvée. Cliquez sur 'Ouvrir & Capturer via Extension'.", "warning");
      return;
    }
    loadExtractedImages(parsed.urls, parsed.title, parsed.detectedUrl || targetUrl);
    saveToHistory(parsed.title, targetUrl, parsed.urls.length);
    if (parsed.urls.length <= 3) {
      showCloudflareFallback(`Seulement ${parsed.urls.length} image(s) trouvée(s) — réessayez via l'extension !`);
    }
    showToast(`${parsed.urls.length} images extraites (${parsed.cms}) !`, "success");
  } catch (err) {
    addLog(`ERREUR : ${err.message}`, "error");
    $("diagnosticPanel").classList.remove("hidden");
    showCloudflareFallback(err.message);
    showToast(err.message, "error");
  } finally {
    setLoading(false);
  }
}

function updateResolvedPreview() {
  const raw = $("inputSiteUrl").value.trim();
  $("btnClearUrl").classList.toggle("hidden", !raw);
  const detected = detectMangaAndChapter(raw);
  const badge = $("detectedSeriesBadge");
  if (badge) {
    if (detected.series || detected.chapter) {
      badge.textContent = `${detected.series || "Manga"}${detected.chapter ? ` • Ch.${detected.chapter}` : ""}`;
      badge.classList.remove("hidden");
    } else {
      badge.classList.add("hidden");
    }
  }
  const chInput = $("inputChapter").value.trim();
  const chList = parseChapterSpec(chInput, detected.chapter ? parseInt(detected.chapter, 10) : 1);
  const resolved = resolveTargetUrl(chList.length ? chList[0] : null);
  const preview = $("resolvedUrlPreview");
  if (resolved && chInput) {
    preview.classList.remove("hidden");
    preview.querySelector("span").textContent = chList.length > 1 ? `${chList.length} chapitres (${chList.slice(0, 4).join(", ")}${chList.length > 4 ? "..." : ""})` : resolved;
  } else {
    preview.classList.add("hidden");
  }
}

function stepChapter(delta) {
  const input = $("inputChapter");
  const cur = parseFloat(input.value);
  let nextVal;
  if (!Number.isNaN(cur)) nextVal = Math.max(0, cur + delta);
  else {
    const m = $("inputSiteUrl").value.match(/(?:chapter|chapitre|ch|ep|episode)[-_\/]?(\d+(?:\.\d+)?)/i);
    nextVal = m ? Math.max(0, parseFloat(m[1]) + delta) : Math.max(1, delta);
  }
  input.value = String(nextVal);
  updateResolvedPreview();
  if ($("inputSiteUrl").value.trim()) extractFromUrl();
}

function initApp() {
  loadHistory();
  applyLanguage("fr");
  if (window.lucide) window.lucide.createIcons();
  setupExtensionBridge();
  refreshHealthAndCaptures();
  setInterval(refreshHealthAndCaptures, 15000);

  $("btnExtExtract").addEventListener("click", triggerExtensionCapture);
  $("btnExtDirect").addEventListener("click", triggerExtensionCapture);

  // Header
  $("btnToggleTheme").addEventListener("click", () => {
    document.documentElement.classList.toggle("dark");
    if (window.lucide) window.lucide.createIcons();
  });
  $("langSelect").addEventListener("change", (e) => applyLanguage(e.target.value));
  $("btnBridgeStatus").addEventListener("click", () => refreshHealthAndCaptures());
  $("btnLlamaStatus").addEventListener("click", () => refreshHealthAndCaptures());

  // Tabs
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.getAttribute("data-tab")));
  });

  // URL Extraction
  $("inputSiteUrl").addEventListener("input", updateResolvedPreview);
  $("inputChapter").addEventListener("input", updateResolvedPreview);
  $("inputSiteUrl").addEventListener("keydown", (e) => { if (e.key === "Enter") extractFromUrl(); });
  $("inputChapter").addEventListener("keydown", (e) => { if (e.key === "Enter") extractFromUrl(); });
  $("btnClearUrl").addEventListener("click", () => { $("inputSiteUrl").value = ""; updateResolvedPreview(); });
  $("btnPrevCh").addEventListener("click", () => stepChapter(-1));
  $("btnNextCh").addEventListener("click", () => stepChapter(1));
  $("btnListChapters").addEventListener("click", handleListSeriesChapters);
  $("seriesChSearch").addEventListener("input", renderSeriesChapters);
  $("btnSeriesSelectAll").addEventListener("click", () => document.querySelectorAll(".series-ch-cb").forEach((c) => { c.checked = true; }));
  $("btnSeriesDeselectAll").addEventListener("click", () => document.querySelectorAll(".series-ch-cb").forEach((c) => { c.checked = false; }));
  $("btnExtractSelectedCh").addEventListener("click", () => extractSelectedSeriesChapters(false));
  $("btnExtSelectedCh").addEventListener("click", () => extractSelectedSeriesChapters(true));
  $("btnExtractUrl").addEventListener("click", extractFromUrl);

  $("btnTestRealMd").addEventListener("click", () => {
    $("inputSiteUrl").value = "https://mangadex.org/title/a96676e5-8ae2-425e-b549-7f15dd34a6d8";
    $("inputChapter").value = "1";
    updateResolvedPreview();
    extractFromUrl();
  });
  $("btnLoadDemo").addEventListener("click", async () => {
    setLoading(true, "Génération démo...", "3 planches");
    try {
      const panels = await generateDemoWebtoon();
      loadExtractedImages(panels, "Démo Webtoon (EN/KR)", "demo://ch-42", true);
      showToast("Démo chargée !", "success");
    } finally {
      setLoading(false);
    }
  });

async function collectWholeChapterToDataset(folder, lang = "korean", pages = null) {
  const autoStitch = $("chkAutoStitch") ? $("chkAutoStitch").checked : true;
  setLoading(true, `Collecte Dataset OCR du chapitre "${folder}" (OCR auto si nécessaire)...`, "data/training_dataset/");
  try {
    const res = await collectDatasetSamples({
      folder,
      pages,
      auto_ocr: true,
      lang,
      auto_stitch: autoStitch
    });
    showToast(`Chapitre ajouté au Dataset : +${res.added} nouveaux, ${res.updated} màj (Total: ${res.rec_samples} crops) !`, "success");
    await refreshCaptures(false);
    await refreshDataset(false);
    if (state.activeCaptureFolder === folder) {
      await openCaptureFolder(folder);
    }
  } catch (err) {
    showToast("Erreur Dataset : " + err.message, "error");
  } finally {
    setLoading(false);
  }
}

  // Extension Captures Inbox
  $("btnRefreshCaptures").addEventListener("click", () => refreshCaptures(true));
  $("capturesDatasetFilter").addEventListener("change", () => renderCapturesInbox());
  $("btnBatchOcr").addEventListener("click", async () => {
    const folders = Array.from(document.querySelectorAll(".cap-select-cb:checked")).map((c) => c.value);
    if (!folders.length) return showToast("Cochez au moins un chapitre.", "warning");
    const lang = $("ocrLangSelect")?.value || "auto";
    const autoStitch = $("chkAutoStitch") ? $("chkAutoStitch").checked : true;
    setLoading(true, `Batch OCR (${folders.length} chapitres)...`, "0%");
    $("btnCancelJob").classList.remove("hidden");
    try {
      const { job_id } = await startBatchOcrJob({ folders, lang, auto_stitch: autoStitch });
      state.activeJobId = job_id;
      const es = new EventSource(`${BRIDGE_BASE}/api/jobs/${encodeURIComponent(job_id)}/stream`);
      es.onmessage = async (ev) => {
        const job = JSON.parse(ev.data);
        const pct = Math.round(((job.current || 0) / Math.max(1, job.total || 1)) * 100);
        setLoading(true, job.message || "Batch OCR...", `${pct}%`);
        if (job.status === "done" || job.status === "error" || job.status === "cancelled") {
          es.close();
          state.activeJobId = null;
          $("btnCancelJob").classList.add("hidden");
          setLoading(false);
          await refreshCaptures(false);
          showToast(job.message || "Batch OCR terminé !", job.status === "done" ? "success" : "warning");
        }
      };
    } catch (err) {
      $("btnCancelJob").classList.add("hidden");
      setLoading(false);
      showToast(err.message, "error");
    }
  });

  $("btnOpenOvernight")?.addEventListener("click", () => {
    $("modalOvernight").classList.remove("hidden");
  });

  $("btnStartOvernight")?.addEventListener("click", async () => {
    const raw = ($("overnightUrls")?.value || "").split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
    if (!raw.length) return showToast("Collez au moins un lien de série.", "warning");
    const chaptersPerSeries = Math.max(0, parseInt($("overnightChaptersPerSeries")?.value || "10", 10) || 0);
    const lang = $("overnightLang")?.value || "auto";
    const collectDataset = $("overnightCollectDataset") ? $("overnightCollectDataset").checked : true;
    $("modalOvernight").classList.add("hidden");
    setLoading(true, `Auto-Nuit (${raw.length} séries)...`, "0%");
    $("btnCancelJob").classList.remove("hidden");
    try {
      const resp = await fetch(`${BRIDGE_BASE}/api/jobs/overnight`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          series_urls: raw,
          chapters_per_series: chaptersPerSeries,
          lang,
          auto_stitch: true,
          ocr_workers: 3,
          collect_dataset: collectDataset,
          skip_existing: true,
        }),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.detail || "Erreur Auto-Nuit");
      state.activeJobId = data.job_id;
      const es = new EventSource(`${BRIDGE_BASE}/api/jobs/${encodeURIComponent(data.job_id)}/stream`);
      es.onmessage = async (ev) => {
        const job = JSON.parse(ev.data);
        const pct = Math.round(((job.current || 0) / Math.max(1, job.total || 1)) * 100);
        setLoading(true, job.message || "Auto-Nuit...", `${pct}%`);
        if (job.status === "done" || job.status === "error" || job.status === "cancelled") {
          es.close();
          state.activeJobId = null;
          $("btnCancelJob").classList.add("hidden");
          setLoading(false);
          await refreshCaptures(false);
          showToast(job.message || "File de nuit terminée !", job.status === "done" ? "success" : "warning");
        }
      };
    } catch (err) {
      $("btnCancelJob").classList.add("hidden");
      setLoading(false);
      showToast(`Erreur Auto-Nuit: ${err.message}`, "error");
    }
  });
  $("capturesGrid").addEventListener("click", async (e) => {
    const backBtn = e.target.closest("[data-manhwa-back]");
    if (backBtn) {
      state.selectedManhwaSeries = null;
      renderCapturesInbox();
      return;
    }
    const manhwaCard = e.target.closest("[data-manhwa-open]");
    if (manhwaCard) {
      state.selectedManhwaSeries = manhwaCard.getAttribute("data-manhwa-open");
      renderCapturesInbox();
      return;
    }
    const openBtn = e.target.closest("[data-cap-open]");
    const colBtn = e.target.closest("[data-cap-collect]");
    const delBtn = e.target.closest("[data-cap-del]");
    if (openBtn) {
      await openCaptureFolder(openBtn.getAttribute("data-cap-open"));
    } else if (colBtn) {
      const folder = colBtn.getAttribute("data-cap-collect");
      const lang = colBtn.getAttribute("data-cap-lang") || "korean";
      await collectWholeChapterToDataset(folder, lang, null);
    } else if (delBtn) {
      const folder = delBtn.getAttribute("data-cap-del");
      showConfirm("Supprimer la capture", `Supprimer définitivement "${folder}" ?`, async () => {
        try {
          await deleteCapture(folder);
          if (state.activeCaptureFolder === folder) {
            state.activeCaptureFolder = null;
            state.images = [];
            renderWorkspace();
          }
          await refreshCaptures(false);
          showToast("Capture supprimée.", "info");
        } catch (err) {
          showToast(err.message, "error");
        }
      });
    }
  });

  // Global Manga Search & Chapter Browser
  let _searchCacheResults = [];
  let _browserChapters = [];
  let _browserSelectedManga = null;

  function _renderBrowserChapters(filterText = "") {
    const listEl = $("mangaBrowserChaptersList");
    if (!listEl) return;
    const q = filterText.trim().toLowerCase();
    const items = q
      ? _browserChapters.filter((c) => `${c.title || ""} ${c.chapter || ""}`.toLowerCase().includes(q))
      : _browserChapters;
    if (!items.length) {
      listEl.innerHTML = `<div class="col-span-full p-6 text-center text-xs text-slate-500">Aucun chapitre trouvé.</div>`;
      return;
    }
    listEl.innerHTML = items
      .map(
        (c, idx) => `
      <button type="button" data-browser-ch-url="${escapeHtml(c.url)}" data-browser-ch-title="${escapeHtml(c.title || `Ch. ${idx + 1}`)}"
        class="px-3 py-2.5 rounded-xl text-left text-xs font-bold bg-slate-100 dark:bg-slate-900 hover:bg-indigo-600 hover:text-white border border-slate-200 dark:border-slate-800 truncate transition cursor-pointer"
        title="${escapeHtml(c.title || c.url)}">
        ${escapeHtml(c.title || `Chapitre ${c.chapter || idx + 1}`)}
      </button>`
      )
      .join("");
  }

  async function _runGlobalMangaSearch() {
    const q = ($("inputMangaSearch")?.value || "").trim();
    if (!q) return showToast("Tapez le nom d'un manga / manhwa.", "warning");
    if (!state.bridgeOnline) return showToast("Bridge Python hors ligne.", "error");
    const source = $("selectSearchSource")?.value || "all";
    $("mangaChapterBrowser").classList.add("hidden");
    $("mangaSearchResults").classList.remove("hidden");
    setLoading(true, `Recherche de "${q}"...`, source);
    try {
      const data = await searchMangaCatalog(q, source);
      _searchCacheResults = data.results || [];
      const grid = $("mangaSearchResults");
      if (!_searchCacheResults.length) {
        grid.innerHTML = `<div class="col-span-full p-8 text-center rounded-2xl bg-slate-100 dark:bg-slate-950/60 border border-dashed border-slate-300 dark:border-slate-700 text-xs text-slate-500">Aucun résultat pour "<strong>${escapeHtml(q)}</strong>". Essayez un autre titre ou un autre site.</div>`;
        return;
      }
      grid.innerHTML = _searchCacheResults
        .map((m, idx) => {
          const coverUrl = m.cover ? `${BRIDGE_BASE}${m.cover}` : "";
          const coverHtml = coverUrl
            ? `<img src="${escapeHtml(coverUrl)}" alt="${escapeHtml(m.title)}" class="w-full h-full object-cover object-top bg-slate-900 group-hover:scale-[1.04] transition-transform duration-300" loading="lazy" />`
            : `<div class="w-full h-full bg-slate-800 flex items-center justify-center text-slate-500 text-xs">Sans cover</div>`;
          return `
            <div data-search-pick="${idx}" class="group flex flex-col rounded-2xl overflow-hidden bg-white dark:bg-slate-950 border border-slate-200 dark:border-slate-800 hover:border-indigo-500 hover:shadow-xl hover:shadow-indigo-500/10 transition cursor-pointer">
              <div class="relative aspect-[2/3] w-full overflow-hidden bg-slate-900">
                ${coverHtml}
                <span class="absolute top-2 left-2 px-2 py-0.5 rounded-md bg-indigo-600/90 text-white text-[10px] font-extrabold shadow">${escapeHtml(m.source_label || m.source)}</span>
                ${m.chapters_count ? `<span class="absolute top-2 right-2 px-2 py-0.5 rounded-md bg-slate-950/85 text-white text-[10px] font-bold shadow">${m.chapters_count} ch</span>` : ""}
              </div>
              <div class="p-3">
                <h3 class="text-xs sm:text-sm font-extrabold leading-snug line-clamp-2 group-hover:text-indigo-400 transition" title="${escapeHtml(m.title)}">${escapeHtml(m.title)}</h3>
              </div>
            </div>`;
        })
        .join("");
      if (window.lucide) window.lucide.createIcons({ nodes: [grid] });
    } catch (err) {
      showToast(`Erreur recherche : ${err.message}`, "error");
    } finally {
      setLoading(false);
    }
  }

  $("btnMangaSearch")?.addEventListener("click", _runGlobalMangaSearch);
  $("inputMangaSearch")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") _runGlobalMangaSearch();
  });
  $("btnSearchBack")?.addEventListener("click", () => {
    $("mangaChapterBrowser").classList.add("hidden");
    $("mangaSearchResults").classList.remove("hidden");
  });
  $("inputFilterBrowserChapters")?.addEventListener("input", (e) => {
    _renderBrowserChapters(e.target.value);
  });
  $("mangaSearchResults")?.addEventListener("click", async (e) => {
    const card = e.target.closest("[data-search-pick]");
    if (!card) return;
    const manga = _searchCacheResults[parseInt(card.getAttribute("data-search-pick"), 10)];
    if (!manga) return;
    _browserSelectedManga = manga;
    setLoading(true, `Chargement des chapitres de "${manga.title}"...`, manga.source_label || "");
    try {
      const data = await fetchMangaChaptersList(manga.url, 30);
      _browserChapters = data.chapters || [];
      $("mangaSearchResults").classList.add("hidden");
      $("mangaChapterBrowser").classList.remove("hidden");
      $("browserMangaTitle").textContent = data.title || manga.title;
      $("browserMangaMeta").textContent = `${_browserChapters.length} chapitres • ${manga.source_label || manga.source}`;
      const cov = $("browserMangaCover");
      if (manga.cover) {
        cov.src = `${BRIDGE_BASE}${manga.cover}`;
        cov.classList.remove("hidden");
      } else {
        cov.classList.add("hidden");
      }
      if ($("inputFilterBrowserChapters")) $("inputFilterBrowserChapters").value = "";
      _renderBrowserChapters("");
      if (window.lucide) window.lucide.createIcons({ nodes: [$("mangaChapterBrowser")] });
    } catch (err) {
      showToast(`Impossible de lister les chapitres : ${err.message}`, "error");
    } finally {
      setLoading(false);
    }
  });
  $("mangaBrowserChaptersList")?.addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-browser-ch-url]");
    if (!btn) return;
    const chUrl = btn.getAttribute("data-browser-ch-url");
    if (!chUrl) return;
    if (_browserSelectedManga?.lang && $("ocrLangSelect")) {
      $("ocrLangSelect").value = _browserSelectedManga.lang === "korean" ? "korean" : "ch";
    }
    $("inputSiteUrl").value = chUrl;
    $("inputChapter").value = "";
    switchTab("url");
    $("btnExtractUrl").click();
  });

  // OCR, Translate, Typeset, Pipeline SSE & Workspace Import
  $("btnSaveWorkspace").addEventListener("click", handleSaveToWorkspace);
  $("btnRunPipeline").addEventListener("click", handleRunPipelineSSE);
  $("btnRunOcr").addEventListener("click", handleRunOCR);
  $("btnTranslateChapter").addEventListener("click", handleRunTranslate);
  $("btnTypesetChapter").addEventListener("click", handleRunTypeset);
  $("btnToolbarCollectDataset").addEventListener("click", async () => {
    if (!state.activeCaptureFolder) return showToast("Cliquez d'abord sur 'Save to Workspace'.", "warning");
    const lang = $("ocrLangSelect").value || "korean";
    const pages = state.translatedPages || state.ocrPages || null;
    await collectWholeChapterToDataset(state.activeCaptureFolder, lang, pages);
  });
  $("btnCancelJob").addEventListener("click", async () => {
    if (state.activeJobId) await cancelPipelineJob(state.activeJobId);
  });
  $("btnToggleDebug").addEventListener("click", () => {
    state.showDebugBoxes = !state.showDebugBoxes;
    if (state.showDebugBoxes) state.showTranslated = false;
    renderWorkspace();
  });

  // Original / Translated toggle + Peek Original on pointer hold
  const trBtn = $("btnToggleTranslated");
  trBtn.addEventListener("click", () => {
    state.showTranslated = !state.showTranslated;
    if (state.showTranslated) state.showDebugBoxes = false;
    renderWorkspace();
  });
  let peekPrev = false;
  trBtn.addEventListener("pointerdown", () => {
    if (state.showTranslated) {
      peekPrev = true;
      state.showTranslated = false;
      renderWorkspace();
    }
  });
  const endPeek = () => {
    if (peekPrev) {
      peekPrev = false;
      state.showTranslated = true;
      renderWorkspace();
    }
  };
  trBtn.addEventListener("pointerup", endPeek);
  trBtn.addEventListener("pointerleave", endPeek);

  // Interactive Bubble Editor delegation (OCR source + Arabic translation + Dataset collection)
  $("view-bubbles").addEventListener("input", (e) => {
    const srcIn = e.target.closest("[data-bubble-src-edit]");
    if (srcIn) {
      const [pIdx, bIdx] = srcIn.getAttribute("data-bubble-src-edit").split(":").map(Number);
      const pages = state.translatedPages || state.ocrPages;
      if (pages?.[pIdx]?.bubbles?.[bIdx]) {
        pages[pIdx].bubbles[bIdx].text = srcIn.value;
      }
      return;
    }
    const ta = e.target.closest("[data-bubble-edit]");
    if (!ta) return;
    const [pIdx, bIdx] = ta.getAttribute("data-bubble-edit").split(":").map(Number);
    const pages = state.translatedPages || state.ocrPages;
    if (pages?.[pIdx]?.bubbles?.[bIdx]) {
      pages[pIdx].bubbles[bIdx].translation = ta.value;
      pages[pIdx].bubbles[bIdx].needs_review = false;
    }
  });
  $("view-bubbles").addEventListener("change", (e) => {
    if (e.target.id === "chkFilterFlagged") {
      state.filterFlaggedOnly = e.target.checked;
      renderWorkspace();
    }
  });
  $("view-bubbles").addEventListener("click", async (e) => {
    if (e.target.closest("#btnCollectChapterDataset") && state.activeCaptureFolder) {
      const lang = $("ocrLangSelect").value || "korean";
      const pages = state.translatedPages || state.ocrPages || null;
      await collectWholeChapterToDataset(state.activeCaptureFolder, lang, pages);
      return;
    }
    const colBtn = e.target.closest("[data-bubble-collect]");
    if (colBtn && state.activeCaptureFolder) {
      const [pIdx, bIdx] = colBtn.getAttribute("data-bubble-collect").split(":").map(Number);
      const pages = state.translatedPages || state.ocrPages;
      try {
        const res = await collectDatasetSamples({ folder: state.activeCaptureFolder, page_idx: pIdx, bubble_idx: bIdx, pages });
        colBtn.textContent = "✓ Dataset";
        showToast(`Bulle ajoutée au dataset (${res.rec_samples} crops) !`, "success");
        await refreshDataset(false);
      } catch (err) {
        showToast("Erreur collecte : " + err.message, "error");
      }
      return;
    }
    const delBtn = e.target.closest("[data-bubble-del]");
    if (delBtn) {
      const [pIdx, bIdx] = delBtn.getAttribute("data-bubble-del").split(":").map(Number);
      const pages = state.translatedPages || state.ocrPages;
      if (pages?.[pIdx]?.bubbles) {
        pages[pIdx].bubbles.splice(bIdx, 1);
        pages[pIdx].num_bubbles = pages[pIdx].bubbles.length;
        renderWorkspace();
      }
      return;
    }
    const reBtn = e.target.closest("[data-page-retypeset]");
    if (reBtn && state.activeCaptureFolder) {
      const pIdx = Number(reBtn.getAttribute("data-page-retypeset"));
      const pages = state.translatedPages || state.ocrPages;
      reBtn.disabled = true;
      reBtn.textContent = "Rendu...";
      try {
        await saveChapterBubbles(state.activeCaptureFolder, pages);
        const res = await runSinglePageTypeset(state.activeCaptureFolder, pIdx);
        const trUrl = res.rendered?.[0]?.url;
        if (trUrl && state.images[pIdx]) {
          state.images[pIdx].translatedUrl = `${trUrl}?t=${Date.now()}`;
          state.showTranslated = true;
          const imgEl = $(`bubblePageImg_${pIdx}`);
          if (imgEl) imgEl.src = `${BRIDGE_BASE}${state.images[pIdx].translatedUrl}`;
        }
        showToast(`Page ${pIdx + 1} mise à jour (${res.rendered?.[0]?.time_sec || 0}s) !`, "success");
      } catch (err) {
        showToast("Erreur re-typeset : " + err.message, "error");
      } finally {
        reBtn.disabled = false;
        reBtn.textContent = "Sauver & Re-Typeset Page";
      }
    }
  });

  // Dataset Tab actions
  $("btnRefreshDataset").addEventListener("click", () => refreshDataset(true));
  $("btnCollectAllChapters").addEventListener("click", async () => {
    if (!state.bridgeOnline) return showToast("Bridge Python hors ligne.", "error");
    setLoading(true, "Collecte de tous les chapitres OCRisés...", "data/training_dataset/");
    try {
      const res = await collectAllChaptersDataset();
      showToast(`${res.chapters_collected} chapitre(s) collecté(s) (+${res.added} crops, total: ${res.rec_samples}) !`, "success");
      await refreshDataset(false);
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      setLoading(false);
    }
  });
  $("datasetChaptersList").addEventListener("click", async (e) => {
    const delChBtn = e.target.closest("[data-ds-del-ch]");
    if (!delChBtn) return;
    const folder = delChBtn.getAttribute("data-ds-del-ch");
    showConfirm("Retirer le chapitre du Dataset", `Supprimer tous les crops de "${folder}" du dataset ?`, async () => {
      try {
        const res = await deleteDatasetChapter(folder);
        showToast(`Chapitre retiré (-${res.removed_crops} crops).`, "info");
        await refreshDataset(false);
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  });
  $("btnExportDatasetZip").addEventListener("click", () => {
    if (!state.bridgeOnline) return showToast("Bridge Python hors ligne.", "error");
    window.location.href = getDatasetExportUrl();
  });
  $("datasetSamplesGrid").addEventListener("click", async (e) => {
    const saveBtn = e.target.closest("[data-ds-save]");
    if (saveBtn) {
      const sid = saveBtn.getAttribute("data-ds-save");
      const txtEl = document.querySelector(`[data-ds-text="${sid}"]`);
      const arEl = document.querySelector(`[data-ds-ar="${sid}"]`);
      try {
        await updateDatasetSample(sid, { text: txtEl ? txtEl.value : "", translation: arEl ? arEl.value : "" });
        showToast("Échantillon mis à jour !", "success");
        await refreshDataset(false);
      } catch (err) {
        showToast(err.message, "error");
      }
      return;
    }
    const delBtn = e.target.closest("[data-ds-del]");
    if (delBtn) {
      const sid = delBtn.getAttribute("data-ds-del");
      try {
        await deleteDatasetSample(sid);
        showToast("Échantillon supprimé.", "info");
        await refreshDataset(false);
      } catch (err) {
        showToast(err.message, "error");
      }
    }
  });

  // Glossary Modal
  $("btnOpenGlossary").addEventListener("click", openGlossaryModal);
  $("selectGlossarySeries").addEventListener("change", loadSelectedGlossary);
  $("btnCreateSeries").addEventListener("click", async () => {
    const name = $("inputNewSeries").value.trim();
    if (!name) return;
    await saveGlossary(name, {});
    state.activeSeries = name;
    $("inputNewSeries").value = "";
    await openGlossaryModal();
    showToast(`Série "${name}" créée !`, "success");
  });
  $("btnSaveGlossary").addEventListener("click", async () => {
    const series = $("selectGlossarySeries").value || "default";
    try {
      const parsed = JSON.parse($("glossaryTextarea").value || "{}");
      await saveGlossary(series, parsed);
      showToast(`Glossaire "${series}" enregistré !`, "success");
    } catch (err) {
      showToast("JSON invalide : " + err.message, "error");
    }
  });

  // MangaDex Picker
  $("btnLoadMdChapter").addEventListener("click", async () => {
    const chapId = $("selectMdChapter").value;
    if (!chapId) return;
    setLoading(true, "Chargement chapitre MangaDex...", "");
    try {
      const md = await extractMangaDexChapterById(chapId, "auto");
      loadExtractedImages(md.urls, md.title, `https://mangadex.org/chapter/${chapId}`);
      showToast(`${md.urls.length} pages chargées !`, "success");
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      setLoading(false);
    }
  });

  // Diagnostics
  $("btnToggleLogs").addEventListener("click", () => $("diagnosticPanel").classList.toggle("hidden"));
  $("btnClearLogs").addEventListener("click", () => {
    state.logs = [];
    $("diagnosticLogList").innerHTML = "";
    $("logCountBadge").classList.add("hidden");
  });

  // Grabber & HTML Tab
  $("btnCopyGrabberSnippet").addEventListener("click", () => copyToClipboard(CONSOLE_GRABBER_SNIPPET, "Script Grabber copié !"));
  $("btnExtractHtml").addEventListener("click", () => {
    const raw = $("inputRawHtml").value.trim();
    const base = $("inputBaseUrl").value.trim();
    if (!raw) return showToast("Collez le HTML, JSON ou URLs.", "warning");
    const parsed = parseImagesFromSource(raw, base);
    if (!parsed.urls.length) return showToast("Aucune image trouvée.", "warning");
    loadExtractedImages(parsed.urls, parsed.title, base || parsed.detectedUrl || "");
    showToast(`${parsed.urls.length} images extraites (${parsed.cms}) !`, "success");
  });

  // Local Files Dropzone
  const handleFiles = (fileList) => {
    const files = Array.from(fileList)
      .filter((f) => f.type.startsWith("image/"))
      .sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }));
    if (!files.length) return showToast("Aucune image valide.", "warning");
    loadExtractedImages(files.map((f) => URL.createObjectURL(f)), `Import local (${files.length})`, "", true);
  };
  $("inputLocalFiles").addEventListener("change", (e) => handleFiles(e.target.files));
  const dz = $("dropzone");
  dz.addEventListener("dragover", (e) => { e.preventDefault(); dz.classList.add("border-indigo-500", "bg-indigo-500/10"); });
  dz.addEventListener("dragleave", () => dz.classList.remove("border-indigo-500", "bg-indigo-500/10"));
  dz.addEventListener("drop", (e) => { e.preventDefault(); dz.classList.remove("border-indigo-500", "bg-indigo-500/10"); handleFiles(e.dataTransfer.files); });

  // View Switcher
  document.querySelectorAll(".view-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchView(btn.getAttribute("data-view")));
  });

  // Grid actions
  $("view-grid").addEventListener("click", (e) => {
    const el = e.target.closest("[data-action]");
    if (!el) return;
    const action = el.getAttribute("data-action");
    const id = el.getAttribute("data-id");
    if (action === "toggle") {
      const item = state.images.find((x) => x.id === id);
      if (item) { item.selected = el.checked; renderWorkspace(); }
    } else if (action === "lightbox") {
      openLightbox(Number(el.getAttribute("data-visidx")));
    } else if (action === "move-up") {
      const idx = Number(el.getAttribute("data-idx"));
      if (idx > 0) { [state.images[idx - 1], state.images[idx]] = [state.images[idx], state.images[idx - 1]]; renderWorkspace(); }
    } else if (action === "move-down") {
      const idx = Number(el.getAttribute("data-idx"));
      if (idx < state.images.length - 1) { [state.images[idx + 1], state.images[idx]] = [state.images[idx], state.images[idx + 1]]; renderWorkspace(); }
    } else if (action === "delete") {
      state.images = state.images.filter((x) => x.id !== id); renderWorkspace();
    } else if (action === "download-one") {
      const item = state.images.find((x) => x.id === id);
      if (item) downloadSingleImage(item, el.getAttribute("data-num"));
    }
  });

  // Selection & Filters
  $("btnSelectAll").addEventListener("click", () => { getVisibleImages().forEach((i) => (i.selected = true)); renderWorkspace(); });
  $("btnDeselectAll").addEventListener("click", () => { state.images.forEach((i) => (i.selected = false)); renderWorkspace(); });
  $("btnRemoveUnselected").addEventListener("click", () => {
    const count = state.images.filter((i) => i.selected).length;
    if (!count) return;
    showConfirm("Supprimer les images", `Retirer ${count} images sélectionnées ?`, () => {
      state.images = state.images.filter((i) => !i.selected);
      renderWorkspace();
    });
  });
  $("btnReverseOrder").addEventListener("click", () => { state.images.reverse(); renderWorkspace(); });
  $("sliderMinWidth").addEventListener("input", (e) => {
    state.minWidth = Number(e.target.value);
    $("labelMinWidth").textContent = `${state.minWidth}px`;
    renderWorkspace();
  });
  $("chkShowFiltered").addEventListener("change", (e) => { state.showFiltered = e.target.checked; renderWorkspace(); });

  // Webtoon Dock
  $("btnAutoScroll").addEventListener("click", () => (state.autoScrollActive ? stopAutoScroll() : startAutoScroll()));
  $("sliderWebtoonWidth").addEventListener("input", (e) => {
    state.webtoonWidth = Number(e.target.value);
    $("labelWebtoonWidth").textContent = `${state.webtoonWidth}%`;
    $("webtoonContainer").style.width = `${state.webtoonWidth}%`;
  });
  $("btnToggleGap").addEventListener("click", () => { state.webtoonGap = !state.webtoonGap; renderWorkspace(); });
  $("btnScrollTop").addEventListener("click", () => window.scrollTo({ top: 0, behavior: "smooth" }));

  // Reader + Swipe + Keys
  const moveReader = (delta) => {
    const visible = getVisibleImages();
    if (!visible.length) return;
    state.readerIndex = Math.max(0, Math.min(state.readerIndex + delta, visible.length - 1));
    renderReaderView(visible);
  };
  $("btnReaderPrev").addEventListener("click", () => moveReader(-1));
  $("btnReaderNext").addEventListener("click", () => moveReader(1));
  $("sliderReaderPage").addEventListener("input", (e) => { state.readerIndex = Number(e.target.value) - 1; renderReaderView(getVisibleImages()); });
  $("btnZoomIn").addEventListener("click", () => { state.readerZoom = Math.min(200, state.readerZoom + 20); renderReaderView(getVisibleImages()); });
  $("btnZoomOut").addEventListener("click", () => { state.readerZoom = Math.max(60, state.readerZoom - 20); renderReaderView(getVisibleImages()); });

  let touchStartX = 0;
  $("readerStage").addEventListener("touchstart", (e) => { touchStartX = e.changedTouches[0].screenX; }, { passive: true });
  $("readerStage").addEventListener("touchend", (e) => {
    const dx = e.changedTouches[0].screenX - touchStartX;
    if (Math.abs(dx) > 50) moveReader(dx < 0 ? 1 : -1);
  }, { passive: true });

  document.addEventListener("keydown", (e) => {
    if (e.target.matches("input, textarea, select")) return;
    if (!$("modalLightbox").classList.contains("hidden")) {
      const v = getVisibleImages();
      if (e.key === "Escape") $("modalLightbox").classList.add("hidden");
      if (e.key === "ArrowLeft") { state.lightboxIndex = (state.lightboxIndex - 1 + v.length) % v.length; updateLightboxUI(v); }
      if (e.key === "ArrowRight") { state.lightboxIndex = (state.lightboxIndex + 1) % v.length; updateLightboxUI(v); }
      return;
    }
    if (state.viewMode === "reader" && state.images.length) {
      if (e.key === "ArrowLeft") moveReader(-1);
      if (e.key === "ArrowRight") moveReader(1);
    }
  });

  // Lightbox
  $("btnCloseLightbox").addEventListener("click", () => $("modalLightbox").classList.add("hidden"));
  $("btnLightboxPrev").addEventListener("click", () => { const v = getVisibleImages(); state.lightboxIndex = (state.lightboxIndex - 1 + v.length) % v.length; updateLightboxUI(v); });
  $("btnLightboxNext").addEventListener("click", () => { const v = getVisibleImages(); state.lightboxIndex = (state.lightboxIndex + 1) % v.length; updateLightboxUI(v); });
  $("btnLightboxCopy").addEventListener("click", () => { const item = getVisibleImages()[state.lightboxIndex]; if (item) copyToClipboard(item.url); });
  $("btnLightboxDownload").addEventListener("click", () => { const item = getVisibleImages()[state.lightboxIndex]; if (item) downloadSingleImage(item, String(state.lightboxIndex + 1).padStart(2, "0")); });

  // Export & Slicer
  $("btnDownloadZip").addEventListener("click", () => downloadSelectedAsZip("zip"));
  $("btnDownloadCbz").addEventListener("click", () => downloadSelectedAsZip("cbz"));
  $("btnOpenSlicer").addEventListener("click", () => $("modalSlicer").classList.remove("hidden"));
  $("btnSliceToZip").addEventListener("click", () => runStitchAndSlice("zip"));
  $("btnSliceToWorkspace").addEventListener("click", () => runStitchAndSlice("workspace", loadExtractedImages));

  $("btnExportJson").addEventListener("click", () => { updateExportTextarea(); $("modalExport").classList.remove("hidden"); });
  $("btnFormatJson").addEventListener("click", () => { state.exportFormat = "json"; updateExportTextarea(); });
  $("btnFormatTxt").addEventListener("click", () => { state.exportFormat = "txt"; updateExportTextarea(); });
  $("btnCopyExport").addEventListener("click", () => copyToClipboard($("exportTextarea").value));
  $("btnDownloadExport").addEventListener("click", () => {
    const ext = state.exportFormat === "json" ? "json" : "txt";
    triggerBlobDownload(new Blob([$("exportTextarea").value], { type: "text/plain;charset=utf-8" }), `chapter_images.${ext}`);
  });

  // History
  $("btnOpenHistory").addEventListener("click", () => { renderHistoryModal(); $("modalHistory").classList.remove("hidden"); });
  $("historyList").addEventListener("click", (e) => {
    const loadBtn = e.target.closest("[data-hist-load]");
    const delBtn = e.target.closest("[data-hist-del]");
    if (loadBtn) {
      const entry = state.history[Number(loadBtn.getAttribute("data-hist-load"))];
      if (entry) {
        $("inputSiteUrl").value = entry.url;
        $("inputChapter").value = "";
        updateResolvedPreview();
        $("modalHistory").classList.add("hidden");
        extractFromUrl();
      }
    } else if (delBtn) {
      state.history.splice(Number(delBtn.getAttribute("data-hist-del")), 1);
      localStorage.setItem("scanflow_history_v2", JSON.stringify(state.history));
      renderHistoryModal();
    }
  });
  $("btnClearHistory").addEventListener("click", () => {
    if (!state.history.length) return;
    showConfirm("Vider l'historique", "Supprimer tout l'historique ?", () => {
      state.history = [];
      localStorage.removeItem("scanflow_history_v2");
      renderHistoryModal();
    });
  });

  // Generic modal close & confirm
  document.querySelectorAll("[data-close-modal]").forEach((btn) => {
    btn.addEventListener("click", () => $(btn.getAttribute("data-close-modal")).classList.add("hidden"));
  });
  $("btnConfirmCancel").addEventListener("click", () => { $("modalConfirm").classList.add("hidden"); state.confirmCallback = null; });
  $("btnConfirmOk").addEventListener("click", () => {
    $("modalConfirm").classList.add("hidden");
    if (typeof state.confirmCallback === "function") state.confirmCallback();
    state.confirmCallback = null;
  });
}

window.addEventListener("DOMContentLoaded", initApp);
