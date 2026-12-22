"""Restore ONLY *.json files from offloaded auto_dataset ZIPs on Google Drive.

Uses HTTP Range requests to read the ZIP Central Directory and fetch only the
compressed byte ranges of *.json entries (no images downloaded).

Layout (Option 1):
  data/auto_dataset/<series>/<chXX>/ocr_bubbles.json
  data/auto_dataset/<series>/<chXX>/chapter_info.json

Usage:
  Preview (default, no downloads):
    .\\ocr-env\\Scripts\\python.exe scripts/restore_auto_dataset_jsons_from_drive.py --dry-run

  Test on 1 archive:
    .\\ocr-env\\Scripts\\python.exe scripts/restore_auto_dataset_jsons_from_drive.py --execute --limit 1

  Restore all missing JSONs:
    .\\ocr-env\\Scripts\\python.exe scripts/restore_auto_dataset_jsons_from_drive.py --execute
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import dataset_manager as dm
import gdrive_sync


def _fmt_size(num_bytes: int) -> str:
    b = max(0, int(num_bytes))
    if b >= 1024 ** 3:
        return f"{b / (1024 ** 3):.2f} GB"
    if b >= 1024 ** 2:
        return f"{b / (1024 ** 2):.2f} MB"
    if b >= 1024:
        return f"{b / 1024:.1f} KB"
    return f"{b} B"


def _dest_dir_for_rel(auto_dir: Path, rel_path: str) -> Path:
    rel = Path(rel_path)
    return (auto_dir / rel).with_suffix("")


def _has_local_jsons(dest_dir: Path) -> bool:
    return (
        (dest_dir / "ocr_bubbles.json").is_file()
        and (dest_dir / "chapter_info.json").is_file()
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Restore *.json files from offloaded auto_dataset ZIPs on Drive without downloading images."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview entries without downloading anything (default).",
    )
    mode.add_argument(
        "--execute",
        action="store_true",
        help="Download and extract only *.json files using HTTP Range requests.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Process at most N archives.",
    )
    parser.add_argument(
        "--series",
        type=str,
        default=None,
        help="Filter to a single series folder name (substring match, case-insensitive).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-download and overwrite existing local JSON files.",
    )
    parser.add_argument(
        "--auto-dir",
        type=Path,
        default=Path("data") / "auto_dataset",
        help="Path to auto_dataset directory (default: data/auto_dataset).",
    )
    parser.add_argument(
        "--index-path",
        type=Path,
        default=Path("data") / "auto_dataset_drive_index.json",
        help="Path to Drive index JSON (default: data/auto_dataset_drive_index.json).",
    )
    args = parser.parse_args(argv)

    is_execute = bool(args.execute)
    if is_execute and not gdrive_sync.is_authorized():
        print("[ERROR] Google Drive is not authorized. Run Drive sign-in in ScanFlow Studio first.")
        return 1

    data = dm.load_auto_dataset_drive_index(
        index_path=args.index_path, auto_dataset_dir=args.auto_dir
    )
    entries = data.get("entries", {})

    targets: list[tuple[str, dict, Path]] = []
    series_filter = (args.series or "").strip().lower()
    for rel_path, entry in sorted(entries.items()):
        if not isinstance(entry, dict):
            continue
        fid = str(entry.get("drive_file_id") or "").strip()
        if not fid:
            continue
        if series_filter and series_filter not in rel_path.lower():
            continue
        dest_dir = _dest_dir_for_rel(args.auto_dir, rel_path)
        targets.append((rel_path, entry, dest_dir))

    pending = [
        (rel, ent, d)
        for rel, ent, d in targets
        if args.force or not _has_local_jsons(d)
    ]
    already_present = len(targets) - len(pending)
    if args.limit is not None and args.limit >= 0:
        pending = pending[: args.limit]

    total_archive_bytes = sum(int(ent.get("size_bytes") or 0) for _, ent, _ in pending)

    if not is_execute:
        print("=== Auto-Dataset JSON Restore from Drive (DRY-RUN PREVIEW) ===")
        print(f"Drive index         : {args.index_path}")
        print(f"Auto dir            : {args.auto_dir}")
        print(f"Total Drive entries : {len(targets)}")
        print(f"Already have JSONs  : {already_present}")
        print(f"To restore          : {len(pending)} (full ZIPs would be {_fmt_size(total_archive_bytes)})")
        print(f"Force overwrite     : {bool(args.force)}")
        print("\nRun with --execute to restore ONLY *.json via HTTP Range requests.")
        return 0

    print("=== Auto-Dataset JSON Restore from Drive (EXECUTE) ===")
    restored = 0
    errors: list[tuple[str, str]] = []
    total_downloaded = 0
    total_skipped_bytes = 0

    for idx, (rel_path, ent, dest_dir) in enumerate(pending, 1):
        fid = str(ent.get("drive_file_id") or "").strip()
        fsize = int(ent.get("size_bytes") or 0)
        try:
            res = gdrive_sync.extract_json_files_from_drive_zip(
                fid,
                dest_dir,
                file_size=fsize if fsize > 0 else None,
                overwrite=bool(args.force),
            )
            dl = int(res.get("bytes_downloaded") or 0)
            arc = int(res.get("archive_size") or fsize)
            total_downloaded += dl
            total_skipped_bytes += max(0, arc - dl)
            restored += 1
            names = ", ".join(res.get("extracted") or []) or "(already present)"
            print(
                f"[{idx}/{len(pending)}] OK    {rel_path} -> {dest_dir} "
                f"[{names}] (dl {_fmt_size(dl)} / zip {_fmt_size(arc)})"
            )
        except Exception as exc:
            errors.append((rel_path, str(exc)))
            print(f"[{idx}/{len(pending)}] ERROR {rel_path}: {exc}")

    print("\n=== Summary ===")
    print(f"Restored archives   : {restored}/{len(pending)}")
    print(f"Downloaded (Range)  : {_fmt_size(total_downloaded)}")
    print(f"Bandwidth saved     : {_fmt_size(total_skipped_bytes)}")
    print(f"Errors              : {len(errors)}")
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
