"""Smart incremental repair merge: monotonic translation reuse & between-neighbors OCR recovery."""

from __future__ import annotations

import difflib
import logging
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np

from core.pipeline.ocr_stage import _bbox_iou

logger = logging.getLogger(__name__)

_PUNCT_RE = re.compile(
    r"""[\s"'“”‘’`~!@#$%^&*()_+\-=\[\]{}|;:,./<>?…·•—–¡¿！？。，、：；「」『』【】（）《》〈〉]+"""
)


def _normalize_text(text: str) -> str:
    """Normalize OCR source text for alignment and fuzzy matching."""
    if not text:
        return ""
    return _PUNCT_RE.sub("", str(text).strip().lower())


def _text_similarity(a: str, b: str) -> float:
    na = _normalize_text(a)
    nb = _normalize_text(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    return difflib.SequenceMatcher(None, na, nb, autojunk=False).ratio()


def _get_box(bubble: dict) -> Optional[List[int]]:
    raw = bubble.get("bubble_box") or bubble.get("bbox")
    if isinstance(raw, (list, tuple)) and len(raw) == 4:
        try:
            return [int(round(float(v))) for v in raw]
        except (TypeError, ValueError):
            return None
    return None


def _flatten_pages(pages: List[dict]) -> List[dict]:
    flat: List[dict] = []
    for p_idx, page in enumerate(pages or []):
        if not isinstance(page, dict):
            continue
        for b_idx, bubble in enumerate(page.get("bubbles") or []):
            if not isinstance(bubble, dict):
                continue
            txt = str(bubble.get("text") or "").strip()
            flat.append(
                {
                    "flat_idx": len(flat),
                    "page_idx": p_idx,
                    "bubble_idx": b_idx,
                    "bubble": bubble,
                    "text": txt,
                    "norm": _normalize_text(txt),
                }
            )
    return flat


def _dp_fuzzy_align_gap(
    prev_slice: List[dict],
    new_slice: List[dict],
    fuzzy_threshold: float,
) -> List[Tuple[int, int]]:
    """Monotonic DP alignment maximizing sum of similarity scores for pairs >= fuzzy_threshold."""
    m = len(prev_slice)
    n = len(new_slice)
    if m == 0 or n == 0:
        return []

    dp = [[0.0] * (n + 1) for _ in range(m + 1)]
    choice = [[0] * (n + 1) for _ in range(m + 1)]  # 1=skip prev, 2=skip new, 3=match

    for i in range(1, m + 1):
        p_norm = prev_slice[i - 1]["norm"]
        for j in range(1, n + 1):
            best = dp[i - 1][j]
            ch = 1
            if dp[i][j - 1] > best:
                best = dp[i][j - 1]
                ch = 2
            n_norm = new_slice[j - 1]["norm"]
            if p_norm and n_norm:
                sim = 1.0 if p_norm == n_norm else difflib.SequenceMatcher(None, p_norm, n_norm, autojunk=False).ratio()
                if sim >= fuzzy_threshold:
                    cand = dp[i - 1][j - 1] + sim
                    if cand > best:
                        best = cand
                        ch = 3
            dp[i][j] = best
            choice[i][j] = ch

    pairs: List[Tuple[int, int]] = []
    i, j = m, n
    while i > 0 and j > 0:
        ch = choice[i][j]
        if ch == 3:
            pairs.append((prev_slice[i - 1]["flat_idx"], new_slice[j - 1]["flat_idx"]))
            i -= 1
            j -= 1
        elif ch == 1:
            i -= 1
        else:
            j -= 1
    pairs.reverse()
    return pairs


def _copy_translation_fields(prev_b: dict, new_b: dict) -> None:
    new_b["translation"] = prev_b.get("translation", "")
    for field in ("is_sfx", "skip", "needs_review"):
        if field in prev_b:
            new_b[field] = prev_b[field]
    if "edited_by" in prev_b:
        new_b["edited_by"] = prev_b["edited_by"]
    new_b["reused_from_prev"] = True


def match_and_reuse_translations(
    prev_pages: List[dict],
    new_ocr_pages: List[dict],
    *,
    fuzzy_threshold: float = 0.85,
) -> dict:
    """Monotonically align prev_pages bubbles to new_ocr_pages bubbles and reuse translations."""
    prev_flat = _flatten_pages(prev_pages)
    new_flat = _flatten_pages(new_ocr_pages)

    prev_norms = [item["norm"] for item in prev_flat]
    new_norms = [item["norm"] for item in new_flat]

    sm = difflib.SequenceMatcher(None, prev_norms, new_norms, autojunk=False)
    matched_pairs: List[Tuple[int, int]] = []

    p_cursor = 0
    n_cursor = 0
    for block in sm.get_matching_blocks():
        if block.a > p_cursor and block.b > n_cursor:
            matched_pairs.extend(
                _dp_fuzzy_align_gap(
                    prev_flat[p_cursor:block.a],
                    new_flat[n_cursor:block.b],
                    fuzzy_threshold,
                )
            )
        for offset in range(block.size):
            pi = block.a + offset
            ni = block.b + offset
            if prev_norms[pi] and new_norms[ni]:
                matched_pairs.append((pi, ni))
        p_cursor = block.a + block.size
        n_cursor = block.b + block.size

    prev_to_new: Dict[int, int] = {}
    new_to_prev: Dict[int, int] = {}
    reused_count = 0

    for pi, ni in sorted(matched_pairs):
        if pi in prev_to_new or ni in new_to_prev:
            continue
        prev_to_new[pi] = ni
        new_to_prev[ni] = pi
        prev_b = prev_flat[pi]["bubble"]
        new_b = new_flat[ni]["bubble"]
        has_tr = bool(str(prev_b.get("translation") or "").strip())
        is_skip = bool(prev_b.get("skip"))
        if has_tr or is_skip:
            _copy_translation_fields(prev_b, new_b)
            reused_count += 1

    newly_translated_needed = sum(
        1
        for item in new_flat
        if item["text"]
        and not item["bubble"].get("reused_from_prev")
        and not item["bubble"].get("skip")
    )

    return {
        "prev_to_new": prev_to_new,
        "new_to_prev": new_to_prev,
        "prev_flat": prev_flat,
        "new_flat": new_flat,
        "reused_count": reused_count,
        "newly_translated_needed": newly_translated_needed,
    }


def _to_numpy_image(img: Any) -> Optional[np.ndarray]:
    if img is None:
        return None
    if isinstance(img, np.ndarray):
        return img
    try:
        arr = np.array(img)
        return arr if arr.ndim >= 2 else None
    except Exception:
        return None


def _shift_candidate_y(cand: dict, y_offset: int) -> dict:
    shifted = dict(cand)
    box = _get_box(cand)
    if box is not None:
        new_box = [box[0], box[1] + y_offset, box[2], box[3] + y_offset]
        shifted["bubble_box"] = new_box
        if "bbox" in shifted:
            shifted["bbox"] = list(new_box)
    if isinstance(cand.get("lines"), list):
        shifted["lines"] = [
            [int(lb[0]), int(lb[1]) + y_offset, int(lb[2]), int(lb[3]) + y_offset]
            for lb in cand["lines"]
            if isinstance(lb, (list, tuple)) and len(lb) == 4
        ]
    if isinstance(cand.get("polys"), list):
        shifted["polys"] = [
            [[int(pt[0]), int(pt[1]) + y_offset] for pt in poly]
            for poly in cand["polys"]
            if isinstance(poly, list)
        ]
    return shifted


def _sort_page_bubbles_reading_order(bubbles: List[dict]) -> List[dict]:
    if len(bubbles) <= 1:
        for idx, b in enumerate(bubbles, 1):
            b["id"] = idx
        return bubbles

    def _y1(b: dict) -> int:
        box = _get_box(b)
        return box[1] if box else 0

    def _y2(b: dict) -> int:
        box = _get_box(b)
        return box[3] if box else 0

    def _x1(b: dict) -> int:
        box = _get_box(b)
        return box[0] if box else 0

    by_y = sorted(bubbles, key=_y1)
    bands: List[List[dict]] = []
    for b in by_y:
        y1, y2 = _y1(b), _y2(b)
        bh = max(1, y2 - y1)
        placed = False
        for band in bands:
            ry1, ry2 = _y1(band[0]), _y2(band[0])
            rh = max(1, ry2 - ry1)
            y_ov = max(0, min(y2, ry2) - max(y1, ry1))
            if y_ov >= min(bh, rh) * 0.45:
                band.append(b)
                placed = True
                break
        if not placed:
            bands.append([b])

    ordered: List[dict] = []
    for band in bands:
        band.sort(key=_x1)
        ordered.extend(band)
    for idx, b in enumerate(ordered, 1):
        b["id"] = idx
    return ordered


def recover_missed_ocr_bubbles(
    prev_pages: List[dict],
    new_ocr_pages: List[dict],
    alignment: dict,
    prepared_image_loader: Callable[[int], Any],
    ocr_fn: Callable[..., List[dict]],
    *,
    min_score: float = 0.30,
    fuzzy_threshold: float = 0.55,
    pad_px: int = 16,
) -> dict:
    """Recover unmatched translated bubbles lying between two matched neighbors via sensitive crop OCR."""
    prev_flat: List[dict] = alignment["prev_flat"]
    new_flat: List[dict] = alignment["new_flat"]
    prev_to_new: Dict[int, int] = alignment["prev_to_new"]

    # Group consecutive unmatched real bubbles by (nearest_prev_matched, nearest_next_matched)
    groups: Dict[Tuple[Optional[int], Optional[int]], List[dict]] = {}
    total_prev = len(prev_flat)
    for k, item in enumerate(prev_flat):
        if k in prev_to_new:
            continue
        b = item["bubble"]
        if not item["text"] or not str(b.get("translation") or "").strip() or bool(b.get("skip")):
            continue
        p_prev = None
        for i in range(k - 1, -1, -1):
            if i in prev_to_new:
                p_prev = i
                break
        p_next = None
        for i in range(k + 1, total_prev):
            if i in prev_to_new:
                p_next = i
                break
        groups.setdefault((p_prev, p_next), []).append(item)

    img_cache: Dict[int, Optional[np.ndarray]] = {}

    def _get_img(page_idx: int) -> Optional[np.ndarray]:
        if page_idx not in img_cache:
            img_cache[page_idx] = _to_numpy_image(prepared_image_loader(page_idx))
        return img_cache[page_idx]

    recovered_ocr_count = 0
    unrecovered_prev_count = 0
    touched_pages: set[int] = set()

    for (p_prev, p_next), group in groups.items():
        if p_prev is None or p_next is None:
            unrecovered_prev_count += len(group)
            continue
        n_a = new_flat[prev_to_new[p_prev]]
        n_b = new_flat[prev_to_new[p_next]]
        page_a = n_a["page_idx"]
        page_b = n_b["page_idx"]
        if not (0 <= page_b - page_a <= 1):
            unrecovered_prev_count += len(group)
            continue

        box_a = _get_box(n_a["bubble"])
        box_b = _get_box(n_b["bubble"])
        if box_a is None or box_b is None:
            unrecovered_prev_count += len(group)
            continue

        strips: List[Tuple[int, int, np.ndarray]] = []  # (page_idx, y_top, crop)
        if page_a == page_b:
            img = _get_img(page_a)
            if img is not None:
                h = img.shape[0]
                y_top = max(0, box_a[3] - pad_px)
                y_bot = min(h, box_b[1] + pad_px)
                if y_bot - y_top >= 12:
                    strips.append((page_a, y_top, img[y_top:y_bot, :]))
        else:
            img_a = _get_img(page_a)
            if img_a is not None:
                h_a = img_a.shape[0]
                y_top_a = max(0, box_a[3] - pad_px)
                if h_a - y_top_a >= 12:
                    strips.append((page_a, y_top_a, img_a[y_top_a:h_a, :]))
            img_b = _get_img(page_b)
            if img_b is not None:
                h_b = img_b.shape[0]
                y_bot_b = min(h_b, box_b[1] + pad_px)
                if y_bot_b >= 12:
                    strips.append((page_b, 0, img_b[0:y_bot_b, :]))

        if not strips:
            unrecovered_prev_count += len(group)
            continue

        candidates: List[Tuple[int, dict]] = []  # (page_idx, full-page bubble)
        for p_idx, y_top, crop in strips:
            try:
                raw_cands = ocr_fn(crop, min_score=min_score) or []
            except Exception as exc:
                logger.warning("Targeted crop OCR failed on page %d: %s", p_idx, exc)
                continue
            existing_boxes = [
                _get_box(eb) for eb in (new_ocr_pages[p_idx].get("bubbles") or []) if _get_box(eb) is not None
            ]
            for cand in raw_cands:
                if not isinstance(cand, dict):
                    continue
                cand_txt = str(cand.get("text") or "").strip()
                if not cand_txt:
                    continue
                shifted = _shift_candidate_y(cand, y_top)
                s_box = _get_box(shifted)
                if s_box is None:
                    continue
                if any(_bbox_iou(s_box, eb) >= 0.35 for eb in existing_boxes):
                    continue
                candidates.append((p_idx, shifted))

        if not candidates:
            unrecovered_prev_count += len(group)
            continue

        used_cands: set[int] = set()
        for prev_item in group:
            prev_b = prev_item["bubble"]
            prev_txt = prev_item["text"]
            best_c_idx = -1
            best_sim = -1.0
            for c_idx, (_p_idx, cand) in enumerate(candidates):
                if c_idx in used_cands:
                    continue
                sim = _text_similarity(cand.get("text", ""), prev_txt)
                if sim > best_sim:
                    best_sim = sim
                    best_c_idx = c_idx

            matched_via_single_gap = (
                len(group) == 1
                and len(candidates) == 1
                and best_c_idx == 0
                and bool(str(candidates[0][1].get("text") or "").strip())
            )
            if best_c_idx != -1 and (best_sim >= fuzzy_threshold or matched_via_single_gap):
                used_cands.add(best_c_idx)
                target_p_idx, cand = candidates[best_c_idx]
                cand_txt = str(cand.get("text") or "").strip()
                recovered = dict(cand)
                recovered["text"] = cand_txt or prev_txt
                recovered["translation"] = prev_b.get("translation", "")
                recovered["is_sfx"] = bool(prev_b.get("is_sfx", False))
                recovered["skip"] = False
                recovered["recovered_from_prev"] = True
                recovered["reused_from_prev"] = True
                if best_sim < 0.75:
                    recovered["needs_review"] = True
                else:
                    recovered["needs_review"] = bool(prev_b.get("needs_review", False))
                if prev_b.get("edited_by") == "user":
                    recovered["edited_by"] = "user"
                new_ocr_pages[target_p_idx].setdefault("bubbles", []).append(recovered)
                touched_pages.add(target_p_idx)
                recovered_ocr_count += 1
            else:
                unrecovered_prev_count += 1

    for p_idx in touched_pages:
        page = new_ocr_pages[p_idx]
        page["bubbles"] = _sort_page_bubbles_reading_order(page.get("bubbles") or [])
        page["num_bubbles"] = len(page["bubbles"])

    return {
        "reused_count": int(alignment.get("reused_count", 0)),
        "newly_translated_needed": int(alignment.get("newly_translated_needed", 0)),
        "recovered_ocr_count": recovered_ocr_count,
        "unrecovered_prev_count": unrecovered_prev_count,
    }


def make_engine_crop_ocr_fn(eng: Any) -> Callable[..., List[dict]]:
    """Wrap a WebtoonOCREngine instance into a thread-safe targeted crop OCR callable."""

    def _crop_ocr(crop: np.ndarray, min_score: float = 0.30) -> List[dict]:
        if crop is None or crop.size == 0 or crop.shape[0] < 8 or crop.shape[1] < 8:
            return []
        if hasattr(eng, "_is_flat_blank_slice") and eng._is_flat_blank_slice(crop):
            return []
        with eng._infer_lock:
            res = eng.ocr(crop)
        if not res or not getattr(res, "txts", None):
            return []
        items: List[dict] = []
        for poly, txt, sc in zip(res.boxes, res.txts, res.scores):
            t = str(txt or "").strip()
            score = float(sc)
            if score < min_score:
                continue
            if hasattr(eng, "_is_valid_text") and not eng._is_valid_text(t):
                continue
            gpoly = [[int(p[0]), int(p[1])] for p in poly]
            xs = [p[0] for p in gpoly]
            ys = [p[1] for p in gpoly]
            items.append(
                {
                    "text": t,
                    "score": round(score, 4),
                    "box": [min(xs), min(ys), max(xs), max(ys)],
                    "poly": gpoly,
                    "clipped": False,
                }
            )
        if not items:
            return []
        return eng._group_bubbles(items)

    return _crop_ocr
