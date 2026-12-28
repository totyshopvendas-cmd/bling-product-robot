"""Exact image identity only: no filename matching or perceptual similarity."""
import asyncio
import hashlib
import io
import ipaddress
import socket
from urllib.parse import urlsplit, urljoin

import httpx
from PIL import Image, ImageOps


def unique_urls(urls):
    return list(dict.fromkeys(u for u in urls or [] if isinstance(u, str) and u.startswith(("https://", "http://"))))


def gallery(product):
    images = (product.get("midia") or {}).get("imagens") or {}
    result = []
    # imagemURL is a cover alias, not an additional gallery entry.
    for source in ("internas", "externas"):
        for image in images.get(source) or []:
            result.append({"index": len(result) + 1, "source": source,
                           "url": image.get("link") or ""})
    return result


def pixel_identity(data):
    with Image.open(io.BytesIO(data)) as image:
        if image.width * image.height > 20_000_000 or getattr(image, "n_frames", 1) != 1:
            return None
        normalized = ImageOps.exif_transpose(image).convert("RGBA")
        digest = hashlib.sha256()
        digest.update(f"{normalized.width}x{normalized.height}:RGBA:".encode())
        digest.update(normalized.tobytes())
        return digest.hexdigest()


async def public_url(url):
    parsed = urlsplit(url)
    if parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username or parsed.password:
        return False
    if parsed.port not in {None, 80, 443}:
        return False
    answers = await asyncio.get_running_loop().getaddrinfo(parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
    return bool(answers) and all(ipaddress.ip_address(a[4][0]).is_global for a in answers)


async def fingerprint(url):
    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
            for _ in range(4):
                if not await public_url(url):
                    return None
                async with client.stream("GET", url) as response:
                    if response.is_redirect:
                        url = urljoin(url, response.headers.get("location", ""))
                        continue
                    if response.status_code != 200 or not response.headers.get("content-type", "").lower().startswith("image/"):
                        return None
                    data = bytearray()
                    async for chunk in response.aiter_bytes():
                        data.extend(chunk)
                        if len(data) > 8 * 1024 * 1024:
                            return None
                    return await asyncio.to_thread(pixel_identity, bytes(data))
    except Exception:
        return None
    return None


async def inspect_gallery(product, cache=None):
    cache = cache if cache is not None else {}
    groups, unknown = {}, []
    photos = gallery(product)
    for photo in photos:
        url = photo["url"]
        if url not in cache:
            cache[url] = await fingerprint(url) if url else None
        key = cache[url]
        if key:
            groups.setdefault(key, []).append(photo["index"])
        else:
            unknown.append(photo["index"])
    duplicate_groups = [indexes for indexes in groups.values() if len(indexes) > 1]
    return {"image_count": len(photos), "duplicate_groups": duplicate_groups,
            "duplicate_count": sum(len(group) - 1 for group in duplicate_groups),
            "unconfirmed_images": unknown}