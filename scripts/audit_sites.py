"""CLI runner for the 4-stage site health audit (Browse -> Chapters -> Extract -> Download)."""

import argparse
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.config import SITE_HEALTH_PATH
from sites.health import run_sites_health_audit
from sites.utils import close_browser


def _fmt_stage(stage: dict) -> str:
    st = (stage or {}).get("status", "unknown")
    cnt = (stage or {}).get("count", 0)
    if st == "ok":
        return f"OK({cnt})"
    if st == "cf":
        return "CF"
    if st == "skipped":
        return "-"
    if st == "fail":
        return "FAIL"
    return "?"


def _print_table(report: dict) -> None:
    sites = report.get("sites") or []
    summary = report.get("summary") or {}
    header = f"{'SITE':<16} {'STATUS':<8} {'BROWSE':<9} {'CHAPTERS':<10} {'EXTRACT':<9} {'DOWNLOAD':<9} {'TIME':<8} REASON"
    print(header)
    print("-" * len(header))
    for s in sites:
        st = s.get("stages") or {}
        lat = f"{(s.get('latency_ms') or 0) / 1000:.1f}s"
        reason = str(s.get("reason") or "")
        print(
            f"{s.get('key', ''):<16} "
            f"{str(s.get('status', '')).upper():<8} "
            f"{_fmt_stage(st.get('browse')):<9} "
            f"{_fmt_stage(st.get('chapters')):<10} "
            f"{_fmt_stage(st.get('extract')):<9} "
            f"{_fmt_stage(st.get('download')):<9} "
            f"{lat:<8} "
            f"{reason}"
        )
    print("-" * len(header))
    print(
        f"Summary: total={summary.get('total', 0)} ok={summary.get('ok', 0)} "
        f"cf={summary.get('cf', 0)} fail={summary.get('fail', 0)} unknown={summary.get('unknown', 0)}"
    )
    print(f"Saved: {SITE_HEALTH_PATH}")


async def _main() -> int:
    parser = argparse.ArgumentParser(description="Audit manga/manhwa sites across 4 stages.")
    parser.add_argument(
        "--site",
        action="append",
        dest="sites",
        help="Site key/id/host to test (repeatable). Defaults to all 10 target sites.",
    )
    parser.add_argument("--timeout", type=float, default=25.0, help="Timeout per stage in seconds (default: 25).")
    parser.add_argument("--concurrency", type=int, default=3, help="Max concurrent sites (default: 3).")
    parser.add_argument("--json", action="store_true", help="Print full JSON report instead of table.")
    args = parser.parse_args()

    try:
        report = await run_sites_health_audit(
            site_keys=args.sites,
            concurrency=args.concurrency,
            timeout_per_stage=args.timeout,
        )
    finally:
        await close_browser()

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        _print_table(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main()))
