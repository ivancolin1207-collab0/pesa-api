# -*- coding: utf-8 -*-
"""
servicios_pesa/services/api_client.py
Cliente HTTP de alto rendimiento para Windows PyQt6 con `requests.Session`
persistente (Keep-Alive, pool 16/16, compresión gzip/deflate y timeouts (6s, 25s)).
"""
from __future__ import annotations

import logging
from typing import Any, Optional

from services.http_client import (
    DEFAULT_HTTP_TIMEOUT,
    _normalize_timeout,
    _resolve_api_url,
    get_http_session,
)

logger = logging.getLogger("services.api_client")


class ApiClient:
    """Cliente singleton compartido sobre `requests.Session` con HTTP Keep-Alive."""

    def __init__(self, base_url: Optional[str] = None) -> None:
        self._base_url_override = str(base_url or "").strip().rstrip("/") or None

    @property
    def session(self):
        return get_http_session()

    def base_url(self, override: Optional[str] = None) -> str:
        raw = str(override or self._base_url_override or "").strip().rstrip("/")
        if raw:
            return raw
        try:
            import config as _cfg
            return str(getattr(_cfg, "API_BASE_URL", "") or "https://pesa-api-za9i.onrender.com").strip().rstrip("/")
        except Exception:
            return "https://pesa-api-za9i.onrender.com"

    def request(
        self,
        method: str,
        path_or_url: str,
        *,
        params: Optional[dict[str, Any]] = None,
        json_body: Any = None,
        headers: Optional[dict[str, str]] = None,
        timeout: Any = DEFAULT_HTTP_TIMEOUT,
        token: Optional[str] = None,
        api_url: Optional[str] = None,
    ):
        sess = self.session
        if sess is None:
            raise RuntimeError("requests no está instalado en el entorno.")
        url = _resolve_api_url(path_or_url, api_url or self.base_url())
        req_headers = dict(headers or {})
        eff_token = token
        if not eff_token:
            try:
                from auth.session_context import session as ctx_session
                eff_token = getattr(ctx_session, "jwt_token", None)
            except Exception:
                eff_token = None
        if eff_token and "Authorization" not in req_headers:
            req_headers["Authorization"] = f"Bearer {eff_token}"

        kwargs: dict[str, Any] = {
            "params": params,
            "headers": req_headers,
            "timeout": _normalize_timeout(timeout),
        }
        if json_body is not None:
            kwargs["json"] = json_body
        return sess.request(method.upper(), url, **kwargs)

    def get(self, path_or_url: str, **kwargs):
        return self.request("GET", path_or_url, **kwargs)

    def post(self, path_or_url: str, **kwargs):
        return self.request("POST", path_or_url, **kwargs)

    def put(self, path_or_url: str, **kwargs):
        return self.request("PUT", path_or_url, **kwargs)

    def patch(self, path_or_url: str, **kwargs):
        return self.request("PATCH", path_or_url, **kwargs)

    def delete(self, path_or_url: str, **kwargs):
        return self.request("DELETE", path_or_url, **kwargs)

    def login(
        self,
        username: str,
        password: str,
        *,
        api_url: Optional[str] = None,
        timeout: tuple[float, float] = (6.0, 20.0),
    ) -> Optional[dict[str, Any]]:
        """Autentica contra `/auth/login` reutilizando el pool Keep-Alive. Retorna payload o None si 401."""
        resp = self.post(
            "/auth/login",
            json_body={"username": username.strip(), "password": password.strip()},
            api_url=api_url,
            timeout=timeout,
            token="",
        )
        if resp.status_code == 200:
            return resp.json()
        if resp.status_code in (401, 403):
            return None
        resp.raise_for_status()
        return None

    def verify_session(
        self,
        token: str,
        *,
        api_url: Optional[str] = None,
        timeout: tuple[float, float] = (6.0, 15.0),
    ) -> tuple[str, Optional[dict[str, Any]]]:
        """
        Valida un JWT contra `/api/auth/me`.
        Retorna:
          - `("ok", payload)` si la sesión sigue vigente (puede traer `access_token` renovado)
          - `("unauthorized", None)` ÚNICAMENTE ante HTTP 401 o 403 explícito del servidor
          - `("network_error", None)` ante fallos de red/timeout/5xx (no expulsa al usuario)
        """
        if not token or not str(token).strip():
            return ("network_error", None)
        try:
            resp = self.get(
                "/api/auth/me",
                token=str(token).strip(),
                api_url=api_url,
                timeout=timeout,
            )
            if resp.status_code == 200:
                return ("ok", resp.json())
            if resp.status_code in (401, 403):
                return ("unauthorized", None)
            return ("network_error", None)
        except Exception as exc:
            logger.debug("verify_session sin conexión o timeout: %s", exc)
            return ("network_error", None)


api_client = ApiClient()
