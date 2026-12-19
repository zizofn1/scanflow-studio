import { state, $, showToast, triggerBlobDownload, getVisibleImages } from "./state.js";
import { fetchImageBlob } from "./api.js";
import { I18N } from "./i18n.js";

export async function downloadSingleImage(imgObj, pageNum) {
  try {
    showToast(`Téléchargement page #${pageNum}...`, "info");
    const blob = await fetchImageBlob(imgObj);
    const ext = blob.type.includes("png") ? "png" : blob.type.includes("webp") ? "webp" : "jpg";
    triggerBlobDownload(blob, `page_${pageNum}.${ext}`);
  } catch {
    showToast("Téléchargement bloqué. Lancez le Bridge Python.", "warning");
  }
}

export async function downloadSelectedAsZip(extFormat = "zip") {
  const targets = getVisibleImages().filter((i) => i.selected);
  if (!targets.length) {
    showToast("Sélectionnez au moins une image.", "warning");
    return;
  }
  const btn = $("btnDownloadZip");
  const label = $("zipBtnLabel");
  btn.disabled = true;
  try {
    const zip = new JSZip();
    let ok = 0;
    for (let i = 0; i < targets.length; i++) {
      label.textContent = `${extFormat.toUpperCase()} ${i + 1}/${targets.length}...`;
      try {
        const useItem = state.showTranslated && targets[i].translatedUrl
          ? { ...targets[i], url: targets[i].translatedUrl }
          : targets[i];
        const blob = await fetchImageBlob(useItem);
        const ext = blob.type.includes("png") ? "png" : blob.type.includes("webp") ? "webp" : "jpg";
        zip.file(`${String(i + 1).padStart(3, "0")}.${ext}`, blob);
        ok++;
      } catch (err) {
        console.warn("ZIP skip:", err);
      }
    }
    if (!ok) {
      showToast("Aucune image récupérée (CORS / anti-hotlink).", "error");
      return;
    }
    label.textContent = "Compression...";
    const content = await zip.generateAsync({ type: "blob" });
    const safeName = state.chapterTitle.replace(/[^a-z0-9_-]+/gi, "_").slice(0, 40) || "chapitre";
    const suffix = state.showTranslated ? "_ar" : "";
    triggerBlobDownload(content, `${safeName}${suffix}.${extFormat}`);
    showToast(`${extFormat.toUpperCase()} prêt (${ok}/${targets.length} images) !`, "success");
  } finally {
    btn.disabled = false;
    label.textContent = I18N[state.lang].btnZip;
  }
}

export async function runStitchAndSlice(mode = "zip", onLoadWorkspace) {
  const targets = getVisibleImages().filter((i) => i.selected);
  if (!targets.length) {
    showToast("Sélectionnez au moins une image à découper.", "warning");
    return;
  }
  const targetWidth = Math.max(300, Math.min(2400, Number($("sliceTargetWidth").value) || 800));
  const sliceHeight = Math.max(400, Math.min(5000, Number($("sliceHeight").value) || 1800));
  const overlap = Math.max(0, Math.min(sliceHeight - 100, Number($("sliceOverlap").value) || 200));

  const statusBox = $("slicerStatus");
  const statusText = $("slicerStatusText");
  statusBox.classList.remove("hidden");
  try {
    const bitmaps = [];
    let totalHeight = 0;
    for (let i = 0; i < targets.length; i++) {
      statusText.textContent = `Chargement ${i + 1}/${targets.length}...`;
      const blob = await fetchImageBlob(targets[i]);
      const bmp = await createImageBitmap(blob);
      const scaledH = Math.round((bmp.height / bmp.width) * targetWidth);
      bitmaps.push({ bmp, scaledH });
      totalHeight += scaledH;
    }

    const step = Math.max(100, sliceHeight - overlap);
    const slicesMeta = [];
    let y = 0;
    while (y < totalHeight) {
      const yEnd = Math.min(y + sliceHeight, totalHeight);
      slicesMeta.push({ yStart: y, yEnd, h: yEnd - y });
      if (yEnd >= totalHeight) break;
      y += step;
    }

    const outBlobs = [];
    const zip = mode === "zip" ? new JSZip() : null;
    for (let sIdx = 0; sIdx < slicesMeta.length; sIdx++) {
      const sl = slicesMeta[sIdx];
      statusText.textContent = `Découpage ${sIdx + 1}/${slicesMeta.length}...`;
      const canvas = document.createElement("canvas");
      canvas.width = targetWidth;
      canvas.height = sl.h;
      const ctx = canvas.getContext("2d");
      ctx.fillStyle = "#ffffff";
      ctx.fillRect(0, 0, canvas.width, canvas.height);

      let cursorY = 0;
      for (const item of bitmaps) {
        const imgTop = cursorY;
        const imgBottom = cursorY + item.scaledH;
        if (imgBottom > sl.yStart && imgTop < sl.yEnd) {
          ctx.drawImage(item.bmp, 0, imgTop - sl.yStart, targetWidth, item.scaledH);
        }
        cursorY = imgBottom;
      }
      const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/png"));
      if (mode === "zip") zip.file(`slice_${String(sIdx + 1).padStart(3, "0")}.png`, blob);
      else outBlobs.push({ url: URL.createObjectURL(blob), width: targetWidth, height: sl.h });
    }
    bitmaps.forEach((b) => b.bmp.close());

    if (mode === "zip") {
      const zipBlob = await zip.generateAsync({ type: "blob" });
      const safeName = state.chapterTitle.replace(/[^a-z0-9_-]+/gi, "_").slice(0, 35) || "webtoon";
      triggerBlobDownload(zipBlob, `${safeName}_ocr_${sliceHeight}px.zip`);
      showToast(`${slicesMeta.length} blocs OCR téléchargés !`, "success");
    } else if (typeof onLoadWorkspace === "function") {
      onLoadWorkspace(outBlobs, `${state.chapterTitle} (OCR ${sliceHeight}px)`, state.sourceUrl, true);
      showToast(`${outBlobs.length} blocs chargés !`, "success");
    }
    $("modalSlicer").classList.add("hidden");
  } catch (err) {
    showToast("Erreur slicer : " + err.message, "error");
  } finally {
    statusBox.classList.add("hidden");
  }
}

export function updateExportTextarea() {
  const selected = getVisibleImages().filter((i) => i.selected);
  if (state.exportFormat === "json") {
    const manifest = {
      title: state.chapterTitle,
      source_url: state.sourceUrl,
      folder: state.activeCaptureFolder,
      exported_at: new Date().toISOString(),
      total_pages: selected.length,
      pages: selected.map((img, i) => ({ page: i + 1, url: img.url, width: img.width || null, height: img.height || null }))
    };
    $("exportTextarea").value = JSON.stringify(manifest, null, 2);
  } else {
    $("exportTextarea").value = selected.map((img) => img.url).join("\n");
  }
}
