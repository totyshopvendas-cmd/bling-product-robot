"""Adapter isolado para a Shopee Open Platform oficial.

Este módulo não é importado pelo robô JohnDrop nem pelo sincronizador atual.
A leitura e a montagem do OAuth podem ser preparadas sem escrever na Shopee.
Qualquer método de escrita exige duas chaves de desbloqueio independentes:
SHOPEE_OFFICIAL_SYNC_ENABLED=true e SHOPEE_WRITE_UNLOCK=I_UNDERSTAND_LIVE_SHOPEE_WRITES.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import time
from dataclasses import dataclass
from typing import Any, Optional
from urllib.parse import urlencode

import httpx


LIVE_API_HOST = "https://partner.shopeemobile.com"
BRAZIL_AUTH_URL = "https://open.shopee.com.br/auth"
TOKEN_PATH = "/api/v2/auth/token/get"
WRITE_UNLOCK_VALUE = "I_UNDERSTAND_LIVE_SHOPEE_WRITES"


class ShopeeSafetyLockError(RuntimeError):
    """Raised when a write is attempted while the integration is locked."""


@dataclass(frozen=True)
class ShopeeOfficialConfig:
    partner_id: int
    partner_key: str
    redirect_uri: str
    api_host: str = LIVE_API_HOST

    @classmethod
    def from_env(cls) -> "ShopeeOfficialConfig":
        raw_id = os.environ.get("SHOPEE_PARTNER_ID", "").strip()
        key = os.environ.get("SHOPEE_PARTNER_KEY", "").strip()
        redirect = os.environ.get("SHOPEE_REDIRECT_URI", "").strip()
        if not raw_id or not raw_id.isdigit() or not key or not redirect:
            raise ValueError("Configure SHOPEE_PARTNER_ID, SHOPEE_PARTNER_KEY e SHOPEE_REDIRECT_URI")
        return cls(partner_id=int(raw_id), partner_key=key, redirect_uri=redirect)


def official_sync_enabled() -> bool:
    return os.environ.get("SHOPEE_OFFICIAL_SYNC_ENABLED", "false").strip().lower() in {"1", "true", "yes"}


def writes_unlocked() -> bool:
    return official_sync_enabled() and os.environ.get("SHOPEE_WRITE_UNLOCK", "") == WRITE_UNLOCK_VALUE


def assert_write_unlocked() -> None:
    if not writes_unlocked():
        raise ShopeeSafetyLockError(
            "Escrita Shopee bloqueada. A integração oficial está em modo somente leitura."
        )


def api_signature(
    partner_id: int,
    partner_key: str,
    api_path: str,
    timestamp: int,
    access_token: Optional[str] = None,
    shop_id: Optional[int] = None,
) -> str:
    """Calcula HMAC-SHA256 conforme a autenticação oficial da Shopee."""
    base = f"{partner_id}{api_path}{timestamp}"
    if access_token is not None and shop_id is not None:
        base += f"{access_token}{shop_id}"
    return hmac.new(partner_key.encode(), base.encode(), hashlib.sha256).hexdigest()


def build_authorization_url(config: ShopeeOfficialConfig, state: str) -> str:
    """Monta o link OAuth brasileiro; não abre o navegador nem autoriza a loja."""
    return build_authorization_url_from_values(config.partner_id, config.redirect_uri, state)


def build_authorization_url_from_values(partner_id: int, redirect_uri: str, state: str) -> str:
    """Monta o link OAuth usando somente dados públicos do App."""
    params = {
        "partner_id": partner_id,
        "auth_type": "seller",
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "state": state,
    }
    return f"{BRAZIL_AUTH_URL}?{urlencode(params)}"


class ShopeeOfficialClient:
    def __init__(self, config: ShopeeOfficialConfig, access_token: str | None = None, shop_id: int | None = None):
        self.config = config
        self.access_token = access_token
        self.shop_id = shop_id

    def _params(self, path: str) -> dict[str, Any]:
        timestamp = int(time.time())
        params: dict[str, Any] = {
            "partner_id": self.config.partner_id,
            "timestamp": timestamp,
            "sign": api_signature(
                self.config.partner_id,
                self.config.partner_key,
                path,
                timestamp,
                self.access_token,
                self.shop_id,
            ),
        }
        if self.access_token is not None and self.shop_id is not None:
            params.update({"access_token": self.access_token, "shop_id": self.shop_id})
        return params

    async def request(self, method: str, path: str, *, json: dict | None = None) -> dict:
        method = method.upper()
        if method not in {"GET", "HEAD"}:
            assert_write_unlocked()
        async with httpx.AsyncClient(base_url=self.config.api_host, timeout=45.0) as client:
            response = await client.request(method, path, params=self._params(path), json=json)
            response.raise_for_status()
            return response.json()

    async def exchange_authorization_code(self, code: str, shop_id: int) -> dict:
        """Troca o código OAuth por tokens; a escrita de catálogo continua bloqueada."""
        timestamp = int(time.time())
        # No token/get da Shopee, o shop_id participa da assinatura mesmo sem
        # access_token. Ele também deve acompanhar os parâmetros da query.
        sign_base = f"{self.config.partner_id}{TOKEN_PATH}{timestamp}{shop_id}"
        params = {
            "partner_id": self.config.partner_id,
            "timestamp": timestamp,
            "shop_id": shop_id,
            "sign": hmac.new(
                self.config.partner_key.encode(), sign_base.encode(), hashlib.sha256
            ).hexdigest(),
        }
        body = {"code": code, "partner_id": self.config.partner_id, "shop_id": shop_id}
        async with httpx.AsyncClient(base_url=self.config.api_host, timeout=45.0) as client:
            response = await client.post(
                TOKEN_PATH,
                params=params,
                json=body,
                headers={"Content-Type": "application/json", "Accept": "application/json"},
            )
            if response.is_error:
                # A Shopee às vezes devolve a causa no corpo mesmo com HTTP 403;
                # manter esse detalhe facilita corrigir a credencial sem expor
                # partner_key, token ou código OAuth.
                detail = response.text[:500].replace("\n", " ")
                raise RuntimeError(f"Shopee token exchange HTTP {response.status_code}: {detail}")
            return response.json()

    async def write(self, path: str, payload: dict) -> dict:
        """Ponto único de escrita, protegido pela trava dupla."""
        return await self.request("POST", path, json=payload)
