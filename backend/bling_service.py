"""Bling API v3 OAuth 2.0 integration.

Credenciais do aplicativo (Client ID/Secret) podem vir do backend/.env OU ser
salvas pelo painel (Configurações -> Bling). Os tokens ficam no banco local e
também em backend/.secrets/bling_tokens.json como cópia de segurança.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Optional, Tuple
from urllib.parse import urlencode

import httpx
from fastapi import HTTPException, Request
from itsdangerous import BadSignature, URLSafeSerializer

from db import db
import secrets_store

logger = logging.getLogger(__name__)

# Serialize Bling API calls (limite oficial: 3 req/s).
_bling_rate_limit = asyncio.Semaphore(1)

# Serializes token refreshes — refresh tokens são de uso único.
_refresh_lock = asyncio.Lock()

DEFAULT_AUTHORIZE_URL = "https://www.bling.com.br/Api/v3/oauth/authorize"
DEFAULT_TOKEN_URL = "https://www.bling.com.br/Api/v3/oauth/token"
DEFAULT_API_BASE_URL = "https://api.bling.com.br/Api/v3"
TOKEN_URL_FALLBACKS = (
    "https://www.bling.com.br/Api/v3/oauth/token",
    "https://api.bling.com.br/Api/v3/oauth/token",
    "https://api.bling.com.br/oauth/token",
)

ACCOUNT_ID = "default"
BLING_APP_SETTINGS_KEY = "bling_app"

# Aliases públicos (compatibilidade com imports antigos).
BLING_AUTHORIZE_URL = DEFAULT_AUTHORIZE_URL
BLING_TOKEN_URL = DEFAULT_TOKEN_URL
BLING_API_BASE_URL = DEFAULT_API_BASE_URL
APP_BASE_URL = ""
APP_SECRET = ""
REDIRECT_URI = "/api/bling/callback"


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def BLING_CLIENT_ID() -> str:  # noqa: N802
    return _env("BLING_CLIENT_ID")


def BLING_CLIENT_SECRET() -> str:  # noqa: N802
    return _env("BLING_CLIENT_SECRET")


def authorize_url() -> str:
    return _env("BLING_AUTHORIZE_URL", DEFAULT_AUTHORIZE_URL)


def token_url() -> str:
    return _env("BLING_TOKEN_URL", DEFAULT_TOKEN_URL)


def api_base_url() -> str:
    return _env("BLING_API_BASE_URL", DEFAULT_API_BASE_URL).rstrip("/")


def _app_secret() -> str:
    secret = _env("APP_SECRET")
    if secret:
        return secret
    cid, csec = BLING_CLIENT_ID(), BLING_CLIENT_SECRET()
    if cid or csec:
        return f"totyshop-bling-{cid}-{csec}"
    return "totyshop-bling-dev-secret"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def public_base_url(request: Optional[Request] = None, origin: Optional[str] = None) -> str:
    if origin and origin.strip():
        return origin.strip().rstrip("/")
    env = _env("APP_BASE_URL").rstrip("/")
    if env:
        return env
    if request is not None:
        proto = request.headers.get("x-forwarded-proto") or (request.url.scheme if request.url else None) or "http"
        host = request.headers.get("x-forwarded-host") or request.headers.get("host") or ""
        host = host.split(",")[0].strip()
        if host:
            return f"{proto}://{host}".rstrip("/")
    return ""


def redirect_uri(app_base: str = "") -> str:
    base = (app_base or _env("APP_BASE_URL")).strip().rstrip("/")
    return f"{base}/api/bling/callback"


def make_state(payload: dict) -> str:
    s = URLSafeSerializer(_app_secret(), salt="bling-oauth-state")
    return s.dumps(payload)


def parse_state(token: str) -> dict:
    s = URLSafeSerializer(_app_secret(), salt="bling-oauth-state")
    try:
        return s.loads(token)
    except BadSignature:
        raise HTTPException(status_code=400, detail="State inválido — tente conectar de novo")


async def _load_stored_creds() -> Tuple[str, str]:
    try:
        doc = await db.settings.find_one({"key": BLING_APP_SETTINGS_KEY}, {"_id": 0})
    except Exception as exc:
        logger.warning("não foi possível ler credenciais Bling no banco: %s", exc)
        doc = None
    value = (doc or {}).get("value") or {}
    cid = (value.get("client_id") or "").strip()
    secret = (value.get("client_secret") or "").strip()
    if cid and secret:
        return cid, secret
    stored = secrets_store.read("bling_app") or {}
    return (stored.get("client_id") or cid).strip(), (stored.get("client_secret") or secret).strip()


async def get_bling_app_creds() -> Tuple[str, str]:
    stored_id, stored_secret = await _load_stored_creds()
    return stored_id or BLING_CLIENT_ID(), stored_secret or BLING_CLIENT_SECRET()


async def save_bling_app_creds(client_id: str, client_secret: str) -> dict:
    client_id = (client_id or "").strip()
    client_secret = (client_secret or "").strip()
    if not client_id:
        raise HTTPException(status_code=400, detail="Client ID é obrigatório")
    if "@" in client_id or " " in client_id:
        raise HTTPException(
            status_code=400,
            detail="Isso parece e-mail ou senha. O Client ID do Bling é a chave longa em Central de Extensões → Informações do app.",
        )
    existing_id, existing_secret = await _load_stored_creds()
    if not client_secret:
        client_secret = existing_secret or BLING_CLIENT_SECRET()
    if not client_secret:
        raise HTTPException(status_code=400, detail="Client Secret é obrigatório")
    payload = {
        "client_id": client_id,
        "client_secret": client_secret,
        "updated_at": _now().isoformat(),
    }
    try:
        await db.settings.update_one(
            {"key": BLING_APP_SETTINGS_KEY},
            {"$set": {"key": BLING_APP_SETTINGS_KEY, "value": payload}},
            upsert=True,
        )
    except Exception as exc:
        logger.warning("não foi possível salvar credenciais Bling no banco: %s", exc)
    secrets_store.write("bling_app", payload)
    return {"ok": True, "client_id": client_id}


def _basic_auth_header(client_id: str, client_secret: str) -> str:
    raw = f"{client_id}:{client_secret}".encode()
    return "Basic " + base64.b64encode(raw).decode()


def _token_headers(client_id: str, client_secret: str) -> dict:
    return {
        "Content-Type": "application/x-www-form-urlencoded",
        "Authorization": _basic_auth_header(client_id, client_secret),
        "Accept": "application/json",
        "enable-jwt": "1",
    }


def _api_headers(access_token: str, token_type: str = "Bearer") -> dict:
    return {
        "Authorization": f"{token_type or 'Bearer'} {access_token}",
        "Accept": "application/json",
        "enable-jwt": "1",
    }


def _bling_error_text(resp: httpx.Response) -> str:
    text = (resp.text or "").strip()
    try:
        data = resp.json()
    except Exception:
        return text[:400] or f"HTTP {resp.status_code}"
    if isinstance(data, dict):
        err = data.get("error_description") or data.get("message") or data.get("error")
        if isinstance(err, dict):
            err = err.get("description") or err.get("message") or err.get("type") or json.dumps(err, ensure_ascii=False)
        if err:
            return str(err)[:400]
        return json.dumps(data, ensure_ascii=False)[:400]
    return str(data)[:400]


def friendly_oauth_error(raw: str) -> str:
    text = (raw or "").strip()
    low = text.lower()
    if "invalid_client" in low or "client credentials are invalid" in low:
        return (
            "Client ID ou Client Secret inválidos. No Bling: Central de Extensões → "
            "Área do Integrador → Informações do app. Copie as duas chaves, cole em "
            "Configurações, salve e clique Conectar de novo."
        )
    if "invalid_grant" in low or "authorization code" in low:
        return (
            "Código expirado ou o Link de redirecionamento no Bling é diferente deste painel. "
            "Copie o link desta tela, cole no aplicativo Bling, salve e conecte de novo."
        )
    if "missing_code" in low:
        return (
            "O Bling não devolveu o código. Confira se o Link de redirecionamento "
            "cadastrado no aplicativo é exatamente o desta tela."
        )
    if "state inválido" in low:
        return "Sessão OAuth inválida — clique em Conectar Bling outra vez."
    return text[:240]


async def build_authorize_url(next_path: str = "/configuracoes", app_base: str = "") -> str:
    client_id, _secret = await get_bling_app_creds()
    if not client_id:
        raise HTTPException(
            status_code=400,
            detail="Client ID do Bling não configurado. Salve as credenciais do aplicativo em Configurações.",
        )
    base = (app_base or _env("APP_BASE_URL")).strip().rstrip("/")
    if not base:
        raise HTTPException(status_code=400, detail="Não foi possível detectar o endereço do painel. Defina APP_BASE_URL.")
    callback = redirect_uri(base)
    state = make_state({
        "next": next_path or "/configuracoes",
        "ts": _now().isoformat(),
        "redirect_uri": callback,
    })
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": callback,
        "state": state,
    }
    return f"{authorize_url()}?{urlencode(params)}"


async def _post_token(data: dict, client_id: str, client_secret: str) -> dict:
    headers = _token_headers(client_id, client_secret)
    primary = token_url()
    urls = [primary] + [u for u in TOKEN_URL_FALLBACKS if u != primary]
    last_error = "token exchange failed"
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
        for url in urls:
            try:
                resp = await client.post(url, data=data, headers=headers)
            except httpx.HTTPError as exc:
                last_error = f"{url}: {exc}"
                logger.warning("Bling token POST falhou em %s: %s", url, exc)
                continue
            if resp.status_code == 200:
                payload = resp.json()
                if payload.get("access_token"):
                    return payload
                last_error = _bling_error_text(resp)
                continue
            last_error = _bling_error_text(resp)
            if resp.status_code in (404, 405, 301, 302, 308):
                logger.warning("Bling token URL %s → %s, tentando fallback", url, resp.status_code)
                continue
            logger.warning(
                "Bling token POST rejeitado em %s (%s): %s",
                url, resp.status_code, friendly_oauth_error(last_error),
            )
            raise HTTPException(status_code=400, detail=friendly_oauth_error(last_error))
    raise HTTPException(status_code=400, detail=friendly_oauth_error(last_error))


async def exchange_code(code: str, callback_uri: str = "") -> dict:
    client_id, client_secret = await get_bling_app_creds()
    if not client_id or not client_secret:
        raise HTTPException(status_code=400, detail="Credenciais do aplicativo Bling ausentes")
    payload = {"grant_type": "authorization_code", "code": code}
    if callback_uri:
        payload["redirect_uri"] = callback_uri
    else:
        base = _env("APP_BASE_URL")
        if base:
            payload["redirect_uri"] = redirect_uri(base)
    return await _post_token(payload, client_id, client_secret)


async def refresh_tokens(refresh_token: str) -> dict:
    client_id, client_secret = await get_bling_app_creds()
    if not client_id or not client_secret:
        raise HTTPException(status_code=400, detail="Credenciais do aplicativo Bling ausentes")
    return await _post_token(
        {"grant_type": "refresh_token", "refresh_token": refresh_token},
        client_id, client_secret,
    )


async def save_tokens(token_data: dict, fallback_refresh_token: Optional[str] = None) -> None:
    now = _now()
    expires_in = int(token_data.get("expires_in") or 21600)
    expires_at = now + timedelta(seconds=expires_in)
    doc = {
        "account_id": ACCOUNT_ID,
        "access_token": token_data["access_token"],
        "refresh_token": token_data.get("refresh_token") or fallback_refresh_token,
        "token_type": token_data.get("token_type", "Bearer"),
        "scope": token_data.get("scope"),
        "expires_at": expires_at.isoformat(),
        "updated_at": now.isoformat(),
        "needs_reconnect": False,
        "last_refresh_error": None,
    }
    await db.bling_tokens.update_one(
        {"account_id": ACCOUNT_ID},
        {"$set": doc, "$setOnInsert": {"created_at": now.isoformat()}},
        upsert=True,
    )
    try:
        secrets_store.write("bling_tokens", doc)
    except Exception as exc:
        logger.warning("não foi possível salvar cópia do token Bling: %s", exc)


async def get_token_doc() -> Optional[dict]:
    try:
        doc = await db.bling_tokens.find_one({"account_id": ACCOUNT_ID}, {"_id": 0})
    except Exception:
        doc = None
    if doc and doc.get("access_token"):
        return doc
    stored = secrets_store.read("bling_tokens")
    if stored and stored.get("access_token"):
        try:
            await db.bling_tokens.update_one({"account_id": ACCOUNT_ID}, {"$set": stored}, upsert=True)
        except Exception as exc:
            logger.warning("não restaurou token Bling no banco: %s", exc)
        return stored
    return None


async def disconnect() -> None:
    await db.bling_tokens.delete_one({"account_id": ACCOUNT_ID})
    secrets_store.delete("bling_tokens")


async def _mark_needs_reconnect(reason: str) -> None:
    """NUNCA apaga o token — apenas marca que o usuário precisa reconectar."""
    await db.bling_tokens.update_one(
        {"account_id": ACCOUNT_ID},
        {"$set": {
            "needs_reconnect": True,
            "last_refresh_error": (reason or "")[:300],
            "updated_at": _now().isoformat(),
        }},
    )


def _is_invalid_grant(detail: str) -> bool:
    return "invalid_grant" in (detail or "").lower()


async def get_valid_access_token() -> Tuple[str, str]:
    doc = await get_token_doc()
    if not doc:
        raise HTTPException(status_code=400, detail="Bling não está conectado")
    if doc.get("needs_reconnect"):
        raise HTTPException(status_code=400, detail="Token Bling expirou — reconecte em Configurações")
    expires_at = datetime.fromisoformat(doc["expires_at"])
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at - timedelta(seconds=60) > _now():
        return doc["access_token"], doc.get("token_type", "Bearer")
    async with _refresh_lock:
        doc = await get_token_doc()
        if not doc:
            raise HTTPException(status_code=400, detail="Bling não está conectado")
        expires_at = datetime.fromisoformat(doc["expires_at"])
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at - timedelta(seconds=60) > _now():
            return doc["access_token"], doc.get("token_type", "Bearer")
        last_err = ""
        for attempt in range(3):
            try:
                data = await refresh_tokens(doc["refresh_token"])
                await save_tokens(data, fallback_refresh_token=doc.get("refresh_token"))
                return data["access_token"], data.get("token_type", "Bearer")
            except HTTPException as he:
                last_err = str(he.detail)
                if _is_invalid_grant(last_err):
                    await _mark_needs_reconnect(last_err)
                    raise HTTPException(status_code=400, detail="Refresh token Bling expirou — reconecte em Configurações")
            except Exception as e:
                last_err = str(e)
            await asyncio.sleep(2.0 * (attempt + 1))
        raise HTTPException(status_code=502, detail=f"Bling refresh temporariamente indisponível: {last_err[:200]}")


async def bling_request(method: str, path: str, params=None, json=None, *, retry_mutations: bool = True) -> httpx.Response:
    """Throttled Bling request — caps at ~2 requests/second."""
    async with _bling_rate_limit:
        access_token, token_type = await get_valid_access_token()
        url = f"{api_base_url()}{path}"
        headers = _api_headers(access_token, token_type)
        req_timeout = 90.0 if method.upper() in ("POST", "PUT", "PATCH") else 20.0
        async with httpx.AsyncClient(timeout=httpx.Timeout(req_timeout)) as client:
            resp = await client.request(method, url, params=params, json=json, headers=headers)
        await asyncio.sleep(0.5)
    if not retry_mutations and method.upper() in {"POST", "PUT", "PATCH", "DELETE"} and resp.status_code in {401, 429}:
        return resp
    if resp.status_code == 401:
        async with _refresh_lock:
            doc = await get_token_doc()
            if not doc or doc.get("needs_reconnect"):
                raise HTTPException(status_code=401, detail="Bling 401 — reconecte em Configurações")
            try:
                data = await refresh_tokens(doc["refresh_token"])
                await save_tokens(data, fallback_refresh_token=doc.get("refresh_token"))
            except HTTPException as he:
                if _is_invalid_grant(str(he.detail)):
                    await _mark_needs_reconnect(str(he.detail))
                    raise HTTPException(status_code=401, detail="Refresh token Bling expirou — reconecte em Configurações")
                raise HTTPException(status_code=503, detail="Bling temporariamente indisponível ao renovar token; conexão mantida")
            except Exception:
                raise HTTPException(status_code=503, detail="Falha temporária ao renovar token Bling; conexão mantida")
        async with _bling_rate_limit:
            access_token, token_type = await get_valid_access_token()
            async with httpx.AsyncClient(timeout=httpx.Timeout(20.0)) as client:
                resp = await client.request(method, url, params=params, json=json, headers=_api_headers(access_token, token_type))
            await asyncio.sleep(0.5)
        if resp.status_code == 401:
            raise HTTPException(status_code=502, detail="Bling recusou a chamada mesmo após renovar token; conexão mantida, tente novamente")
    if resp.status_code == 429:
        await asyncio.sleep(2.0)
        async with _bling_rate_limit:
            access_token, token_type = await get_valid_access_token()
            async with httpx.AsyncClient(timeout=httpx.Timeout(20.0)) as client:
                resp = await client.request(method, url, params=params, json=json, headers=_api_headers(access_token, token_type))
            await asyncio.sleep(0.5)
        if resp.status_code == 401:
            raise HTTPException(status_code=502, detail="Bling recusou a chamada após retry; conexão mantida, tente novamente")
    return resp


async def check_client_credentials() -> dict:
    """Probe the token endpoint with a bogus code: invalid_grant => credentials OK."""
    client_id, client_secret = await get_bling_app_creds()
    base = _env("APP_BASE_URL")
    cb = redirect_uri(base) if base else "/api/bling/callback"
    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.post(
            token_url(),
            data={"grant_type": "authorization_code", "code": "probe", "redirect_uri": cb},
            headers=_token_headers(client_id, client_secret),
        )
    err_type = ""
    try:
        data = resp.json()
        err = data.get("error")
        err_type = err.get("type", "") if isinstance(err, dict) else str(err or "")
    except Exception:
        pass
    return {
        "credentials_ok": err_type == "invalid_grant",
        "error_type": err_type or f"http_{resp.status_code}",
        "redirect_uri": cb,
        "client_id_prefix": (client_id or "")[:8],
    }


async def status() -> dict:
    doc = await get_token_doc()
    if not doc:
        return {"connected": False}
    if doc.get("needs_reconnect"):
        return {
            "connected": False,
            "needs_reconnect": True,
            "last_refresh_error": doc.get("last_refresh_error"),
            "updated_at": doc.get("updated_at"),
        }
    return {
        "connected": True,
        "expires_at": doc.get("expires_at"),
        "scope": doc.get("scope"),
        "updated_at": doc.get("updated_at"),
    }


async def ping() -> dict:
    resp = await bling_request("GET", "/produtos", params={"pagina": 1, "limite": 1})
    if resp.status_code >= 400:
        raise HTTPException(resp.status_code, _bling_error_text(resp))
    body = resp.json() if resp.content else {}
    data = body.get("data") if isinstance(body, dict) else None
    return {"ok": True, "status_code": resp.status_code, "items": len(data or [])}


async def oauth_config(app_base: str = "") -> dict:
    client_id, client_secret = await get_bling_app_creds()
    stored_id, stored_secret = await _load_stored_creds()
    source = "database" if stored_id or stored_secret else ("env" if client_id else "none")
    issues = []
    if not client_id:
        issues.append("Client ID não configurado")
    if not client_secret:
        issues.append("Client Secret não configurado")
    if not app_base:
        issues.append("Endereço do painel não detectado (APP_BASE_URL)")
    st = await status()
    callback = redirect_uri(app_base) if app_base else ""
    return {
        "connected": st.get("connected", False),
        "expires_at": st.get("expires_at"),
        "scope": st.get("scope"),
        "updated_at": st.get("updated_at"),
        "configured": bool(client_id and client_secret),
        "client_id": client_id,
        "has_secret": bool(client_secret),
        "source": source,
        "redirect_uri": callback,
        "authorize_url": authorize_url(),
        "token_url": token_url(),
        "api_base_url": api_base_url(),
        "issues": issues,
    }
