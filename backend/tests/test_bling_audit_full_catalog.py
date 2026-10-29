"""Full-catalog/limited preview regressions with MOCKED Bling and DB; no real writes."""
import asyncio
from types import SimpleNamespace

import pytest
from .test_bling_audit_safety_retest import audit


# Preview selection and queue preservation until catalog fetch completes.
@pytest.mark.parametrize('full_catalog,expected_limit', [(True, None), (False, 2)])
def test_preview_honors_catalog_mode_before_queue_writes(monkeypatch, full_catalog, expected_limit):
    events = []

    async def fetch(limit):
        assert limit == expected_limit
        events.append('fetch')
        return [{'id': 99, 'codigo': 'TEST_full_catalog'}]

    async def build(product):
        return {'product_id': 99, 'sku': product['codigo'], 'safe_actions': [],
                'field_gaps': ['marca'], 'delete_review_required': False, 'needs_ai': False}

    async def update(query, data, upsert):
        assert events == ['fetch']
        assert upsert is True
        events.append('update')

    async def delete(*args, **kwargs):
        pytest.fail('Preview must not delete the existing queue')

    async def log(*args):
        pass

    monkeypatch.setattr(audit, '_fetch_full_products', fetch)
    monkeypatch.setattr(audit, '_build_issue', build)
    monkeypatch.setattr(audit, 'db', SimpleNamespace(bling_audit_issues=SimpleNamespace(update_one=update, delete_many=delete)))
    monkeypatch.setattr(audit, 'add_log', log)
    monkeypatch.setattr(audit, 'audit_state', audit.AuditState())
    asyncio.run(audit._run_preview(audit.AuditStartRequest(full_catalog=full_catalog, max_products=2)))
    assert events == ['fetch', 'update']
    assert audit.audit_state.state == 'idle' and audit.audit_state.scanned == 1


# Exercise multiple catalog pages versus an explicit finite cap.
@pytest.mark.parametrize('limit,expected_pages,expected_count', [(None, [1, 2, 3], 205), (101, [1, 2], 101)])
def test_full_product_fetch_paginates_or_obeys_cap(monkeypatch, limit, expected_pages, expected_count):
    pages, details = [], []

    async def request(method, path, params):
        assert method == 'GET' and path == '/produtos'
        assert params['limite'] == 100
        page = params['pagina']
        pages.append(page)
        first = (page - 1) * 100 + 1
        rows = [{'id': i} for i in range(first, min(first + 100, 206))]
        return SimpleNamespace(status_code=200, json=lambda: {'data': rows})

    async def detail(pid):
        details.append(pid)
        return {'id': pid, 'codigo': f'TEST_{pid}'}

    monkeypatch.setattr(audit.bling_service, 'bling_request', request)
    monkeypatch.setattr(audit.bling_enrichment, '_fetch_bling_product_full', detail)
    products = asyncio.run(audit._fetch_full_products(limit))
    assert pages == expected_pages
    assert len(products) == expected_count
    assert details == list(range(1, expected_count + 1))
    assert products[-1]['codigo'] == f'TEST_{expected_count}'