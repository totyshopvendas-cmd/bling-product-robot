"""Dropper public API validation and parser/image safety regression tests; no real Bling imports."""
import asyncio
import os
import py_compile
import re
import time
from pathlib import Path

import pytest
import requests
from dotenv import load_dotenv

load_dotenv(Path('/app/frontend/.env'))
BASE_URL = os.environ['REACT_APP_BACKEND_URL'].rstrip('/')


def api(method, path, **kwargs):
    response = requests.request(method, f'{BASE_URL}/api{path}', timeout=90, **kwargs)
    assert response.status_code == 200, f'{path}: HTTP {response.status_code}: {response.text[:200]}'
    return response.json()


def wait_for_job(action, previous_finished):
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        state = api('GET', '/dropper/status')
        if (state['last_action'] == action and state['state'] != 'running'
                and state['finished_at'] != previous_finished):
            assert state['state'] == 'idle', state.get('message')
            return state
        time.sleep(1)
    pytest.fail(f'{action} did not finish within 180 seconds')


# Live supplier browser and safe Bling dry-run API flows.
def test_status_credentials_browser_and_cache():
    state = api('GET', '/dropper/status')
    assert state['credentials'] == {'username_set': True, 'password_set': True}
    assert state['chromium']['installed'] is True
    assert isinstance(state['cached_products'], int)
    assert state['state'] in ('idle', 'running', 'error')


def test_login_safe_response():
    result = api('POST', '/dropper/login-test')
    assert result['ok'] is True
    assert '/cliente/' in result['url_after_login']
    assert set(result) == {'ok', 'url_after_login'}


def test_scrape_five_real_products_and_persistence():
    previous = api('GET', '/dropper/status')
    assert previous['state'] != 'running', 'Do not overlap another robot run'
    result = api('POST', '/dropper/scrape/start', json={'max_products': 5, 'dry_run': True})
    assert result == {'ok': True, 'started': True, 'action': 'scrape', 'max_products': 5}
    state = wait_for_job('scrape', previous['finished_at'])
    assert state['success'] == state['processed'] == state['cached_products'] == 5
    products = api('GET', '/dropper/products', params={'limit': 5})
    assert len(products) == len({p['sku'] for p in products}) == 5
    for product in products:
        assert product['sku'].startswith('PRODDP')
        assert len(product['raw_title']) > 10
        assert product['raw_title'].lower() not in ('credenciais', 'produto', 'foto sku')
        assert product['price'] > 0 and product['cost'] > 0 and product['stock'] > 0
        assert product['source'] == 'dropper' and '_id' not in product
        assert isinstance(product['images'], list)
        assert isinstance(product['variations'], list)
    assert api('GET', '/dropper/products', params={'limit': 5}) == products
    print('Live products verified:', ', '.join(p['sku'] for p in products))
    print('Captured product image counts:', [len(p['images']) for p in products])


def test_dry_run_five_with_current_bling_connection():
    bling = api('GET', '/bling/status')
    print('Bling connection:', {k: bling.get(k) for k in ('connected', 'needs_reconnect')})
    previous = api('GET', '/dropper/status')
    result = api('POST', '/dropper/import/start', json={'max_products': 5, 'dry_run': True})
    assert result['ok'] is True and result['dry_run'] is True and result['max_products'] == 5
    state = wait_for_job('import_dry_run', previous['finished_at'])
    assert state['processed'] == state['success'] == 5 and state['failed'] == 0
    assert len(state['last_preview']) == 5
    products = {p['sku']: p for p in api('GET', '/dropper/products', params={'limit': 5})}
    for item in state['last_preview']:
        assert item['action'] in ('would_create', 'would_update')
        payload = item['payload']
        assert payload['codigo'] == item['sku']
        assert isinstance(payload['nome'], str) and len(payload['nome']) > 10
        assert isinstance(payload['preco'], (float, int)) and payload['preco'] > 0
        assert payload['precoCusto'] == products[item['sku']]['cost']
        assert isinstance(payload['marca'], str) and payload['marca']
        if item['sku'] == 'PRODDP2023':
            assert payload['marca'] == 'Dropping'
    assert api('GET', '/dropper/status')['last_action'] == 'import_dry_run'


def test_invalid_limits_rejected():
    for endpoint in ('scrape/start', 'import/start'):
        for limit in (0, 21):
            response = requests.post(f'{BASE_URL}/api/dropper/{endpoint}',
                                     json={'max_products': limit, 'dry_run': True}, timeout=20)
            assert response.status_code == 422
            assert response.json()['detail'][0]['loc'] == ['body', 'max_products']


def test_stop_idle_safe():
    assert api('POST', '/dropper/stop') == {'ok': True}
    assert api('GET', '/dropper/status')['state'] != 'running'


def test_captured_product_keeps_explicit_color_variations():
    products = api('GET', '/dropper/products', params={'limit': 5})
    product = next(p for p in products if p['sku'] == 'PRODDP2023')
    assert '3 variações inclusas' in product['raw_description']
    assert {v.lower() for v in product['variations']} == {'rosa', 'azul', 'lilás'}
    actual = re.findall(r'(ROSA|AZUL|Lilás)\s+[—–-]\s+SKU\s+ProdDP\d+\s+(\d+)\s+un', product['raw_description'], flags=re.I)
    assert len(actual) == 3
    assert {k.lower(): v for k, v in product['variation_quantities'].items()} == {name.lower(): int(qty) for name, qty in actual}
    for other in products:
        assert not {'tela', 'lote'} & {v.lower() for v in other['variations']}


def test_captured_brand_not_contaminated_by_page_fields():
    from bling_enrichment import _extract_brand
    products = api('GET', '/dropper/products', params={'limit': 5})
    product = next(p for p in products if p['sku'] == 'PRODDP2023')
    assert 'Marca Dropping Categoria' in product['raw_description']
    assert _extract_brand(product['raw_title'], product['raw_description']) == 'Dropping'


# Variation parser rejects supplier allocation disclaimers and code-like items.
def test_variation_allocation_disclaimers():
    from bling_enrichment import _parse_variations
    disclaimers = [
        'As cores serão enviadas conforme disponibilidade do estoque.',
        'Os modelos são enviados conforme estoque.',
        'Enviado conforme disponibilidade.',
        'Envio aleatório.',
        'Cores sortidas.',
        'Sem opção de escolha.',
        'Não é possível escolher.',
        'De acordo com o estoque.',
    ]
    for text in disclaimers:
        assert _parse_variations(f'Cores disponíveis: Azul, Verde.\n{text}') == [], text


def test_codes_ignored_voltages_accepted():
    from bling_enrichment import _parse_variations
    assert _parse_variations('Modelos disponíveis: TZ-002, ABC123, Preto, Azul') == ['Preto', 'Azul']
    assert _parse_variations('Variações disponíveis: 110v, 220v') == ['110v', '220v']


def test_uppercase_real_colors_preserved():
    from bling_enrichment import _parse_variations
    assert _parse_variations('Cores disponíveis: PRETO, BRANCO') == ['Preto', 'Branco']


def test_letter_only_hyphenated_codes_not_variations():
    from bling_enrichment import _parse_variations
    assert _parse_variations('Modelos disponíveis: AB-CD, XY-ZW, Preto, Azul') == ['Preto', 'Azul']


def test_uppercase_compound_colors_preserved():
    from bling_enrichment import _parse_variations
    assert _parse_variations('Cores disponíveis: AZUL CLARO, VERDE ESCURO') == ['Azul Claro', 'Verde Escuro']


# Supplier allocation disclaimer must override even structured Dropper child options.
def test_dropper_explicit_options_respect_allocation_disclaimer():
    from dropper_bot import _normalize_product
    product = _normalize_product({
        'title': 'TEST_Produto com cores sortidas', 'sku': 'TEST_DROPPER', 'price': 10,
        'description': '2 variações inclusas: ROSA — SKU ProdDP2024 5 un AZUL — SKU ProdDP2025 6 un Anunciar. As cores serão enviadas conforme disponibilidade do estoque.',
    })
    assert product['variations'] == []
    assert product['variation_quantities'] == {}


# Optional image module compiles/imports and gracefully declines without images/key; no AI calls.
def test_image_module_compiles_and_no_images_graceful():
    py_compile.compile('/app/backend/product_ai_inspector.py', doraise=True)
    from product_ai_inspector import inspect_product_images
    assert asyncio.run(inspect_product_images('TEST_Product', '', [])) == {'ok': False, 'reason': 'no_key_or_images'}


def test_image_without_key_graceful(monkeypatch):
    from product_ai_inspector import inspect_product_images
    monkeypatch.delenv('EMERGENT_LLM_KEY', raising=False)
    assert asyncio.run(inspect_product_images('TEST_Product', '', ['not-a-url'])) == {'ok': False, 'reason': 'no_key_or_images'}


def test_image_unsupported_url_graceful():
    from product_ai_inspector import inspect_product_images
    result = asyncio.run(inspect_product_images('TEST_Product', '', ['not-a-url']))
    assert result['ok'] is False and result['reason'] in ('no_supported_images', 'no_key_or_images')