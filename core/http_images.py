"""Smart HTTP image fetching, Referer/Origin fallback, and proxy client pooling."""

import re
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlparse

import httpx

from core.config import DEFAULT_UA

KNOWN_CDN_REFERERS = {
    "pstatic.net": "https://www.webtoons.com/",
    "webtoons.com": "https://www.webtoons.com/",
    "mangalik.net": "https://mangaleknet.com/",
    "mangaleknet.com": "https://mangaleknet.com/",
}

_proxy_client: Optional[httpx.AsyncClient] = None


def get_proxy_client() -> httpx.AsyncClient:
    """Return a shared connection-pooled httpx.AsyncClient for /proxy-img."""
    global _proxy_client
    if _proxy_client is None or _proxy_client.is_closed:
        _proxy_client = httpx.AsyncClient(
            timeout=15.0,
            follow_redirects=True,
            limits=httpx.Limits(max_connections=40, max_keepalive_connections=20),
        )
    return _proxy_client


def infer_referer(img_url: str, referer: str) -> str:
    """Infer an appropriate Referer header for an image URL."""
    if referer and referer.startswith(("http://", "https://")):
        p = urlparse(referer)
        return f"{p.scheme}://{p.netloc}/"
    host = (urlparse(img_url).hostname or "").lower()
    for suffix, ref in KNOWN_CDN_REFERERS.items():
        if host.endswith(suffix):
            return ref
    p = urlparse(img_url)
    return f"{p.scheme}://{p.netloc}/" if p.scheme and p.netloc else ""


def detect_image_ext(content: bytes, content_type: str, url: str) -> str:
    """Detect image file extension from magic bytes, Content-Type, or URL."""
    ct = (content_type or "").lower()
    if content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return ".webp"
    if content[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if content[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if "webp" in ct or url.lower().endswith(".webp"):
        return ".webp"
    if "jpeg" in ct or "jpg" in ct or re.search(r"\.jpe?g(\?|$)", url, re.I):
        return ".jpg"
    if "png" in ct or url.lower().endswith(".png"):
        return ".png"
    return ".png"


async def fetch_image_bytes_smart(
    client: httpx.AsyncClient,
    url: str,
    referer: str = "",
    min_bytes: int = 200,
) -> Optional[Tuple[bytes, str, str]]:
    """Fetch an image trying Referer+Origin first, then no-Referer, then image's own origin."""
    base_headers = {
        "User-Agent": DEFAULT_UA,
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
    }
    p_img = urlparse(url)
    own_origin = f"{p_img.scheme}://{p_img.netloc}/" if p_img.scheme and p_img.netloc else ""

    attempts: List[Dict[str, str]] = []
    if referer:
        h1 = dict(base_headers)
        h1["Referer"] = referer
        pr = urlparse(referer)
        if pr.scheme and pr.netloc:
            h1["Origin"] = f"{pr.scheme}://{pr.netloc}"
        attempts.append(h1)
    attempts.append(dict(base_headers))
    if own_origin and own_origin != referer:
        h3 = dict(base_headers)
        h3["Referer"] = own_origin
        attempts.append(h3)

    for hdrs in attempts:
        try:
            r = await client.get(url, headers=hdrs)
            ct = (r.headers.get("content-type") or "").lower()
            if r.status_code == 200 and len(r.content) > min_bytes and not ct.startswith("text/html"):
                ext = detect_image_ext(r.content, ct, url)
                return r.content, ct or f"image/{ext.lstrip('.')}", ext
        except Exception:
            continue
    return None
