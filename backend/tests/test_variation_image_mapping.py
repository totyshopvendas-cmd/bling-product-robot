"""Pure tests for conservative variation-image color matching."""
import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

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
