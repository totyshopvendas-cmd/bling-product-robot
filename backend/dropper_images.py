"""Compare public supplier images with Bling's resized/re-encoded copies."""
import asyncio
import hashlib
import time
from io import BytesIO
from urllib.parse import urlparse, urljoin

import httpx
import imagehash
from PIL import Image, ImageOps

_cache = {}


def trusted_image_url(url):
    parsed = urlparse(url)
    host = parsed.hostname or ""
    return (parsed.scheme == "https" and not parsed.username and not parsed.password and parsed.port in {None, 443}
            and (host.endswith(".public.blob.vercel-storage.com") or host.endswith(".dropping.com.br")
                 or host == "orgbling.s3.amazonaws.com" or host.endswith(".bling.com.br")))


async def fingerprint(url):
    if not trusted_image_url(url):
        return None
    parsed = urlparse(url)
    # Bling signs the same immutable S3 path with changing query parameters.
    key = hashlib.sha256(f"{parsed.netloc}{parsed.path}".encode()).hexdigest()
    if key in _cache and time.monotonic() - _cache[key][0] < 600:
        return _cache[key][1]
    try:
        async with httpx.AsyncClient(timeout=25, follow_redirects=False) as client:
            current = url
            for _ in range(4):
                if not trusted_image_url(current):
                    return None
                async with client.stream("GET", current) as response:
                    if response.is_redirect:
                        current = urljoin(current, response.headers.get("location", "")); continue
                    if response.status_code != 200 or not response.headers.get("content-type", "").startswith("image/"):
                        return None
                    data = bytearray()
                    async for chunk in response.aiter_bytes():
                        data.extend(chunk)
                        if len(data) > 12_000_000:
                            return None
                    with Image.open(BytesIO(data)) as original:
                        if original.width * original.height > 25_000_000:
                            return None
                        image = ImageOps.exif_transpose(original).convert("RGB")
                        result = (hashlib.sha256(data).hexdigest(), imagehash.phash(image, hash_size=16),
                                  imagehash.dhash(image, hash_size=16), image.width / image.height, imagehash.colorhash(image, binbits=3))
                    while len(_cache) >= 512:
                        oldest = min(_cache, key=lambda cached_key: _cache[cached_key][0])
                        _cache.pop(oldest)
                    _cache[key] = (time.monotonic(), result)
                    return result
    except Exception:
        return None
    return None


async def missing_images(expected, actual):
    expected = list(dict.fromkeys(expected))
    if not actual:
        return expected
    remaining = [url for url in expected if url not in actual]
    if not remaining:
        return []
    semaphore = asyncio.Semaphore(6)
    async def limited(url):
        async with semaphore:
            return await fingerprint(url)
    urls = list(dict.fromkeys(remaining + actual))
    fingerprints = dict(zip(urls, await asyncio.gather(*(limited(url) for url in urls))))
    def matches(first, second):
        return bool(first and second and (first[0] == second[0] or
                    (first[1] - second[1] <= 4 and first[2] - second[2] <= 6 and first[4] - second[4] <= 2 and abs(first[3] - second[3]) < 0.02)))
    return [url for url in remaining if not any(matches(fingerprints.get(url), fingerprints.get(other)) for other in actual)]