"""Pure tests for conservative variation-image color matching."""
import asyncio
import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import bling_variations
from bling_variations import _image_color_matches, _image_plan_for_variations


def test_image_filename_color_matches_variation():
    assert _image_color_matches("Cor:Azul", "https://cdn.example/produto-azul-01.jpg")
    assert _image_color_matches("Azul Marinho", "https://cdn.example/produto-azul-marinho.jpg")
    assert _image_color_matches("Preta", "https://cdn.example/item_black.png")
    assert not _image_color_matches("Azul", "https://cdn.example/item-01.jpg")


def test_image_plan_assigns_only_matching_color_images():
    plan, fallback = _image_plan_for_variations(
        ["Azul", "Preto"],
        [
            "https://cdn.example/item-azul.jpg",
            "https://cdn.example/item-preto.jpg",
        ],
    )
    assert plan["Azul"] == ["https://cdn.example/item-azul.jpg"]
    assert plan["Preto"] == ["https://cdn.example/item-preto.jpg"]
    assert fallback == []


def test_image_plan_uses_parent_fallback_when_filename_is_generic():
    urls = ["https://cdn.example/item-01.jpg", "https://cdn.example/item-02.jpg"]
    plan, fallback = _image_plan_for_variations(["Azul", "Preto"], urls)
    assert plan["Azul"] == urls
    assert plan["Preto"] == urls
    assert fallback == ["Azul", "Preto"]


class _FakeResponse:
    def __init__(self, data, status_code=200):
        self.status_code = status_code
        self._data = data
        self.text = ""

    def json(self):
        return self._data


def test_create_variations_fallback_copies_parent_images_once_when_child_is_empty(monkeypatch):
    """Bling cloneInfo does NOT copy images onto variations: generic parent
    filenames must copy 1 deduplicated set of parent photos onto each empty
    variation without duplicating on subsequent runs."""
    parent_urls = [f"https://orgbling.s3.amazonaws.com/p/foto-{i}.jpg" for i in range(1, 8)]
    calls = []
    child_store = {501: [], 502: []}

    async def fake_request(method, path, **kwargs):
        calls.append((method, path, kwargs.get("json")))
        if method == "PATCH" and path == "/produtos/500":
            return _FakeResponse({"data": {"variations": {"saved": [
                {"id": 501, "nomeVariacao": "Cor:Preto"},
                {"id": 502, "nomeVariacao": "Cor:Branco"},
            ]}}})
        if method == "GET" and path == "/produtos/500":
            return _FakeResponse({"data": {"midia": {"imagens": {
                "internas": [{"link": u} for u in parent_urls],
            }}}})
        if method == "GET" and path in ("/produtos/501", "/produtos/502"):
            cid = int(path.rsplit("/", 1)[-1])
            return _FakeResponse({"data": {"midia": {"imagens": {
                "internas": list(child_store[cid]),
            }}}})
        if method == "PATCH" and path in ("/produtos/501", "/produtos/502"):
            cid = int(path.rsplit("/", 1)[-1])
            imgs = ((kwargs.get("json") or {}).get("midia") or {}).get("imagens", {}).get("imagensURL") or []
            child_store[cid].extend(imgs)
            return _FakeResponse({"data": {"id": cid}})
        raise AssertionError(f"Unexpected Bling call: {method} {path}")

    async def noop(*_args, **_kwargs):
        return None

    async def zero_stock(*_args, **_kwargs):
        return 0

    monkeypatch.setattr(bling_variations.bling_service, "bling_request", fake_request)
    monkeypatch.setattr(bling_variations, "_set_children_stock", noop)
    monkeypatch.setattr(bling_variations, "_read_parent_stock_with_retry", zero_stock)
    monkeypatch.setattr(bling_variations, "add_log", noop)

    result = asyncio.run(bling_variations.create_variations(
        500,
        {"nome": "Umidificador", "codigo": "UM-1", "preco": 50},
        ["Preto", "Branco"],
        total_stock=0,
        parent_images=parent_urls,
    ))

    assert result["created"] == 2
    child_patches = [c for c in calls if c[0] == "PATCH" and c[1] in ("/produtos/501", "/produtos/502")]
    assert len(child_patches) == 2
    assert len(child_store[501]) == 7
    assert len(child_store[502]) == 7
    # Re-running fill_empty_variation_images must NOT patch children that already have photos
    copied_again = asyncio.run(bling_variations.fill_empty_variation_images(
        500,
        {
            "id": 500,
            "variacoes": [
                {"id": 501, "variacao": {"nome": "Cor:Preto"}},
                {"id": 502, "variacao": {"nome": "Cor:Branco"}},
            ],
        },
    ))
    assert copied_again == 0
    assert len([c for c in calls if c[0] == "PATCH" and c[1] in ("/produtos/501", "/produtos/502")]) == 2


def test_copy_images_skips_child_that_already_has_images_in_bling(monkeypatch):
    """If Bling already holds images on the variation, never PATCH imagensURL."""
    calls = []

    async def fake_request(method, path, **kwargs):
        calls.append((method, path, kwargs.get("json")))
        if method == "GET" and path == "/produtos/601":
            return _FakeResponse({"data": {"midia": {"imagens": {
                "internas": [{"link": "https://orgbling.s3.amazonaws.com/existing.jpg"}],
            }}}})
        raise AssertionError(f"Should not PATCH when child already has images: {method} {path}")

    async def noop(*_args, **_kwargs):
        return None

    monkeypatch.setattr(bling_variations.bling_service, "bling_request", fake_request)
    monkeypatch.setattr(bling_variations, "add_log", noop)

    copied = asyncio.run(bling_variations._copy_images_to_children(
        [601],
        ["https://orgbling.s3.amazonaws.com/produto-azul.jpg"],
    ))

    assert copied == 0
    assert [c for c in calls if c[0] == "PATCH"] == []


def test_copy_images_sends_single_deduped_patch_only_when_empty_and_is_idempotent(monkeypatch):
    """Copies deduplicated URLs once when child has 0 images; never clears with
    empty PATCH and never duplicates on a second run."""
    child_images = []
    patch_payloads = []

    async def fake_request(method, path, **kwargs):
        if method == "GET" and path == "/produtos/701":
            return _FakeResponse({"data": {"midia": {"imagens": {
                "internas": list(child_images),
            }}}})
        if method == "PATCH" and path == "/produtos/701":
            payload = kwargs.get("json") or {}
            patch_payloads.append(payload)
            imgs = ((payload.get("midia") or {}).get("imagens") or {}).get("imagensURL") or []
            child_images.extend(imgs)
            return _FakeResponse({"data": {"id": 701}})
        raise AssertionError(f"Unexpected call: {method} {path}")

    async def noop(*_args, **_kwargs):
        return None

    monkeypatch.setattr(bling_variations.bling_service, "bling_request", fake_request)
    monkeypatch.setattr(bling_variations, "add_log", noop)

    urls = [
        "https://orgbling.s3.amazonaws.com/a/item-azul.jpg?sig=1",
        "https://orgbling.s3.amazonaws.com/b/item-azul.jpg?sig=2",
        "data:image/png;base64,abc",
    ]
    first = asyncio.run(bling_variations._copy_images_to_children([701], urls))
    second = asyncio.run(bling_variations._copy_images_to_children([701], urls))

    assert first == 1
    assert second == 0
    assert len(patch_payloads) == 1
    assert patch_payloads[0] == {
        "midia": {
            "imagens": {
                "imagensURL": [{"link": "https://orgbling.s3.amazonaws.com/a/item-azul.jpg?sig=1"}],
            }
        }
    }


def test_create_variations_never_uses_external_parent_images_when_bling_parent_is_empty(monkeypatch):
    """When Bling parent has no images, never upload external JohnDrop URLs."""
    calls = []

    async def fake_request(method, path, **kwargs):
        calls.append((method, path, kwargs.get("json")))
        if method == "PATCH" and path == "/produtos/800":
            return _FakeResponse({"data": {"variations": {"saved": [
                {"id": 801, "nomeVariacao": "Cor:Azul"},
            ]}}})
        if method == "GET" and path == "/produtos/800":
            return _FakeResponse({"data": {"midia": {"imagens": {"internas": [], "externas": []}}}})
        raise AssertionError(f"Unexpected call: {method} {path}")

    async def noop(*_args, **_kwargs):
        return None

    async def zero_stock(*_args, **_kwargs):
        return 0

    monkeypatch.setattr(bling_variations.bling_service, "bling_request", fake_request)
    monkeypatch.setattr(bling_variations, "_set_children_stock", noop)
    monkeypatch.setattr(bling_variations, "_read_parent_stock_with_retry", zero_stock)
    monkeypatch.setattr(bling_variations, "add_log", noop)

    result = asyncio.run(bling_variations.create_variations(
        800,
        {"nome": "Produto", "codigo": "P-800", "preco": 25},
        ["Azul"],
        total_stock=0,
        parent_images=["https://jonhdrop.com.br/uploads/item-azul.jpg"],
    ))

    assert result["created"] == 1
    assert [c for c in calls if c[0] == "PATCH" and c[1] == "/produtos/801"] == []


def test_create_variations_copies_color_match_for_matched_and_parent_fallback_for_unmatched(monkeypatch):
    """In mixed mode, the color-matched child gets its matched color URL and the
    unmatched empty child gets 1 deduplicated copy of the parent's photos."""
    calls = []
    parent_urls = [
        "https://orgbling.s3.amazonaws.com/p/item-azul.jpg",
        "https://orgbling.s3.amazonaws.com/p/foto-generica.jpg",
    ]

    async def fake_request(method, path, **kwargs):
        calls.append((method, path, kwargs.get("json")))
        if method == "PATCH" and path == "/produtos/900":
            return _FakeResponse({"data": {"variations": {"saved": [
                {"id": 901, "nomeVariacao": "Cor:Azul"},
                {"id": 902, "nomeVariacao": "Cor:Branco"},
            ]}}})
        if method == "GET" and path == "/produtos/900":
            return _FakeResponse({"data": {"midia": {"imagens": {
                "internas": [{"link": u} for u in parent_urls],
            }}}})
        if method == "GET" and path in ("/produtos/901", "/produtos/902"):
            return _FakeResponse({"data": {"midia": {"imagens": {"internas": [], "externas": []}}}})
        if method == "PATCH" and path in ("/produtos/901", "/produtos/902"):
            return _FakeResponse({"data": {"id": int(path.rsplit("/", 1)[-1])}})
        raise AssertionError(f"Unexpected call: {method} {path}")

    async def noop(*_args, **_kwargs):
        return None

    async def zero_stock(*_args, **_kwargs):
        return 0

    monkeypatch.setattr(bling_variations.bling_service, "bling_request", fake_request)
    monkeypatch.setattr(bling_variations, "_set_children_stock", noop)
    monkeypatch.setattr(bling_variations, "_read_parent_stock_with_retry", zero_stock)
    monkeypatch.setattr(bling_variations, "add_log", noop)

    result = asyncio.run(bling_variations.create_variations(
        900,
        {"nome": "Produto", "codigo": "P-900", "preco": 30},
        ["Azul", "Branco"],
        total_stock=0,
    ))

    assert result["created"] == 2
    patch_901 = [c[2] for c in calls if c[0] == "PATCH" and c[1] == "/produtos/901"]
    patch_902 = [c[2] for c in calls if c[0] == "PATCH" and c[1] == "/produtos/902"]
    assert patch_901 == [{
        "midia": {"imagens": {"imagensURL": [{"link": "https://orgbling.s3.amazonaws.com/p/item-azul.jpg"}]}}
    }]
    assert patch_902 == [{
        "midia": {"imagens": {"imagensURL": [
            {"link": "https://orgbling.s3.amazonaws.com/p/item-azul.jpg"},
            {"link": "https://orgbling.s3.amazonaws.com/p/foto-generica.jpg"},
        ]}}
    }]
