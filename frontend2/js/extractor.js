import { AD_ICON_PATTERN, state, $, addLog, setLoading } from "./state.js";
import { fetchResilient } from "./api.js";

export const CONSOLE_GRABBER_SNIPPET =
  "(()=>{const imgs=[...document.querySelectorAll('img')].map(i=>({url:i.dataset.url||i.dataset.src||i.dataset.lazySrc||i.dataset.original||i.currentSrc||i.src,w:i.naturalWidth||i.width||0,h:i.naturalHeight||i.height||0})).filter(x=>x.url&&/^https?:/i.test(x.url)&&!/bg_transparency|spinner|loading|blank|pixel/i.test(x.url)&&(x.w===0||x.w>=250));const unique=[...new Map(imgs.map(i=>[i.url,i])).values()];const payload=JSON.stringify({title:document.title,source_url:location.href,pages:unique},null,2);copy(payload);console.log('%c[ScanFlow] '+unique.length+' images copiées !','color:#10b981;font-weight:bold');})();";

export function normalizeExtractedUrl(raw, baseUrl = "") {
  if (!raw || typeof raw !== "string") return null;
  let cleaned = raw
    .replace(/\\u002[fF]/g, "/")
    .replace(/\\\//g, "/")
    .replace(/&amp;/g, "&")
    .replace(/[\r\n\t]+/g, "")
    .trim()
    .replace(/^['"]|['"]$/g, "");
  if (!cleaned || cleaned.startsWith("data:") || cleaned.startsWith("javascript:") || cleaned.startsWith("#")) return null;
  if (cleaned.startsWith("//")) cleaned = "https:" + cleaned;
  try {
    const resolved = baseUrl ? new URL(cleaned, baseUrl).href : new URL(cleaned).href;
    if (!/^https?:\/\//i.test(resolved)) return null;
    return resolved;
  } catch {
    return null;
  }
}

export function getImgElementUrl(img) {
  const attrs = [
    "data-url", "data-src", "data-lazy-src", "data-original",
    "data-full-url", "data-image", "data-img", "data-echo",
    "data-cfsrc", "data-ks-lazyload", "src"
  ];
  for (const attr of attrs) {
    const val = img.getAttribute(attr);
    if (val) {
      const t = val.replace(/[\r\n\t]+/g, "").trim();
      if (t && !t.startsWith("data:") && !/(spinner|loading|blank|pixel|spacer|bg_transparency)\.(gif|png|svg)/i.test(t) && t.length > 4) {
        return t;
      }
    }
  }
  const srcset = img.getAttribute("srcset") || img.getAttribute("data-srcset");
  if (srcset) {
    const parts = srcset.split(",").map((p) => p.trim().split(/\s+/)[0]).filter(Boolean);
    if (parts.length) return parts[parts.length - 1];
  }
  return "";
}

export function parseImagesFromSource(sourceText, baseUrl = "") {
  const trimmed = (sourceText || "").trim();
  const dedupe = (arr) => {
    const out = [];
    const seen = new Set();
    for (const item of arr) {
      const url = typeof item === "string" ? normalizeExtractedUrl(item, baseUrl) : normalizeExtractedUrl(item?.url, baseUrl);
      if (url && !seen.has(url)) {
        seen.add(url);
        out.push(typeof item === "object" && item ? { ...item, url } : url);
      }
    }
    return out;
  };

  if (trimmed.startsWith("{") || trimmed.startsWith("[")) {
    try {
      const parsed = JSON.parse(trimmed);
      const list = Array.isArray(parsed) ? parsed : (parsed.pages || parsed.images || parsed.urls || []);
      const urls = dedupe(list.map((x) => (typeof x === "string" ? x : { url: x.url || x.src || x.image, width: x.w || x.width || 0, height: x.h || x.height || 0 })));
      if (urls.length) {
        return { title: parsed.title || "JSON importé", urls, cms: "JSON Direct", isMadara: false, detectedUrl: parsed.source_url || baseUrl };
      }
    } catch {}
  }

  if (!/<[a-z][\s\S]*>/i.test(trimmed)) {
    const lines = trimmed.split(/[\r\n\s,]+/).filter((l) => /^https?:\/\//i.test(l.trim()));
    return { title: "Liste d'images", urls: dedupe(lines), cms: "Liste URLs", isMadara: false, detectedUrl: baseUrl };
  }

  const doc = new DOMParser().parseFromString(trimmed, "text/html");
  const pageTitle = (doc.querySelector("title")?.textContent || "").trim() || "Chapitre extrait";
  const detectedUrl =
    baseUrl ||
    doc.querySelector("link[rel='canonical']")?.getAttribute("href") ||
    doc.querySelector("meta[property='og:url']")?.getAttribute("content") ||
    "";
  if (!baseUrl && detectedUrl) baseUrl = detectedUrl;
  const isMadara = /wp-manga|reading-content|madara/i.test(trimmed);

  const tsMatch = trimmed.match(/ts_reader\.run\s*\(\s*(\{[\s\S]*?\})\s*\)/i);
  if (tsMatch) {
    try {
      const tsObj = JSON.parse(tsMatch[1]);
      const clean = dedupe(tsObj?.sources?.[0]?.images || tsObj?.images || []);
      if (clean.length) return { title: pageTitle, urls: clean, cms: "MangaThemesia", isMadara, detectedUrl };
    } catch {
      const arrMatch = tsMatch[1].match(/"images"\s*:\s*\[([\s\S]*?)\]/i);
      if (arrMatch) {
        const rawUrls = arrMatch[1].match(/"(https?:[^"]+)"/g) || [];
        const clean = dedupe(rawUrls.map((s) => s.slice(1, -1)));
        if (clean.length) return { title: pageTitle, urls: clean, cms: "MangaThemesia (regex)", isMadara, detectedUrl };
      }
    }
  }

  const readerSelectors = [
    ".reading-content img",
    ".page-break img",
    "img.wp-manga-chapter-img",
    "#readerarea img",
    ".container-chapter-reader img",
    "#_imageList img",
    ".viewer_lst img",
    ".vung-doc img",
    ".chapter-content img",
    ".chapter_content img",
    "#chapter-reader img",
    ".reader-main img",
    ".chapter-images img",
    "[class*='chapter-page'] img",
    "[class*='reader-page'] img"
  ];
  for (const sel of readerSelectors) {
    const nodes = doc.querySelectorAll(sel);
    if (nodes.length >= 2) {
      const urls = dedupe(Array.from(nodes).map(getImgElementUrl));
      if (urls.length >= 2) return { title: pageTitle, urls, cms: `DOM (${sel})`, isMadara, detectedUrl };
    }
  }

  const jsPat = /(?:imgHttps|imgHttpLis|chapter_images|chapterImages|imageList|imgList|lstImages|pages)\s*[:=]\s*\[([\s\S]{20,}?)\]/gi;
  let m;
  while ((m = jsPat.exec(trimmed)) !== null) {
    const quoted = m[1].match(/['"](https?:\\?\/\\?\/[^'"]+)['"]/g) || [];
    const urls = dedupe(quoted.map((s) => s.slice(1, -1)));
    if (urls.length >= 2) return { title: pageTitle, urls, cms: "JS Array", isMadara, detectedUrl };
  }

  const nextDataEl = doc.querySelector("script#__NEXT_DATA__");
  if (nextDataEl?.textContent) {
    const matches = nextDataEl.textContent.match(/https?:\\?\/\\?\/[^"'\s<>\\]+\.(?:jpe?g|png|webp|avif)(?:\?[^"'\s<>\\]*)?/gi) || [];
    const urls = dedupe(matches.filter((u) => !AD_ICON_PATTERN.test(u)));
    if (urls.length >= 2) return { title: pageTitle, urls, cms: "Next.js", isMadara, detectedUrl };
  }

  const fallback = [];
  doc.querySelectorAll("img").forEach((img) => {
    const u = getImgElementUrl(img);
    if (u) fallback.push(u);
  });
  return { title: pageTitle, urls: dedupe(fallback), cms: "Générique HTML", isMadara, detectedUrl };
}

export function parseChapterSpec(spec, fallbackStart = 1) {
  const raw = (spec || "").trim();
  if (!raw) return [];

  // "+5" => 5 chapters starting from fallbackStart
  const plusMatch = raw.match(/^\+\s*(\d+)$/);
  if (plusMatch) {
    const count = Math.min(50, Math.max(1, parseInt(plusMatch[1], 10)));
    const start = Number.isFinite(fallbackStart) ? Math.max(0, Math.floor(fallbackStart)) : 1;
    return Array.from({ length: count }, (_, i) => String(start + i));
  }

  const out = [];
  const seen = new Set();
  for (const part of raw.split(/[,;\s]+/)) {
    const p = part.trim();
    if (!p) continue;
    const rangeM = p.match(/^(\d+)\s*(?:-|\.\.)\s*(\d+)$/);
    if (rangeM) {
      const a = parseInt(rangeM[1], 10);
      const b = parseInt(rangeM[2], 10);
      const step = a <= b ? 1 : -1;
      const limit = Math.min(50, Math.abs(b - a) + 1);
      for (let k = 0; k < limit; k++) {
        const val = String(a + k * step);
        if (!seen.has(val)) {
          seen.add(val);
          out.push(val);
        }
      }
    } else if (/^\d+(?:\.\d+)?$/.test(p)) {
      if (!seen.has(p)) {
        seen.add(p);
        out.push(p);
      }
    }
  }
  return out;
}

export function detectMangaAndChapter(urlStr = "", pageTitle = "") {
  let series = "";
  let chapter = "";

  if (urlStr) {
    try {
      const u = new URL(/^https?:\/\//i.test(urlStr) ? urlStr : `https://${urlStr}`);
      const epParam = u.searchParams.get("episode_no") || u.searchParams.get("ch") || u.searchParams.get("chapter");
      if (epParam) chapter = epParam;

      const parts = u.pathname.split("/").filter(Boolean);
      // Webtoons: /en/action/doom-breaker/s3-episode-102/...
      if (u.hostname.includes("webtoons.com") && parts.length >= 3) {
        series = parts[2];
      } else {
        // Generic: /manga/<series>/<chapter>/ or /series/<series>/chapter-59/
        const mIdx = parts.findIndex((p) => /^(?:manga|series|comic|manhwa|webtoon|title)$/i.test(p));
        if (mIdx >= 0 && parts[mIdx + 1] && !/^[a-f0-9-]{36}$/i.test(parts[mIdx + 1])) {
          series = parts[mIdx + 1];
        }
        for (const seg of parts) {
          const cm = seg.match(/^(?:chapter|chapitre|ch|ep|episode)[-_]?(\d+(?:\.\d+)?)$/i) || seg.match(/^(\d+(?:\.\d+)?)$/);
          if (cm) {
            chapter = cm[1];
          }
        }
      }
    } catch {}
  }

  if (!chapter && pageTitle) {
    const tm = pageTitle.match(/(?:ch(?:apter)?|chapitre|ep(?:isode)?|الحلقة|الفصل)\s*\.?\s*(\d+(?:\.\d+)?)/i)
      || pageTitle.match(/\b(\d+(?:\.\d+)?)\b/);
    if (tm) chapter = tm[1];
  }
  if (!series && pageTitle) {
    series = pageTitle.split(/[|—–-]/)[0].replace(/\b\d+(?:\.\d+)?\b/g, "").trim();
  }

  const prettySeries = series
    .replace(/[-_]+/g, " ")
    .replace(/\b\w/g, (c) => c.toUpperCase())
    .trim();
  const seriesSlug = prettySeries
    .toLowerCase()
    .replace(/[^a-z0-9\u0600-\u06FF\uAC00-\uD7AF\u4E00-\u9FFF]+/g, "_")
    .replace(/^_+|_+$/g, "");

  return { series: prettySeries, seriesSlug, chapter };
}

export function resolveTargetUrl(chapterOverride = null) {
  let url = $("inputSiteUrl").value.trim();
  const ch = chapterOverride !== null ? String(chapterOverride).trim() : $("inputChapter").value.trim();
  if (!url) return "";
  if (!/^https?:\/\//i.test(url)) url = "https://" + url;
  if (!ch) return url;
  if (/\{ch(?:apter)?\}/i.test(url)) return url.replace(/\{ch(?:apter)?\}/gi, encodeURIComponent(ch));
  if (/mangadex\.org\/title\//i.test(url)) return url;
  // Query parameter replacement (e.g. Webtoons ?title_no=10971&episode_no=1)
  const queryChapPattern = /([?&](?:episode_no|chapter_no|ch|chapter|ep)=)(\d+(?:\.\d+)?)/i;
  if (queryChapPattern.test(url)) return url.replace(queryChapPattern, `$1${ch}`);
  const chapPattern = /(\b(?:chapter|chapitre|ch|ep|episode)[-_\/]?)(\d+(?:\.\d+)?)/i;
  if (chapPattern.test(url)) return url.replace(chapPattern, `$1${ch}`);
  // Trailing numeric segment like /manga/the-s-rank-butler/59/
  const trailingNum = url.match(/^(.*\/)(\d+(?:\.\d+)?)(\/?)$/);
  if (trailingNum) return `${trailingNum[1]}${ch}${trailingNum[3]}`;
  return `${url.replace(/\/+$/, "")}/chapter-${ch}/`;
}

export async function extractMangaDexChapterById(chapterId, engine = "auto") {
  setLoading(true, "Connexion MangaDex API...", chapterId.slice(0, 8));
  addLog(`MangaDex API : chapitre ${chapterId}`, "info");
  const metaJson = await fetchResilient(`https://api.mangadex.org/chapter/${chapterId}`, { engine, tryDirectFirst: true, expectJson: true });
  const attrs = metaJson?.data?.attributes || {};
  const title = `MangaDex — Ch. ${attrs.chapter || "?"}${attrs.title ? " : " + attrs.title : ""}`;
  const serverJson = await fetchResilient(`https://api.mangadex.org/at-home/server/${chapterId}`, { engine, tryDirectFirst: true, expectJson: true });
  const baseUrl = serverJson.baseUrl;
  const hash = serverJson.chapter?.hash;
  const files = serverJson.chapter?.data?.length ? serverJson.chapter.data : (serverJson.chapter?.dataSaver || []);
  const folder = serverJson.chapter?.data?.length ? "data" : "data-saver";
  if (!baseUrl || !hash || !files.length) throw new Error("Chapitre MangaDex externe ou vide.");
  const urls = files.map((file) => `${baseUrl}/${folder}/${hash}/${file}`);
  addLog(`MangaDex At-Home : ${urls.length} pages`, "success");
  return { title, urls };
}

export async function extractMangaDexFromTitleUrl(mangaId, desiredChapter, engine = "auto") {
  setLoading(true, "Recherche des chapitres MangaDex...", mangaId.slice(0, 8));
  const feedUrl = `https://api.mangadex.org/manga/${mangaId}/feed?limit=100&order[chapter]=asc&contentRating[]=safe&contentRating[]=suggestive&contentRating[]=erotica`;
  const feedJson = await fetchResilient(feedUrl, { engine, tryDirectFirst: true, expectJson: true });
  const chapters = (feedJson?.data || []).filter((c) => !c.attributes?.externalUrl && (c.attributes?.pages || 0) > 0);
  if (!chapters.length) throw new Error("Aucun chapitre lisible sur MangaDex.");

  state.mdChaptersCache = chapters;
  const sel = $("selectMdChapter");
  sel.innerHTML = "";
  chapters.forEach((ch) => {
    const a = ch.attributes || {};
    const opt = document.createElement("option");
    opt.value = ch.id;
    opt.textContent = `Ch. ${a.chapter || "?"} [${(a.translatedLanguage || "?").toUpperCase()}] — ${a.pages}p${a.title ? " — " + a.title : ""}`;
    sel.appendChild(opt);
  });
  $("mdPickerLabel").textContent = `${chapters.length} chapitres MangaDex :`;
  $("mdChapterPickerBar").classList.remove("hidden");

  let picked = null;
  if (desiredChapter) {
    const matches = chapters.filter((c) => String(c.attributes?.chapter) === String(desiredChapter));
    if (matches.length) {
      picked = matches.find((c) => c.attributes?.translatedLanguage === "en")
        || matches.find((c) => c.attributes?.translatedLanguage === "fr")
        || matches.find((c) => c.attributes?.translatedLanguage === "ar")
        || matches[0];
    }
  }
  picked = picked || chapters.find((c) => c.attributes?.translatedLanguage === "en") || chapters[0];
  sel.value = picked.id;
  return await extractMangaDexChapterById(picked.id, engine);
}

export async function generateDemoWebtoon() {
  const panels = [
    { bg: ["#0f172a", "#312e81", "#1e1b4b"], accent: "#818cf8", tag: "CHAPTER 42 — EN", bubbles: [{ x: 90, y: 180, w: 360, h: 150, text: ["THE GATE IS OPENING!", "FALL BACK!"] }, { x: 350, y: 820, w: 370, h: 170, text: ["NO... I WON'T RUN", "THIS TIME!"] }], sfx: "KRAAAACK!!" },
    { bg: ["#1e1b4b", "#581c87", "#0f172a"], accent: "#e879f9", tag: "MANHWA — KR", bubbles: [{ x: 100, y: 210, w: 360, h: 160, text: ["일찍 나오셨네요?", "아직 출근 전인데..."] }, { x: 350, y: 840, w: 360, h: 150, text: ["아, 안녕하세요!", "기다리고 있었어요."] }], sfx: "번쩍!!" },
    { bg: ["#064e3b", "#0f172a", "#020617"], accent: "#34d399", tag: "END OF DEMO", bubbles: [{ x: 160, y: 420, w: 480, h: 190, text: ["READY FOR OCR!", "TEST THE SLICER", "OR EXPORT ZIP"] }], sfx: "FIN." }
  ];
  const generated = [];
  for (let i = 0; i < panels.length; i++) {
    const p = panels[i];
    const canvas = document.createElement("canvas");
    canvas.width = 800;
    canvas.height = 1300;
    const ctx = canvas.getContext("2d");
    const grad = ctx.createLinearGradient(0, 0, 800, 1300);
    grad.addColorStop(0, p.bg[0]);
    grad.addColorStop(0.5, p.bg[1]);
    grad.addColorStop(1, p.bg[2]);
    ctx.fillStyle = grad;
    ctx.fillRect(0, 0, 800, 1300);
    ctx.strokeStyle = "#ffffff";
    ctx.lineWidth = 6;
    ctx.strokeRect(32, 42, 736, 560);
    ctx.strokeRect(32, 650, 736, 610);
    ctx.fillStyle = "rgba(15, 23, 42, 0.85)";
    ctx.fillRect(48, 58, 300, 42);
    ctx.fillStyle = p.accent;
    ctx.font = "bold 18px Inter, sans-serif";
    ctx.fillText(`${p.tag} • #${i + 1}`, 64, 85);
    ctx.save();
    ctx.translate(400, 628);
    ctx.rotate(-0.07);
    ctx.font = "900 68px Inter, sans-serif";
    ctx.textAlign = "center";
    ctx.lineWidth = 10;
    ctx.strokeStyle = "#020617";
    ctx.strokeText(p.sfx, 0, 0);
    ctx.fillStyle = p.accent;
    ctx.fillText(p.sfx, 0, 0);
    ctx.restore();
    p.bubbles.forEach((b) => {
      ctx.save();
      ctx.fillStyle = "#ffffff";
      ctx.strokeStyle = "#0f172a";
      ctx.lineWidth = 5;
      ctx.beginPath();
      ctx.ellipse(b.x + b.w / 2, b.y + b.h / 2, b.w / 2, b.h / 2, 0, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();
      ctx.fillStyle = "#0f172a";
      ctx.font = "bold 24px Inter, sans-serif";
      ctx.textAlign = "center";
      const lineH = 34;
      const startY = b.y + b.h / 2 - ((b.text.length - 1) * lineH) / 2 + 8;
      b.text.forEach((line, li) => ctx.fillText(line, b.x + b.w / 2, startY + li * lineH));
      ctx.restore();
    });
    const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/png"));
    generated.push({ url: URL.createObjectURL(blob), width: 800, height: 1300 });
  }
  return generated;
}
