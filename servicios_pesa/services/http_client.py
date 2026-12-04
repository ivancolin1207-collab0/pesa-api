# -*- coding: utf-8 -*-
"""
servicios_pesa/services/http_client.py
Pool persistente de conexiones HTTP/HTTPS Keep-Alive hacia Render para evitar
handshakes TLS repetitivos en peticiones API, descargas de PDF y sync.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import urllib.error
import urllib.request
from typing import Any, Optional

logger = logging.getLogger("services.http_client")

try:
    import certifi
    _HAS_CERTIFI = True
except ImportError:
    certifi = None  # type: ignore[assignment]
    _HAS_CERTIFI = False

try:
    import requests
    from requests.adapters import HTTPAdapter
    _HAS_REQUESTS = True
except ImportError:
    requests = None  # type: ignore[assignment]
    HTTPAdapter = None  # type: ignore[assignment]
    _HAS_REQUESTS = False

try:
    import urllib3
    _HAS_URLLIB3 = True
except ImportError:
    urllib3 = None  # type: ignore[assignment]
    _HAS_URLLIB3 = False

DEFAULT_HTTP_TIMEOUT: tuple[float, float] = (10.0, 40.0)


def get_ca_bundle_path() -> Optional[str]:
    """Retorna la ruta real de certificados CA (`certifi.where()`) verificando su existencia."""
    for env_key in ("REQUESTS_CA_BUNDLE", "SSL_CERT_FILE"):
        p_env = os.getenv(env_key, "").strip()
        if p_env and os.path.isfile(p_env):
            return p_env
    if _HAS_CERTIFI and certifi is not None:
        try:
            ca_p = certifi.where()
            if ca_p and os.path.isfile(ca_p):
                return ca_p
        except Exception as exc:
            logger.warning("No se pudo resolver certifi.where(): %s", exc)
    return None

_lock = threading.Lock()
_session = None
_pool_manager = None


def _normalize_timeout(timeout: Any) -> tuple[float, float] | float:
    if isinstance(timeout, tuple) and len(timeout) == 2:
        return (float(timeout[0]), float(timeout[1]))
    try:
        t = float(timeout)
        return (min(4.0, max(1.0, t)), t)
    except Exception:
        return DEFAULT_HTTP_TIMEOUT


def get_http_session():
    """Retorna una instancia singleton de `requests.Session` con Keep-Alive, pool 16/16 y TLS certifi."""
    global _session
    if not _HAS_REQUESTS:
        return None
    if _session is None:
        with _lock:
            if _session is None:
                s = requests.Session()
                ca_path = get_ca_bundle_path()
                if ca_path:
                    s.verify = ca_path
                adapter = HTTPAdapter(pool_connections=16, pool_maxsize=16, max_retries=0)
                s.mount("https://", adapter)
                s.mount("http://", adapter)
                s.headers.update({
                    "User-Agent": "PesaDesktop/2.0",
                    "Accept-Encoding": "gzip, deflate",
                    "Connection": "keep-alive",
                })
                _session = s
    return _session


def _get_urllib3_pool():
    global _pool_manager
    if not _HAS_URLLIB3:
        return None
    if _pool_manager is None:
        with _lock:
            if _pool_manager is None:
                ca_path = get_ca_bundle_path()
                kw: dict[str, Any] = {"num_pools": 16, "maxsize": 16}
                if ca_path:
                    kw["ca_certs"] = ca_path
                _pool_manager = urllib3.PoolManager(**kw)
    return _pool_manager


def _resolve_api_url(path_or_url: str, base_url: Optional[str] = None) -> str:
    raw = str(path_or_url or "").strip()
    if raw.startswith(("http://", "https://")):
        return raw
    base = str(base_url or "").strip().rstrip("/")
    if not base:
        try:
            import config as _cfg
            base = str(getattr(_cfg, "API_BASE_URL", "") or "").strip().rstrip("/")
        except Exception:
            base = ""
    if not base:
        base = "https://pesa-api-za9i.onrender.com"
    if not raw.startswith("/"):
        raw = "/" + raw
    return f"{base}{raw}"


class _CompatHttpClient:
    """Wrapper ligero sobre `get_http_session()` para llamadas directas a rutas relativas."""

    def request(self, method: str, path_or_url: str, **kwargs):
        session = get_http_session()
        if session is None:
            raise RuntimeError("requests no está disponible.")
        url = _resolve_api_url(path_or_url, kwargs.pop("base_url", None))
        kwargs["timeout"] = _normalize_timeout(kwargs.get("timeout", DEFAULT_HTTP_TIMEOUT))
        return session.request(method.upper(), url, **kwargs)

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


http_client = _CompatHttpClient()


def http_request(
    method: str,
    url: str,
    *,
    headers: Optional[dict[str, str]] = None,
    data: Optional[bytes] = None,
    json_body: Any = None,
    timeout: Any = DEFAULT_HTTP_TIMEOUT,
) -> tuple[int, dict[str, str], bytes]:
    """
    Ejecuta una petición HTTP reutilizando conexiones TCP/TLS Keep-Alive.
    Retorna `(status_code, lower_headers_dict, body_bytes)`.
    Lanza `urllib.error.HTTPError` cuando status >= 400.
    """
    req_headers = {
        "User-Agent": "PesaDesktop/2.0",
        "Accept-Encoding": "gzip, deflate",
    }
    if headers:
        req_headers.update(headers)

    eff_timeout = _normalize_timeout(timeout)
    session = get_http_session()
    if session is not None:
        kwargs: dict[str, Any] = {"headers": req_headers, "timeout": eff_timeout}
        if json_body is not None:
            kwargs["json"] = json_body
        elif data is not None:
            kwargs["data"] = data
        resp = session.request(method.upper(), url, **kwargs)
        body = resp.content or b""
        hdrs = {str(k).lower(): str(v) for k, v in resp.headers.items()}
        if resp.status_code >= 400:
            raise urllib.error.HTTPError(url, resp.status_code, resp.reason or "", resp.headers, None)
        return resp.status_code, hdrs, body

    pool = _get_urllib3_pool()
    if pool is not None:
        body_bytes = data
        if json_body is not None:
            body_bytes = json.dumps(json_body).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json")
        read_tmo = eff_timeout[1] if isinstance(eff_timeout, tuple) else float(eff_timeout)
        resp = pool.request(
            method.upper(),
            url,
            body=body_bytes,
            headers=req_headers,
            timeout=read_tmo,
        )
        hdrs = {str(k).lower(): str(v) for k, v in resp.headers.items()}
        if resp.status >= 400:
            raise urllib.error.HTTPError(url, resp.status, "", resp.headers, None)
        return int(resp.status), hdrs, resp.data or b""

    body_bytes = data
    if json_body is not None:
        body_bytes = json.dumps(json_body).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")
    read_tmo = eff_timeout[1] if isinstance(eff_timeout, tuple) else float(eff_timeout)
    req = urllib.request.Request(url, data=body_bytes, headers=req_headers, method=method.upper())
    with urllib.request.urlopen(req, timeout=read_tmo) as resp:
        hdrs = {str(k).lower(): str(v) for k, v in resp.headers.items()}
        return int(resp.status), hdrs, resp.read()
