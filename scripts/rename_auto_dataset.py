import time
from pathlib import Path

AUTO_DATASET_DIR = Path("data") / "auto_dataset"
LANG_PREFIXES = ("cn_", "kr_", "en_")


def rename_unprefixed_folders(
    base_dir: Path = AUTO_DATASET_DIR,
    default_prefix: str = "cn",
    seen_skips: set[str] | None = None,
) -> None:
    if not base_dir.exists():
        return

    folders = [p for p in base_dir.iterdir() if p.is_dir()]
    existing_names = {p.name for p in folders}

    unprefixed_no_match: list[Path] = []
    for folder in folders:
        name = folder.name
        if name.startswith(LANG_PREFIXES):
            continue

        has_match = any(f"{pfx}{name}" in existing_names for pfx in LANG_PREFIXES)
        if has_match:
            if seen_skips is not None and name not in seen_skips:
                print(f"[SKIP] Match exists for '{name}', keeping as-is.")
                seen_skips.add(name)
            continue

        unprefixed_no_match.append(folder)

    # Wait until at least 2 unprefixed folders without a match exist,
    # then rename the older one(s) and keep the newest one untouched.
    if len(unprefixed_no_match) < 2:
        return

    unprefixed_no_match.sort(key=lambda p: p.stat().st_mtime)
    for folder in unprefixed_no_match[:-1]:
        name = folder.name
        target_name = f"{default_prefix}_{name}"
        target_path = base_dir / target_name
        try:
            folder.rename(target_path)
            existing_names.add(target_name)
            print(f"[RENAMED] '{name}' -> '{target_name}'")
        except (PermissionError, OSError) as exc:
            print(f"[WAIT] '{name}' busy ({exc}), will retry...")


def watch_auto_dataset(interval_seconds: float = 2.0) -> None:
    print(f"Watching {AUTO_DATASET_DIR} every {interval_seconds}s... (Ctrl+C to stop)")
    seen_skips: set[str] = set()
    try:
        while True:
            rename_unprefixed_folders(seen_skips=seen_skips)
            time.sleep(interval_seconds)
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    watch_auto_dataset()
