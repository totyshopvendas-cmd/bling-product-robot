"""Persistent OAuth and deploy regression checks; all Bling/DB transport MOCKED."""
import ast
import asyncio
import importlib
import pathlib
import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException

BACKEND = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
import bling_service as service
import bling_audit as audit


@pytest.fixture
def token_doc(monkeypatch):
    doc = {'account_id': service.ACCOUNT_ID, 'access_token': 'TEST_old',
           'refresh_token': 'TEST_previous',
           'expires_at': (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()}

    class Tokens:
        async def find_one(self, *_args, **_kwargs):
            return dict(doc)

        async def update_one(self, _query, update, **_kwargs):
            doc.update(update['$set'])

    async def sleep(_seconds):
        pass

    monkeypatch.setattr(service, 'db', SimpleNamespace(bling_tokens=Tokens()))
    monkeypatch.setattr(service, '_refresh_lock', asyncio.Lock())
    monkeypatch.setattr(service, '_bling_rate_limit', asyncio.Semaphore(1))
    monkeypatch.setattr(service.asyncio, 'sleep', sleep)
    return doc


# Partial rotation persists old refresh token and is readable through the service.
@pytest.mark.parametrize('refresh_value', ['absent', None, ''])
def test_partial_rotation_retains_previous_token(monkeypatch, token_doc, refresh_value):
    async def refresh(token):
        assert token == 'TEST_previous'
        data = {'access_token': 'TEST_new', 'expires_in': 3600}
        if refresh_value != 'absent':
            data['refresh_token'] = refresh_value
        return data

    monkeypatch.setattr(service, 'refresh_tokens', refresh)
    assert asyncio.run(service.get_valid_access_token()) == ('TEST_new', 'Bearer')
    saved = asyncio.run(service.get_token_doc())
    assert saved['access_token'] == 'TEST_new'
    assert saved['refresh_token'] == 'TEST_previous'
    assert saved['needs_reconnect'] is False
    assert datetime.fromisoformat(saved['expires_at']) > datetime.now(timezone.utc)


def test_status_without_expiry(token_doc):
    token_doc.pop('expires_at')
    state = asyncio.run(service.status())
    assert state['connected'] is True and state['expires_at'] is None


# OAuth grant requests and both API attempts must explicitly opt into JWT.
def test_jwt_headers_on_oauth_and_api_retry(monkeypatch, token_doc):
    seen = []
    codes = iter([401, 200])
    token_doc['expires_at'] = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()

    class Client:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def post(self, _url, **kwargs):
            seen.append(('token', kwargs))
            return httpx.Response(200, json={'access_token': 'TEST_new', 'expires_in': 3600})

        async def request(self, _method, _url, **kwargs):
            seen.append(('api', kwargs))
            return httpx.Response(next(codes), json={'data': []})

    monkeypatch.setattr(service.httpx, 'AsyncClient', Client)
    asyncio.run(service.exchange_code('TEST_code'))
    response = asyncio.run(service.bling_request('GET', '/produtos/TEST_only'))
    assert response.status_code == 200 and response.json() == {'data': []}
    assert len(seen) == 4
    assert all(kwargs['headers']['enable-jwt'] == '1' for _, kwargs in seen)
    assert [kwargs['data']['grant_type'] for kind, kwargs in seen if kind == 'token'] == ['authorization_code', 'refresh_token']
    assert [kwargs['headers']['Authorization'] for kind, kwargs in seen if kind == 'api'] == ['Bearer TEST_old', 'Bearer TEST_new']
    assert token_doc['refresh_token'] == 'TEST_previous'
    assert token_doc['needs_reconnect'] is False


@pytest.mark.parametrize('error', [HTTPException(500, 'upstream unavailable'), httpx.ConnectError('TEST_network')])
def test_transient_refresh_preserves_connection(monkeypatch, token_doc, error):
    calls = []

    async def refresh(token):
        calls.append(token)
        raise error

    monkeypatch.setattr(service, 'refresh_tokens', refresh)
    with pytest.raises(HTTPException) as caught:
        asyncio.run(service.get_valid_access_token())
    assert caught.value.status_code == 502
    assert calls == ['TEST_previous'] * 3
    assert token_doc['refresh_token'] == 'TEST_previous'
    assert not token_doc.get('needs_reconnect')
    assert asyncio.run(service.status())['connected'] is True


def test_deploy_dependency_and_lazy_imports():
    assert 'playwright==1.60.0' in (BACKEND / 'requirements.txt').read_text().splitlines()
    violations = []
    def scan(nodes, filename):
        for node in nodes:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if isinstance(node, ast.Import):
                if any(alias.name.startswith('playwright') for alias in node.names):
                    violations.append(f'{filename}:{node.lineno}')
            if isinstance(node, ast.ImportFrom) and (node.module or '').startswith('playwright'):
                violations.append(f'{filename}:{node.lineno}')
            for field in ('body', 'orelse', 'finalbody', 'handlers'):
                children = getattr(node, field, [])
                if children:
                    scan(children, filename)
    for path in BACKEND.glob('*.py'):
        scan(ast.parse(path.read_text()).body, path.name)
    assert violations == []
    assert not (BACKEND / '=3.1.5').exists()
    server = importlib.import_module('server')
    assert server.app.title == 'TotyShop Automation'


# A transient service error must never become a reconnection instruction in audit.
def test_audit_temporary_refresh_error_keeps_connection_message():
    error = HTTPException(503, 'Falha temporária ao renovar token Bling; conexão mantida')
    message = audit._friendly_bling_error(error)
    assert 'conexão mantida' in message.lower(), message
    assert 'reconecte' not in message.lower(), message


def test_preview_after_401_and_network_refresh_failure(monkeypatch, token_doc):
    token_doc['expires_at'] = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()

    class Client:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def request(self, *_args, **_kwargs):
            return httpx.Response(401, json={'error': 'invalid_token'})

    async def refresh(_token):
        raise httpx.ConnectError('TEST_network_failure')

    async def fetch(_max_products):
        await service.bling_request('GET', '/produtos/TEST_only')

    async def log(*_args, **_kwargs):
        pass

    monkeypatch.setattr(service.httpx, 'AsyncClient', Client)
    monkeypatch.setattr(service, 'refresh_tokens', refresh)
    monkeypatch.setattr(audit, '_fetch_full_products', fetch)
    monkeypatch.setattr(audit, 'add_log', log)
    monkeypatch.setattr(audit, 'audit_state', audit.AuditState())
    asyncio.run(audit._run_preview(audit.AuditStartRequest(max_products=1)))
    assert audit.audit_state.state == 'error'
    assert asyncio.run(service.status())['connected'] is True
    assert not token_doc.get('needs_reconnect')
    assert token_doc['refresh_token'] == 'TEST_previous'
    assert 'conexão mantida' in audit.audit_state.message.lower(), audit.audit_state.message