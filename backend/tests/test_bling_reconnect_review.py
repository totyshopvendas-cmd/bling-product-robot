"""Reconnect regressions: public GETs only; Bling/DB calls MOCKED in unit cases."""
import asyncio
import pathlib
import sys
from datetime import datetime, timedelta, timezone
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


# Public connection state and audit responses; no public mutation endpoints.
def test_public_disconnected_status_and_readable_audit():
    response = requests.get(f'{BASE}/api/bling/status', timeout=30)
    assert response.status_code == 200
    assert response.json()['connected'] is False
    assert response.json()['needs_reconnect'] is True
    response = requests.get(f'{BASE}/api/bling-audit/status', timeout=30)
    assert response.status_code == 200
    data = response.json()
    assert data['state'] == 'error'
    assert 'reconecte' in data['message'].lower()
    assert 'invalid_token' not in data['message'] and '{' not in data['message']
    response = requests.get(f'{BASE}/api/bling-audit/issues', timeout=30)
    assert response.status_code == 200
    assert isinstance(response.json(), list)
    assert all('_id' not in row for row in response.json())


# Retry/persistence simulated in memory: never refresh a real OAuth token.
@pytest.mark.parametrize('retry_status', [401, 200])
def test_401_refresh_once_and_persist_reconnect(monkeypatch, retry_status):
    doc = {'account_id': service.ACCOUNT_ID, 'access_token': 'TEST_old',
           'refresh_token': 'TEST_refresh', 'expires_at': (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()}
    requests_seen, refreshes, updates = [], [], []

    class Tokens:
        async def find_one(self, *_args):
            return dict(doc)

        async def update_one(self, query, update, **_kwargs):
            updates.append(update['$set'])
            doc.update(update['$set'])

    class Client:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def request(self, method, url, **kwargs):
            requests_seen.append((method, kwargs['headers']['Authorization']))
            code = 401 if len(requests_seen) == 1 else retry_status
            return httpx.Response(code, json={'error': {'type': 'invalid_token'}} if code == 401 else {'data': []})

    async def refresh(token):
        refreshes.append(token)
        return {'access_token': 'TEST_new', 'refresh_token': 'TEST_rotated', 'expires_in': 3600}

    async def no_sleep(_seconds):
        pass

    monkeypatch.setattr(service, 'db', SimpleNamespace(bling_tokens=Tokens()))
    monkeypatch.setattr(service.httpx, 'AsyncClient', Client)
    monkeypatch.setattr(service, 'refresh_tokens', refresh)
    monkeypatch.setattr(service.asyncio, 'sleep', no_sleep)
    monkeypatch.setattr(service, '_refresh_lock', asyncio.Lock())
    monkeypatch.setattr(service, '_bling_rate_limit', asyncio.Semaphore(1))

    async def run():
        if retry_status == 401:
            with pytest.raises(HTTPException) as caught:
                await service.bling_request('GET', '/produtos')
            assert caught.value.status_code == 401
            assert caught.value.detail == 'Token Bling expirou — reconecte em Configurações'
            state = await service.status()
            assert state['connected'] is False and state['needs_reconnect'] is True
            with pytest.raises(HTTPException):
                await service.bling_request('GET', '/produtos')
        else:
            response = await service.bling_request('GET', '/produtos')
            assert response.status_code == 200 and response.json() == {'data': []}
            assert (await service.status())['connected'] is True
        assert requests_seen == [('GET', 'Bearer TEST_old'), ('GET', 'Bearer TEST_new')]
        assert refreshes == ['TEST_refresh']
        assert doc['access_token'] == 'TEST_new' and doc['refresh_token'] == 'TEST_rotated'
        assert bool(doc.get('needs_reconnect')) == (retry_status == 401)
    asyncio.run(run())


@pytest.mark.parametrize('start,payload', [(audit.preview_start, audit.AuditStartRequest(max_products=1)),
                                         (audit.safe_corrections_start, audit.ApplySafeRequest(max_products=1))])
def test_start_guards_do_not_schedule_when_disconnected(monkeypatch, start, payload):
    async def token():
        return {'needs_reconnect': True}

    monkeypatch.setattr(service, 'get_token_doc', token)
    monkeypatch.setattr(audit, 'audit_state', audit.AuditState())
    with pytest.raises(HTTPException) as caught:
        asyncio.run(start(payload))
    assert caught.value.status_code == 400 and 'reconecte' in caught.value.detail
    assert audit.audit_state.task is None and audit.audit_state.state == 'error'


def test_friendly_error_uses_http_status_without_raw_marker():
    # HTTP 401 itself must identify an authentication error, regardless of body.
    message = audit._friendly_bling_error(HTTPException(401, 'Unauthorized'))
    assert 'reconecte' in message.lower(), message


def test_apply_reports_reconnect_when_token_revoked_mid_run(monkeypatch):
    # No product PATCH occurs: the MOCKED detail GET raises before any update.
    class Cursor:
        def limit(self, _n):
            return self

        async def to_list(self, _n):
            return [{'id': 'TEST_issue', 'product_id': 1, 'sku': 'TEST_sku', 'safe_actions': [{'type': 'brand', 'to': 'Acme'}]}]

    async def fetch(_pid):
        raise HTTPException(401, 'Token Bling expirou — reconecte em Configurações')

    async def log(*_args):
        pass

    monkeypatch.setattr(audit, 'db', SimpleNamespace(bling_audit_issues=SimpleNamespace(find=lambda *_args: Cursor())))
    monkeypatch.setattr(audit.bling_enrichment, '_fetch_bling_product_full', fetch)
    monkeypatch.setattr(audit, 'add_log', log)
    monkeypatch.setattr(audit, 'audit_state', audit.AuditState())
    asyncio.run(audit._run_apply_safe(audit.ApplySafeRequest(max_products=1)))
    assert audit.audit_state.failed == 1 and audit.audit_state.safe_applied == 0
    assert audit.audit_state.state == 'error' and 'reconecte' in (audit.audit_state.message or '').lower()