"""Audit safety rules with MOCKED DB/Bling dependencies; no external product writes."""
import asyncio
import pathlib
import sys
import time
from types import SimpleNamespace

import pytest
from .test_bling_audit_review import BASE, get
import requests

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import bling_audit as audit


def test_patch_only_explicit_actions():
    current = {'marca': 'Acme', 'gtin': '7891234567895', 'gtinEmbalagem': '17891234567892', 'tipoProducao': 'P', 'condicao': 0}
    assert audit._safe_patch_from_actions([], current) == {}
    assert audit._safe_patch_from_actions([{'type': 'tipoProducao'}, {'type': 'condicao'}, {'type': 'gtin', 'to': ''}], current) == {'tipoProducao': 'T', 'condicao': 1}
    assert audit._safe_patch_from_actions([{'type': 'brand', 'to': 'Generico'}], current) == {'marca': 'Generico'}
    assert audit._safe_patch_from_actions([{'type': 'brand', 'to': 'Acme'}], current) == {}
    assert current['gtin'] == '7891234567895' and current['marca'] == 'Acme'


def test_missing_brand_can_use_extracted_brand(monkeypatch):
    async def sources(sku):
        return {'raw_title': 'Produto Acme'}, None
    monkeypatch.setattr(audit, '_source_docs', sources)
    monkeypatch.setattr(audit, '_desired_brand', lambda *args: 'Acme')
    issue = asyncio.run(audit._build_issue({'id': 1, 'codigo': 'TEST_brand', 'nome': 'Produto Acme', 'marca': '', 'tipoProducao': 'T', 'condicao': 1}))
    assert issue['safe_actions'] == [{'type': 'brand', 'from': '', 'to': 'Acme'}]


def test_dimensions_require_all_positive_axes():
    for dims in ({'altura': 10}, {'altura': 10, 'largura': 4}, {'altura': 10, 'largura': -1, 'profundidade': 2}, {'altura': 0, 'largura': 1, 'comprimento': 3}):
        assert 'medidas' in audit._field_gaps({'dimensoes': dims})
    for key in ('comprimento', 'profundidade'):
        assert 'medidas' not in audit._field_gaps({'dimensoes': {'altura': 1, 'largura': 2, key: 3}})


def test_failed_fetch_preserves_old_queue(monkeypatch):
    rows = [{'id': 'TEST_old', 'status': 'delete_approved_pending_manual_execution'}]
    class Collection:
        async def delete_many(self, *args, **kwargs):
            rows.clear()
            raise AssertionError('Queue deletion must never occur')
        async def update_one(self, *args, **kwargs):
            raise AssertionError('Failed fetch must not replace queue')
    async def fetch(max_products):
        raise RuntimeError('TEST reconecte Bling')
    async def log(*args):
        pass
    monkeypatch.setattr(audit, 'db', SimpleNamespace(bling_audit_issues=Collection()))
    monkeypatch.setattr(audit, '_fetch_full_products', fetch)
    monkeypatch.setattr(audit, 'add_log', log)
    monkeypatch.setattr(audit, 'audit_state', audit.AuditState())
    asyncio.run(audit._run_preview(audit.AuditStartRequest(max_products=1)))
    assert rows == [{'id': 'TEST_old', 'status': 'delete_approved_pending_manual_execution'}]
    assert audit.audit_state.state == 'error' and 'reconecte' in audit.audit_state.message


def test_apply_query_and_exact_patch(monkeypatch):
    captured, updates = [], []
    class Cursor:
        def limit(self, n):
            assert n == 1
            return self
        async def to_list(self, n):
            return [{'id': 'TEST_apply', 'product_id': 10, 'sku': 'TEST_safe', 'safe_actions': [{'type': 'condicao', 'to': 1}]}]
    class Collection:
        def find(self, query, projection):
            assert query == {'safe_actions': {'$ne': []}, 'delete_review_required': False, 'status': 'pending'}
            assert projection == {'_id': 0}
            return Cursor()
        async def update_one(self, query, update):
            updates.append(update['$set']['status'])
    async def fetch(pid):
        return {'marca': 'Acme', 'gtin': '789', 'gtinEmbalagem': '1789', 'condicao': 0}
    async def request(method, path, **kwargs):
        captured.append((method, path, kwargs['json']))
        return SimpleNamespace(status_code=200)
    async def log(*args):
        pass
    monkeypatch.setattr(audit, 'db', SimpleNamespace(bling_audit_issues=Collection()))
    monkeypatch.setattr(audit, 'audit_state', audit.AuditState())
    monkeypatch.setattr(audit, 'add_log', log)
    monkeypatch.setattr(audit.bling_enrichment, '_fetch_bling_product_full', fetch)
    monkeypatch.setattr(audit.bling_service, 'bling_request', request)
    asyncio.run(audit._run_apply_safe(audit.ApplySafeRequest(max_products=1)))
    assert captured == [('PATCH', '/produtos/10', {'condicao': 1})]
    assert updates == ['safe_applied'] and audit.audit_state.safe_applied == 1


def test_pending_status_count_queries(monkeypatch):
    queries = []
    async def count(query):
        queries.append(query)
        return 0
    monkeypatch.setattr(audit, 'db', SimpleNamespace(bling_audit_issues=SimpleNamespace(count_documents=count)))
    monkeypatch.setattr(audit, 'audit_state', audit.AuditState())
    result = asyncio.run(audit.status())
    assert queries == [{}, {'safe_actions': {'$ne': []}, 'status': 'pending', 'delete_review_required': False}, {'safe_actions.type': 'brand', 'status': 'pending', 'delete_review_required': False}, {'delete_review_required': True, 'status': 'pending'}, {'needs_ai': True, 'status': 'pending'}]
    assert result['counts'] == {'issues': 0, 'safe_pending': 0, 'brand_pending': 0, 'delete_review': 0, 'needs_ai': 0}


def test_public_empty_queue_apply_is_harmless():
    # Live apply is permitted only for an empty queue and disconnected Bling.
    assert get('bling/status')['connected'] is False
    before = get('bling-audit/issues?limit=500')
    if before or get('bling-audit/status')['counts']['issues']:
        pytest.skip('Do not run live apply with any real audit issue')
    response = requests.post(f'{BASE}/api/bling-audit/safe-corrections/start', json={'max_products': 1}, timeout=30)
    assert response.status_code == 200, response.text
    assert response.json() == {'ok': True, 'started': True, 'action': 'apply_safe', 'max_products': 1}
    for _ in range(30):
        state = get('bling-audit/status')
        if state['last_action'] == 'apply_safe' and state['finished_at']:
            break
        time.sleep(.2)
    assert state['state'] == 'idle' and state['safe_applied'] == 0 and state['failed'] == 0
    assert get('bling-audit/issues?limit=500') == before