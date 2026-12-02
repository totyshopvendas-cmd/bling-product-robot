from image_safety import bling_image_links


def test_no_bling_image_means_no_safe_variation_image():
    assert bling_image_links({"id": 10, "midia": {"imagens": {}}}) == []


def test_only_images_returned_by_bling_are_eligible():
    product = {
        "midia": {
            "imagens": {
                "internas": [{"link": "https://cdn.bling.com/pai.jpg"}],
                "externas": [{"link": "https://cdn.bling.com/pai-2.jpg"}],
            }
        }
    }
    assert bling_image_links(product) == [
        "https://cdn.bling.com/pai.jpg",
        "https://cdn.bling.com/pai-2.jpg",
    ]
    assert "https://fornecedor.example/imagem.jpg" not in bling_image_links(product)
