"""API regression tests for marketplace spreadsheet preview/export endpoints."""

from io import BytesIO
import os
import zipfile
import xml.etree.ElementTree as ET

import openpyxl
import pytest
import requests
from dotenv import dotenv_values


def _base_url() -> str:
    # Uses public URL from frontend env exactly as requested (no localhost fallback).
    env_url = os.environ.get("REACT_APP_BACKEND_URL")
    if not env_url:
        env_url = dotenv_values("/app/frontend/.env").get("REACT_APP_BACKEND_URL")
    if not env_url:
        pytest.skip("REACT_APP_BACKEND_URL is missing")
    return str(env_url).rstrip("/")


API_BASE = f"{_base_url()}/api"


@pytest.fixture(scope="module")
def client():
    session = requests.Session()
    session.headers.update({"Content-Type": "application/json"})
    return session


def _payload(marketplace: str) -> dict:
    return {
        "marketplace": marketplace,
        "limit": 1,
        "skus": ["TZ-002"],
        "use_ai": False,
        "include_variations": True,
    }


def _export(client: requests.Session, marketplace: str):
    response = client.post(f"{API_BASE}/magalu/export", json=_payload(marketplace), timeout=180)
    assert response.status_code == 200, response.text
    assert len(response.content) > 10000
    return response


# ---------- Preview endpoint behaviors ----------
def test_preview_for_magalu_shopee_amazon_returns_one_product_and_eight_rows(client):
    for marketplace in ("magalu", "shopee", "amazon"):
        response = client.post(f"{API_BASE}/magalu/preview", json=_payload(marketplace), timeout=180)
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["marketplace"] == marketplace
        assert data["products"] == 1
        assert data["rows"] == 8


# ---------- Magalu XLSX content ----------
def test_export_magalu_contains_required_tabs_and_tz002_variation_stocks(client):
    response = _export(client, "magalu")

    workbook = openpyxl.load_workbook(BytesIO(response.content), data_only=True)
    assert set(("PRODUTO", "ESTOQUE", "PREÇO")).issubset(set(workbook.sheetnames))

    stock_sheet = workbook["ESTOQUE"]
    found = {stock_sheet.cell(r, 3).value: stock_sheet.cell(r, 4).value for r in range(4, 30)}
    assert found["TZ-002-RX"] == 8
    assert found["TZ-002-PK"] == 3
    assert found["TZ-002-AZ"] == 2
    assert found["TZ-002-BR"] == 8
    assert found["TZ-002-CI"] == 8
    assert found["TZ-002-CZ"] == 2
    assert found["TZ-002-AM"] == 0
    assert found["TZ-002-PT"] == 0


# ---------- Shopee XLSX(zip/xml) content ----------
def test_export_shopee_is_valid_xlsx_zip_and_fills_model_sheet(client):
    response = _export(client, "shopee")
    content = response.content

    assert zipfile.is_zipfile(BytesIO(content))
    with zipfile.ZipFile(BytesIO(content), "r") as zf:
        wb_xml = ET.fromstring(zf.read("xl/workbook.xml"))
        rels_xml = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
        ns = {
            "a": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
            "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
        }
        relmap = {r.attrib["Id"]: r.attrib["Target"] for r in rels_xml}
        model_target = None
        for sheet in wb_xml.findall(".//a:sheet", ns):
            if sheet.attrib.get("name") == "Modelo":
                rel_id = sheet.attrib.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id")
                model_target = relmap.get(rel_id)
                break
        assert model_target
        model_path = f"xl/{model_target}" if not model_target.startswith("/") else model_target[1:]
        model_xml = zf.read(model_path).decode("utf-8")

    assert "TZ-002-RX" in model_xml
    assert "Garrafa Térmica" in model_xml


# ---------- Amazon XLSM content ----------
def test_export_amazon_is_valid_xlsm_and_fills_model_from_row_7(client):
    response = _export(client, "amazon")
    workbook = openpyxl.load_workbook(BytesIO(response.content), keep_vba=True, data_only=True)
    model = workbook["Modelo"]

    assert model.cell(7, 1).value == "TZ-002-RX"
    assert model.cell(7, 4).value == "020336082747"
