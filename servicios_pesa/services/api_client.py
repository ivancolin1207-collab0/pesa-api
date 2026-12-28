# -*- coding: utf-8 -*-
"""
servicios_pesa/services/api_client.py
Cliente HTTP de alto rendimiento para Windows PyQt6 con `requests.Session`
persistente (Keep-Alive, pool 16/16, compresión gzip/deflate y timeouts (6s, 25s)).
"""
from __future__ import annotations

import logging
import os
import sys
import time
from typing import Any, Optional

from services.http_client import (
    DEFAULT_HTTP_TIMEOUT,
    _normalize_timeout,
    _resolve_api_url,
    get_ca_bundle_path,
    get_http_session,
)

logger = logging.getLogger("services.api_client")


class ApiClient:
    """Cliente singleton compartido sobre `requests.Session` con HTTP Keep-Alive y TLS certifi."""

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

    @staticmethod
    def should_use_api() -> bool:
        """
        Retorna True cuando el cliente debe operar 100% vía API HTTP Render:
          - Siempre en ejecutables congelados (`sys.frozen`), salvo `PESA_FORCE_DIRECT_DB=1`.
          - Cuando no existen credenciales PostgreSQL directas (`DATABASE_URL` / `PESA_DB_PASSWORD`).
          - O si tiene JWT activo y no se forzó BD directa explícitamente.
        """
        if os.getenv("PESA_FORCE_DIRECT_DB", "").strip() == "1":
            return False
        if os.getenv("PESA_FORCE_API_MODE", "").strip() == "1":
            return True
        if getattr(sys, "frozen", False):
            return True
        try:
            import config as _cfg
            if not bool(getattr(_cfg, "HAS_DIRECT_DB_CONFIG", False)):
                return True
        except Exception:
            return True
        return False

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
        retries: int = 1,
        **extra_kwargs: Any,
    ):
        sess = self.session
        if sess is None:
            raise RuntimeError("requests no está instalado en el entorno.")
        url = _resolve_api_url(path_or_url, api_url or self.base_url())
        req_headers = dict(headers or {})
        eff_token = token
        if eff_token is None:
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
        if "data" in extra_kwargs and extra_kwargs["data"] is not None:
            kwargs["data"] = extra_kwargs["data"]
        if "files" in extra_kwargs and extra_kwargs["files"] is not None:
            kwargs["files"] = extra_kwargs["files"]
        ca_path = get_ca_bundle_path()
        if ca_path:
            kwargs["verify"] = ca_path

        try:
            import requests as _req
            retry_excs: tuple[type[BaseException], ...] = (
                _req.exceptions.ConnectionError,
                _req.exceptions.ReadTimeout,
            )
        except Exception:
            retry_excs = (ConnectionError, TimeoutError)

        attempts = max(1, 1 + int(retries))
        last_exc: Optional[BaseException] = None
        last_resp = None
        allow_refresh = bool(extra_kwargs.pop("_allow_refresh", True))
        _retry_statuses = {502, 503, 504}
        for idx in range(attempts):
            try:
                resp = sess.request(method.upper(), url, **kwargs)
                last_resp = resp
                if getattr(resp, "status_code", 0) in _retry_statuses and idx + 1 < attempts:
                    logger.warning(
                        "Reintentando %s %s tras HTTP %s (cold start Render)",
                        method.upper(), url, resp.status_code,
                    )
                    time.sleep(1.5)
                    continue
                if (
                    getattr(resp, "status_code", 0) == 401
                    and allow_refresh
                    and token is None
                    and "/api/auth/" not in str(path_or_url)
                    and self._try_refresh_access_token(api_url=api_url)
                ):
                    try:
                        from auth.session_context import session as ctx_session
                        new_tok = getattr(ctx_session, "jwt_token", None)
                    except Exception:
                        new_tok = None
                    if new_tok:
                        req_headers["Authorization"] = f"Bearer {new_tok}"
                        kwargs["headers"] = req_headers
                        return sess.request(method.upper(), url, **kwargs)
                return resp
            except retry_excs as exc:
                last_exc = exc
                if idx + 1 < attempts:
                    logger.warning("Reintentando %s %s tras error transitorio/cold start: %s", method.upper(), url, exc)
                    time.sleep(1.5)
                    continue
                raise
        if last_resp is not None:
            return last_resp
        raise last_exc  # pragma: no cover

    def _try_refresh_access_token(self, *, api_url: Optional[str] = None) -> bool:
        """Renueva el access_token silenciosamente con refresh_token tras HTTP 401."""
        try:
            from auth.session_context import session as ctx_session
            ref_tok = str(getattr(ctx_session, "refresh_token", "") or "").strip()
            if not ref_tok:
                return False
            url = _resolve_api_url("/api/auth/refresh", api_url or self.base_url())
            ca_path = get_ca_bundle_path()
            kw: dict[str, Any] = {
                "json": {"refresh_token": ref_tok},
                "timeout": _normalize_timeout((8.0, 20.0)),
            }
            if ca_path:
                kw["verify"] = ca_path
            resp = self.session.post(url, **kw)
            if getattr(resp, "status_code", 0) != 200:
                return False
            data = resp.json() or {}
            new_access = str(data.get("access_token") or "").strip()
            new_refresh = str(data.get("refresh_token") or "").strip() or ref_tok
            if not new_access:
                return False
            ctx_session.update_tokens(new_access, new_refresh)
            try:
                from auth.session_store import save_session
                save_session(
                    token=new_access,
                    refresh_token=new_refresh,
                    api_url=api_url or self.base_url(),
                    usuario={
                        "id": ctx_session.user_id,
                        "username": ctx_session.username,
                        "nombre": ctx_session.nombre_completo,
                        "nombre_completo": ctx_session.nombre_completo,
                        "rol": ctx_session.role,
                        "roles": ctx_session.roles,
                        "id_tecnico": ctx_session.id_tecnico,
                    },
                )
            except Exception:
                pass
            logger.info("Access token renovado silenciosamente vía /api/auth/refresh.")
            return True
        except Exception as exc:
            logger.debug("No se pudo renovar token vía /api/auth/refresh: %s", exc)
            return False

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

    def check_render_health(self, timeout: tuple[float, float] = (8.0, 20.0)) -> tuple[bool, str, str]:
        """Verifica conexión real contra Render /health retornando `(ok, badge_label, error_detail)`."""
        base = self.base_url()
        try:
            resp = self.get("/health", timeout=timeout, token="", retries=1)
            if getattr(resp, "status_code", 0) == 200:
                return (True, "API Render", "")
            return (False, "Sin conexión a Render", f"HTTP {resp.status_code} desde {base}/health")
        except Exception as exc:
            msg = str(exc).strip() or exc.__class__.__name__
            logger.warning("Healthcheck Render falló (%s): %s", base, msg)
            return (False, "Sin conexión a Render", f"{exc.__class__.__name__}: {msg}")

    def login(
        self,
        username: str,
        password: str,
        *,
        api_url: Optional[str] = None,
        timeout: tuple[float, float] = (10.0, 40.0),
    ) -> Optional[dict[str, Any]]:
        """Autentica contra `/api/auth/login` con Keep-Alive. Retorna dict en 200, None en 401/403 o lanza en red/TLS/5xx."""
        try:
            resp = self.post(
                "/api/auth/login",
                json_body={"username": username.strip(), "password": password.strip()},
                api_url=api_url,
                timeout=timeout,
                token="",
                retries=1,
            )
        except Exception as exc:
            logger.error("Error de red/TLS al autenticar en %s: %s", api_url or self.base_url(), exc)
            raise RuntimeError(
                f"No se pudo conectar con el servidor Render ({api_url or self.base_url()}): {exc}"
            ) from exc

        if resp.status_code == 200:
            return resp.json()
        if resp.status_code in (401, 403):
            return None
        detail = ""
        try:
            detail = str(resp.json().get("detail") or "")
        except Exception:
            detail = (resp.text or "")[:200]
        raise RuntimeError(f"Error del servidor Render (HTTP {resp.status_code}): {detail or 'Respuesta inesperada'}")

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

    # ── Alertas ADMIN: OS Concluidas sin Enviar ────────────────────────────────

    def get_admin_alertas_os_sin_enviar(
        self,
        *,
        dias_ventana: int = 30,
        minutos_gracia: int = 30,
        tecnico: str = "",
        timeout: tuple[float, float] = (8.0, 25.0),
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "dias_ventana": int(dias_ventana),
            "minutos_gracia": int(minutos_gracia),
        }
        if str(tecnico or "").strip():
            params["tecnico"] = str(tecnico).strip()
        resp = self.get(
            "/api/admin/alertas/os-sin-enviar",
            params=params,
            timeout=timeout,
            retries=1,
        )
        if resp.status_code == 200:
            return resp.json()
        detail = ""
        try:
            detail = str(resp.json().get("detail") or "")
        except Exception:
            detail = (resp.text or "")[:240]
        raise RuntimeError(f"HTTP {resp.status_code}: {detail or 'Error consultando alertas de envío'}")

    def enviar_admin_alertas_os(
        self,
        *,
        folios: list[str],
        para: str,
        cc_adicional: str = "",
        asunto: str = "",
        mensaje: str = "",
        timeout: tuple[float, float] = (12.0, 60.0),
    ) -> dict[str, Any]:
        resp = self.post(
            "/api/admin/alertas/os-sin-enviar/enviar",
            json_body={
                "folios": list(folios),
                "para": str(para or "").strip(),
                "cc_adicional": str(cc_adicional or "").strip(),
                "asunto": str(asunto or "").strip(),
                "mensaje": str(mensaje or "").strip(),
            },
            timeout=timeout,
            retries=0,
        )
        if resp.status_code == 200:
            return resp.json()
        detail = ""
        try:
            detail = str(resp.json().get("detail") or "")
        except Exception:
            detail = (resp.text or "")[:240]
        raise RuntimeError(f"HTTP {resp.status_code}: {detail or 'Error enviando correo pendiente'}")

    def marcar_externo_admin_alertas_os(
        self,
        *,
        folios: list[str],
        nota: str = "",
        timeout: tuple[float, float] = (8.0, 25.0),
    ) -> dict[str, Any]:
        resp = self.post(
            "/api/admin/alertas/os-sin-enviar/marcar-externo",
            json_body={
                "folios": list(folios),
                "nota": str(nota or "").strip(),
            },
            timeout=timeout,
            retries=1,
        )
        if resp.status_code == 200:
            return resp.json()
        detail = ""
        try:
            detail = str(resp.json().get("detail") or "")
        except Exception:
            detail = (resp.text or "")[:240]
        raise RuntimeError(f"HTTP {resp.status_code}: {detail or 'Error marcando envío externo'}")

    # ── KPI Global Multi-Puesto y Multi-Rama (Matriz Excel) ──────────────────

    def get_kpi_matriz(self, timeout: tuple[float, float] = (8.0, 25.0)):
        return self.get("/api/kpi-global/matriz", timeout=timeout, retries=1)

    def get_kpi_tablero(
        self,
        *,
        periodo: str = "",
        puesto_id: Optional[int] = None,
        area: str = "",
        q: str = "",
        timeout: tuple[float, float] = (8.0, 25.0),
    ):
        params: dict[str, Any] = {}
        if str(periodo or "").strip():
            params["periodo"] = str(periodo).strip()
        if puesto_id is not None:
            params["puesto_id"] = int(puesto_id)
        if str(area or "").strip():
            params["area"] = str(area).strip()
        if str(q or "").strip():
            params["q"] = str(q).strip()
        return self.get("/api/kpi-global/tablero", params=params, timeout=timeout, retries=1)

    def get_kpi_estado_colaborador(
        self,
        personal_id: int,
        *,
        periodo: str = "",
        timeout: tuple[float, float] = (8.0, 25.0),
    ):
        params = {"periodo": str(periodo).strip()} if str(periodo or "").strip() else {}
        return self.get(
            f"/api/kpi-global/evaluaciones/estado-colaborador/{int(personal_id)}",
            params=params,
            timeout=timeout,
            retries=1,
        )

    def get_kpi_evaluaciones_matriz(
        self,
        *,
        periodo: str = "",
        personal_id: Optional[int] = None,
        puesto_id: Optional[int] = None,
        q: str = "",
        page: int = 1,
        limit: int = 35,
        timeout: tuple[float, float] = (8.0, 25.0),
    ):
        params: dict[str, Any] = {"page": int(page), "limit": int(limit)}
        if str(periodo or "").strip():
            params["periodo"] = str(periodo).strip()
        if personal_id is not None:
            params["personal_id"] = int(personal_id)
        if puesto_id is not None:
            params["puesto_id"] = int(puesto_id)
        if str(q or "").strip():
            params["q"] = str(q).strip()
        return self.get("/api/kpi-global/evaluaciones-matriz", params=params, timeout=timeout, retries=1)

    def guardar_kpi_evaluacion_matriz(
        self,
        payload: dict[str, Any],
        *,
        eval_id: Optional[int] = None,
        timeout: tuple[float, float] = (10.0, 30.0),
    ):
        if eval_id is not None:
            return self.put(f"/api/kpi-global/evaluaciones-matriz/{int(eval_id)}", json_body=payload, timeout=timeout, retries=0)
        return self.post("/api/kpi-global/evaluaciones-matriz", json_body=payload, timeout=timeout, retries=0)

    def eliminar_kpi_evaluacion_matriz(self, eval_id: int, timeout: tuple[float, float] = (8.0, 25.0)):
        return self.delete(f"/api/kpi-global/evaluaciones-matriz/{int(eval_id)}", timeout=timeout, retries=0)

    def guardar_personal_kpi_matriz(
        self,
        payload: dict[str, Any],
        *,
        personal_id: Optional[int] = None,
        timeout: tuple[float, float] = (8.0, 25.0),
    ):
        if personal_id is not None:
            return self.put(f"/api/admin/kpi-global/personal/{int(personal_id)}", json_body=payload, timeout=timeout, retries=0)
        return self.post("/api/admin/kpi-global/personal", json_body=payload, timeout=timeout, retries=0)

    def actualizar_puestos_personal_kpi_matriz(
        self,
        personal_id: int,
        payload: dict[str, Any],
        *,
        periodo: str = "",
        timeout: tuple[float, float] = (8.0, 25.0),
    ):
        params = {"periodo": str(periodo).strip()} if str(periodo or "").strip() else None
        return self.put(
            f"/api/kpi-global/personal/{int(personal_id)}/puestos",
            params=params,
            json_body=payload,
            timeout=timeout,
            retries=0,
        )

    def eliminar_personal_kpi_matriz(self, personal_id: int, timeout: tuple[float, float] = (8.0, 25.0)):
        return self.delete(f"/api/admin/kpi-global/personal/{int(personal_id)}", timeout=timeout, retries=0)

    def sincronizar_tecnicos_kpi_matriz(self, timeout: tuple[float, float] = (10.0, 30.0)):
        return self.post("/api/admin/kpi-global/personal/sincronizar-tecnicos", json_body={}, timeout=timeout, retries=0)

    def guardar_puesto_kpi_matriz(
        self,
        payload: dict[str, Any],
        *,
        puesto_id: Optional[int] = None,
        timeout: tuple[float, float] = (8.0, 25.0),
    ):
        if puesto_id is not None:
            return self.put(f"/api/admin/kpi-global/matriz/puestos/{int(puesto_id)}", json_body=payload, timeout=timeout, retries=0)
        return self.post("/api/admin/kpi-global/matriz/puestos", json_body=payload, timeout=timeout, retries=0)

    def eliminar_puesto_kpi_matriz(self, puesto_id: int, timeout: tuple[float, float] = (8.0, 25.0)):
        return self.delete(f"/api/admin/kpi-global/matriz/puestos/{int(puesto_id)}", timeout=timeout, retries=0)

    def guardar_rama_kpi_matriz(
        self,
        payload: dict[str, Any],
        *,
        rama_id: Optional[int] = None,
        timeout: tuple[float, float] = (8.0, 25.0),
    ):
        if rama_id is not None:
            return self.put(f"/api/admin/kpi-global/matriz/ramas/{int(rama_id)}", json_body=payload, timeout=timeout, retries=0)
        return self.post("/api/admin/kpi-global/matriz/ramas", json_body=payload, timeout=timeout, retries=0)

    def eliminar_rama_kpi_matriz(self, rama_id: int, timeout: tuple[float, float] = (8.0, 25.0)):
        return self.delete(f"/api/admin/kpi-global/matriz/ramas/{int(rama_id)}", timeout=timeout, retries=0)

    def guardar_criterio_kpi_matriz(
        self,
        payload: dict[str, Any],
        *,
        criterio_id: Optional[int] = None,
        timeout: tuple[float, float] = (8.0, 25.0),
    ):
        if criterio_id is not None:
            return self.put(f"/api/admin/kpi-global/matriz/criterios/{int(criterio_id)}", json_body=payload, timeout=timeout, retries=0)
        return self.post("/api/admin/kpi-global/matriz/criterios", json_body=payload, timeout=timeout, retries=0)

    def eliminar_criterio_kpi_matriz(self, criterio_id: int, timeout: tuple[float, float] = (8.0, 25.0)):
        return self.delete(f"/api/admin/kpi-global/matriz/criterios/{int(criterio_id)}", timeout=timeout, retries=0)

    def importar_excel_kpi_matriz(
        self,
        filename: str,
        file_bytes: bytes,
        timeout: tuple[float, float] = (15.0, 60.0),
    ):
        return self.post(
            "/api/admin/kpi-global/matriz/importar-excel",
            files={
                "archivo": (
                    filename,
                    file_bytes,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
            timeout=timeout,
            retries=0,
        )

    def descargar_excel_kpi_matriz(
        self,
        *,
        periodo: str = "",
        puesto_id: Optional[int] = None,
        timeout: tuple[float, float] = (12.0, 45.0),
    ):
        params: dict[str, Any] = {}
        if str(periodo or "").strip():
            params["periodo"] = str(periodo).strip()
        if puesto_id is not None:
            params["puesto_id"] = int(puesto_id)
        return self.get("/api/kpi-global/exportar-excel", params=params, timeout=timeout, retries=1)

    def descargar_pdf_kpi_matriz(
        self,
        *,
        periodo: str = "",
        personal_id: Optional[int] = None,
        puesto_id: Optional[int] = None,
        timeout: tuple[float, float] = (12.0, 45.0),
    ):
        params: dict[str, Any] = {}
        if str(periodo or "").strip():
            params["periodo"] = str(periodo).strip()
        if personal_id is not None:
            params["personal_id"] = int(personal_id)
        if puesto_id is not None:
            params["puesto_id"] = int(puesto_id)
        return self.get("/api/kpi-global/exportar-pdf", params=params, timeout=timeout, retries=1)

    def get_kpi_mi_alcance(self, timeout: tuple[float, float] = (8.0, 20.0)):
        return self.get("/api/kpi-global/mi-alcance", timeout=timeout, retries=1)

    def get_kpi_delegaciones(self, timeout: tuple[float, float] = (8.0, 25.0)):
        return self.get("/api/kpi-global/delegaciones", timeout=timeout, retries=1)

    def guardar_kpi_delegaciones(
        self,
        evaluador_usuario_id: int,
        payload: dict[str, Any],
        timeout: tuple[float, float] = (8.0, 25.0),
    ):
        return self.put(
            f"/api/kpi-global/delegaciones/{int(evaluador_usuario_id)}",
            json_body=payload,
            timeout=timeout,
            retries=0,
        )

    def get_kpi_metricas(
        self,
        personal_id: int,
        puesto_id: int,
        timeout: tuple[float, float] = (8.0, 25.0),
    ):
        return self.get(
            f"/api/kpi-global/personal/{int(personal_id)}/puestos/{int(puesto_id)}/metricas",
            timeout=timeout,
            retries=1,
        )

    def crear_kpi_metrica(
        self,
        personal_id: int,
        puesto_id: int,
        payload: dict[str, Any],
        timeout: tuple[float, float] = (8.0, 25.0),
    ):
        return self.post(
            f"/api/kpi-global/personal/{int(personal_id)}/puestos/{int(puesto_id)}/metricas",
            json_body=payload,
            timeout=timeout,
            retries=0,
        )

    def editar_kpi_metrica(
        self,
        personal_id: int,
        puesto_id: int,
        criterio_id: int,
        payload: dict[str, Any],
        timeout: tuple[float, float] = (8.0, 25.0),
    ):
        return self.put(
            f"/api/kpi-global/personal/{int(personal_id)}/puestos/{int(puesto_id)}/metricas/{int(criterio_id)}",
            json_body=payload,
            timeout=timeout,
            retries=0,
        )

    def eliminar_kpi_metrica(
        self,
        personal_id: int,
        puesto_id: int,
        criterio_id: int,
        *,
        alcance: str = "COLABORADOR",
        timeout: tuple[float, float] = (8.0, 25.0),
    ):
        return self.delete(
            f"/api/kpi-global/personal/{int(personal_id)}/puestos/{int(puesto_id)}/metricas/{int(criterio_id)}",
            params={"alcance": str(alcance or "COLABORADOR").strip().upper()},
            timeout=timeout,
            retries=0,
        )

    def get_kpi_organigrama(
        self,
        *,
        periodo: str = "",
        timeout: tuple[float, float] = (8.0, 25.0),
    ):
        params: dict[str, Any] = {}
        if str(periodo or "").strip():
            params["periodo"] = str(periodo).strip()
        return self.get("/api/kpi-global/organigrama", params=params, timeout=timeout, retries=1)

    def guardar_nodo_organigrama(
        self,
        personal_id: int,
        payload: dict[str, Any],
        *,
        periodo: str = "",
        timeout: tuple[float, float] = (8.0, 25.0),
    ):
        params: dict[str, Any] = {}
        if str(periodo or "").strip():
            params["periodo"] = str(periodo).strip()
        return self.put(
            f"/api/kpi-global/organigrama/nodo/{int(personal_id)}",
            params=params,
            json_body=payload,
            timeout=timeout,
            retries=0,
        )

    def guardar_estructura_organigrama(
        self,
        payload: dict[str, Any],
        *,
        periodo: str = "",
        timeout: tuple[float, float] = (8.0, 25.0),
    ):
        params: dict[str, Any] = {}
        if str(periodo or "").strip():
            params["periodo"] = str(periodo).strip()
        return self.put(
            "/api/kpi-global/organigrama/estructura",
            params=params,
            json_body=payload,
            timeout=timeout,
            retries=0,
        )

    def sincronizar_delegaciones_organigrama(
        self,
        payload: dict[str, Any],
        *,
        periodo: str = "",
        timeout: tuple[float, float] = (8.0, 25.0),
    ):
        params: dict[str, Any] = {}
        if str(periodo or "").strip():
            params["periodo"] = str(periodo).strip()
        return self.post(
            "/api/kpi-global/organigrama/sincronizar-delegaciones",
            params=params,
            json_body=payload,
            timeout=timeout,
            retries=0,
        )

    def get_kpi_telemetria(
        self,
        personal_id: int,
        *,
        periodo: str = "",
        puesto_id: Optional[int] = None,
        timeout: tuple[float, float] = (8.0, 25.0),
    ):
        params: dict[str, Any] = {}
        if str(periodo or "").strip():
            params["periodo"] = str(periodo).strip()
        if puesto_id is not None:
            params["puesto_id"] = int(puesto_id)
        return self.get(
            f"/api/kpi-global/telemetria/{int(personal_id)}",
            params=params,
            timeout=timeout,
            retries=1,
        )

    def crear_kpi_excepcion_erp(
        self,
        payload: dict[str, Any],
        timeout: tuple[float, float] = (8.0, 20.0),
    ):
        return self.post(
            "/api/kpi-global/excepciones-erp",
            json_body=payload,
            timeout=timeout,
            retries=0,
        )

    def crear_lote_mixto(
        self,
        payload: dict[str, Any],
        timeout: tuple[float, float] = (12.0, 45.0),
    ):
        resp = self.post(
            "/api/v1/ordenes/lote-mixto",
            json_body=payload,
            timeout=timeout,
            retries=0,
        )
        if getattr(resp, "status_code", 0) == 404:
            resp = self.post(
                "/api/ordenes/lote-mixto",
                json_body=payload,
                timeout=timeout,
                retries=0,
            )
        return resp

    def descargar_pdf_lote_combinado(
        self,
        lote_id: str,
        *,
        calca: bool = False,
        timeout: tuple[float, float] = (12.0, 45.0),
    ):
        params = {"calca": "true" if calca else "false"}
        resp = self.get(
            f"/api/v1/ordenes/lote/{lote_id}/pdf",
            params=params,
            timeout=timeout,
            retries=1,
        )
        if getattr(resp, "status_code", 0) == 404:
            resp = self.get(
                f"/api/ordenes/lote/{lote_id}/pdf",
                params=params,
                timeout=timeout,
                retries=1,
            )
        return resp

    def eliminar_kpi_excepcion_erp(
        self,
        excepcion_id: int,
        timeout: tuple[float, float] = (8.0, 20.0),
    ):
        return self.delete(
            f"/api/kpi-global/excepciones-erp/{int(excepcion_id)}",
            timeout=timeout,
            retries=0,
        )

    # ── Dashboard CCA (exclusivo ADMIN y Alan Guevara) ─────────────────────────

    def get_dashboard_cca(
        self,
        *,
        periodo: str = "mes",
        campo_fecha: str = "creacion",
        tecnico: str = "",
        servicio: str = "",
        estatus_os: str = "",
        estado_cca: str = "todos",
        es_entrenamiento: bool = False,
        q: str = "",
        page: int = 1,
        limit: int = 50,
        timeout: tuple[float, float] = (8.0, 25.0),
    ):
        params: dict[str, Any] = {
            "periodo": periodo,
            "campo_fecha": campo_fecha,
            "tecnico": tecnico,
            "servicio": servicio,
            "estatus_os": estatus_os,
            "estado_cca": estado_cca,
            "es_entrenamiento": "true" if es_entrenamiento else "false",
            "q": q,
            "page": int(page),
            "limit": int(limit),
        }
        resp = self.get("/api/dashboard-cca", params=params, timeout=timeout, retries=1)
        if getattr(resp, "status_code", 0) == 404:
            resp = self.get("/api/v1/dashboard-cca", params=params, timeout=timeout, retries=1)
        return resp

    def revisar_cca_folio(
        self,
        folio: str,
        *,
        revisado: bool,
        nota: Optional[str] = None,
        timeout: tuple[float, float] = (8.0, 20.0),
    ):
        from urllib.parse import quote
        clean = quote(str(folio or "").strip(), safe="")
        body: dict[str, Any] = {"revisado": bool(revisado)}
        if nota is not None:
            body["nota"] = str(nota)
        resp = self.put(f"/api/dashboard-cca/{clean}/revisar", json_body=body, timeout=timeout, retries=0)
        if getattr(resp, "status_code", 0) == 404:
            resp = self.put(f"/api/v1/dashboard-cca/{clean}/revisar", json_body=body, timeout=timeout, retries=0)
        return resp

    def revisar_cca_lote(
        self,
        folios: list[str],
        *,
        revisado: bool,
        nota: Optional[str] = None,
        timeout: tuple[float, float] = (8.0, 25.0),
    ):
        body: dict[str, Any] = {"folios": [str(f).strip() for f in (folios or []) if str(f).strip()], "revisado": bool(revisado)}
        if nota is not None:
            body["nota"] = str(nota)
        resp = self.put("/api/dashboard-cca/lote/revisar", json_body=body, timeout=timeout, retries=0)
        if getattr(resp, "status_code", 0) == 404:
            resp = self.put("/api/v1/dashboard-cca/lote/revisar", json_body=body, timeout=timeout, retries=0)
        return resp

    def descargar_pdf_dashboard_cca(
        self,
        folio: str,
        timeout: tuple[float, float] = (10.0, 35.0),
    ):
        from urllib.parse import quote
        clean = quote(str(folio or "").strip(), safe="")
        hdrs = {"Accept": "application/pdf", "Cache-Control": "no-cache, no-store"}
        resp = self.get(f"/api/dashboard-cca/{clean}/pdf", headers=hdrs, timeout=timeout, retries=1)
        if getattr(resp, "status_code", 0) == 404:
            resp = self.get(f"/api/v1/dashboard-cca/{clean}/pdf", headers=hdrs, timeout=timeout, retries=1)
        return resp

    # ── Vendedor Solicitante & Dashboard Vendedores ─────────────────────────

    def get_vendedores_catalogo(self, timeout: tuple[float, float] = (8.0, 20.0)):
        resp = self.get("/api/catalogos/vendedores", timeout=timeout, retries=1)
        if getattr(resp, "status_code", 0) == 404:
            resp = self.get("/api/v1/catalogos/vendedores", timeout=timeout, retries=1)
        return resp

    def get_dashboard_vendedores(
        self,
        *,
        vendedor: str = "",
        periodo: str = "mes",
        desde: str = "",
        hasta: str = "",
        campo_fecha: str = "creacion",
        cliente: str = "",
        planta: str = "",
        tipo_documento: str = "",
        servicio: str = "",
        tecnico: str = "",
        estatus: str = "",
        facturacion: str = "todas",
        es_entrenamiento: bool = False,
        q: str = "",
        timeout: tuple[float, float] = (8.0, 25.0),
    ):
        params: dict[str, Any] = {
            "vendedor": vendedor,
            "periodo": periodo,
            "desde": desde,
            "hasta": hasta,
            "campo_fecha": campo_fecha,
            "cliente": cliente,
            "planta": planta,
            "tipo_documento": tipo_documento,
            "servicio": servicio,
            "tecnico": tecnico,
            "estatus": estatus,
            "facturacion": facturacion,
            "es_entrenamiento": "true" if es_entrenamiento else "false",
            "q": q,
        }
        resp = self.get("/api/dashboard-vendedores", params=params, timeout=timeout, retries=1)
        if getattr(resp, "status_code", 0) == 404:
            resp = self.get("/api/v1/dashboard-vendedores", params=params, timeout=timeout, retries=1)
        return resp

    def reasignar_vendedor_ordenes(
        self,
        folios: list[str],
        vendedor_solicitante: str,
        timeout: tuple[float, float] = (8.0, 25.0),
    ):
        body = {
            "folios": [str(f).strip() for f in (folios or []) if str(f).strip()],
            "vendedor_solicitante": str(vendedor_solicitante or "").strip(),
        }
        resp = self.put("/api/dashboard-vendedores/reasignar", json_body=body, timeout=timeout, retries=0)
        if getattr(resp, "status_code", 0) == 404:
            resp = self.put("/api/v1/dashboard-vendedores/reasignar", json_body=body, timeout=timeout, retries=0)
        return resp

    def exportar_excel_dashboard_vendedores(
        self,
        *,
        vendedor: str = "",
        periodo: str = "mes",
        desde: str = "",
        hasta: str = "",
        campo_fecha: str = "creacion",
        cliente: str = "",
        planta: str = "",
        tipo_documento: str = "",
        servicio: str = "",
        tecnico: str = "",
        estatus: str = "",
        facturacion: str = "todas",
        es_entrenamiento: bool = False,
        q: str = "",
        timeout: tuple[float, float] = (10.0, 35.0),
    ):
        params: dict[str, Any] = {
            "vendedor": vendedor,
            "periodo": periodo,
            "desde": desde,
            "hasta": hasta,
            "campo_fecha": campo_fecha,
            "cliente": cliente,
            "planta": planta,
            "tipo_documento": tipo_documento,
            "servicio": servicio,
            "tecnico": tecnico,
            "estatus": estatus,
            "facturacion": facturacion,
            "es_entrenamiento": "true" if es_entrenamiento else "false",
            "q": q,
        }
        resp = self.get("/api/dashboard-vendedores/export/excel", params=params, timeout=timeout, retries=1)
        if getattr(resp, "status_code", 0) == 404:
            resp = self.get("/api/v1/dashboard-vendedores/export/excel", params=params, timeout=timeout, retries=1)
        return resp

    def get_siguiente_folio(
        self,
        tipo: str = "OS",
        *,
        cantidad: int = 1,
        fecha: Optional[str] = None,
        anio: Optional[int] = None,
        entrenamiento: bool = False,
        timeout: tuple[float, float] = (5.0, 12.0),
    ):
        params: dict[str, Any] = {
            "tipo": str(tipo or "OS").strip().upper(),
            "cantidad": max(1, int(cantidad or 1)),
            "entrenamiento": "true" if entrenamiento else "false",
        }
        if fecha:
            params["fecha"] = str(fecha).strip()
        if anio is not None:
            params["anio"] = int(anio)
        resp = self.get("/api/ordenes/siguiente-folio", params=params, timeout=timeout, retries=1)
        if getattr(resp, "status_code", 0) == 404:
            resp = self.get("/api/v1/ordenes/siguiente-folio", params=params, timeout=timeout, retries=1)
        if getattr(resp, "status_code", 0) == 404:
            resp = self.get("/api/folios/siguiente", params=params, timeout=timeout, retries=1)
        return resp

    def actualizar_factura_vendedores(
        self,
        folios: list[str],
        factura: Optional[str],
        *,
        grupo_key: Optional[str] = None,
        timeout: tuple[float, float] = (8.0, 20.0),
    ):
        body: dict[str, Any] = {
            "folios": [str(f).strip() for f in (folios or []) if str(f).strip()],
            "factura": str(factura).strip() if factura is not None else "",
        }
        if grupo_key:
            body["grupo_key"] = str(grupo_key).strip()
        resp = self.put("/api/dashboard-vendedores/factura", json_body=body, timeout=timeout, retries=0)
        if getattr(resp, "status_code", 0) == 404:
            resp = self.put("/api/v1/dashboard-vendedores/factura", json_body=body, timeout=timeout, retries=0)
        return resp

    def descargar_pdf_dashboard_vendedores(
        self,
        folio: str,
        timeout: tuple[float, float] = (10.0, 35.0),
    ):
        from urllib.parse import quote
        clean = quote(str(folio or "").strip(), safe="")
        hdrs = {"Accept": "application/pdf", "Cache-Control": "no-cache, no-store"}
        resp = self.get(f"/api/dashboard-vendedores/{clean}/pdf", headers=hdrs, timeout=timeout, retries=1)
        if getattr(resp, "status_code", 0) == 404:
            resp = self.get(f"/api/v1/dashboard-vendedores/{clean}/pdf", headers=hdrs, timeout=timeout, retries=1)
        return resp

    def ajustar_fecha_servicio_admin(
        self,
        folio: str,
        fecha_servicio: str,
        motivo: str,
        *,
        sincronizar_informe: bool = True,
        timeout: tuple[float, float] = (10.0, 45.0),
    ) -> dict[str, Any]:
        """Actualiza Fecha de Servicio (exclusivo ADMIN) sin tocar firmas ni Fecha de Conclusión."""
        from urllib.parse import quote
        clean = quote(str(folio or "").strip(), safe="")
        body: dict[str, Any] = {
            "fecha_servicio": str(fecha_servicio or "").strip()[:10],
            "motivo": str(motivo or "").strip(),
            "sincronizar_informe": bool(sincronizar_informe),
        }
        resp = self.put(
            f"/api/admin/ordenes/{clean}/fecha-servicio",
            json_body=body,
            timeout=timeout,
            retries=0,
        )
        if getattr(resp, "status_code", 0) == 404:
            resp = self.put(
                f"/api/v1/admin/ordenes/{clean}/fecha-servicio",
                json_body=body,
                timeout=timeout,
                retries=0,
            )
        if getattr(resp, "status_code", 0) != 200:
            detail = ""
            try:
                detail = str((resp.json() or {}).get("detail") or "")
            except Exception:
                detail = (getattr(resp, "text", "") or "")[:240]
            raise RuntimeError(
                detail or f"Error al ajustar fecha de servicio (HTTP {getattr(resp, 'status_code', 0)})"
            )
        return dict(resp.json() or {})


api_client = ApiClient()
