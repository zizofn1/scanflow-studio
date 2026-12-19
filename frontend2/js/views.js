import { state, $, escapeHtml, getVisibleImages, BRIDGE_BASE } from "./state.js";
import { attachImageAutoFallback } from "./api.js";

export function updateStatusBadges() {
  const bDot = $("bridgeStatusDot");
  const bBtn = $("btnBridgeStatus");
  if (bDot && bBtn) {
    if (state.bridgeOnline) {
      bDot.className = "w-2 h-2 rounded-full bg-emerald-400 animate-pulse";
      bBtn.className = "status-pill bg-emerald-500/10 text-emerald-500 border-emerald-500/25";
    } else {
      bDot.className = "w-2 h-2 rounded-full bg-rose-400";
      bBtn.className = "status-pill bg-rose-500/10 text-rose-500 border-rose-500/25";
    }
  }
  const lDot = $("llamaStatusDot");
  const lBtn = $("btnLlamaStatus");
  if (lDot && lBtn) {
    if (state.llamaOnline) {
      lDot.className = "w-2 h-2 rounded-full bg-emerald-400 animate-pulse";
      lBtn.className = "status-pill bg-emerald-500/10 text-emerald-500 border-emerald-500/25";
    } else {
      lDot.className = "w-2 h-2 rounded-full bg-slate-400";
      lBtn.className = "status-pill bg-slate-500/10 text-slate-400 border-slate-500/20";
    }
  }
}

function _extractManhwaSeries(ch) {
  if (ch.series && ch.series.trim() && ch.series.trim().toLowerCase() !== "default") {
    return ch.series.trim();
  }
  let raw = (ch.title || ch.folder || "Manhwa").trim();
  // Webtoon style: "第9話 - 9 | 非官方校園戀人" or "Ep. 117 - Battle | I Am the Sorcerer King | WEBTOON"
  if (raw.includes("|")) {
    const parts = raw
      .split("|")
      .map((s) => s.trim())
      .filter((s) => s && !/^(?:LINE\s*)?WEBTOON/i.test(s) && !/^Read\s+Webtoon/i.test(s));
    if (parts.length >= 2) {
      return parts[parts.length - 1];
    }
  }
  // Standard style: "Drunken Maniac Chapter 31 : Read Webtoon..."
  raw = raw
    .replace(/[_-]\d{4}-\d{2}-\d{2}(?:[_-]\d{2}-\d{2})?$/g, "")
    .replace(/\s*:\s*Read\s+.*$/i, "")
    .replace(/\s*\|\s*(?:LINE\s*)?WEBTOON.*$/i, "")
    .replace(/^(?:第?\s*\d+\s*[話话회화]\s*[-–—_: ]*)/i, "")
    .replace(/\s*[-–—_|:]?\s*(?:ep(?:isode)?\.?|ch(?:apter|apitre)?\.?|第)\s*\d+.*$/i, "")
    .replace(/^[-–—_:\s\d]+/, "")
    .replace(/[_]+/g, " ")
    .trim();
  return raw || (ch.folder || "Manhwa");
}

function _extractChapterNum(ch) {
  if (ch.chapter && String(ch.chapter).trim()) {
    const m = String(ch.chapter).match(/\d+(?:\.\d+)?/);
    if (m) return parseFloat(m[0]);
  }
  const src = `${ch.title || ""} ${ch.folder || ""}`;
  const m = src.match(/(?:第\s*|ep(?:isode)?\.?\s*|ch(?:apter|apitre)?\.?\s*)(\d+(?:\.\d+)?)/i);
  if (m) return parseFloat(m[1]);
  const m2 = src.match(/\b(\d+)\b/);
  return m2 ? parseFloat(m2[1]) : 0;
}

function _extractChapterLabel(ch) {
  const num = _extractChapterNum(ch);
  return num > 0 ? `${num}` : (ch.title || ch.folder).slice(0, 12);
}

export function renderCapturesInbox() {
  const grid = $("capturesGrid");
  const badge = $("capturesCountBadge");
  if (!grid) return;

  if (badge) {
    badge.textContent = state.capturesList.length;
    badge.classList.toggle("hidden", state.capturesList.length === 0);
  }

  if (!state.bridgeOnline) {
    grid.innerHTML = `
      <div class="col-span-full p-6 rounded-2xl bg-amber-500/10 border border-amber-500/25 text-xs text-amber-600 dark:text-amber-300">
        Bridge Python hors ligne. Lancez <code class="font-mono font-bold">python scraper_bridge.py</code> pour recevoir les captures de l'extension WebtoonSnap.
      </div>`;
    return;
  }

  if (!state.capturesList.length) {
    grid.innerHTML = `
      <div class="col-span-full p-8 text-center rounded-2xl bg-slate-100 dark:bg-slate-950/60 border border-dashed border-slate-300 dark:border-slate-700 text-xs text-slate-500">
        Aucune capture reçue de l'extension WebtoonSnap. Dans l'extension, cochez <strong>"Send images to Local Python Server"</strong> puis lancez un chapitre.
      </div>`;
    return;
  }

  const filterMode = $("capturesDatasetFilter")?.value || "all";
  const visibleCaptures = state.capturesList.filter((ch) => {
    if (filterMode === "in") return Boolean(ch.in_dataset);
    if (filterMode === "not_in") return !ch.in_dataset;
    return true;
  });

  if (!visibleCaptures.length) {
    grid.innerHTML = `<div class="col-span-full p-8 text-center rounded-2xl bg-slate-100 dark:bg-slate-950/60 border border-dashed border-slate-300 dark:border-slate-700 text-xs text-slate-500">Aucune capture ne correspond à ce filtre.</div>`;
    return;
  }

  // Group chapters by Manhwa Series and sort chapters descending (latest first, like a manga site)
  const groups = new Map();
  for (const ch of visibleCaptures) {
    const seriesName = _extractManhwaSeries(ch);
    if (!groups.has(seriesName)) groups.set(seriesName, []);
    groups.get(seriesName).push(ch);
  }
  for (const list of groups.values()) {
    list.sort((a, b) => _extractChapterNum(b) - _extractChapterNum(a));
  }

  if (state.selectedManhwaSeries && !groups.has(state.selectedManhwaSeries)) {
    state.selectedManhwaSeries = null;
  }

  grid.innerHTML = "";

  // LEVEL 1: Manga-Site Poster Library Grid (2:3 vertical posters + latest 2 chapter pills)
  if (!state.selectedManhwaSeries) {
    for (const [seriesName, chapters] of groups.entries()) {
      const firstCh = chapters[0];
      const coverUrl = firstCh.cover_url ? `${BRIDGE_BASE}${firstCh.cover_url}` : "";
      const latestTwo = chapters.slice(0, 2);
      const lang = firstCh.lang || "auto";

      const card = document.createElement("div");
      card.className = "group flex flex-col rounded-2xl overflow-hidden bg-white dark:bg-slate-950 border border-slate-200 dark:border-slate-800 hover:border-indigo-500 hover:shadow-xl hover:shadow-indigo-500/10 transition";

      const coverHtml = coverUrl
        ? `<img src="${escapeHtml(coverUrl)}" alt="${escapeHtml(seriesName)}" class="w-full h-full object-cover object-top bg-slate-900 group-hover:scale-[1.04] transition-transform duration-300" loading="lazy" />`
        : `<div class="w-full h-full bg-slate-800 flex items-center justify-center text-slate-500 text-xs">Sans aperçu</div>`;

      const chapterPillsHtml = latestTwo
        .map((c) => {
          const lbl = _extractChapterLabel(c);
          const statusDot = c.has_typeset
            ? `<span class="px-1.5 py-0.5 rounded bg-emerald-500/20 text-emerald-400 text-[9px] font-extrabold">AR</span>`
            : c.has_ocr
              ? `<span class="px-1.5 py-0.5 rounded bg-violet-500/20 text-violet-400 text-[9px] font-extrabold">OCR</span>`
              : `<span class="px-1.5 py-0.5 rounded bg-rose-500/20 text-rose-400 text-[9px] font-extrabold">NEW</span>`;
          return `
            <button type="button" data-cap-open="${escapeHtml(c.folder)}" title="${escapeHtml(c.title || c.folder)}"
              class="w-full flex items-center justify-between gap-1.5 px-2.5 py-1.5 rounded-lg bg-slate-100 dark:bg-slate-900 hover:bg-indigo-600 hover:text-white text-[11px] font-bold transition cursor-pointer">
              ${statusDot}
              <span class="font-mono">Ch. ${escapeHtml(lbl)}</span>
            </button>`;
        })
        .join("");

      card.innerHTML = `
        <div data-manhwa-open="${escapeHtml(seriesName)}" class="relative aspect-[2/3] w-full overflow-hidden bg-slate-900 cursor-pointer">
          ${coverHtml}
          <div class="absolute inset-x-0 bottom-0 h-16 bg-gradient-to-t from-black/80 via-black/30 to-transparent pointer-events-none"></div>
          <span class="absolute top-2 left-2 px-2 py-0.5 rounded-md bg-indigo-600/90 text-white text-[10px] font-extrabold uppercase shadow">
            ${escapeHtml(lang)}
          </span>
          <span class="absolute top-2 right-2 px-2 py-0.5 rounded-md bg-slate-950/85 text-white text-[10px] font-bold shadow">
            ${chapters.length} ch
          </span>
        </div>
        <div class="p-3 flex-1 flex flex-col justify-between gap-2.5">
          <h3 data-manhwa-open="${escapeHtml(seriesName)}" title="${escapeHtml(seriesName)}"
            class="text-xs sm:text-sm font-extrabold leading-snug line-clamp-2 cursor-pointer hover:text-indigo-400 transition">
            ${escapeHtml(seriesName)}
          </h3>
          <div class="space-y-1.5">
            ${chapterPillsHtml}
          </div>
        </div>`;
      grid.appendChild(card);
    }
    if (window.lucide) window.lucide.createIcons({ nodes: [grid] });
    return;
  }

  // LEVEL 2: Selected Manhwa -> All its Chapters
  const selectedChapters = groups.get(state.selectedManhwaSeries) || [];
  const header = document.createElement("div");
  header.className = "col-span-full flex flex-wrap items-center justify-between gap-3 px-4 py-3 rounded-2xl bg-indigo-500/10 border border-indigo-500/25";
  header.innerHTML = `
    <div class="flex items-center gap-3 min-w-0">
      <button type="button" data-manhwa-back="1" class="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-xs font-bold bg-slate-900 hover:bg-indigo-600 text-white cursor-pointer transition">
        <i data-lucide="arrow-left" class="w-3.5 h-3.5"></i>
        <span>Tous les Manhwas</span>
      </button>
      <div class="min-w-0">
        <p class="text-sm font-extrabold truncate">${escapeHtml(state.selectedManhwaSeries)}</p>
        <p class="text-[11px] text-slate-400">${selectedChapters.length} ${selectedChapters.length > 1 ? "chapitres" : "chapitre"}</p>
      </div>
    </div>`;
  grid.appendChild(header);

  for (const ch of selectedChapters) {
    const card = document.createElement("div");
    const isActive = state.activeCaptureFolder === ch.folder;
    card.className = `relative rounded-2xl overflow-hidden bg-slate-50 dark:bg-slate-950 border transition ${
      isActive ? "border-indigo-500 ring-2 ring-indigo-500/25" : "border-slate-200 dark:border-slate-800 hover:border-indigo-400/60"
    }`;
    const coverUrl = ch.cover_url ? `${BRIDGE_BASE}${ch.cover_url}` : "";
    const coverHtml = coverUrl
      ? `<img src="${escapeHtml(coverUrl)}" alt="" class="w-full h-36 object-cover object-top bg-slate-900" loading="lazy" />`
      : `<div class="w-full h-36 bg-slate-800 flex items-center justify-center text-slate-500 text-xs">Sans aperçu</div>`;
    card.innerHTML = `
      <label class="absolute top-2 left-2 z-10 inline-flex items-center px-2 py-1 rounded-lg bg-slate-950/80 border border-slate-700 cursor-pointer">
        <input type="checkbox" class="cap-select-cb w-3.5 h-3.5 accent-violet-500 cursor-pointer" value="${escapeHtml(ch.folder)}" />
      </label>
      ${ch.in_dataset ? `<span class="absolute top-2 right-2 z-10 px-2 py-0.5 rounded-lg bg-emerald-600 text-white text-[10px] font-extrabold shadow">Dataset ✓</span>` : ""}
      ${coverHtml}
      <div class="p-3 space-y-2">
        <p class="text-xs font-bold truncate" title="${escapeHtml(ch.title)}">Ch. ${escapeHtml(_extractChapterLabel(ch))} — ${escapeHtml(ch.title || ch.folder)}</p>
        <div class="flex flex-wrap items-center gap-1.5 text-[10px] font-semibold">
          <span class="px-2 py-0.5 rounded-lg bg-slate-200 dark:bg-slate-800">${ch.image_count} imgs</span>
          ${ch.has_ocr ? `<span class="px-2 py-0.5 rounded-lg bg-violet-500/15 text-violet-500">OCR ✓</span>` : ""}
          ${ch.has_translation ? `<span class="px-2 py-0.5 rounded-lg bg-emerald-500/15 text-emerald-500">AR ✓</span>` : ""}
          ${ch.has_typeset ? `<span class="px-2 py-0.5 rounded-lg bg-fuchsia-500/15 text-fuchsia-400">Typeset ✓</span>` : ""}
        </div>
        <div class="flex items-center gap-1.5 pt-1">
          <button type="button" data-cap-open="${escapeHtml(ch.folder)}"
            class="flex-1 px-2.5 py-1.5 rounded-xl text-[11px] font-bold bg-indigo-600 hover:bg-indigo-500 text-white cursor-pointer transition">
            Ouvrir
          </button>
          <button type="button" data-cap-collect="${escapeHtml(ch.folder)}" data-cap-lang="${escapeHtml(ch.lang || "korean")}" title="Ajouter au Dataset OCR"
            class="px-2 py-1.5 rounded-xl text-[11px] font-bold bg-emerald-500/15 text-emerald-500 hover:bg-emerald-600 hover:text-white cursor-pointer transition">
            +DS
          </button>
          <button type="button" data-cap-del="${escapeHtml(ch.folder)}" title="Supprimer"
            class="p-1.5 rounded-xl bg-slate-200/80 dark:bg-slate-800 hover:bg-rose-500 hover:text-white text-slate-500 cursor-pointer transition">
            <i data-lucide="trash-2" class="w-3.5 h-3.5"></i>
          </button>
        </div>
      </div>`;
    grid.appendChild(card);
  }
  if (window.lucide) window.lucide.createIcons({ nodes: [grid] });
}

export function renderWorkspace() {
  const hasAny = state.images.length > 0;
  $("emptyState").classList.toggle("hidden", hasAny);
  $("workspaceBar").classList.toggle("hidden", !hasAny);

  const ocrGroup = $("capturePipelineActions");
  if (ocrGroup) ocrGroup.classList.toggle("hidden", !state.activeCaptureFolder);
  const saveWsBtn = $("btnSaveWorkspace");
  if (saveWsBtn) saveWsBtn.classList.toggle("hidden", !hasAny || Boolean(state.activeCaptureFolder));

  const dbgToggle = $("btnToggleDebug");
  if (dbgToggle) {
    const hasDbg = state.images.some((i) => i.debugUrl);
    dbgToggle.classList.toggle("hidden", !hasDbg);
    dbgToggle.classList.toggle("bg-violet-600", state.showDebugBoxes);
    dbgToggle.classList.toggle("text-white", state.showDebugBoxes);
  }
  const trToggle = $("btnToggleTranslated");
  if (trToggle) {
    const hasTr = state.images.some((i) => i.translatedUrl);
    trToggle.classList.toggle("hidden", !hasTr);
    trToggle.classList.toggle("bg-emerald-600", state.showTranslated);
    trToggle.classList.toggle("text-white", state.showTranslated);
    trToggle.textContent = state.showTranslated ? "AR ✓ (Maintenir: Orig)" : "Voir AR";
  }

  if (!hasAny) {
    $("view-grid").classList.add("hidden");
    $("view-webtoon").classList.add("hidden");
    $("view-reader").classList.add("hidden");
    $("view-bubbles").classList.add("hidden");
    stopAutoScroll();
    return;
  }

  const visible = getVisibleImages();
  const filteredCount = state.images.length - state.images.filter((i) => !i.filteredByHeuristic && !(i.width > 0 && i.width < state.minWidth)).length;
  const selectedCount = visible.filter((i) => i.selected).length;

  $("chapterTitleBadge").textContent = state.chapterTitle;
  $("statsCount").textContent = `${visible.length} imgs • ${selectedCount} sél.`;
  $("statsFiltered").textContent = `${filteredCount} filtrées`;
  $("statsFiltered").classList.toggle("hidden", filteredCount === 0);

  $("view-grid").classList.toggle("hidden", state.viewMode !== "grid");
  $("view-webtoon").classList.toggle("hidden", state.viewMode !== "webtoon");
  $("view-reader").classList.toggle("hidden", state.viewMode !== "reader");
  $("view-bubbles").classList.toggle("hidden", state.viewMode !== "bubbles");

  if (state.viewMode !== "webtoon") stopAutoScroll();

  if (state.viewMode === "grid") renderGridView(visible);
  else if (state.viewMode === "webtoon") renderWebtoonView(visible);
  else if (state.viewMode === "reader") renderReaderView(visible);
  else if (state.viewMode === "bubbles") renderBubblesView();

  if (window.lucide) window.lucide.createIcons();
}

function updateWorkspaceStatsOnly() {
  const visible = getVisibleImages();
  const filteredCount = state.images.length - state.images.filter((i) => !i.filteredByHeuristic && !(i.width > 0 && i.width < state.minWidth)).length;
  const selectedCount = visible.filter((i) => i.selected).length;
  $("statsCount").textContent = `${visible.length} imgs • ${selectedCount} sél.`;
  $("statsFiltered").textContent = `${filteredCount} filtrées`;
  $("statsFiltered").classList.toggle("hidden", filteredCount === 0);
}

function renderGridView(visible) {
  const container = $("view-grid");
  container.innerHTML = "";
  if (!visible.length) {
    container.innerHTML = `<div class="col-span-full p-10 text-center rounded-2xl bg-slate-100 dark:bg-slate-900 text-xs text-slate-500">Toutes les images sont masquées par les filtres.</div>`;
    return;
  }
  visible.forEach((imgObj, visIdx) => {
    const realIdx = state.images.findIndex((x) => x.id === imgObj.id);
    const pageNum = String(visIdx + 1).padStart(2, "0");
    const isFiltered = imgObj.filteredByHeuristic || (imgObj.width > 0 && imgObj.width < state.minWidth);

    const card = document.createElement("div");
    card.className = `group relative rounded-2xl overflow-hidden bg-white dark:bg-slate-900 border-2 transition shadow-sm hover:shadow-xl ${
      imgObj.selected ? "border-indigo-500/80" : "border-slate-200 dark:border-slate-800 opacity-70"
    }`;
    card.innerHTML = `
      <div class="absolute top-2 inset-x-2 z-10 flex items-center justify-between gap-1">
        <label class="inline-flex items-center gap-1.5 px-2 py-1 rounded-xl bg-slate-950/75 backdrop-blur-md text-white text-[11px] font-bold cursor-pointer">
          <input type="checkbox" data-action="toggle" data-id="${imgObj.id}" ${imgObj.selected ? "checked" : ""} class="w-3.5 h-3.5 accent-indigo-500 cursor-pointer" />
          <span>#${pageNum}</span>
        </label>
        ${isFiltered ? `<span class="px-2 py-0.5 rounded-lg bg-amber-500 text-slate-950 text-[10px] font-extrabold">Filtrée</span>` : ""}
      </div>
      <div class="aspect-[3/4] bg-slate-100 dark:bg-slate-950 overflow-hidden cursor-zoom-in relative" data-action="lightbox" data-visidx="${visIdx}">
        <img alt="Page ${pageNum}" loading="lazy" class="w-full h-full object-cover object-top group-hover:scale-[1.03] transition-transform duration-300" />
        <span class="dims-badge absolute bottom-2 right-2 px-2 py-0.5 rounded-lg bg-slate-950/75 text-[10px] font-mono text-slate-200">
          ${imgObj.width ? `${imgObj.width}×${imgObj.height}` : "..."}
        </span>
      </div>
      <div class="p-2 flex items-center justify-between bg-slate-50 dark:bg-slate-900 border-t border-slate-100 dark:border-slate-800">
        <div class="flex items-center gap-1">
          <button type="button" data-action="move-up" data-idx="${realIdx}" class="p-1.5 rounded-lg hover:bg-slate-200 dark:hover:bg-slate-800 cursor-pointer ${realIdx === 0 ? "opacity-30 pointer-events-none" : ""}"><i data-lucide="chevron-left" class="w-3.5 h-3.5"></i></button>
          <button type="button" data-action="move-down" data-idx="${realIdx}" class="p-1.5 rounded-lg hover:bg-slate-200 dark:hover:bg-slate-800 cursor-pointer ${realIdx === state.images.length - 1 ? "opacity-30 pointer-events-none" : ""}"><i data-lucide="chevron-right" class="w-3.5 h-3.5"></i></button>
        </div>
        <div class="flex items-center gap-1">
          <button type="button" data-action="download-one" data-id="${imgObj.id}" data-num="${pageNum}" class="p-1.5 rounded-lg hover:bg-emerald-500/15 hover:text-emerald-500 text-slate-500 cursor-pointer"><i data-lucide="download" class="w-3.5 h-3.5"></i></button>
          <button type="button" data-action="delete" data-id="${imgObj.id}" class="p-1.5 rounded-lg hover:bg-rose-500/15 hover:text-rose-500 text-slate-500 cursor-pointer"><i data-lucide="trash-2" class="w-3.5 h-3.5"></i></button>
        </div>
      </div>`;
    const imgEl = card.querySelector("img");
    attachImageAutoFallback(imgEl, imgObj);
    imgEl.addEventListener("load", () => {
      if (imgEl.src.includes("placehold.co")) return;
      if (!imgObj.width && imgEl.naturalWidth > 0) {
        imgObj.width = imgEl.naturalWidth;
        imgObj.height = imgEl.naturalHeight;
        const badge = card.querySelector(".dims-badge");
        if (badge) badge.textContent = `${imgObj.width}×${imgObj.height}`;
        if (imgObj.width < state.minWidth && !state.showFiltered) {
          imgObj.selected = false;
          card.classList.add("hidden");
          updateWorkspaceStatsOnly();
        }
      }
    });
    container.appendChild(card);
  });
}

function renderWebtoonView(visible) {
  const container = $("webtoonContainer");
  container.innerHTML = "";
  container.style.width = `${state.webtoonWidth}%`;
  container.className = `flex flex-col items-center rounded-2xl overflow-hidden shadow-2xl bg-slate-950 transition-all ${
    state.webtoonGap ? "gap-4 bg-transparent shadow-none" : "gap-0"
  }`;
  visible.forEach((imgObj, i) => {
    const img = document.createElement("img");
    img.alt = `Planche ${i + 1}`;
    img.loading = "lazy";
    attachImageAutoFallback(img, imgObj);
    img.className = `w-full h-auto block select-none ${state.webtoonGap ? "rounded-xl shadow-lg" : ""}`;
    container.appendChild(img);
  });
}

export function renderReaderView(visible) {
  if (!visible.length) return;
  state.readerIndex = Math.max(0, Math.min(state.readerIndex, visible.length - 1));
  const current = visible[state.readerIndex];
  const img = $("readerImg");
  attachImageAutoFallback(img, current);
  img.style.transform = `scale(${state.readerZoom / 100})`;
  $("readerPageIndicator").textContent = `${state.readerIndex + 1} / ${visible.length}`;
  $("sliderReaderPage").max = visible.length;
  $("sliderReaderPage").value = state.readerIndex + 1;
  $("readerZoomLabel").textContent = `${state.readerZoom}%`;
}

function renderBubblesView() {
  const container = $("view-bubbles");
  const pages = state.translatedPages || state.ocrPages;
  if (!pages || !pages.length) {
    container.innerHTML = `
      <div class="p-10 text-center rounded-3xl bg-white dark:bg-slate-900 border border-dashed border-slate-300 dark:border-slate-700 space-y-2">
        <p class="text-sm font-bold">Aucun résultat OCR pour ce chapitre.</p>
        <p class="text-xs text-slate-500">Enregistrez dans l'espace de travail ou ouvrez une capture, puis cliquez sur <strong>Lancer OCR</strong>.</p>
      </div>`;
    return;
  }

  const flaggedTotal = pages.reduce(
    (acc, p) => acc + (p.bubbles || []).filter((b) => b.needs_review).length,
    0
  );

  let html = `
    <div class="flex flex-wrap items-center justify-between gap-3 px-4 py-3 rounded-2xl bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 text-xs">
      <div class="flex items-center gap-3">
        <span class="font-bold">Éditeur de bulles &amp; Collecte Dataset OCR</span>
        ${flaggedTotal > 0 ? `<span class="px-2 py-0.5 rounded-lg bg-amber-500/15 text-amber-400 font-bold">${flaggedTotal} à vérifier</span>` : `<span class="px-2 py-0.5 rounded-lg bg-emerald-500/15 text-emerald-400 font-bold">0 signalée</span>`}
      </div>
      <div class="flex flex-wrap items-center gap-3">
        ${state.activeCaptureFolder ? `
          <button id="btnCollectChapterDataset" type="button" class="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-[11px] font-bold bg-indigo-600 hover:bg-indigo-500 text-white cursor-pointer">
            + Tout le chapitre → Dataset OCR
          </button>` : ""}
        <label class="inline-flex items-center gap-1.5 cursor-pointer select-none">
          <input id="chkFilterFlagged" type="checkbox" ${state.filterFlaggedOnly ? "checked" : ""} class="w-3.5 h-3.5 accent-amber-500" />
          <span class="text-slate-400">Afficher signalées uniquement</span>
        </label>
      </div>
    </div>`;

  pages.forEach((page, pIdx) => {
    const allBubbles = page.bubbles || [];
    const visibleBubbles = state.filterFlaggedOnly
      ? allBubbles.map((b, bi) => ({ b, bi })).filter(({ b }) => b.needs_review)
      : allBubbles.map((b, bi) => ({ b, bi }));

    const fname = (page.image || "").split(/[/\\]/).pop();
    const imgObj = state.images[pIdx];
    let imgSrc = "";
    if (imgObj) {
      if (state.showTranslated && imgObj.translatedUrl) imgSrc = `${BRIDGE_BASE}${imgObj.translatedUrl}`;
      else if (state.showDebugBoxes && imgObj.debugUrl) imgSrc = `${BRIDGE_BASE}${imgObj.debugUrl}`;
      else imgSrc = `${BRIDGE_BASE}${imgObj.url}`;
    } else if (state.activeCaptureFolder && fname) {
      imgSrc = `${BRIDGE_BASE}/captures/${state.activeCaptureFolder}/${fname}`;
    }

    html += `
      <div class="rounded-3xl bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 overflow-hidden shadow-lg">
        <div class="px-5 py-3 bg-slate-50 dark:bg-slate-950/60 border-b border-slate-200 dark:border-slate-800 flex flex-wrap items-center justify-between gap-2 text-xs">
          <span class="font-bold">Page ${pIdx + 1} — <span class="font-mono text-indigo-500">${escapeHtml(fname)}</span></span>
          <div class="flex items-center gap-2">
            <span class="px-2 py-0.5 rounded-lg bg-violet-500/15 text-violet-400 font-bold">${allBubbles.length} bulles • ${page.time_sec || 0}s</span>
            ${state.activeCaptureFolder ? `
              <button type="button" data-page-retypeset="${pIdx}" class="px-2.5 py-1 rounded-lg text-[11px] font-bold bg-emerald-600 hover:bg-emerald-500 text-white cursor-pointer">
                Sauver &amp; Re-Typeset Page
              </button>` : ""}
          </div>
        </div>
        <div class="grid grid-cols-1 lg:grid-cols-12 gap-4 p-4">
          <div class="lg:col-span-5 bg-slate-950 rounded-2xl overflow-hidden flex items-start justify-center max-h-[600px] overflow-y-auto">
            ${imgSrc ? `<img id="bubblePageImg_${pIdx}" src="${escapeHtml(imgSrc)}" alt="${escapeHtml(fname)}" class="w-full h-auto" loading="lazy" />` : `<div class="p-8 text-xs text-slate-500">Aperçu indisponible</div>`}
          </div>
          <div class="lg:col-span-7 space-y-2.5 max-h-[600px] overflow-y-auto pr-1">
            ${visibleBubbles.length === 0 ? `<p class="text-xs text-slate-500 p-4">Aucune bulle à afficher.</p>` : ""}
            ${visibleBubbles.map(({ b, bi }) => {
              const arText = b.translation || b.translated || b.ar || "";
              return `
              <div class="bubble-card p-3 rounded-2xl border space-y-1.5 ${b.needs_review ? "bg-amber-500/5 border-amber-500/40" : "bg-slate-50 dark:bg-slate-950 border-slate-200 dark:border-slate-800"}">
                <div class="flex items-center justify-between text-[10px] font-mono text-slate-400">
                  <div class="flex items-center gap-2">
                    <span class="font-bold text-indigo-400">#${b.id ?? bi + 1} • ${escapeHtml(b.script || "?")}</span>
                    <span>score ${Number(b.avg_score || 0).toFixed(2)}</span>
                    ${b.needs_review ? `<span class="px-1.5 py-0.5 rounded bg-amber-500 text-slate-950 font-extrabold">À vérifier</span>` : ""}
                  </div>
                  <div class="flex items-center gap-1.5">
                    ${state.activeCaptureFolder ? `
                      <button type="button" data-bubble-collect="${pIdx}:${bi}" title="Ajouter ce crop + texte OCR au dataset d'entraînement" class="px-2 py-0.5 rounded bg-indigo-500/15 text-indigo-400 hover:bg-indigo-600 hover:text-white font-bold cursor-pointer">
                        + Dataset
                      </button>` : ""}
                    <button type="button" data-bubble-del="${pIdx}:${bi}" title="Supprimer cette bulle (SFX / faux positif)" class="px-2 py-0.5 rounded bg-rose-500/15 text-rose-400 hover:bg-rose-500 hover:text-white cursor-pointer">
                      Supprimer
                    </button>
                  </div>
                </div>
                <input type="text" data-bubble-src-edit="${pIdx}:${bi}" value="${escapeHtml(b.text || "")}" placeholder="Texte OCR (Ground Truth)..."
                  class="w-full text-xs font-medium text-slate-800 dark:text-slate-100 bg-white dark:bg-slate-900/70 border border-slate-200 dark:border-slate-800 rounded-lg px-2.5 py-1.5 focus:outline-none focus:ring-2 focus:ring-indigo-500" />
                <textarea dir="rtl" rows="2" data-bubble-edit="${pIdx}:${bi}" placeholder="Traduction arabe..."
                  class="w-full text-sm font-semibold text-emerald-700 dark:text-emerald-300 bg-white dark:bg-slate-900 border border-slate-300 dark:border-slate-700 rounded-xl px-3 py-2 focus:outline-none focus:ring-2 focus:ring-emerald-500 resize-y">${escapeHtml(arText)}</textarea>
              </div>`;
            }).join("")}
          </div>
        </div>
      </div>`;
  });
  container.innerHTML = html;
}

export function startAutoScroll() {
  if (state.autoScrollActive) return;
  state.autoScrollActive = true;
  $("autoScrollLabel").textContent = "Pause";
  const step = () => {
    if (!state.autoScrollActive) return;
    const speed = Number($("selectScrollSpeed").value) || 2;
    window.scrollBy(0, speed);
    if (window.innerHeight + window.scrollY >= document.body.offsetHeight - 2) {
      stopAutoScroll();
      return;
    }
    state.autoScrollRaf = requestAnimationFrame(step);
  };
  state.autoScrollRaf = requestAnimationFrame(step);
}

export function stopAutoScroll() {
  state.autoScrollActive = false;
  if (state.autoScrollRaf) cancelAnimationFrame(state.autoScrollRaf);
  const lbl = $("autoScrollLabel");
  if (lbl) lbl.textContent = "Auto-Scroll";
}

export function openLightbox(visIdx) {
  const visible = getVisibleImages();
  if (!visible.length) return;
  state.lightboxIndex = Math.max(0, Math.min(visIdx, visible.length - 1));
  updateLightboxUI(visible);
  $("modalLightbox").classList.remove("hidden");
}

export function updateLightboxUI(visible) {
  const item = visible[state.lightboxIndex];
  if (!item) return;
  $("lightboxBadge").textContent = `#${String(state.lightboxIndex + 1).padStart(2, "0")} / ${visible.length}`;
  $("lightboxDims").textContent = item.width ? `${item.width}×${item.height}px` : "";
  $("lightboxUrl").textContent = item.isBlob ? "Image locale / générée" : item.url;
  attachImageAutoFallback($("lightboxImg"), item);
}

export function renderHistoryModal() {
  const list = $("historyList");
  list.innerHTML = "";
  if (!state.history.length) {
    list.innerHTML = `<p class="text-center text-xs text-slate-500 py-8">Aucun chapitre dans l'historique.</p>`;
    return;
  }
  state.history.forEach((entry, idx) => {
    const row = document.createElement("div");
    row.className = "p-3 rounded-2xl bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 flex items-center justify-between gap-3";
    row.innerHTML = `
      <div class="min-w-0">
        <p class="text-xs font-bold truncate">${escapeHtml(entry.title)}</p>
        <p class="text-[11px] font-mono text-slate-400 truncate">${escapeHtml(entry.url)}</p>
        <p class="text-[10px] text-indigo-500 font-semibold mt-0.5">${entry.count} images • ${escapeHtml(entry.date)}</p>
      </div>
      <div class="flex items-center gap-1.5 shrink-0">
        <button type="button" data-hist-load="${idx}" class="px-3 py-1.5 rounded-xl text-xs font-bold bg-indigo-600 hover:bg-indigo-500 text-white cursor-pointer">Charger</button>
        <button type="button" data-hist-del="${idx}" class="p-1.5 rounded-xl text-slate-400 hover:text-rose-500 cursor-pointer"><i data-lucide="trash-2" class="w-3.5 h-3.5"></i></button>
      </div>`;
    list.appendChild(row);
  });
  if (window.lucide) window.lucide.createIcons({ nodes: [list] });
}

export function renderDatasetPanel(summary) {
  const grid = $("datasetSamplesGrid");
  const badge = $("datasetCountBadge");
  if (!grid) return;

  const bubblesCount = summary?.total_bubbles || 0;
  const recCount = summary?.rec_samples || 0;
  const detCount = summary?.det_pages || 0;
  const trCount = summary?.translation_pairs || 0;

  if (badge) {
    badge.textContent = recCount;
    badge.classList.toggle("hidden", recCount === 0);
  }
  const sBub = $("statDatasetBubbles");
  const sRec = $("statDatasetRec");
  const sDet = $("statDatasetDet");
  const sTr = $("statDatasetTr");
  const chBox = $("datasetChaptersList");
  if (sBub) sBub.textContent = `${bubblesCount} bulles`;
  if (sRec) sRec.textContent = `${recCount} jomal (rec_gt.txt)`;
  if (sDet) sDet.textContent = `${detCount} pages (det_gt.txt)`;
  if (sTr) sTr.textContent = `${trCount} paires (pairs.jsonl)`;

  if (chBox) {
    const chs = summary?.chapters || [];
    if (!chs.length) {
      chBox.innerHTML = "";
      chBox.classList.add("hidden");
    } else {
      chBox.classList.remove("hidden");
      chBox.innerHTML = chs.map((c) => `
        <div class="px-3 py-2 rounded-xl bg-slate-100 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 flex items-center justify-between gap-3 text-xs">
          <div class="min-w-0">
            <span class="font-bold truncate block">${escapeHtml(c.folder)}</span>
            <span class="text-[10px] text-slate-400">${c.crops} crops • ${c.pages} pages • ${c.tr_pairs} paires AR</span>
          </div>
          <button type="button" data-ds-del-ch="${escapeHtml(c.folder)}" class="px-2 py-1 rounded-lg text-[10px] font-bold bg-rose-500/15 text-rose-400 hover:bg-rose-500 hover:text-white cursor-pointer shrink-0">
            Retirer chapitre
          </button>
        </div>
      `).join("");
    }
  }

  if (!state.bridgeOnline) {
    grid.innerHTML = `<div class="col-span-full p-6 rounded-2xl bg-amber-500/10 border border-amber-500/25 text-xs text-amber-400">Bridge Python hors ligne.</div>`;
    return;
  }

  const samples = summary?.samples || [];
  if (!samples.length) {
    grid.innerHTML = `
      <div class="col-span-full p-8 text-center rounded-2xl bg-slate-100 dark:bg-slate-950/60 border border-dashed border-slate-300 dark:border-slate-700 text-xs text-slate-500">
        Aucun échantillon OCR collecté dans <code>data/training_dataset/</code>. Ouvrez un chapitre dans <strong>Bulles OCR</strong>, corrigez le texte si besoin, puis cliquez sur <strong>+ Dataset</strong> ou <strong>+ Tout le chapitre → Dataset OCR</strong>.
      </div>`;
    return;
  }

  grid.innerHTML = samples.map((s) => `
    <div class="p-3 rounded-2xl bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 space-y-2">
      <div class="h-24 bg-slate-900 rounded-xl overflow-hidden flex items-center justify-center p-1">
        <img src="${escapeHtml(BRIDGE_BASE + s.crop_url)}" alt="" class="max-h-full max-w-full object-contain" loading="lazy" />
      </div>
      <div class="flex items-center justify-between text-[10px] font-mono text-slate-400">
        <span class="uppercase font-bold text-indigo-400">${escapeHtml(s.script || "?")} • ${Number(s.score || 0).toFixed(2)}</span>
        <span class="truncate max-w-[130px]" title="${escapeHtml(s.folder)}">${escapeHtml(s.folder)}</span>
      </div>
      <input type="text" data-ds-text="${escapeHtml(s.id)}" value="${escapeHtml(s.text || "")}"
        class="w-full px-2.5 py-1.5 rounded-lg text-xs bg-white dark:bg-slate-900 border border-slate-300 dark:border-slate-700" placeholder="OCR Ground Truth" />
      <input type="text" dir="rtl" data-ds-ar="${escapeHtml(s.id)}" value="${escapeHtml(s.translation || "")}"
        class="w-full px-2.5 py-1.5 rounded-lg text-xs bg-white dark:bg-slate-900 border border-slate-300 dark:border-slate-700 text-emerald-400" placeholder="الترجمة (اختياري)" />
      <div class="flex items-center justify-end gap-1.5">
        <button type="button" data-ds-save="${escapeHtml(s.id)}" class="px-2.5 py-1 rounded-lg text-[11px] font-bold bg-emerald-600 hover:bg-emerald-500 text-white cursor-pointer">Sauver</button>
        <button type="button" data-ds-del="${escapeHtml(s.id)}" class="px-2 py-1 rounded-lg text-[11px] font-bold bg-rose-500/15 text-rose-400 hover:bg-rose-500 hover:text-white cursor-pointer">Suppr.</button>
      </div>
    </div>
  `).join("");
}
