import asyncio
import pathlib
import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import bling_service as service


def test_api_401_after_refresh_does_not_disconnect(monkeypatch):
    doc = {
        'account_id': service.ACCOUNT_ID,
        'access_token': 'old',
        'refresh_token': 'refresh-ok',
        'expires_at': (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat(),
    }
    calls = []

    class Tokens:
        async def find_one(self, *_args, **_kwargs):
            return dict(doc)

        async def update_one(self, _query, update, **_kwargs):
            doc.update(update['$set'])

    class Client:
        def __init__(self, **_kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *_args): pass
        async def request(self, method, _url, **kwargs):
            calls.append(kwargs['headers']['Authorization'])
            return httpx.Response(401, json={'error': {'type': 'invalid_token'}})

    async def refresh(_refresh_token):
        return {'access_token': 'new', 'refresh_token': 'refresh-rotated', 'expires_in': 3600}

    async def no_sleep(_seconds): pass

    monkeypatch.setattr(service, 'db', SimpleNamespace(bling_tokens=Tokens()))
    monkeypatch.setattr(service.httpx, 'AsyncClient', Client)
    monkeypatch.setattr(service, 'refresh_tokens', refresh)
    monkeypatch.setattr(service.asyncio, 'sleep', no_sleep)
    monkeypatch.setattr(service, '_refresh_lock', asyncio.Lock())
    monkeypatch.setattr(service, '_bling_rate_limit', asyncio.Semaphore(1))

    with pytest.raises(HTTPException) as caught:
        asyncio.run(service.bling_request('GET', '/produtos'))
    assert caught.value.status_code == 502
    assert 'conexão mantida' in caught.value.detail
    assert calls == ['Bearer old', 'Bearer new']
    assert doc['refresh_token'] == 'refresh-rotated'
    assert not doc.get('needs_reconnect')
    assert asyncio.run(service.status())['connected'] is True


def test_refresh_invalid_grant_is_the_only_hard_disconnect(monkeypatch):
    doc = {
        'account_id': service.ACCOUNT_ID,
        'access_token': 'old',
        'refresh_token': 'refresh-expired',
        'expires_at': (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(),
    }

    class Tokens:
        async def find_one(self, *_args, **_kwargs):
            return dict(doc)

        async def update_one(self, _query, update, **_kwargs):
            doc.update(update['$set'])

    async def refresh(_refresh_token):
        raise HTTPException(status_code=400, detail='Bling refresh failed: {"error":"invalid_grant"}')

    async def no_sleep(_seconds): pass

    monkeypatch.setattr(service, 'db', SimpleNamespace(bling_tokens=Tokens()))
    monkeypatch.setattr(service, 'refresh_tokens', refresh)
    monkeypatch.setattr(service.asyncio, 'sleep', no_sleep)
    monkeypatch.setattr(service, '_refresh_lock', asyncio.Lock())

    with pytest.raises(HTTPException) as caught:
        asyncio.run(service.get_valid_access_token())
    assert caught.value.status_code == 400
    assert 'reconecte' in caught.value.detail.lower()
    assert doc['needs_reconnect'] is True