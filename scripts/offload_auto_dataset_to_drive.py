"""One-shot resumable CLI to offload data/auto_dataset/ ZIPs (including v1/) to Google Drive.

Usage:
  Preview (safe default, no uploads or deletions):
    .\\ocr-env\\Scripts\\python.exe scripts/offload_auto_dataset_to_drive.py --dry-run

  Upload all un-uploaded ZIPs (keeps local files intact):
    .\\ocr-env\\Scripts\\python.exe scripts/offload_auto_dataset_to_drive.py --execute

  Upload + verify + delete local direct archives (keeps v1/ locally):
    .\\ocr-env\\Scripts\\python.exe scripts/offload_auto_dataset_to_drive.py --execute --delete-local

  Upload + verify + delete local direct AND v1/ archives (explicit opt-in):
    .\\ocr-env\\Scripts\\python.exe scripts/offload_auto_dataset_to_drive.py --execute --delete-local --delete-local-v1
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Safely offload data/auto_dataset/ ZIP archives to Google Drive with verification."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview counts and byte totals without uploading or deleting (default).",
    )
    mode.add_argument(
        "--execute",
        action="store_true",
        help="Upload un-uploaded ZIPs to Google Drive, verify size/md5, and update the Drive index.",
    )
    parser.add_argument(
        "--delete-local",
        action="store_true",
        help="Delete verified local direct (non-v1) ZIP archives after Drive verification.",
    )
    parser.add_argument(
        "--delete-local-v1",
        action="store_true",
        help="Explicit opt-in: delete verified local v1/ ZIP archives after Drive verification.",
    )
    parser.add_argument(
        "--no-v1",
        action="store_true",
        help="Exclude data/auto_dataset/v1/ from scan and upload.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Process at most N archives (useful for testing on a small batch first).",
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
    include_v1 = not bool(args.no_v1)

    if is_execute and not gdrive_sync.is_authorized():
        print("[ERROR] Google Drive is not authorized. Run Drive sign-in in ScanFlow Studio first.")
        return 1

    if not is_execute:
        res = dm.offload_auto_dataset_batch(
            args.auto_dir,
            dry_run=True,
            include_v1=include_v1,
            delete_local=bool(args.delete_local),
            delete_local_v1=bool(args.delete_local_v1),
            limit=args.limit,
            index_path=args.index_path,
        )
        print("=== Auto-Dataset Google Drive Offload (DRY-RUN PREVIEW) ===")
        print(f"Auto dir            : {args.auto_dir}")
        print(f"Drive index         : {args.index_path}")
        print(f"Drive authorized    : {gdrive_sync.is_authorized()}")
        print(f"Total ZIPs scanned  : {res['total_zips']} (direct={res['direct_count']}, v1={res['v1_count']})")
        print(f"Already verified    : {res['already_synced_count']}")
        print(f"To upload           : {res['to_upload_count']} ({_fmt_size(res['to_upload_bytes'])})")
        print(f"Reclaimable direct  : {_fmt_size(res['reclaimable_direct_bytes'])}")
        print(f"Reclaimable v1/     : {_fmt_size(res['reclaimable_v1_bytes'])}")
        print(
            f"Will reclaim w/flags: {_fmt_size(res['reclaimable_bytes'])} "
            f"(delete_local={bool(args.delete_local)}, delete_local_v1={bool(args.delete_local_v1)})"
        )
        print("\nRun with --execute to upload (and optionally --delete-local / --delete-local-v1).")
        return 0

    def _on_progress(ev: dict) -> None:
        idx = ev.get("index", 0)
        total = ev.get("total", 0)
        rel = ev.get("rel_path", "")
        st = ev.get("status", "")
        if st == "uploaded":
            rec = int(ev.get("reclaimed_bytes") or 0)
            extra = f" (reclaimed {_fmt_size(rec)})" if rec > 0 else " (kept local)"
            print(f"[{idx}/{total}] OK      {rel}{extra}")
        elif st == "already_synced":
            print(f"[{idx}/{total}] SKIP    {rel} (already verified on Drive)")
        else:
            print(f"[{idx}/{total}] ERROR   {rel}: {ev.get('error', '')}")

    print("=== Auto-Dataset Google Drive Offload (EXECUTE) ===")
    res = dm.offload_auto_dataset_batch(
        args.auto_dir,
        dry_run=False,
        include_v1=include_v1,
        delete_local=bool(args.delete_local),
        delete_local_v1=bool(args.delete_local_v1),
        limit=args.limit,
        index_path=args.index_path,
        progress_cb=_on_progress,
    )
    print("\n=== Summary ===")
    print(f"Uploaded & verified : {res['uploaded_count']}")
    print(f"Already synced      : {res['skipped_already_synced']}")
    print(f"Local deleted       : {res['deleted_local_count']}")
    print(f"Bytes reclaimed     : {_fmt_size(res['reclaimed_bytes'])} ({res['reclaimed_bytes']} bytes)")
    print(f"Errors              : {len(res['errors'])}")
    return 0 if not res["errors"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
