import asyncio
import pathlib
import sys
import zipfile

import openpyxl

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from magalu_export import MagaluGenerateRequest, build_workbook


_LOOP = asyncio.new_event_loop()
asyncio.set_event_loop(_LOOP)


def run_async(coro):
    return _LOOP.run_until_complete(coro)


def test_marketplace_exports_tz002_three_templates():
    async def run():
        for marketplace in ["magalu", "shopee", "amazon"]:
            data, preview = await build_workbook(
                MagaluGenerateRequest(
                    marketplace=marketplace,
                    limit=1,
                    skus=["TZ-002"],
                    use_ai=False,
                    include_variations=True,
                )
            )
            assert preview["products"] == 1
            assert preview["rows"] == 8
            assert len(data) > 50000

    run_async(run())


def test_magalu_export_preserves_variation_quantities_from_johndrop_description(tmp_path):
    async def run():
        return await build_workbook(
            MagaluGenerateRequest(marketplace="magalu", limit=1, skus=["TZ-002"], use_ai=False, include_variations=True)
        )

    data, _ = run_async(run())
    path = tmp_path / "magalu.xlsx"
    path.write_bytes(data)
    wb = openpyxl.load_workbook(path, data_only=True)
    stock = wb["ESTOQUE"]
    values = {stock.cell(row, 3).value: stock.cell(row, 4).value for row in range(4, 12)}
    assert values["TZ-002-RX"] == 8
    assert values["TZ-002-PK"] == 3
    assert values["TZ-002-AZ"] == 2
    assert values["TZ-002-BR"] == 8
    assert values["TZ-002-CI"] == 8
    assert values["TZ-002-CZ"] == 2
    assert values["TZ-002-AM"] == 0
    assert values["TZ-002-PT"] == 0


def test_amazon_and_shopee_generated_files_are_openable(tmp_path):
    async def run(marketplace):
        return await build_workbook(
            MagaluGenerateRequest(marketplace=marketplace, limit=1, skus=["TZ-002"], use_ai=False, include_variations=True)
        )

    amazon, _ = run_async(run("amazon"))
    amazon_path = tmp_path / "amazon.xlsm"
    amazon_path.write_bytes(amazon)
    wb = openpyxl.load_workbook(amazon_path, keep_vba=True, data_only=True)
    assert wb["Modelo"].cell(7, 1).value == "TZ-002-RX"
    assert wb["Modelo"].cell(7, 4).value == "020336082747"

    shopee, _ = run_async(run("shopee"))
    shopee_path = tmp_path / "shopee.xlsx"
    shopee_path.write_bytes(shopee)
    assert zipfile.is_zipfile(shopee_path)
    with zipfile.ZipFile(shopee_path) as zf:
        sheet_xml = zf.read("xl/worksheets/sheet2.xml").decode("utf-8")
    assert "TZ-002-RX" in sheet_xml
    assert "Garrafa Térmica" in sheet_xml