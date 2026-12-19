import { parseChapterSpec, detectMangaAndChapter, parseImagesFromSource, extractMangaDexChapterById } from "./extractor.js";
import { extractViaLocalBridge, fetchResilient, isCloudflareChallenge } from "./api.js";

const $ = (id) => document.getElementById(id);

const queue = [];
let loadedPickerChapters = []; // [{ chapter, title, url, mdId? }]
let running = false;
let stopRequested = false;

function escapeHtml(str) {
  return String(str || "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

function log(msg, level = "info") {
  const colors = { info: "text-slate-300", ok: "text-emerald-400", warn: "text-amber-400", err: "text-rose-400" };
  const row = document.createElement("div");
  row.className = colors[level] || colors.info;
  row.textContent = `[${new Date().toLocaleTimeString()}] ${msg}`;
  $("logBox").appendChild(row);
  $("logBox").scrollTop = $("logBox").scrollHeight;
}

function resolveChapterUrl(baseUrl, ch) {
  let url = baseUrl.trim();
  if (!/^https?:\/\//i.test(url)) url = "https://" + url;
  if (!ch) return url;
  if (/\{ch(?:apter)?\}/i.test(url)) return url.replace(/\{ch(?:apter)?\}/gi, encodeURIComponent(ch));
  if (/mangadex\.org\/title\//i.test(url)) return url;
  const chapPattern = /(\b(?:chapter|chapitre|ch|ep|episode)[-_\/]?)(\d+(?:\.\d+)?)/i;
  if (chapPattern.test(url)) return url.replace(chapPattern, `$1${ch}`);
  const trailingNum = url.match(/^(.*\/)(\d+(?:\.\d+)?)(\/?)$/);
  if (trailingNum) return `${trailingNum[1]}${ch}${trailingNum[3]}`;
  return `${url.replace(/\/+$/, "")}/chapter-${ch}/`;
}

function renderQueue() {
  $("queueCount").textContent = queue.length;
  $("queueList").innerHTML = queue.length
    ? queue.map((q, idx) => `
        <div class="p-3 rounded-2xl bg-slate-950 border border-slate-800 flex items-center justify-between gap-3 text-xs">
          <div class="min-w-0">
            <p class="font-bold truncate">${escapeHtml(q.series)} <span class="text-indigo-400 uppercase">[${escapeHtml(q.lang)}]</span></p>
            <p class="text-[11px] text-slate-400 truncate">${q.chapters.length} chapitres: ${escapeHtml(q.chapters.map((c) => (typeof c === "object" ? c.chapter : c)).join(", "))}</p>
            <p class="text-[10px] font-mono ${q.status === "done" ? "text-emerald-400" : q.status === "running" ? "text-amber-400" : "text-slate-500"}">${escapeHtml(q.statusText || q.status)}</p>
          </div>
          ${!running ? `<button type="button" data-q-del="${idx}" class="px-2 py-1 rounded-lg bg-rose-500/15 text-rose-400 cursor-pointer shrink-0">Suppr.</button>` : ""}
        </div>
      `).join("")
    : `<p class="text-xs text-slate-500 py-6 text-center">Ajoutez un ou plusieurs manhwas ci-dessus.</p>`;
}

async function loadArchives() {
  try {
    const resp = await fetch("/api/auto-collector/list");
    const data = await resp.json();
    $("statArchives").textContent = `${data.total_archives || 0} chapitres`;
    $("statDisk").textContent = `${data.total_mb || 0} MB`;
    const items = data.items || [];
    $("archivesGrid").innerHTML = items.length
      ? items.map((it) => `
          <div class="p-3 rounded-2xl bg-slate-950 border border-slate-800 space-y-2 text-xs">
            <div class="flex items-center justify-between">
              <span class="font-bold text-indigo-400 truncate">${escapeHtml(it.series)}</span>
              <span class="px-1.5 py-0.5 rounded bg-slate-800 text-[10px] uppercase">${escapeHtml(it.lang)}</span>
            </div>
            <p class="font-semibold truncate">${escapeHtml(it.filename)} — ${it.total_bubbles} bulles</p>
            <p class="text-[11px] text-slate-400">${it.total_pages} pages • <strong>${it.size_mb} MB</strong></p>
            <div class="flex items-center gap-1.5 pt-1">
              <a href="${escapeHtml(it.download_url)}" class="flex-1 text-center py-1.5 rounded-xl font-bold bg-emerald-600 hover:bg-emerald-500 text-white">Télécharger</a>
              <button type="button" data-arc-del="${escapeHtml(it.series)}/${escapeHtml(it.filename)}" class="px-2.5 py-1.5 rounded-xl bg-rose-500/15 text-rose-400 hover:bg-rose-500 hover:text-white cursor-pointer">Suppr.</button>
            </div>
          </div>
        `).join("")
      : `<p class="text-xs text-slate-500 col-span-full py-6 text-center">Aucune archive compressée pour le moment.</p>`;
  } catch (err) {
    log(`Erreur liste archives: ${err.message}`, "err");
  }
}

async function extractChapterUrls(job, chItem, engine) {
  if (typeof chItem === "object" && chItem.mdId) {
    const md = await extractMangaDexChapterById(chItem.mdId, engine === "local" ? "auto" : engine);
    return { title: md.title, urls: md.urls, targetUrl: `https://mangadex.org/chapter/${chItem.mdId}`, chNum: chItem.chapter };
  }
  const chStr = typeof chItem === "object" ? chItem.chapter : String(chItem);
  const targetUrl = (typeof chItem === "object" && chItem.url) ? chItem.url : resolveChapterUrl(job.url, chStr);

  if (engine === "local" || engine === "auto") {
    const data = await extractViaLocalBridge(targetUrl);
    if (isCloudflareChallenge(data.html)) throw new Error("Cloudflare détecté");
    let urls = [];
    if (Array.isArray(data.dom_images) && data.dom_images.length >= 2) urls = data.dom_images.map((i) => (typeof i === "string" ? i : i?.url)).filter(Boolean);
    else if (Array.isArray(data.intercepted_images) && data.intercepted_images.length >= 2) urls = data.intercepted_images;
    else urls = parseImagesFromSource(data.html || "", data.url || targetUrl).urls;
    return { title: data.title || `Ch.${chStr}`, urls, targetUrl, chNum: chStr };
  }
  const html = await fetchResilient(targetUrl, { engine });
  const parsed = parseImagesFromSource(html, targetUrl);
  return { title: parsed.title, urls: parsed.urls, targetUrl, chNum: chStr };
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
        resolve(event.data.chapters);
      } else {
        reject(new Error(event.data.error || "Extension found 0 chapters"));
      }
    }

    window.addEventListener("message", onMsg);
    window.postMessage({ type: "SCANFLOW_EXT_FETCH_CHAPTERS", payload: { url, requestId } }, "*");
  });
}

async function fetchChaptersListForUrl(url) {
  const mdMatch = url.match(/mangadex\.org\/title\/([a-f0-9-]{36})/i);
  if (mdMatch) {
    let offset = 0;
    const allChs = [];
    while (true) {
      const feedUrl = `https://api.mangadex.org/manga/${mdMatch[1]}/feed?limit=100&offset=${offset}&order[chapter]=asc&contentRating[]=safe&contentRating[]=suggestive&contentRating[]=erotica`;
      const feedJson = await fetchResilient(feedUrl, { engine: "auto", tryDirectFirst: true, expectJson: true });
      const batch = (feedJson?.data || []).filter((c) => !c.attributes?.externalUrl && (c.attributes?.pages || 0) > 0);
      allChs.push(...batch);
      const total = feedJson?.total || 0;
      offset += 100;
      if (offset >= total || (feedJson?.data || []).length === 0) break;
    }
    return allChs.map((c) => {
      const a = c.attributes || {};
      return {
        chapter: String(a.chapter || "?"),
        title: `Ch.${a.chapter || "?"} [${(a.translatedLanguage || "?").toUpperCase()}] (${a.pages}p)`,
        url: `https://mangadex.org/chapter/${c.id}`,
        mdId: c.id
      };
    });
  }
  try {
    const resp = await fetch(`/api/manga/chapters?url=${encodeURIComponent(url)}`);
    const data = await resp.json();
    if (resp.ok && Array.isArray(data.chapters) && data.chapters.length > 0) {
      return data.chapters;
    }
  } catch (err) {
    console.warn("Bridge chapter list failed, trying extension:", err);
  }
  return await fetchChaptersViaExtension(url);
}

function pickSmart6Chapters(rawChapters) {
  // Exclude chapter 0 / 0.0 (prologue) and sort ascending by chapter number
  const valid = rawChapters
    .filter((c) => parseFloat(c.chapter) > 0 || !/^0(?:\.0+)?$/.test(String(c.chapter).trim()))
    .slice()
    .sort((a, b) => (parseFloat(a.chapter) || 0) - (parseFloat(b.chapter) || 0));

  if (valid.length <= 6) return valid;

  const picked = [];
  const usedIdx = new Set();
  const addAt = (idx) => {
    const i = Math.max(0, Math.min(valid.length - 1, idx));
    if (!usedIdx.has(i)) {
      usedIdx.add(i);
      picked.push(valid[i]);
      return true;
    }
    return false;
  };

  // 1. Always Chapter 1 (not 0)
  const idx1 = valid.findIndex((c) => parseFloat(c.chapter) === 1);
  addAt(idx1 >= 0 ? idx1 : 0);

  // 2. Always Chapter 5
  const idx5 = valid.findIndex((c) => parseFloat(c.chapter) === 5);
  addAt(idx5 >= 0 ? idx5 : Math.min(4, valid.length - 1));

  // 3. Divide total chapters by 4 to pick 4 evenly spaced chapters
  const n = valid.length;
  const targets = [
    Math.round(n * 0.25),
    Math.round(n * 0.50),
    Math.round(n * 0.75),
    n - 1
  ];
  for (let t of targets) {
    while (usedIdx.has(t) && t < n - 1) t++;
    while (usedIdx.has(t) && t > 0) t--;
    addAt(t);
  }

  return picked.slice(0, 6);
}

async function loadChaptersForUrl() {
  const url = $("inputUrl").value.trim();
  if (!url) return;
  $("btnLoadChapters").disabled = true;
  $("btnLoadChapters").textContent = "...";
  loadedPickerChapters = [];
  try {
    loadedPickerChapters = await fetchChaptersListForUrl(url);

    const listEl = $("chapterChecklist");
    $("pickerTitle").textContent = `${loadedPickerChapters.length} chapitres trouvés :`;
    $("chapterPickerPanel").classList.remove("hidden");
    listEl.innerHTML = loadedPickerChapters.length
      ? loadedPickerChapters.map((c, idx) => `
          <label class="flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg bg-slate-900 border border-slate-800 hover:border-sky-500/50 cursor-pointer truncate">
            <input type="checkbox" data-pick-idx="${idx}" checked class="w-3.5 h-3.5 accent-sky-500 shrink-0" />
            <span class="truncate" title="${escapeHtml(c.title)}">${escapeHtml(c.title)}</span>
          </label>
        `).join("")
      : `<p class="col-span-full text-slate-400">Aucun chapitre détecté sur cette page.</p>`;
  } catch (err) {
    log(`Erreur chargement chapitres: ${err.message}`, "err");
  } finally {
    $("btnLoadChapters").disabled = false;
    $("btnLoadChapters").textContent = "Chapitres";
  }
}

async function runQueueLoop() {
  if (running || !queue.length) return;
  running = true;
  stopRequested = false;
  $("btnStartQueue").classList.add("hidden");
  $("btnStopQueue").classList.remove("hidden");

  for (const job of queue) {
    if (stopRequested) break;
    if (job.status === "done") continue;
    job.status = "running";
    let okCount = 0;

    for (let i = 0; i < job.chapters.length; i++) {
      if (stopRequested) break;
      const chItem = job.chapters[i];
      const chLabel = typeof chItem === "object" ? chItem.chapter : chItem;
      job.statusText = `Ch.${chLabel} (${i + 1}/${job.chapters.length}) — Extraction & OCR...`;
      renderQueue();
      log(`[${job.series}] Extraction Ch.${chLabel}...`);
      try {
        const { title, urls, targetUrl, chNum } = await extractChapterUrls(job, chItem, job.engine);
        if (!urls.length) {
          log(`[${job.series}] Ch.${chLabel}: 0 images`, "warn");
          continue;
        }
        log(`[${job.series}] Ch.${chLabel}: ${urls.length} imgs → OCR (${job.lang}) + Compression...`);
        const resp = await fetch("/api/auto-collector/process-chapter", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            title,
            url: targetUrl,
            series: job.series,
            chapter: chNum,
            lang: job.lang,
            auto_stitch: job.autoStitch,
            images: urls.map((u) => ({ url: typeof u === "string" ? u : u.url }))
          })
        });
        const res = await resp.json();
        if (!resp.ok) throw new Error(res.detail || `HTTP ${resp.status}`);
        okCount++;
        const mb = (res.zip_bytes / (1024 * 1024)).toFixed(2);
        log(`[${job.series}] Ch.${chLabel} ✓ ${res.total_bubbles} bulles → ${res.filename} (${mb} MB)`, "ok");
        await loadArchives();
      } catch (err) {
        log(`[${job.series}] Ch.${chLabel} ERREUR: ${err.message}`, "err");
      }
    }

    job.status = stopRequested ? "stopped" : "done";
    job.statusText = `${okCount}/${job.chapters.length} chapitres compressés`;
    renderQueue();
  }

  running = false;
  $("btnStartQueue").classList.remove("hidden");
  $("btnStopQueue").classList.add("hidden");
  renderQueue();
}

$("inputUrl").addEventListener("input", () => {
  const det = detectMangaAndChapter($("inputUrl").value.trim());
  if (det.series) {
    $("detectedBadge").textContent = `${det.series}${det.chapter ? ` • Ch.${det.chapter}` : ""}`;
    $("detectedBadge").classList.remove("hidden");
  } else {
    $("detectedBadge").classList.add("hidden");
  }
});

$("btnAddQueue").addEventListener("click", () => {
  const url = $("inputUrl").value.trim();
  const chSpec = $("inputChapters").value.trim();
  if (!url) return;
  const det = detectMangaAndChapter(url);
  const chapters = parseChapterSpec(chSpec, det.chapter ? parseInt(det.chapter, 10) : 1);
  if (!chapters.length) return;
  queue.push({
    series: det.series || "Manga",
    url,
    chapters,
    lang: $("selectLang").value,
    engine: $("selectEngine").value,
    autoStitch: $("chkAutoStitch").checked,
    status: "pending",
    statusText: "En attente"
  });
  $("inputUrl").value = "";
  $("detectedBadge").classList.add("hidden");
  renderQueue();
});

$("btnLoadChapters").addEventListener("click", loadChaptersForUrl);
$("btnPickAll").addEventListener("click", () => document.querySelectorAll("[data-pick-idx]").forEach((c) => (c.checked = true)));
$("btnPickNone").addEventListener("click", () => document.querySelectorAll("[data-pick-idx]").forEach((c) => (c.checked = false)));
$("btnPickFirst10").addEventListener("click", () => {
  document.querySelectorAll("[data-pick-idx]").forEach((c, idx) => (c.checked = idx < 10));
});
$("btnAddPickedChapters").addEventListener("click", () => {
  const url = $("inputUrl").value.trim();
  const det = detectMangaAndChapter(url);
  const picked = [];
  document.querySelectorAll("[data-pick-idx]:checked").forEach((c) => {
    const item = loadedPickerChapters[Number(c.getAttribute("data-pick-idx"))];
    if (item) picked.push(item);
  });
  if (!picked.length) return;
  queue.push({
    series: det.series || "Manga",
    url,
    chapters: picked,
    lang: $("selectLang").value,
    engine: $("selectEngine").value,
    autoStitch: $("chkAutoStitch").checked,
    status: "pending",
    statusText: `${picked.length} chapitres sélectionnés`
  });
  $("chapterPickerPanel").classList.add("hidden");
  $("inputUrl").value = "";
  $("detectedBadge").classList.add("hidden");
  renderQueue();
});

$("btnSmartSample6").addEventListener("click", async () => {
  const urls = ($("multiMangaUrls").value || "")
    .split(/[\r\n]+/)
    .map((u) => u.trim())
    .filter((u) => /^https?:\/\//i.test(u));
  if (!urls.length) return;

  $("btnSmartSample6").disabled = true;
  $("btnSmartSample6").textContent = "Analyse...";
  try {
    for (const url of urls) {
      const det = detectMangaAndChapter(url);
      const series = det.series || "Manga";
      log(`[Smart-6] Lecture des chapitres de ${series}...`);
      try {
        const allChs = await fetchChaptersListForUrl(url);
        const picked = pickSmart6Chapters(allChs);
        if (!picked.length) {
          log(`[Smart-6] ${series}: aucun chapitre trouvé`, "warn");
          continue;
        }
        queue.push({
          series,
          url,
          chapters: picked,
          lang: $("selectLang").value,
          engine: $("selectEngine").value,
          autoStitch: $("chkAutoStitch").checked,
          status: "pending",
          statusText: `Smart-6 (${picked.map((c) => c.chapter).join(", ")}) / ${allChs.length} total`
        });
        log(`[Smart-6] ${series}: ${picked.map((c) => `Ch.${c.chapter}`).join(", ")} (sur ${allChs.length})`, "ok");
      } catch (err) {
        log(`[Smart-6] ${series} erreur: ${err.message}`, "err");
      }
    }
    $("multiMangaUrls").value = "";
    renderQueue();
  } finally {
    $("btnSmartSample6").disabled = false;
    $("btnSmartSample6").textContent = "Auto-Sample 6 Ch / Manga → File";
  }
});

$("queueList").addEventListener("click", (e) => {
  const del = e.target.closest("[data-q-del]");
  if (del && !running) {
    queue.splice(Number(del.getAttribute("data-q-del")), 1);
    renderQueue();
  }
});
$("btnClearQueue").addEventListener("click", () => { if (!running) { queue.length = 0; renderQueue(); } });
$("btnStartQueue").addEventListener("click", runQueueLoop);
$("btnStopQueue").addEventListener("click", () => { stopRequested = true; });
$("btnRefreshArchives").addEventListener("click", loadArchives);
$("archivesGrid").addEventListener("click", async (e) => {
  const del = e.target.closest("[data-arc-del]");
  if (!del) return;
  await fetch(`/api/auto-collector/${del.getAttribute("data-arc-del")}`, { method: "DELETE" });
  await loadArchives();
});

if (window.lucide) window.lucide.createIcons();
renderQueue();
loadArchives();
