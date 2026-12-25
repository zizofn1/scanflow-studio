"""Retranslate all site manhwa glossaries with Hy-MT3-7B (Stage 3 + deterministic templates).

- Preserves hand-crafted Eleceed (74 entries) and Lookism (126 entries) reference glossaries.
- Cleanly swaps llama-server to Hy-MT3-7B (quality, 2 slots), translates all 21 site glossaries,
  and restores the previously active LLM profile in `finally:`.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any, Dict

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import vault
from core.config import LLAMA_SERVER_URL
from core.glossary_extractor import normalize_dedupe_key, translate_promoted_terms
from core.llama_manager import probe_llama_sync, start_llm, stop_llm
from core.storage import atomic_write_json

REPORT_PATH = REPO_ROOT / "benchmarks" / "reports" / "glossary_audit_report.json"
PRESERVE_HANDCRAFTED = {"Eleceed", "Lookism"}


def main() -> None:
    rep = json.loads(REPORT_PATH.read_text(encoding="utf-8"))
    site_series: Dict[str, Any] = rep.get("site_series") or {}

    prev_live = probe_llama_sync()
    print(f"Previous LLM state: {prev_live}", flush=True)

    print("Switching llama-server to Hy-MT3-7B (profile='quality', slots=2)...", flush=True)
    stop_llm()
    start_res = start_llm(profile="quality", slots=2, wait_ready=True, timeout=120.0, skip_initial_probe=True)
    if not start_res.get("ok"):
        raise RuntimeError(f"Failed to start Hy-MT3-7B: {start_res}")
    print(f"Hy-MT3-7B ready: {start_res}", flush=True)

    t_all = time.perf_counter()
    total_terms = 0
    total_changed = 0

    try:
        for s_name, info in sorted(site_series.items()):
            if s_name in PRESERVE_HANDCRAFTED:
                print(f"  [SKIP hand-crafted] {s_name}", flush=True)
                continue
            g_path = REPO_ROOT / info["path"]
            if not g_path.exists():
                continue
            is_priv = bool(info.get("private"))
            current = vault.read_json_locked(g_path, {}) or {}
            if not isinstance(current, dict) or not current:
                continue

            to_translate: Dict[str, Dict[str, Any]] = {}
            for term, val in current.items():
                if not isinstance(val, dict):
                    continue
                k = normalize_dedupe_key(term)
                to_translate[k] = {
                    "term": term,
                    "type": str(val.get("type") or "title"),
                    "gender": str(val.get("gender") or "N/A"),
                    "aliases": list(val.get("aliases") or []),
                    "context_sentence": "",
                }

            t0 = time.perf_counter()
            meta = translate_promoted_terms(
                to_translate,
                existing_translated={},
                hy_mt_url=LLAMA_SERVER_URL,
                ensure_running=False,
                max_workers=2,
            )
            dt = round(time.perf_counter() - t0, 1)

            updated: Dict[str, Dict[str, Any]] = {}
            changed = 0
            sample_diffs = []
            for term, old_val in current.items():
                if not isinstance(old_val, dict):
                    updated[term] = old_val
                    continue
                k = normalize_dedupe_key(term)
                new_ar = str(to_translate.get(k, {}).get("ar") or "").strip()
                old_ar = str(old_val.get("ar") or "").strip()
                final_ar = new_ar if new_ar else old_ar
                if final_ar != old_ar:
                    changed += 1
                    if len(sample_diffs) < 5:
                        sample_diffs.append(f"{term}: {old_ar} -> {final_ar}")
                updated[term] = {
                    **old_val,
                    "ar": final_ar,
                }

            if is_priv:
                vault.write_json_locked(g_path, updated)
            else:
                atomic_write_json(g_path, updated)

            total_terms += len(updated)
            total_changed += changed
            print(
                f"  [7B] {s_name:35s} | {len(updated):3d} terms | changed={changed:3d} | {dt:5.1f}s "
                f"| tr={meta['translated']} rej={meta['rejected']}",
                flush=True,
            )
            for sd in sample_diffs[:3]:
                print(f"       diff: {sd}", flush=True)
    finally:
        print("\nStopping Hy-MT3-7B and restoring previous LLM state...", flush=True)
        stop_llm()
        if prev_live.get("online"):
            prev_prof = prev_live.get("detected_profile") or "turbo"
            prev_slots = int(prev_live.get("total_slots") or 4)
            restored = start_llm(
                profile=prev_prof,
                slots=prev_slots,
                wait_ready=True,
                timeout=60.0,
                skip_initial_probe=True,
            )
            print(f"Restored LLM: {restored}", flush=True)

    print(
        f"\nALL DONE in {round(time.perf_counter() - t_all, 1)}s | total_terms={total_terms} | improved/changed={total_changed}",
        flush=True,
    )


if __name__ == "__main__":
    main()
