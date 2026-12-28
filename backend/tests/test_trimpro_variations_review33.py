"""TRIMPRO, parser safety and export filters: ALL database/provider/browser IO MOCKED."""
import asyncio
import copy
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
import trimpro_login as login
import trimpro_api as api
import robot_variations as rv
import bling_variations as bv
import product_exports as pe
from variation_detector import analyze_variations
from .test_delivery28_isolated import Collection, run, response


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    db = SimpleNamespace(trimpro_access=Collection(), robot_variation_decisions=Collection(),
                         product_raw=Collection(), product_export_jobs=Collection())
    for module in (api, rv, pe):
        monkeypatch.setattr(module, 'db', db)
    monkeypatch.setattr(api, '_last_attempt', 0)
    monkeypatch.setattr(api, '_lock', asyncio.Lock())
    monkeypatch.setenv('TRIMPRO_USERNAME', 'TEST_USER')
    monkeypatch.setenv('TRIMPRO_PASSWORD', 'TEST_PASSWORD')
    monkeypatch.setenv('TRIMPRO_CATALOG_URL', 'https://supplier.invalid/dashboard/catalog')
    monkeypatch.setattr(rv, 'add_log', AsyncMock())
    monkeypatch.setattr(rv.bling_service, 'bling_request', AsyncMock(side_effect=AssertionError('Forbidden Bling')))
    monkeypatch.setattr(pe, '_launch', lambda _: None)
    return db


class Page:
    def __init__(self, mode='valid'):
        self.mode = mode
        self.url = ''
        self.submits = 0
        self.fills = []
    async def goto(self, url, **kwargs):
        if self.mode in {'error', 'unreadable'}:
            raise RuntimeError('TEST_PASSWORD https://private.invalid/token')
        self.url = url
    def locator(self, selector):
        return SimpleNamespace(inner_text=self.body, count=AsyncMock(return_value=0))
    async def body(self):
        if self.mode == 'unreadable':
            raise RuntimeError('TEST_PASSWORD https://private.invalid/token')
        return {'captcha': 'CAPTCHA', 'rejected': 'Credenciais inválidas'}.get(self.mode, '')
    def get_by_label(self, label, **kwargs):
        async def fill(value): self.fills.append((label, value))
        return SimpleNamespace(fill=fill)
    def get_by_role(self, *args, **kwargs):
        async def click(): self.submits += 1
        return SimpleNamespace(click=click)
    async def wait_for_url(self, *args, **kwargs):
        if self.mode == 'rejected': raise TimeoutError('TEST_PASSWORD private URL')
        self.url = 'https://supplier.invalid/dashboard'


def test_new_blockers_and_axis_scope():
    for warning in ['As cores são enviadas aleatoriamente conforme disponibilidade em estoque.',
                    'Cores são aleatórias.', 'Cores enviadas aleatórias.']:
        result = analyze_variations('Cores: Azul, Verde. Tamanhos: P, M. ' + warning)
        axes = {a.axis: a for a in result.axes}
        assert axes['Cor'].blocked and not axes['Cor'].should_create
        assert axes['Tamanho'].should_create
    result = analyze_variations('Cores: Azul, Verde', 'B125A-P18Sortido')
    assert all(not a.should_create for a in result.axes)


def test_restricted_model_warning_preserves_color():
    result = analyze_variations('Cores: Azul, Verde. Modelos: Flor, Coração. Modelos são aleatórios.')
    axes = {a.axis: a for a in result.axes}
    assert axes['Cor'].should_create and axes['Modelo'].blocked


def test_existing_label_divergence_and_matching():
    current = {'formato': 'V', 'variacoes': [{'id': 2, 'variacao': {'nome': 'Cor:Azul'}},
                                            {'id': 3, 'variacao': {'nome': 'Cor:Verde'}}]}
    original = copy.deepcopy(current)
    assert rv.build_variation_plan('Cores: Azul, Branco', current=current)['status'] == 'review'
    assert rv.build_variation_plan('', current=current)['status'] == 'review'
    assert rv.build_variation_plan('Cores: Azul, Verde', current=current)['status'] == 'preserved'
    assert current == original


def test_non_ready_plans_never_contact_bling(isolated, monkeypatch):
    creator = AsyncMock(side_effect=AssertionError('Forbidden mutation'))
    monkeypatch.setattr(bv, 'create_variations', creator)
    for description, full, expected in [('', {}, 'review'),
        ('Cores: Azul, Verde. Cores são aleatórias.', {}, 'no_variations'),
        ('Cores: Azul, Verde', {'idProdutoPai': 10}, 'preserved'),
        ('Cores: Azul, Verde. Tamanhos: P, M', {}, 'review')]:
        result = run(rv.apply_variation_plan(1, full, description, '', 'TEST_SAFE', allow_create=True))
        assert result['status'] == expected and not result['applied']
    rv.bling_service.bling_request.assert_not_awaited()
    creator.assert_not_awaited()


def test_reread_new_variations_prevents_mutation(monkeypatch):
    latest = {'id': 1, 'codigo': 'TEST_SAFE', 'formato': 'V'}
    request = AsyncMock(return_value=response(data=latest))
    monkeypatch.setattr(rv.bling_service, 'bling_request', request)
    creator = AsyncMock()
    monkeypatch.setattr(bv, 'create_variations', creator)
    result = run(rv.apply_variation_plan(1, {}, 'Cores: Azul, Verde', '', 'TEST_SAFE', allow_create=True))
    assert result['status'] == 'preserved'
    creator.assert_not_awaited()
    assert [c.args[0] for c in request.call_args_list] == ['GET']


def test_bling_nested_child_is_preserved_before_mutation(monkeypatch):
    child = {'id': 2, 'codigo': 'TEST_CHILD', 'formato': 'S', 'produtoPai': {'id': 1}}
    request = AsyncMock(return_value=response(data=child))
    creator = AsyncMock(return_value={'created': 2, 'stock_ok': True})
    monkeypatch.setattr(rv.bling_service, 'bling_request', request)
    monkeypatch.setattr(bv, 'create_variations', creator)
    result = run(rv.apply_variation_plan(2, child, 'Cores: Azul, Verde', '', 'TEST_CHILD', allow_create=True))
    assert not creator.called, 'Child reached create_variations with preserve_existing=True but unrecognized produtoPai.id'
    assert result['status'] == 'preserved' and not result['applied']


def test_nested_child_preserved_at_creation_layer(monkeypatch):
    for reference in [{'produtoPai': {'id': 1}}, {'variacao': {'produtoPai': {'id': 1}}}]:
        child = {'id': 2, 'codigo': 'TEST_CHILD', 'formato': 'S', **reference}
        result = run(bv.create_variations(2, child, ['Azul', 'Verde'], preserve_existing=True))
        assert result['preserved'] is True and result['created'] == 0
    rv.bling_service.bling_request.assert_not_awaited()


def test_voltage_specs_not_options_and_exhausted_colon():
    assert not analyze_variations('Tensão: 110v/220v. Modelo: 110v/220v').should_create_any
    result = analyze_variations('Cores disponíveis:\nPreto: 8 un\nRosa: esgotado\nVerde: sem estoque')
    colors = next(axis for axis in result.axes if axis.axis == 'Cor')
    assert {option.value: option.stock for option in colors.options} == {'Preto': 8, 'Rosa': 0, 'Verde': 0}


def test_trimpro_success_exactly_one_submit():
    page = Page()
    run(login.authenticate(page))
    assert page.submits == 1 and len(page.fills) == 2
    assert page.url.endswith('/dashboard/catalog')


def test_trimpro_rejected_exactly_one_submit():
    page = Page('rejected')
    with pytest.raises(login.TrimproError, match='recusou'):
        run(login.authenticate(page))
    assert page.submits == 1


def test_trimpro_missing_credentials_never_navigates(monkeypatch):
    monkeypatch.delenv('TRIMPRO_PASSWORD')
    page = Page()
    with pytest.raises(login.TrimproError, match='não configuradas'):
        run(login.authenticate(page))
    assert page.submits == 0 and not page.url


def test_trimpro_captcha_never_submits():
    page = Page('captcha')
    with pytest.raises(login.TrimproError, match='verificação humana'):
        run(login.authenticate(page))
    assert page.submits == 0


def test_trimpro_navigation_error_redacted():
    with pytest.raises(login.TrimproError) as exc:
        run(login.authenticate(Page('error')))
    assert 'TEST_PASSWORD' not in str(exc.value) and 'private.invalid' not in str(exc.value)


def test_trimpro_unreadable_page_error_redacted():
    with pytest.raises(login.TrimproError) as exc:
        run(login.authenticate(Page('unreadable')))
    assert 'TEST_PASSWORD' not in str(exc.value) and 'private.invalid' not in str(exc.value)


def test_trimpro_status_schema_no_document_or_secrets(isolated):
    isolated.trimpro_access.docs = [{'key': 'latest', '_id': 'TEST_OBJECT_ID', 'ok': True,
        'message': 'TEST connected', 'password': 'TEST_PASSWORD', 'cookie': 'TEST_COOKIE'}]
    data = run(api.status()).model_dump()
    assert data['authenticated'] is True and data['execution_enabled'] is False
    assert set(data) == {'configured', 'authenticated', 'execution_enabled', 'message', 'checked_at'}


def test_trimpro_api_valid_rejected_generic_error(isolated, monkeypatch):
    for outcome in ['valid', 'rejected', 'error']:
        @asynccontextmanager
        async def supplier():
            if outcome == 'rejected': raise login.TrimproError('TEST rejected')
            if outcome == 'error': raise RuntimeError('TEST_PASSWORD private URL')
            yield object()
        monkeypatch.setattr(api, 'supplier_page', supplier)
        monkeypatch.setattr(api, '_last_attempt', 0)
        result = run(api.verify_connection()).model_dump()
        assert result['authenticated'] == (outcome == 'valid')
        assert result['execution_enabled'] is False
        assert 'TEST_PASSWORD' not in str(result)
        assert run(api.status()).checked_at == result['checked_at']


def test_trimpro_mutex_and_cooldown(monkeypatch):
    async def scenario():
        started, release = asyncio.Event(), asyncio.Event()
        @asynccontextmanager
        async def supplier():
            started.set()
            await release.wait()
            yield object()
        monkeypatch.setattr(api, 'supplier_page', supplier)
        task = asyncio.create_task(api.verify_connection())
        await started.wait()
        with pytest.raises(HTTPException) as exc: await api.verify_connection()
        assert exc.value.status_code == 429
        release.set()
        await task
        with pytest.raises(HTTPException) as exc: await api.verify_connection()
        assert exc.value.status_code == 429
    run(scenario())


def test_export_sources_automatic_and_explicit(isolated, monkeypatch):
    docs = [{'sku': 'TEST_MISSING'}, {'sku': 'TEST_NULL', 'source': None},
            {'sku': 'TEST_JOHN', 'source': 'johndrop'}, {'sku': 'TEST_OLD', 'source': 'dropper'},
            {'sku': 'TEST_TRIM', 'source': 'trimpro'}]
    isolated.product_raw.docs = docs
    monkeypatch.setattr(pe.exporter, '_recent_skus', AsyncMock(return_value=[d['sku'] for d in docs]))
    for explicit in [False, True]:
        for source, expected in [('all', {d['sku'] for d in docs}),
            ('johndrop', {'TEST_MISSING', 'TEST_NULL', 'TEST_JOHN'}), ('trimpro', {'TEST_TRIM'})]:
            isolated.product_export_jobs.docs = []
            result = run(pe.create_job(pe.ExportRequest(destinations=['kwai'], source=source,
                skus=[d['sku'] for d in docs] if explicit else [])))
            assert set(result['skus']) == expected


def test_export_rejects_new_dropper_filter():
    with pytest.raises(ValidationError): pe.ExportRequest(source='dropper')