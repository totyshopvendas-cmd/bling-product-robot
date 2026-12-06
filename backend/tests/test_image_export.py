"""Tests for the automatic parent/simple image export."""
import asyncio
import io
import os
import sys
import zipfile

from PIL import Image

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import bling_image_export as bie


def _png_bytes(color):
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), color).save(buf, format="PNG")
    return buf.getvalue()


def test_unique_images_deduplicates_by_filename_and_skips_missing_links():
    images = [
        {"filename": "Foto A.jpg", "link": "https://cdn/a-1"},
        {"filename": "foto a.jpg", "link": "https://cdn/a-2"},
        {"filename": "Foto B.jpg", "link": "https://cdn/b"},
        {"filename": "sem-link.jpg", "link": ""},
    ]
    result = bie._unique_images(images)
    assert [item["filename"] for item in result] == ["Foto A.jpg", "Foto B.jpg"]


def test_build_export_contains_only_parents_and_simples_with_manifest(monkeypatch, tmp_path):
    monkeypatch.setattr(bie, "exports_dir", lambda: tmp_path)

    async def fake_download(_client, _sem, img):
        return _png_bytes(img["color"])

    monkeypatch.setattr(bie, "_download", fake_download)
    records = [
        {
            "product_id": 10,
            "sku": "PAI/01",
            "nome": "Produto pai",
            "formato": "V",
            "images": [
                {"filename": "capa.jpg", "link": "https://cdn/pai", "color": (255, 0, 0)},
                {"filename": "CAPA.JPG", "link": "https://cdn/pai-dup", "color": (0, 255, 0)},
            ],
        },
        {
            "product_id": 20,
            "sku": "SIMPLES 02",
            "nome": "Produto simples",
            "formato": "S",
            "images": [
                {"filename": "solo.png", "link": "https://cdn/solo", "color": (0, 0, 255)},
            ],
        },
        {
            "product_id": 21,
            "sku": "FILHA-02",
            "nome": "Variação filha",
            "formato": "V",
            "images": [],
        },
    ]

    result = asyncio.run(bie.build_image_export(records, export_id="scan_test"))
    assert result["ok"] is True
    assert bie.get_export_state()["images_found"] == 2
    assert bie.get_export_state()["images_downloaded"] == 2

    archive_path = tmp_path / result["file_name"]
    with zipfile.ZipFile(archive_path) as archive:
        names = set(archive.namelist())
        assert "BANCO_DE_IMAGENS_BLING/Produtos_Pai/PAI_01/01_capa.jpg" in names
        assert "BANCO_DE_IMAGENS_BLING/Produtos_Simples/SIMPLES_02/01_solo.png" in names
        assert not any("FILHA" in name for name in names)
        manifest = archive.read("BANCO_DE_IMAGENS_BLING/INDICE_IMAGENS.csv").decode("utf-8-sig")
        assert "produto_pai;" not in manifest
        assert "produto_pai" in manifest
        assert "produto_simples" in manifest
        assert "BANCO_DE_IMAGENS_BLING/LEIA-ME.txt" in names
