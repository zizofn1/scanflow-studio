const $ = (id) => document.getElementById(id);

let allSamples = [];
let selectedSeries = "all";
let selectedChapterFolder = "all";

function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function toast(msg, ok = true) {
  const el = document.createElement("div");
  el.className = `px-4 py-2.5 rounded-xl text-xs font-bold shadow-xl ${ok ? "bg-emerald-600 text-white" : "bg-rose-600 text-white"}`;
  el.textContent = msg;
  $("toastBox").appendChild(el);
  setTimeout(() => el.remove(), 3500);
}

async function loadDataset() {
  try {
    const sc = $("globalScriptSelect")?.value || "all";
    const exportLink = $("btnExportZip");
    if (exportLink) exportLink.href = `/api/dataset/export?script=${encodeURIComponent(sc)}`;

    const url = `/api/dataset/stats?limit=300&script=${encodeURIComponent(sc)}&series=${encodeURIComponent(selectedSeries)}&chapter_folder=${encodeURIComponent(selectedChapterFolder)}`;
    const resp = await fetch(url);
    const data = await resp.json();

    $("cntBubbles").textContent = data.total_bubbles ?? 0;
    $("cntSentences").textContent = data.total_sentences ?? data.rec_samples ?? 0;
    $("cntPages").textContent = data.det_pages ?? 0;
    $("cntPairs").textContent = data.translation_pairs ?? 0;

    const byScript = data.by_script || {};
    $("scriptPills").innerHTML = Object.entries(byScript)
      .map(([k, v]) => `<span class="px-2.5 py-1 rounded-lg bg-slate-800 border border-slate-700 font-mono text-[11px] uppercase">${escapeHtml(k)}: <strong>${v}</strong></span>`)
      .join("");

    // Populate Manga series dropdown
    const seriesList = data.series_list || [];
    const sel = $("seriesSelect");
    const prevVal = selectedSeries;
    sel.innerHTML = `<option value="all">Tous les Mangas (${seriesList.length})</option>` +
      seriesList.map((s) => `<option value="${escapeHtml(s.series)}">${escapeHtml(s.series)} (${s.chapters.length} ch • ${s.bubbles} bulles)</option>`).join("");
    sel.value = seriesList.some((s) => s.series === prevVal) ? prevVal : "all";
    selectedSeries = sel.value;

    // Render clean Chapter Switcher pills
    let chsToShow = [];
    if (selectedSeries === "all") {
      seriesList.forEach((s) => s.chapters.forEach((c) => chsToShow.push({ ...c, series: s.series })));
    } else {
      const found = seriesList.find((s) => s.series === selectedSeries);
      if (found) chsToShow = found.chapters.map((c) => ({ ...c, series: found.series }));
    }

    const allBtnClass = selectedChapterFolder === "all"
      ? "bg-indigo-600 text-white border-indigo-500"
      : "bg-slate-950 text-slate-300 border-slate-800 hover:border-indigo-500/50";

    $("chaptersList").innerHTML = chsToShow.length
      ? `<button type="button" data-pick-ch="all" class="px-3 py-2 rounded-xl border text-xs font-bold cursor-pointer ${allBtnClass}">Tous les chapitres</button>` +
        chsToShow.map((c) => {
          const active = selectedChapterFolder === c.folder;
          return `
            <div class="inline-flex items-center gap-1 rounded-xl border px-2.5 py-1.5 text-xs ${active ? "bg-indigo-600/20 border-indigo-500 text-indigo-200" : "bg-slate-950 border-slate-800 text-slate-300"}">
              <button type="button" data-pick-ch="${escapeHtml(c.folder)}" class="font-bold cursor-pointer hover:text-white">
                ${selectedSeries === "all" ? `${escapeHtml(c.series)} • ` : ""}${escapeHtml(c.chapter)} <span class="text-[10px] opacity-75">(${c.bubbles})</span>
              </button>
              <button type="button" data-del-ch="${escapeHtml(c.folder)}" title="Retirer ce chapitre du dataset" class="ml-1 text-rose-400 hover:text-rose-300 font-bold cursor-pointer">×</button>
            </div>`;
        }).join("")
      : `<p class="text-xs text-slate-500">Aucun chapitre dans le dataset.</p>`;

    allSamples = data.samples || [];
    renderSamples();
  } catch (err) {
    toast("Erreur chargement dataset: " + err.message, false);
  }
}

function renderSamples() {
  const q = ($("searchInput").value || "").trim().toLowerCase();
  const filtered = allSamples.filter((s) => {
    if (q && !(s.text || "").toLowerCase().includes(q) && !(s.folder || "").toLowerCase().includes(q)) return false;
    return true;
  });

  $("shownCount").textContent = filtered.length;
  $("samplesGrid").innerHTML = filtered.length
    ? filtered.map((s) => `
        <div class="p-3 rounded-2xl bg-slate-950 border border-slate-800 space-y-2">
          <div class="h-24 bg-slate-900 rounded-xl overflow-hidden flex items-center justify-center p-1">
            <img src="${escapeHtml(s.crop_url)}" alt="" class="max-h-full max-w-full object-contain" loading="lazy" />
          </div>
          <div class="flex items-center justify-between text-[10px] font-mono text-slate-400">
            <span class="uppercase font-bold text-indigo-400">${escapeHtml(s.script)} • ${escapeHtml(s.chapter || "")}</span>
            <span class="truncate max-w-[120px]">${escapeHtml(s.series || s.folder)}</span>
          </div>
          <input type="text" data-txt="${escapeHtml(s.id)}" value="${escapeHtml(s.text || "")}" class="w-full px-2.5 py-1.5 rounded-lg text-xs bg-slate-900 border border-slate-700" />
          <input type="text" dir="rtl" data-ar="${escapeHtml(s.id)}" value="${escapeHtml(s.translation || "")}" class="w-full px-2.5 py-1.5 rounded-lg text-xs bg-slate-900 border border-slate-700 text-emerald-400" placeholder="الترجمة" />
          <div class="flex justify-end gap-1.5">
            <button type="button" data-save="${escapeHtml(s.id)}" class="px-2.5 py-1 rounded-lg text-[11px] font-bold bg-emerald-600 text-white cursor-pointer">Sauver</button>
            <button type="button" data-del="${escapeHtml(s.id)}" class="px-2 py-1 rounded-lg text-[11px] font-bold bg-rose-500/15 text-rose-400 cursor-pointer">Suppr.</button>
          </div>
        </div>
      `).join("")
    : `<p class="text-xs text-slate-500 col-span-full py-6 text-center">Aucun échantillon.</p>`;
}

$("btnRefresh").addEventListener("click", loadDataset);
$("btnCollectAll").addEventListener("click", async () => {
  $("btnCollectAll").disabled = true;
  try {
    const r = await fetch("/api/dataset/collect-all", { method: "POST" });
    const d = await r.json();
    toast(`${d.chapters_collected} chapitres collectés (${d.total_bubbles} bulles) !`);
    await loadDataset();
  } catch (err) {
    toast(err.message, false);
  } finally {
    $("btnCollectAll").disabled = false;
  }
});

$("seriesSelect").addEventListener("change", () => {
  selectedSeries = $("seriesSelect").value;
  selectedChapterFolder = "all";
  loadDataset();
});

$("chaptersList").addEventListener("click", async (e) => {
  const pickBtn = e.target.closest("[data-pick-ch]");
  if (pickBtn) {
    selectedChapterFolder = pickBtn.getAttribute("data-pick-ch");
    await loadDataset();
    return;
  }
  const delBtn = e.target.closest("[data-del-ch]");
  if (delBtn) {
    const folder = delBtn.getAttribute("data-del-ch");
    await fetch(`/api/dataset/chapters/${encodeURIComponent(folder)}`, { method: "DELETE" });
    if (selectedChapterFolder === folder) selectedChapterFolder = "all";
    toast(`Chapitre retiré.`);
    await loadDataset();
  }
});

$("samplesGrid").addEventListener("click", async (e) => {
  const saveBtn = e.target.closest("[data-save]");
  if (saveBtn) {
    const id = saveBtn.getAttribute("data-save");
    const text = document.querySelector(`[data-txt="${id}"]`)?.value || "";
    const translation = document.querySelector(`[data-ar="${id}"]`)?.value || "";
    await fetch(`/api/dataset/samples/${encodeURIComponent(id)}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text, translation })
    });
    toast("Échantillon sauvegardé !");
    await loadDataset();
    return;
  }
  const delBtn = e.target.closest("[data-del]");
  if (delBtn) {
    const id = delBtn.getAttribute("data-del");
    await fetch(`/api/dataset/samples/${encodeURIComponent(id)}`, { method: "DELETE" });
    toast("Supprimé.");
    await loadDataset();
  }
});

$("searchInput").addEventListener("input", renderSamples);
$("globalScriptSelect").addEventListener("change", () => {
  selectedSeries = "all";
  selectedChapterFolder = "all";
  loadDataset();
});

if (window.lucide) window.lucide.createIcons();
loadDataset();
