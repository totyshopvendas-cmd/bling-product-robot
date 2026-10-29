"""Public audit API checks and isolated safety regressions; never write real Bling products."""
import asyncio
import os
import pathlib
import sys
import time
from types import SimpleNamespace

import pytest
import requests
from dotenv import dotenv_values

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import bling_audit as audit
import bling_enrichment as enrichment

BASE = (os.environ.get('REACT_APP_BACKEND_URL') or dotenv_values('/app/frontend/.env')['REACT_APP_BACKEND_URL']).rstrip('/')


def get(path):
    response = requests.get(f'{BASE}/api/{path}', timeout=30)
    assert response.status_code == 200, response.text
    return response.json()


# Public read endpoints and disconnected preview lifecycle.
def test_public_status_without_bling_connection():
    connection = get('bling/status')
    assert connection['connected'] is False and connection['needs_reconnect'] is True
    status = get('bling-audit/status')
    assert status['state'] in ('idle', 'running', 'error')
    assert all(isinstance(status['counts'][key], int) for key in ('issues', 'safe_pending', 'delete_review', 'needs_ai'))
    assert '_id' not in status


@pytest.mark.parametrize('kind', ['all', 'safe', 'ai', 'delete'])
def test_public_issue_filters(kind):
    rows = get(f'bling-audit/issues?kind={kind}')
    assert isinstance(rows, list)
    for row in rows:
        assert '_id' not in row and isinstance(row['id'], str)
        if kind == 'safe':
            assert row['safe_actions']
        if kind == 'ai':
            assert row['needs_ai'] is True
        if kind == 'delete':
            assert row['delete_review_required'] is True


def test_disconnected_preview_has_readable_error_and_finishes():
    assert get('bling/status')['connected'] is False
    response = requests.post(f'{BASE}/api/bling-audit/preview/start', json={'full_catalog': True, 'max_products': 1}, timeout=30)
    assert response.status_code == 200, response.text
    assert response.json() == {'ok': True, 'started': True, 'action': 'preview', 'max_products': 1}
    for _ in range(30):
        state = get('bling-audit/status')
        if state['state'] == 'error' and state['last_action'] == 'preview':
            break
        time.sleep(.2)
    assert state['state'] == 'error' and state['finished_at']
    assert state['scanned'] == 0 and state['safe_applied'] == 0
    assert 'reconect' in state['message'].lower(), state


def test_approve_missing_issue_never_executes_delete():
    response = requests.post(f'{BASE}/api/bling-audit/delete-plan/TEST_nonexistent_review/approve', timeout=30)
    assert response.status_code == 200
    assert response.json() == {'ok': False, 'executed_delete': False}


@pytest.mark.parametrize('path,payload', [
    ('preview/start', {'max_products': 0}),
    ('safe-corrections/start', {'max_products': 51}),
])
def test_audit_request_validation(path, payload):
    response = requests.post(f'{BASE}/api/bling-audit/{path}', json=payload, timeout=30)
    assert response.status_code == 422
    assert response.json()['detail'][0]['loc'] == ['body', 'max_products']


# Isolated rule/safety cases: unit dependencies stubbed, no public API mocks or external writes.
def test_partial_dimensions_still_require_review():
    gaps = audit._field_gaps({'dimensoes': {'altura': 10, 'largura': 0, 'profundidade': 0}})
    assert 'medidas' in gaps


def test_existing_generic_brand_is_not_a_missing_brand():
    assert 'marca' not in audit._field_gaps({'marca': 'Generico'})


def test_compatible_names_with_accents_do_not_trigger_deletion():
    reasons = audit._suspect_wrong({'codigo': 'TEST_1', 'nome': 'Garrafa Termica Inox'}, {'raw_title': 'Garrafa Térmica Inox'}, None)
    assert reasons == []


def test_missing_brand_gets_safe_generic_fallback(monkeypatch):
    async def source_docs(sku):
        return {'raw_title': 'Garrafa térmica'}, None
    monkeypatch.setattr(audit, '_source_docs', source_docs)
    issue = asyncio.run(audit._build_issue({'id': 992, 'codigo': 'TEST_brand', 'nome': 'Garrafa térmica', 'marca': '', 'tipoProducao': 'T', 'condicao': 1}))
    assert 'marca' in issue['field_gaps']
    assert any(action['type'] == 'brand' and action['to'] == 'Generico' for action in issue['safe_actions']), issue


def test_positive_delete_approval_is_only_review_metadata(monkeypatch):
    updates = []
    async def update_one(query, update):
        updates.append((query, update))
        return SimpleNamespace(modified_count=1)
    collection = SimpleNamespace(update_one=update_one)
    monkeypatch.setattr(audit, 'db', SimpleNamespace(bling_audit_issues=collection))
    result = asyncio.run(audit.approve_delete_plan('TEST_review'))
    assert result == {'ok': True, 'executed_delete': False}
    assert updates[0][0] == {'id': 'TEST_review', 'delete_review_required': True}
    assert updates[0][1]['$set']['status'] == 'delete_approved_pending_manual_execution'


def test_safe_correction_preserves_existing_brand_and_gtins(monkeypatch):
    full = {'id': 991, 'codigo': 'TEST_safe', 'nome': 'Garrafa térmica', 'marca': 'Acme', 'tipoProducao': 'P', 'condicao': 1, 'gtin': '7891234567895', 'gtinEmbalagem': '17891234567892'}
    captured = []
    async def source_docs(sku):
        return {'raw_title': 'Garrafa térmica'}, None
    async def fetch(pid):
        return full
    async def request(method, path, **kwargs):
        captured.append((method, path, kwargs['json']))
        return SimpleNamespace(status_code=200)
    async def no_op(*args, **kwargs):
        return None
    class Cursor:
        def limit(self, n):
            return self
        async def to_list(self, n):
            return [issue]
    class Collection:
        def find(self, query, projection):
            return Cursor()
        update_one = staticmethod(no_op)
    monkeypatch.setattr(audit, '_source_docs', source_docs)
    issue = asyncio.run(audit._build_issue(full))
    assert issue['desired_brand'] == 'Generico' and not issue['delete_review_required']
    assert not any(action['type'] == 'brand' for action in issue['safe_actions'])
    monkeypatch.setattr(audit, 'db', SimpleNamespace(bling_audit_issues=Collection()))
    monkeypatch.setattr(audit, 'audit_state', audit.AuditState())
    monkeypatch.setattr(audit, 'add_log', no_op)
    monkeypatch.setattr(enrichment, '_fetch_bling_product_full', fetch)
    monkeypatch.setattr(enrichment.bling_service, 'bling_request', request)
    asyncio.run(audit._run_apply_safe(audit.ApplySafeRequest(max_products=1)))
    assert len(captured) == 1
    payload = captured[0][2]
    assert payload.get('marca', full['marca']) == full['marca'], payload
    assert payload.get('gtin', full['gtin']) == full['gtin'], payload
    assert payload.get('gtinEmbalagem', full['gtinEmbalagem']) == full['gtinEmbalagem'], payload