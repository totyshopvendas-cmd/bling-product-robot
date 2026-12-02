"""Helpers puros para impedir fallback de mídia do fornecedor no Bling."""
from typing import List


def bling_image_links(product: dict) -> List[str]:
    """Return only image links currently present in a Bling product response."""
    images = ((product or {}).get("midia") or {}).get("imagens") or {}
    links: List[str] = []
    for group in ("internas", "externas"):
        for image in images.get(group) or []:
            link = (image or {}).get("link") or ""
            if link and link not in links:
                links.append(link)
    return links
