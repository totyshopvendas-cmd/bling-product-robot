"""Unit tests for Bling duplicate/triplicate image analyzer and safe file cleaner."""
import asyncio
import io
import os
import sys

from PIL import Image, ImageDraw

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import bling_image_cleaner as bic
import bling_files_bot as bfb


def _make_image_bytes(pattern: str, fmt: str = "PNG", size=(64, 64), quality: int = 90) -> bytes:
    img = Image.new("RGB", size, (255, 255, 255))
    draw = ImageDraw.Draw(img)
    if pattern == "stripes_v":
        for x in range(0, size[0], 8):
            draw.rectangle([x, 0, x + 3, size[1]], fill=(20, 40, 200))
    elif pattern == "stripes_h":
        for y in range(0, size[1], 8):
            draw.rectangle([0, y, size[0], y + 3], fill=(200, 30, 30))
    elif pattern == "diagonal":
        for i in range(0, size[0], 4):
            draw.line([(0, i), (i, 0)], fill=(10, 150, 40), width=2)
    elif pattern == "circle":
        draw.ellipse([8, 8, size[0] - 8, size[1] - 8], fill=(0, 0, 0), outline=(255, 128, 0))
    buf = io.BytesIO()
    if fmt.upper() == "JPEG":
        img.save(buf, format="JPEG", quality=quality)
    else:
        img.save(buf, format="PNG")
    return buf.getvalue()


def test_visual_fingerprint_detects_reencoded_copies_without_false_positives():
    png_v = _make_image_bytes("stripes_v", fmt="PNG", size=(80, 80))
    jpg_v = _make_image_bytes("stripes_v", fmt="JPEG", size=(64, 64), quality=70)
    png_h = _make_image_bytes("stripes_h", fmt="PNG", size=(80, 80))
    png_c = _make_image_bytes("circle", fmt="PNG", size=(80, 80))

    fp_png_v = bic.compute_image_fingerprint(png_v)
    fp_jpg_v = bic.compute_image_fingerprint(jpg_v)
    fp_png_h = bic.compute_image_fingerprint(png_h)
    fp_png_c = bic.compute_image_fingerprint(png_c)

    assert fp_png_v["sha256"] != fp_jpg_v["sha256"]
    assert bic.are_visually_duplicate(fp_png_v, fp_jpg_v)
    assert not bic.are_visually_duplicate(fp_png_v, fp_png_h)
    assert not bic.are_visually_duplicate(fp_png_v, fp_png_c)


def test_analyze_product_detects_triplicated_variation_and_protects_unique_color_photo():
    """Simulates a variation with triplicated photos (like product 16743995749)
    plus one unique color photo that MUST remain protected."""
    bytes_by_id = {
        # Parent unique photos
        101: _make_image_bytes("stripes_v"),
        102: _make_image_bytes("stripes_h"),
        # Variation 1: triplicated copies of parent photos (different anexo_ids & random filenames!)
        201: _make_image_bytes("stripes_v", fmt="JPEG", quality=80),
        202: _make_image_bytes("stripes_h", fmt="JPEG", quality=80),
        203: _make_image_bytes("stripes_v", fmt="PNG"),
        204: _make_image_bytes("stripes_h", fmt="PNG"),
        205: _make_image_bytes("stripes_v", fmt="JPEG", quality=65),
        206: _make_image_bytes("stripes_h", fmt="JPEG", quality=65),
        # Unique color-specific photo on variation 1
        207: _make_image_bytes("circle"),
    }

    async def fake_fp(img):
        return bic.compute_image_fingerprint(bytes_by_id[img["anexo_id"]])

    product = {
        "id": 16743995749,
        "codigo": "UM-01",
        "nome": "Umidificador",
        "formato": "V",
        "midia": {
            "imagens": {
                "internas": [
                    {"link": "https://orgbling.s3.amazonaws.com/p/orig-1.png?sig=a", "ordem": 0, "anexo": {"id": 101}},
                    {"link": "https://orgbling.s3.amazonaws.com/p/orig-2.png?sig=b", "ordem": 1, "anexo": {"id": 102}},
                ]
            }
        },
        "variacoes": [
            {
                "id": 16743995750,
                "codigo": "UM-01-BR",
                "nome": "Umidificador Branco",
                "variacao": {"nome": "Cor:Branco", "produtoPai": {"cloneInfo": True}},
                "midia": {
                    "imagens": {
                        "internas": [
                            {"link": f"https://orgbling.s3.amazonaws.com/c/hash{aid}.png", "ordem": i, "anexo": {"id": aid}}
                            for i, aid in enumerate([201, 202, 203, 204, 205, 206, 207])
                        ]
                    }
                },
            }
        ],
    }

    # Default behavior (per-SKU): variation keeps 1st copy of each distinct photo (201, 202, 207)
    # even though 201/202 match parent photos — ONLY intra-SKU duplicates (203, 204, 205, 206) are flagged!
    res_default = asyncio.run(bic.analyze_product_images(product, fingerprint_fn=fake_fp))
    plan_default = bic.finalize_scan_plan([res_default])
    assert set(plan_default["protected_anexo_ids"]) == {101, 102, 201, 202, 207}
    assert {d["anexo_id"] for d in plan_default["duplicates"]} == {203, 204, 205, 206}
    assert plan_default["skus_checked"] == 2
    assert plan_default["skus_with_photos"] == 2
    assert plan_default["skus_without_photos"] == 0

    # Opt-in include_redundant_children=True still works if explicitly requested
    res = asyncio.run(bic.analyze_product_images(product, fingerprint_fn=fake_fp, include_redundant_children=True))
    plan = bic.finalize_scan_plan([res])

    # Parent's 2 unique photos + variation's 1 unique circle photo MUST be protected
    assert set(plan["protected_anexo_ids"]) == {101, 102, 207}
    # All 6 redundant/triplicated copies on the variation MUST be flagged
    dup_ids = {d["anexo_id"] for d in plan["duplicates"]}
    assert dup_ids == {201, 202, 203, 204, 205, 206}


def test_per_sku_check_protects_variation_sharing_parent_photos_and_flags_missing_photo_sku():
    """Variation with 1 copy of parent photos has 0 duplicates; variation with 0 photos is flagged in skus_without_photos."""
    bytes_by_id = {
        101: _make_image_bytes("stripes_v"),
        102: _make_image_bytes("stripes_h"),
        301: _make_image_bytes("stripes_v", fmt="JPEG", quality=85),
        302: _make_image_bytes("stripes_h", fmt="JPEG", quality=85),
    }

    async def fake_fp(img):
        return bic.compute_image_fingerprint(bytes_by_id[img["anexo_id"]])

    product = {
        "id": 9001,
        "codigo": "CAM-01",
        "nome": "Camisa",
        "formato": "V",
        "midia": {
            "imagens": {
                "internas": [
                    {"link": "https://orgbling.s3.amazonaws.com/p/a.png", "ordem": 0, "anexo": {"id": 101}},
                    {"link": "https://orgbling.s3.amazonaws.com/p/b.png", "ordem": 1, "anexo": {"id": 102}},
                ]
            }
        },
        "variacoes": [
            {
                "id": 9002,
                "codigo": "CAM-01-AZUL",
                "nome": "Camisa Azul",
                "variacao": {"nome": "Cor:Azul"},
                "midia": {
                    "imagens": {
                        "internas": [
                            {"link": "https://orgbling.s3.amazonaws.com/c/a.jpg", "ordem": 0, "anexo": {"id": 301}},
                            {"link": "https://orgbling.s3.amazonaws.com/c/b.jpg", "ordem": 1, "anexo": {"id": 302}},
                        ]
                    }
                },
            },
            {
                "id": 9003,
                "codigo": "CAM-01-PRETO",
                "nome": "Camisa Preto",
                "variacao": {"nome": "Cor:Preto"},
                "midia": {"imagens": {"internas": []}},
            },
        ],
    }

    res = asyncio.run(bic.analyze_product_images(product, fingerprint_fn=fake_fp))
    plan = bic.finalize_scan_plan([res])
    assert plan["total_duplicates"] == 0
    assert set(plan["protected_anexo_ids"]) == {101, 102, 301, 302}
    assert plan["skus_checked"] == 3
    assert plan["skus_with_photos"] == 2
    assert plan["skus_without_photos"] == 1
    assert len(plan["missing_photo_products"]) == 1
    assert plan["missing_photo_products"][0]["skus_without_photos"][0]["sku"] == "CAM-01-PRETO"


def test_structural_plan_keeps_parent_and_targets_every_variation_image():
    async def fake_fp(img):
        return {"sha256": str(img["anexo_id"]), "dhash": "", "size": 1}

    product = {
        "id": 7001,
        "codigo": "KIT-01",
        "nome": "Kit",
        "formato": "V",
        "midia": {"imagens": {"internas": [
            {"link": "https://cdn/pai-a.jpg", "anexo": {"id": 11}},
        ]}},
        "variacoes": [{
            "id": 7002,
            "codigo": "KIT-01-A",
            "nome": "Kit Azul",
            "variacao": {"nome": "Cor: Azul"},
            "midia": {"imagens": {"internas": [
                {"link": "https://cdn/var-a.jpg", "anexo": {"id": 21}},
                {"link": "https://cdn/var-b.jpg", "anexo": {"id": 22}},
            ]}},
        }],
    }
    result = asyncio.run(bic.analyze_product_images(product, fingerprint_fn=fake_fp))
    plan = bic.finalize_scan_plan([result])
    assert plan["parent_protected_anexo_ids"] == [11]
    assert {x["anexo_id"] for x in plan["structure_targets"]} == {21, 22}


def test_structural_browser_script_does_not_delete_parent_images(monkeypatch):
    async def fake_scan(_scan_id=None):
        return {
            "scan_id": "scan_structure",
            "parent_protected_anexo_ids": [100],
            "parent_protected_filenames": ["pai.jpg"],
            "structure_targets": [
                {"product_id": 12, "parent_id": 10, "sku": "SKU-V-A", "anexo_id": 100},
                {"product_id": 12, "parent_id": 10, "sku": "SKU-V-A", "anexo_id": 200},
            ],
        }

    monkeypatch.setattr(bic, "get_latest_scan_full", fake_scan)
    res = asyncio.run(bic.generate_browser_cleanup_script(mode="structure"))
    assert res["ok"] is True
    assert res["count"] == 1
    assert "200" in res["script"]
    assert "100" not in res["script"]


def test_browser_cleanup_script_includes_only_unprotected_duplicate_ids(monkeypatch):
    async def fake_scan(_scan_id=None):
        return {
            "scan_id": "scan_ok",
            "include_redundant_children": False,
            "protected_anexo_ids": [1001, 1002],
            "duplicates": [
                {"product_id": 10, "parent_id": 10, "sku": "SKU-1", "anexo_id": 1001},  # protected -> MUST skip
                {"product_id": 10, "parent_id": 10, "sku": "SKU-1", "anexo_id": 2001},
                {"product_id": 10, "parent_id": 10, "sku": "SKU-1", "anexo_id": 2002},
            ],
        }

    monkeypatch.setattr(bic, "get_latest_scan_full", fake_scan)
    res = asyncio.run(bic.generate_browser_cleanup_script())
    assert res["ok"] is True
    assert res["count"] == 2
    assert "xajax_deleteAttachments" in res["script"]
    assert "2001" in res["script"] and "2002" in res["script"]
    assert "1001" not in res["script"]


def test_browser_cleanup_script_falls_back_to_unique_s3_hash_when_anexo_id_missing(monkeypatch):
    async def fake_scan(_scan_id=None):
        return {
            "scan_id": "scan_no_ids",
            "include_redundant_children": False,
            "protected_anexo_ids": [],
            "protected_filenames": [
                "56d69c9f1dba07ddc8d87fe41a8ba171.jpg",
                "c31d4a774205d8b1df97d475a1d7c3f2",
            ],
            "duplicates": [
                {
                    "product_id": 201,
                    "parent_id": 200,
                    "sku": "AL-8890-PT",
                    "anexo_id": None,
                    "filename": "56d69c9f1dba07ddc8d87fe41a8ba171",  # protected -> MUST skip!
                    "thumb": "https://orgbling.s3.amazonaws.com/x/t/56d69c9f1dba07ddc8d87fe41a8ba171?sig=1",
                },
                {
                    "product_id": 201,
                    "parent_id": 200,
                    "sku": "AL-8890-PT",
                    "anexo_id": None,
                    "filename": "00fc619c40f4d0242e257dcfe5dfb03f.png",
                    "thumb": "https://orgbling.s3.amazonaws.com/x/t/00fc619c40f4d0242e257dcfe5dfb03f?sig=2",
                },
                {
                    "product_id": 202,
                    "parent_id": 200,
                    "sku": "AL-8890-AZ",
                    "anexo_id": None,
                    "filename": "ef16e0f717ca1a59e167b10cdb9c2cf3",
                    "thumb": "https://orgbling.s3.amazonaws.com/x/t/ef16e0f717ca1a59e167b10cdb9c2cf3?sig=3",
                },
            ],
        }

    monkeypatch.setattr(bic, "get_latest_scan_full", fake_scan)
    res = asyncio.run(bic.generate_browser_cleanup_script(product_ids=[200], max_deletes=500))
    assert res["ok"] is True
    assert res["mode"] == "s3_hash"
    assert res["count"] == 2
    assert "xajax_listarAnexos" in res["script"]
    assert "xajax_deleteAttachments" in res["script"]
    assert "00fc619c40f4d0242e257dcfe5dfb03f" in res["script"]
    assert "ef16e0f717ca1a59e167b10cdb9c2cf3" in res["script"]
    assert "56d69c9f1dba07ddc8d87fe41a8ba171" not in res["script"]


def test_global_safety_shield_never_deletes_shared_anexo_id():
    """If anexo_id=999 is protected on product A, it must NEVER be deleted even
    if it appeared as a duplicate reference on product B."""
    res_a = {
        "product_id": 1, "sku": "A", "nome": "Prod A", "formato": "S",
        "variation_count": 0, "total_images": 1, "kept_count": 1, "duplicate_count": 0,
        "protected": [{"product_id": 1, "anexo_id": 999, "filename": "shared.png"}],
        "duplicates": [],
        "galleries": [],
    }
    res_b = {
        "product_id": 2, "sku": "B", "nome": "Prod B", "formato": "S",
        "variation_count": 0, "total_images": 2, "kept_count": 1, "duplicate_count": 1,
        "protected": [{"product_id": 2, "anexo_id": 500, "filename": "b.png"}],
        "duplicates": [
            {"product_id": 2, "parent_id": 2, "anexo_id": 999, "filename": "shared.png"},
            {"product_id": 2, "parent_id": 2, "anexo_id": 888, "filename": "dup-only.png"},
        ],
        "galleries": [],
    }

    plan = bic.finalize_scan_plan([res_a, res_b])
    assert 999 in plan["protected_anexo_ids"]
    assert [d["anexo_id"] for d in plan["duplicates"]] == [888]


def test_surgical_row_selection_respects_anexo_id_and_leaves_one_copy_when_no_id():
    # Case 1: DOM exposes anexo_id
    rows_with_ids = [
        {"row_index": 0, "filename": "foto.png", "anexo_id": 1001},  # protected!
        {"row_index": 1, "filename": "foto.png", "anexo_id": 2002},  # duplicate
        {"row_index": 2, "filename": "foto.png", "anexo_id": 2003},  # triplicate
    ]
    indices, skipped = bfb.select_rows_for_surgical_delete(
        rendered_rows=rows_with_ids,
        filename="foto.png",
        target_duplicate_ids={2002, 2003},
        target_duplicate_count=2,
        protected_anexo_ids={1001},
        protected_filenames={"foto.png"},
    )
    assert indices == [1, 2]
    assert skipped == 1

    # Case 2: DOM does NOT expose anexo_id, filename is protected -> must keep >= 1 copy!
    rows_no_ids = [
        {"row_index": 0, "filename": "foto.png", "anexo_id": None},
        {"row_index": 1, "filename": "foto.png", "anexo_id": None},
        {"row_index": 2, "filename": "foto.png", "anexo_id": None},
    ]
    indices2, skipped2 = bfb.select_rows_for_surgical_delete(
        rendered_rows=rows_no_ids,
        filename="foto.png",
        target_duplicate_ids=set(),
        target_duplicate_count=3,  # even if asked for 3, must cap at len - 1 = 2!
        protected_anexo_ids=set(),
        protected_filenames={"foto.png"},
    )
    assert indices2 == [0, 1]
    assert skipped2 == 1


def test_period_row_selection_protects_active_and_deletes_only_orphans_or_duplicates():
    rows = [
        {"row_index": 0, "filename": "active-1.png", "anexo_id": 111},
        {"row_index": 1, "filename": "dup-copy.png", "anexo_id": 222},
        {"row_index": 2, "filename": "orphan-old.png", "anexo_id": 333},
        {"row_index": 3, "filename": "active-by-name.png", "anexo_id": None},
    ]
    indices, skipped = bfb.select_rows_for_period_delete(
        rendered_rows=rows,
        protected_anexo_ids={111},
        protected_filenames={"active-1.png", "active-by-name.png"},
        duplicate_anexo_ids={222},
    )
    assert indices == [1, 2]
    assert skipped == 2


def test_period_cleanup_refuses_incomplete_scan(monkeypatch):
    async def fake_incomplete_scan(_scan_id=None):
        return {
            "scan_id": "scan_partial",
            "scope": "variations",
            "complete": False,
            "protected_anexo_ids": [1],
            "protected_filenames": ["a.png"],
            "duplicates": [],
        }

    monkeypatch.setattr(bfb, "get_latest_scan_full", fake_incomplete_scan)
    res = asyncio.run(bfb.run_period_cleanup(
        bling_user="user@example.com",
        bling_pass="secret",
        start_date="01/06/2025",
        end_date="31/10/2026",
        dry_run=True,
    ))
    assert res["ok"] is False
    assert "Catálogo Completo" in res["reason"]
