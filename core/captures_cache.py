"""Thread-safe mtime + per-folder fingerprint cache for GET /api/captures."""

from dataclasses import dataclass, field
import os
from pathlib import Path
import threading
import time
from typing import Callable, Dict, List, Optional, Set, Tuple

_LIST_TTL_SECONDS = 30.0
_STAT_FILES = (
    "chapter_info.json",
    "ocr_bubbles.json",
    "translated_bubbles.json",
    "prev_translated_bubbles.json",
    "chapter_vault.sflow",
    "prepared",
    "translated",
)


@dataclass
class _RootCache:
    folder_cache: Dict[str, Tuple[tuple, float, dict]] = field(default_factory=dict)
    dirty_folders: Set[str] = field(default_factory=set)
    full_invalidated: bool = True
    cached_dir_mtime_ns: Optional[int] = None
    cached_at: float = 0.0
    ordered_folders: List[Tuple[float, str]] = field(default_factory=list)
    generation: int = 0
    refreshing: bool = False


_cache_lock = threading.Lock()
_root_caches: Dict[str, _RootCache] = {}


def _root_key(captures_dir: Path) -> str:
    return str(captures_dir.resolve())


def _get_root_cache_locked(key: str) -> _RootCache:
    rc = _root_caches.get(key)
    if rc is None:
        rc = _RootCache()
        _root_caches[key] = rc
    return rc


def invalidate_captures_cache(
    folder: Optional[str] = None,
    captures_dir: Optional[Path] = None,
) -> None:
    """Invalidate one capture folder or the full captures listing cache.

    Never holds `_cache_lock` across filesystem I/O.
    """
    with _cache_lock:
        if captures_dir is not None:
            targets = [_get_root_cache_locked(_root_key(captures_dir))]
        else:
            targets = list(_root_caches.values())

        for rc in targets:
            rc.generation += 1
            if folder is not None:
                fname = Path(folder).name
                rc.dirty_folders.add(fname)
                rc.folder_cache.pop(fname, None)
            else:
                rc.full_invalidated = True
                rc.dirty_folders.clear()
                rc.folder_cache.clear()
                rc.ordered_folders.clear()


def _folder_fingerprint(path: str) -> Tuple[tuple, float]:
    """Compute a lightweight stat-only fingerprint for a single capture folder."""
    st = os.stat(path)
    sub = []
    for fn in _STAT_FILES:
        fp = os.path.join(path, fn)
        try:
            fst = os.stat(fp)
            sub.append((fst.st_mtime_ns, fst.st_size))
        except OSError:
            sub.append(None)
    return ((st.st_mtime_ns, tuple(sub)), st.st_mtime)


def _merge_dataset_flags(
    ordered: List[Tuple[float, str]],
    folder_cache: Dict[str, Tuple[tuple, float, dict]],
    dataset_folders: Set[str],
) -> List[dict]:
    out: List[dict] = []
    for _mt, name in ordered:
        cached = folder_cache.get(name)
        if cached is None:
            continue
        entry = cached[2]
        out.append({**entry, "in_dataset": name in dataset_folders})
    return out


def _run_full_scan(
    captures_dir: Path,
    key: str,
    dir_mtime_ns: int,
    start_gen: int,
    prev_cache: Dict[str, Tuple[tuple, float, dict]],
    build_entry_fn: Callable[[Path], dict],
) -> Tuple[List[Tuple[float, str]], Dict[str, Tuple[tuple, float, dict]], bool]:
    """Scan captures_dir reusing unchanged entries via stat fingerprint.

    Returns (ordered, new_cache, changed).
    """
    new_cache: Dict[str, Tuple[tuple, float, dict]] = {}
    changed = False
    try:
        entries = [e for e in os.scandir(captures_dir) if e.is_dir()]
    except OSError:
        return [], {}, False

    for entry in entries:
        try:
            fp, mtime = _folder_fingerprint(entry.path)
        except OSError:
            continue
        prev = prev_cache.get(entry.name)
        if prev is not None and prev[0] == fp:
            new_cache[entry.name] = (fp, mtime, prev[2])
        else:
            changed = True
            try:
                built = build_entry_fn(Path(entry.path))
                new_cache[entry.name] = (fp, mtime, built)
            except OSError:
                continue

    if len(new_cache) != len(prev_cache) or set(new_cache.keys()) != set(prev_cache.keys()):
        changed = True

    ordered = sorted(
        ((v[1], k) for k, v in new_cache.items()),
        key=lambda item: item[0],
        reverse=True,
    )

    with _cache_lock:
        rc = _get_root_cache_locked(key)
        if rc.generation == start_gen:
            rc.folder_cache = new_cache
            rc.ordered_folders = ordered
            rc.cached_dir_mtime_ns = dir_mtime_ns
            rc.cached_at = time.monotonic()
            rc.full_invalidated = False
            rc.dirty_folders.clear()

    return ordered, new_cache, changed


def warm_captures_cache(
    captures_dir: Path,
    build_entry_fn: Callable[[Path], dict],
) -> int:
    """Pre-populate the captures listing cache in the background on server startup."""
    if not captures_dir.exists():
        return 0
    try:
        dir_mtime_ns = captures_dir.stat().st_mtime_ns
    except OSError:
        return 0
    key = _root_key(captures_dir)
    with _cache_lock:
        rc = _get_root_cache_locked(key)
        start_gen = rc.generation
        prev_cache = {} if rc.full_invalidated else dict(rc.folder_cache)
    ordered, _new_cache, _changed = _run_full_scan(
        captures_dir, key, dir_mtime_ns, start_gen, prev_cache, build_entry_fn
    )
    return len(ordered)


def get_captures_list(
    captures_dir: Path,
    dataset_folders: Set[str],
    build_entry_fn: Callable[[Path], dict],
) -> List[dict]:
    """Return capture summaries ordered newest-first using a stale-while-revalidate mtime cache."""
    if not captures_dir.exists():
        return []

    try:
        dir_mtime_ns = captures_dir.stat().st_mtime_ns
    except OSError:
        return []

    key = _root_key(captures_dir)
    now = time.monotonic()

    # Check Fast Path A (warm hit), Fast Path B (dirty subset), or Fast Path C (stale-while-revalidate)
    to_refresh: Optional[Set[str]] = None
    start_gen = 0
    prev_cache: Dict[str, Tuple[tuple, float, dict]] = {}
    stale_snapshot: Optional[List[dict]] = None
    spawn_bg_refresh = False

    with _cache_lock:
        rc = _get_root_cache_locked(key)
        is_fresh = (
            not rc.full_invalidated
            and rc.cached_dir_mtime_ns == dir_mtime_ns
            and (now - rc.cached_at) < _LIST_TTL_SECONDS
        )
        if is_fresh and not rc.dirty_folders:
            return _merge_dataset_flags(rc.ordered_folders, rc.folder_cache, dataset_folders)
        if is_fresh and rc.dirty_folders:
            to_refresh = set(rc.dirty_folders)
            start_gen = rc.generation
        elif not rc.full_invalidated and not rc.dirty_folders and rc.ordered_folders:
            # Fast Path C: Stale-while-revalidate — return cached snapshot immediately (~1ms)
            # and refresh in a single background daemon thread.
            stale_snapshot = _merge_dataset_flags(rc.ordered_folders, rc.folder_cache, dataset_folders)
            if not rc.refreshing:
                rc.refreshing = True
                start_gen = rc.generation
                prev_cache = dict(rc.folder_cache)
                spawn_bg_refresh = True
        else:
            start_gen = rc.generation
            prev_cache = {} if rc.full_invalidated else dict(rc.folder_cache)

    if stale_snapshot is not None:
        if spawn_bg_refresh:
            def _bg_refresh() -> None:
                try:
                    _ord, _nc, changed = _run_full_scan(
                        captures_dir, key, dir_mtime_ns, start_gen, prev_cache, build_entry_fn
                    )
                    if changed:
                        try:
                            from core.events import publish_event
                            publish_event("captures_changed", {"action": "bulk"})
                        except Exception:
                            pass
                finally:
                    with _cache_lock:
                        _get_root_cache_locked(key).refreshing = False

            threading.Thread(target=_bg_refresh, name="captures-cache-swr", daemon=True).start()
        return stale_snapshot

    # Fast Path B: refresh only explicitly invalidated folders
    if to_refresh is not None:
        refreshed: Dict[str, Optional[Tuple[tuple, float, dict]]] = {}
        for fname in to_refresh:
            fpath = captures_dir / fname
            if fpath.is_dir():
                try:
                    fp, mtime = _folder_fingerprint(str(fpath))
                    entry = build_entry_fn(fpath)
                    refreshed[fname] = (fp, mtime, entry)
                except OSError:
                    refreshed[fname] = None
            else:
                refreshed[fname] = None

        with _cache_lock:
            rc = _get_root_cache_locked(key)
            if rc.generation == start_gen:
                for fname, val in refreshed.items():
                    if val is None:
                        rc.folder_cache.pop(fname, None)
                    else:
                        rc.folder_cache[fname] = val
                    rc.dirty_folders.discard(fname)
                rc.ordered_folders = sorted(
                    ((v[1], k) for k, v in rc.folder_cache.items()),
                    key=lambda item: item[0],
                    reverse=True,
                )
                return _merge_dataset_flags(rc.ordered_folders, rc.folder_cache, dataset_folders)

            # A concurrent invalidation happened; return merged view of refreshed entries
            merged = dict(rc.folder_cache)
            for fname, val in refreshed.items():
                if val is None:
                    merged.pop(fname, None)
                else:
                    merged[fname] = val
            ordered = sorted(
                ((v[1], k) for k, v in merged.items()),
                key=lambda item: item[0],
                reverse=True,
            )
            return _merge_dataset_flags(ordered, merged, dataset_folders)

    # Cold Start Path: synchronous full scan (pre-warmed on server boot)
    ordered, new_cache, _changed = _run_full_scan(
        captures_dir, key, dir_mtime_ns, start_gen, prev_cache, build_entry_fn
    )
    return _merge_dataset_flags(ordered, new_cache, dataset_folders)
