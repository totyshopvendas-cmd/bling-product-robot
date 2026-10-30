"""Final reconnect review: MOCKED product failures; public read-only schema checks."""
import asyncio
import pathlib
import sys
from types import SimpleNamespace

import httpx
import pytest
import requests
from dotenv import dotenv_values
from fastapi import HTTPException

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import bling_audit as audit
import bling_service as service

BASE = dotenv_values('/app/frontend/.env')['REACT_APP_BACKEND_URL'].rstrip('/')


# Two-item queue proves abort, counters, untouched issue state, and no false success.
@pytest.mark.parametrize('scenario', ['fetch_unauthorized', 'fetch_invalid_token', 'patch_unauthorized', 'patch_response_401'])
def test_apply_auth_failure_aborts_queue(monkeypatch, scenario):
    fetched, patched, updates, logs = [], [], [], []
    docs = [{'id': f'TEST_{pid}', 'product_id': pid, 'sku': f'TEST_{pid}',
             'safe_actions': [{'type': 'condicao', 'to': 1}]} for pid in [1, 2]]

    class Cursor:
        def limit(self, _n):
            return self

        async def to_list(self, _n):
            return docs

    class Collection:
        def find(self, *_args):
            return Cursor()

        async def update_one(self, *args):
            updates.append(args)

    async def fetch(pid):
        fetched.append(pid)
        if scenario == 'fetch_unauthorized':
            raise HTTPException(401, 'Unauthorized')
        if scenario == 'fetch_invalid_token':
            raise RuntimeError('{"error":{"type":"invalid_token"}}')
        return {'condicao': 0}

    async def request(method, path, **kwargs):
        patched.append((method, path, kwargs['json']))
        if scenario == 'patch_unauthorized':
            raise HTTPException(401, 'Unauthorized')
        return httpx.Response(401, json={'error': {'type': 'invalid_token'}})

    async def log(level, message):
        logs.append((level, message))

    monkeypatch.setattr(audit, 'db', SimpleNamespace(bling_audit_issues=Collection()))
    monkeypatch.setattr(audit, 'audit_state', audit.AuditState())
    monkeypatch.setattr(audit.bling_enrichment, '_fetch_bling_product_full', fetch)
    monkeypatch.setattr(audit.bling_service, 'bling_request', request)
    monkeypatch.setattr(audit, 'add_log', log)
    asyncio.run(audit._run_apply_safe(audit.ApplySafeRequest(max_products=2)))
    state = audit.audit_state.to_dict()
    assert state['state'] == 'error', {'state': state, 'fetched': fetched, 'logs': logs}
    assert 'reconecte' in state['message'].lower() and 'invalid_token' not in state['message']
    assert state['failed'] == 1 and state['safe_applied'] == 0
    assert state['finished_at'] is not None
    assert fetched == [1]
    assert len(patched) == (1 if scenario.startswith('patch') else 0)
    assert updates == []
    assert not any(level == 'success' for level, _ in logs)


# Actual service retry branch, all transport/token calls MOCKED: 429 then 401.
@pytest.mark.parametrize('method', ['GET', 'PATCH'])
def test_rate_limit_retry_401_is_normalized(monkeypatch, method):
    codes = iter([429, 401])
    marks = []
    calls = []
    doc = {'account_id': service.ACCOUNT_ID, 'access_token': 'TEST_access',
           'refresh_token': 'TEST_refresh'}

    class Tokens:
        async def find_one(self, *_args):
            return dict(doc)

        async def update_one(self, query, update, **_kwargs):
            marks.append(update['$set'])
            doc.update(update['$set'])

    class Client:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def request(self, *_args, **_kwargs):
            calls.append(_args[0])
            return httpx.Response(next(codes), json={'error': {'type': 'invalid_token'}})

    async def token():
        return 'TEST_access', 'Bearer'

    async def sleep(_seconds):
        pass

    monkeypatch.setattr(service.httpx, 'AsyncClient', Client)
    monkeypatch.setattr(service, 'get_valid_access_token', token)
    monkeypatch.setattr(service, 'db', SimpleNamespace(bling_tokens=Tokens()))
    monkeypatch.setattr(service.asyncio, 'sleep', sleep)
    monkeypatch.setattr(service, '_bling_rate_limit', asyncio.Semaphore(1))
    with pytest.raises(HTTPException) as caught:
        asyncio.run(service.bling_request(method, '/produtos/TEST_only'))
    assert caught.value.status_code == 401
    assert caught.value.detail == 'Token Bling expirou — reconecte em Configurações'
    assert calls == [method, method]
    assert len(marks) == 1 and marks[0]['needs_reconnect'] is True
    assert 'invalid_token' in doc['last_refresh_error']
    assert doc['access_token'] == 'TEST_access' and doc['refresh_token'] == 'TEST_refresh'
    assert asyncio.run(service.status())['needs_reconnect'] is True
    assert asyncio.run(service.status())['connected'] is False


# Public GET only; do not force a particular mutable connection precondition.
@pytest.mark.parametrize('endpoint', ['bling/status', 'bling-audit/status', 'bling-audit/issues'])
def test_public_read_only_schema(endpoint):
    response = requests.get(f'{BASE}/api/{endpoint}', timeout=30)
    assert response.status_code == 200
    data = response.json()
    if endpoint == 'bling/status':
        assert isinstance(data['connected'], bool)
        if data.get('needs_reconnect'):
            assert data['connected'] is False
    elif endpoint == 'bling-audit/status':
        assert data['state'] in ['idle', 'running', 'error']
        assert isinstance(data['failed'], int) and isinstance(data['safe_applied'], int)
        assert isinstance(data['counts']['safe_pending'], int)
        if data.get('message'):
            assert 'invalid_token' not in data['message']
    else:
        assert isinstance(data, list)
        assert all('_id' not in row for row in data)