"""Recursos de "app próprio" (sem Emergent):

* Login opcional por senha  — defina APP_PASSWORD no .env para proteger o painel
  quando ele estiver num servidor/VPS. Sem APP_PASSWORD (uso no seu PC) nada muda.
* Chaves de IA pela tela    — /api/settings/ai (status, salvar, testar).
* Backup / restauração      — /api/admin/backup (baixa .json com todo o banco) e
  /api/admin/restore (envia o .json de volta). Serve para levar os dados do PC
  para um servidor, ou guardar uma cópia de segurança.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import os
import time
from datetime import datetime
from typing import Dict, Optional

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel
from starlette.middleware.base import BaseHTTPMiddleware

import ai_client
import secrets_store
from db import db

router = APIRouter(tags=["admin"])

COOKIE = "totyshop_session"
SESSION_DAYS = 30

# Caminhos que precisam ficar abertos mesmo com senha: retornos OAuth e
# arquivos que Bling / Instagram / Pinterest buscam direto no servidor.
PUBLIC_PREFIXES = (
    "/api/auth/",
    "/api/bling/callback",
    "/api/social/youtube/oauth/callback",
    "/api/social/ad/asset/",
    "/api/img/",
)


# ----------------------------------------------------------------- login ---
def _password() -> str:
    return (os.environ.get("APP_PASSWORD") or "").strip()


def _secret() -> bytes:
    return (os.environ.get("APP_SECRET") or "totyshop-local").encode()


def _sign(expires: int) -> str:
    msg = f"{expires}:{hashlib.sha256(_password().encode()).hexdigest()}".encode()
    return f"{expires}.{hmac.new(_secret(), msg, hashlib.sha256).hexdigest()}"


def _valid(token: Optional[str]) -> bool:
    if not token or "." not in token:
        return False
    exp_s, _sig = token.split(".", 1)
    try:
        exp = int(exp_s)
    except ValueError:
        return False
    if exp < time.time():
        return False
    return hmac.compare_digest(token, _sign(exp))


def auth_required() -> bool:
    return bool(_password())


class AuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        if (
            auth_required()
            and path.startswith("/api/")
            and request.method != "OPTIONS"
            and not path.startswith(PUBLIC_PREFIXES)
            and not _valid(request.cookies.get(COOKIE))
        ):
            return JSONResponse({"detail": "login necessário"}, status_code=401)
        return await call_next(request)


class LoginRequest(BaseModel):
    password: str


@router.get("/auth/status")
async def auth_status(request: Request) -> dict:
    return {"required": auth_required(), "authenticated": (not auth_required()) or _valid(request.cookies.get(COOKIE))}


@router.post("/auth/login")
async def auth_login(req: LoginRequest, request: Request) -> Response:
    if not auth_required():
        return JSONResponse({"ok": True, "required": False})
    if not hmac.compare_digest(req.password.strip(), _password()):
        await asyncio.sleep(1)  # freia tentativa e erro
        raise HTTPException(401, "Senha incorreta")
    exp = int(time.time()) + SESSION_DAYS * 86400
    resp = JSONResponse({"ok": True})
    secure = request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "").startswith("https")
    resp.set_cookie(COOKIE, _sign(exp), max_age=SESSION_DAYS * 86400, httponly=True, samesite="lax", secure=secure)
    return resp


@router.post("/auth/logout")
async def auth_logout() -> Response:
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(COOKIE)
    return resp


# ------------------------------------------------------------------- IA ----
AI_KEYS_SETTINGS_KEY = "ai_keys"


def _clean_ai_keys(raw: object) -> Dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    out: Dict[str, str] = {}
    for prov, val in raw.items():
        if prov in ai_client.PROVIDERS and isinstance(val, str) and val.strip():
            out[prov] = val.strip()
    return out


async def hydrate_ai_keys_from_db() -> Dict[str, str]:
    """Sincroniza chaves de IA entre MongoDB (`db.settings`) e `secrets_store` local.

    Na Railway o disco do container é efêmero e é limpo a cada deploy. Salvar
    em `db.settings` garante persistência entre deploys; manter o espelho em
    `secrets_store` preserva a leitura síncrona usada por `ai_client.get_key()`.
    """
    local = _clean_ai_keys(secrets_store.read("ai_keys"))
    remote: Dict[str, str] = {}
    try:
        doc = await db.settings.find_one({"key": AI_KEYS_SETTINGS_KEY})
        remote = _clean_ai_keys((doc or {}).get("value"))
    except Exception:
        remote = {}

    merged = {**remote, **local}
    if merged != local:
        secrets_store.write("ai_keys", merged)
    if merged and merged != remote:
        try:
            await db.settings.update_one(
                {"key": AI_KEYS_SETTINGS_KEY},
                {"$set": {
                    "key": AI_KEYS_SETTINGS_KEY,
                    "value": merged,
                    "updated_at": datetime.utcnow().isoformat(),
                }},
                upsert=True,
            )
        except Exception:
            pass
    return merged


async def requeue_waiting_ai(only_missing_key: bool = False) -> int:
    """Retorna itens em `waiting_ai` para `pending` quando há chave de IA configurada."""
    if not ai_client.has_text_ai():
        return 0
    query: Dict[str, object] = {"status": "waiting_ai"}
    if only_missing_key:
        query["last_error"] = {"$regex": "Nenhuma chave de IA", "$options": "i"}
    try:
        res = await db.enrich_pending.update_many(
            query,
            {
                "$set": {"status": "pending", "attempts": 0, "last_error": None},
                "$unset": {"completion_issues": ""},
            },
        )
        return int(getattr(res, "modified_count", 0) or 0)
    except Exception:
        return 0


class AIKeysRequest(BaseModel):
    anthropic: Optional[str] = None
    openai: Optional[str] = None
    gemini: Optional[str] = None
    openrouter: Optional[str] = None


@router.get("/settings/ai")
async def ai_settings() -> dict:
    if not secrets_store.read("ai_keys"):
        await hydrate_ai_keys_from_db()
    return ai_client.status()


@router.post("/settings/ai")
async def ai_settings_save(req: AIKeysRequest) -> dict:
    """Salva/atualiza chaves no MongoDB e no disco local.

    Campo vazio ("") apaga; campo ausente (null) mantém.
    """
    current: Dict[str, str] = dict(await hydrate_ai_keys_from_db())
    for prov, val in req.model_dump().items():
        if prov not in ai_client.PROVIDERS:
            continue
        if val is None:
            continue
        val = val.strip()
        if val:
            _validate_ai_key(prov, val)
            current[prov] = val
        else:
            current.pop(prov, None)
    secrets_store.write("ai_keys", current)
    try:
        await db.settings.update_one(
            {"key": AI_KEYS_SETTINGS_KEY},
            {"$set": {
                "key": AI_KEYS_SETTINGS_KEY,
                "value": current,
                "updated_at": datetime.utcnow().isoformat(),
            }},
            upsert=True,
        )
    except Exception:
        pass

    requeued = await requeue_waiting_ai(only_missing_key=False)
    if requeued > 0:
        try:
            import enrich_worker
            asyncio.create_task(enrich_worker._tick())
        except Exception:
            pass
    out = ai_client.status()
    out["requeued_waiting_ai"] = requeued
    return out


class AITestRequest(BaseModel):
    provider: str


@router.post("/settings/ai/test")
async def ai_settings_test(req: AITestRequest) -> dict:
    if req.provider not in ai_client.PROVIDERS:
        raise HTTPException(400, "provedor inválido")
    return await ai_client.test_provider(req.provider)


@router.get("/settings/ai/test")
async def ai_settings_test_get(provider: str) -> dict:
    if provider not in ai_client.PROVIDERS:
        raise HTTPException(400, "provedor inválido")
    return await ai_client.test_provider(provider)


# --------------------------------------------------------------- backup ----
# Logs e caches regeneráveis ficam de fora por padrão (deixam o arquivo enorme).
SKIP_BY_DEFAULT = {"robot_logs", "social_ad_assets"}


@router.get("/admin/backup")
async def admin_backup(full: bool = False) -> Response:
    from bson import json_util

    names = sorted(await db.list_collection_names())
    dump = {"_meta": {"app": "totyshop", "created_at": datetime.now().isoformat(), "full": full}}
    for name in names:
        if not full and name in SKIP_BY_DEFAULT:
            continue
        dump[name] = [doc async for doc in db[name].find({})]
    body = json_util.dumps(dump, ensure_ascii=False)
    fname = f"totyshop_backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    return Response(body, media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="{fname}"'})


@router.post("/admin/restore")
async def admin_restore(file: UploadFile = File(...)) -> dict:
    """Restaura um backup: cada coleção presente no arquivo é SUBSTITUÍDA."""
    from bson import json_util

    raw = await file.read()
    try:
        data = json_util.loads(raw.decode("utf-8"))
    except Exception:
        raise HTTPException(400, "Arquivo inválido — envie o .json gerado pelo Backup")
    if not isinstance(data, dict) or (data.get("_meta") or {}).get("app") != "totyshop":
        raise HTTPException(400, "Este arquivo não é um backup do TotyShop")
    restored = {}
    for name, docs in data.items():
        if name.startswith("_") or not isinstance(docs, list):
            continue
        await db[name].delete_many({})
        if docs:
            await db[name].insert_many(docs)
        restored[name] = len(docs)
    return {"ok": True, "restored": restored}


def setup(app, api_router) -> None:
    api_router.include_router(router)
    app.add_middleware(AuthMiddleware)
AI_KEY_PREFIXES = {
    "anthropic": "sk-ant-",
    "openai": "sk-",
    "gemini": "AIza",
    "openrouter": "sk-or-",
}


def _validate_ai_key(provider: str, value: str) -> None:
    prefix = AI_KEY_PREFIXES.get(provider)
    if prefix and not value.startswith(prefix):
        raise HTTPException(
            400,
            f"Chave de {provider} inválida (deve começar com '{prefix}'). "
            "Verifique se o navegador não preencheu uma senha automaticamente.",
        )
