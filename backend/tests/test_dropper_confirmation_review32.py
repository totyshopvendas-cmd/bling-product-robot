"""Focused PATCH/stock read-back regressions; ALL Bling/image/database IO MOCKED."""
import asyncio
import copy
import socket
import sys
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dropper_pipeline as pipe
import dropper_stock as stock
import dropper_images as images

REAL_BLING_REQUEST = pipe.bling_service.bling_request


def run(coro):
    return asyncio.run(coro)


def reply(code=200, data=None):
    return SimpleNamespace(status_code=code, json=lambda: {"data": copy.deepcopy(data)})


@pytest.fixture(autouse=True)
def forbid_external_io(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Real network/database/AI IO forbidden in focused review32")
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(pipe.bling_service, "bling_request", AsyncMock(side_effect=forbidden))
    monkeypatch.setattr(pipe, "db", SimpleNamespace())
    monkeypatch.setattr(pipe.bling_service, "db", SimpleNamespace())
    monkeypatch.setattr(images.httpx, "AsyncClient", forbidden)
    monkeypatch.setattr(images, "_cache", {})


def install_request(monkeypatch, responses):
    request = AsyncMock(side_effect=responses)
    monkeypatch.setattr(pipe.bling_service, "bling_request", request)
    return request


def assert_product_calls(request, methods, payload):
    assert [call.args for call in request.call_args_list] == [(method, "/produtos/1") for method in methods]
    patches = [call for call in request.call_args_list if call.args[0] == "PATCH"]
    if patches:
        assert patches[0].kwargs == {"json": payload, "retry_mutations": False}


# PATCH confirmation: skip correct writes and independently read after gateway failures.
def test_matching_current_zero_patch(monkeypatch):
    payload = {"nome": "TEST_CONFIRMED", "condicao": 1, "tipoProducao": "T"}
    request = install_request(monkeypatch, [reply(data={"id": 1, **payload})])
    assert run(pipe._patch(1, payload)) == []
    assert_product_calls(request, ["GET"], payload)


@pytest.mark.parametrize("status", [204, 504])
def test_different_current_one_patch_readback_confirmed(monkeypatch, status):
    payload = {"nome": "TEST_CONFIRMED"}
    request = install_request(monkeypatch, [reply(data={"id": 1, "nome": "TEST_OLD"}), reply(status), reply(data={"id": 1, **payload})])
    assert run(pipe._patch(1, payload)) == []
    assert_product_calls(request, ["GET", "PATCH", "GET"], payload)


def test_504_still_wrong_explicit_unconfirmed_no_retry(monkeypatch):
    old = {"id": 1, "nome": "TEST_OLD"}
    payload = {"nome": "TEST_CONFIRMED"}
    request = install_request(monkeypatch, [reply(data=old), reply(504), reply(data=old)])
    with pytest.raises(RuntimeError, match="HTTP 504: gravação não confirmada; não reenviada automaticamente"):
        run(pipe._patch(1, payload))
    assert_product_calls(request, ["GET", "PATCH", "GET"], payload)


@pytest.mark.parametrize("status", [400, 422])
def test_patch_4xx_stops_no_resend(monkeypatch, status):
    payload = {"nome": "TEST_CONFIRMED"}
    request = install_request(monkeypatch, [reply(data={"id": 1, "nome": "TEST_OLD"}), reply(status)])
    with pytest.raises(RuntimeError, match=f"HTTP {status}"):
        run(pipe._patch(1, payload))
    assert_product_calls(request, ["GET", "PATCH"], payload)


# Fields added to verification must prevent unsafe skip, including cloneInfo=False.
@pytest.mark.parametrize("field,expected,wrong", [
    ("gtinEmbalagem", "12345670", "87654321"),
    ("pesoLiquido", 0.5, 0.8),
    ("condicao", 1, 2),
    ("tipoProducao", "T", "P"),
])
def test_new_verified_field_mismatch_not_skipped(monkeypatch, field, expected, wrong):
    payload = {field: expected}
    assert pipe.verify_payload({field: wrong}, payload)
    assert pipe.verify_payload({field: expected}, payload) == []
    request = install_request(monkeypatch, [reply(data={"id": 1, field: wrong}), reply(204), reply(data={"id": 1, field: expected})])
    assert run(pipe._patch(1, payload)) == []
    assert_product_calls(request, ["GET", "PATCH", "GET"], payload)


def test_clone_false_must_compare_not_ignore_detachment(monkeypatch):
    payload = {"variacao": {"nome": "Tamanho:33", "produtoPai": {"cloneInfo": False}}}
    inherited = {"id": 1, "variacao": {"nome": "Tamanho:33", "produtoPai": {"cloneInfo": True}}}
    assert any("Independência" in error for error in pipe.verify_payload(inherited, payload))
    request = install_request(monkeypatch, [reply(data=inherited), reply(204), reply(data={"id": 1, **payload})])
    assert run(pipe._patch(1, payload)) == []
    assert_product_calls(request, ["GET", "PATCH", "GET"], payload)
    request = install_request(monkeypatch, [reply(data={"id": 1, **payload})])
    assert run(pipe._patch(1, payload)) == []
    assert_product_calls(request, ["GET"], payload)


def photo_bytes(reverse=False, resized=False):
    im = Image.new("RGB", (800, 600), "white")
    draw = ImageDraw.Draw(im)
    for n in range(12):
        x, y = (n * 61) % 800, (n * 97) % 600
        if reverse:
            x = 800 - x - 50
        draw.rectangle((x, y, x + 45, y + 30), fill="red" if n % 2 else "blue")
    if resized:
        im = im.resize((400, 300))
    out = BytesIO()
    im.save(out, format="JPEG" if resized else "PNG", quality=92)
    return out.getvalue()


# Exercise real asynchronous content matching, with in-memory HTTP image streams only.
@pytest.mark.parametrize("unrelated", [False, True])
def test_async_image_confirmation_reencoded_vs_unrelated(monkeypatch, unrelated):
    expected = "https://dropper.dropping.com.br/TEST_original.png"
    actual = "https://orgbling.s3.amazonaws.com/TEST_copy.jpg"
    assets = {expected: photo_bytes(), actual: photo_bytes(reverse=unrelated, resized=True)}
    downloads = []
    class Stream:
        status_code = 200
        is_redirect = False
        headers = {"content-type": "image/jpeg"}
        def __init__(self, url):
            self.url = url
        async def __aenter__(self):
            downloads.append(self.url)
            return self
        async def __aexit__(self, *args):
            pass
        async def aiter_bytes(self):
            yield assets[self.url]
    class Client:
        def __init__(self, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
        def stream(self, method, url):
            assert method == "GET"
            return Stream(url)
    monkeypatch.setattr(images.httpx, "AsyncClient", Client)
    payload = {"midia": {"imagens": {"imagensURL": [{"link": expected}]}}}
    current = {"id": 1, "midia": {"imagens": {"internas": [{"link": actual}]}}}
    errors = run(pipe.confirm_payload(current, payload))
    assert bool(errors) is unrelated
    assert set(downloads) == set(assets)
    request = install_request(monkeypatch, [reply(data=current)] + ([reply(204), reply(data=current)] if unrelated else []))
    result = run(pipe._patch(1, payload))
    assert bool(result) is unrelated
    assert_product_calls(request, ["GET", "PATCH", "GET"] if unrelated else ["GET"], payload)
    # Byte-identical existing URL is accepted, without any download/write.
    downloads.clear()
    assert run(pipe.confirm_payload({"midia": payload["midia"]}, payload)) == []
    assert downloads == []


# Stock: actual saldoFisicoTotal takes priority, one POST maximum, independent read-back.
@pytest.mark.parametrize("status,after", [(503, 0), (504, 0), (503, 3), (504, 3)])
def test_stock_gateway_confirmed_or_uncertain_no_retry(monkeypatch, status, after):
    def balance(qty):
        return reply(data=[{"produto": {"id": 1}, "saldoFisicoTotal": qty, "saldoFisico": 999}])
    request = install_request(monkeypatch, [balance(9), reply(status), balance(after)])
    if after == 0:
        assert run(stock.set_balance(1, 0, "TEST_STOCK", 99)) == {"before": 9.0, "after": 0.0, "deposit_id": 99, "verified": True}
    else:
        with pytest.raises(RuntimeError, match="Saldo após gravação diverge.*revisão necessária"):
            run(stock.set_balance(1, 0, "TEST_STOCK", 99))
    assert [call.args for call in request.call_args_list] == [("GET", "/estoques/saldos/99"), ("POST", "/estoques"), ("GET", "/estoques/saldos/99")]
    body = request.call_args_list[1].kwargs["json"]
    assert body["produto"] == {"id": 1} and body["deposito"] == {"id": 99}
    assert body["quantidade"] == 0 and body["operacao"] == "B"
    assert request.call_args_list[0].kwargs["params"] == {"idsProdutos[]": [1]}


def test_stock_current_equal_zero_post(monkeypatch):
    row = [{"produto": {"id": 1}, "saldoFisicoTotal": 0, "saldoFisico": 999}]
    request = install_request(monkeypatch, [reply(data=row), reply(data=row)])
    assert run(stock.set_balance(1, 0, "TEST_STOCK", 99)) == {"before": 0.0, "after": 0.0, "deposit_id": 99, "verified": True}
    assert [call.args for call in request.call_args_list] == [("GET", "/estoques/saldos/99")] * 2


@pytest.mark.parametrize("status", [400, 422])
def test_stock_4xx_stops_no_post_retry(monkeypatch, status):
    request = install_request(monkeypatch, [reply(data=[{"produto": {"id": 1}, "saldoFisicoTotal": 9}]), reply(status)])
    with pytest.raises(RuntimeError, match=f"HTTP {status}.*não repetido automaticamente"):
        run(stock.set_balance(1, 0, "TEST_STOCK", 99))
    assert [call.args for call in request.call_args_list] == [("GET", "/estoques/saldos/99"), ("POST", "/estoques")]


# Shared transport must not silently defeat the caller's HTTP4xx/no-resend contract.
@pytest.mark.parametrize("method,path", [("PATCH", "/produtos/1"), ("POST", "/estoques")])
def test_shared_transport_429_write_not_blindly_resent(monkeypatch, method, path):
    service = pipe.bling_service
    monkeypatch.setattr(service, "get_valid_access_token", AsyncMock(return_value=("TEST_MOCK_TOKEN", "Bearer")))
    monkeypatch.setattr(service.asyncio, "sleep", AsyncMock())
    transport = AsyncMock(side_effect=[reply(429), reply(204)])
    class Client:
        def __init__(self, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
        request = transport
    monkeypatch.setattr(service.httpx, "AsyncClient", Client)
    result = run(REAL_BLING_REQUEST(method, path, json={"TEST_payload": True}, retry_mutations=False))
    assert transport.await_count == 1, f"HTTP429 blindly resent {method}: {transport.await_count} writes; caller only sees HTTP{result.status_code}"
    assert result.status_code == 429