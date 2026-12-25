"""Thread-safe in-process Server-Sent Events (SSE) pub/sub bus."""

import asyncio
import json
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

_lock = threading.Lock()
_subscribers: List[Tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = []


def _enqueue_drop_oldest(q: asyncio.Queue, item: Any) -> None:
    try:
        q.put_nowait(item)
    except asyncio.QueueFull:
        try:
            q.get_nowait()
        except asyncio.QueueEmpty:
            pass
        try:
            q.put_nowait(item)
        except asyncio.QueueFull:
            pass


def subscribe(maxsize: int = 64) -> Tuple[asyncio.AbstractEventLoop, asyncio.Queue]:
    """Register an async queue bound to the current running event loop."""
    loop = asyncio.get_running_loop()
    q: asyncio.Queue = asyncio.Queue(maxsize=maxsize)
    with _lock:
        _subscribers.append((loop, q))
    return loop, q


def unsubscribe(sub: Tuple[asyncio.AbstractEventLoop, asyncio.Queue]) -> None:
    """Remove a previously registered subscriber."""
    with _lock:
        try:
            _subscribers.remove(sub)
        except ValueError:
            pass


def publish_event(event_type: str, data: Optional[Dict[str, Any]] = None) -> None:
    """Publish a JSON event to all connected SSE subscribers without blocking.

    Safe to call from synchronous worker threads or async coroutines.
    """
    payload = {
        "type": event_type,
        "data": data if data is not None else {},
        "ts": time.time(),
    }
    with _lock:
        targets = list(_subscribers)
    for loop, q in targets:
        try:
            if loop.is_closed():
                continue
            loop.call_soon_threadsafe(_enqueue_drop_oldest, q, payload)
        except RuntimeError:
            # Event loop closed concurrently during shutdown
            continue


def close_all_subscribers() -> None:
    """Signal all open SSE streams to terminate cleanly during server shutdown."""
    with _lock:
        targets = list(_subscribers)
        _subscribers.clear()
    for loop, q in targets:
        try:
            if loop.is_closed():
                continue
            loop.call_soon_threadsafe(_enqueue_drop_oldest, q, None)
        except RuntimeError:
            continue


def format_sse_event(event_type: str, data: Dict[str, Any]) -> str:
    """Serialize an event name and JSON payload in standard SSE wire format."""
    body = json.dumps(data, ensure_ascii=False)
    return f"event: {event_type}\ndata: {body}\n\n"
