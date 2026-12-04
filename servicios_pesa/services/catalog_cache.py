# -*- coding: utf-8 -*-
"""
services/catalog_cache.py — Caché asíncrono en memoria + SQLite para catálogos ERP.
Permite apertura instantánea (< 50 ms) de formularios y selectores sin congelar el hilo GUI.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any

from PyQt6.QtCore import QObject, QThread, pyqtSignal

logger = logging.getLogger(__name__)


class _CatalogWarmupWorker(QThread):
    """Descarga en segundo plano clientes, sucursales, técnicos, servicios y consecutivos."""

    finished_data = pyqtSignal(dict)

    def run(self) -> None:
        payload: dict[str, Any] = {}
        try:
            from services.api_client import api_client
            if api_client.should_use_api():
                resp = api_client.get("/api/v1/desktop/catalogos/resumen", timeout=(10.0, 35.0))
                if getattr(resp, "status_code", 0) != 200:
                    raise RuntimeError(f"HTTP {getattr(resp, 'status_code', 0)} en /catalogos/resumen")
                data = resp.json() or {}
                payload["clientes"] = [
                    (
                        c.get("id"),
                        c.get("razon_social") or "",
                        c.get("direccion") or "",
                        c.get("rfc") or "",
                        c.get("email") or "",
                    )
                    for c in (data.get("clientes") or [])
                ]
                suc_map: dict[int, list[tuple]] = {}
                for s in (data.get("sucursales") or []):
                    cid = s.get("cliente_id")
                    if cid is not None:
                        suc_map.setdefault(int(cid), []).append(
                            (s.get("id"), s.get("nombre_sucursal") or "", s.get("direccion") or "")
                        )
                payload["sucursales_by_cliente"] = suc_map
                payload["tecnicos"] = [
                    (t.get("id"), t.get("nombre_completo") or "")
                    for t in (data.get("tecnicos") or [])
                ]
                payload["tipos_servicio"] = [
                    (ts.get("id"), ts.get("nombre") or "")
                    for ts in (data.get("tipos_servicio") or [])
                ]
                payload["tipos_instrumento"] = [
                    (ti.get("id"), ti.get("nombre") or "")
                    for ti in (data.get("tipos_instrumento") or [])
                ]
                payload["max_consecutivos"] = {
                    str(k): int(v or 0)
                    for k, v in (data.get("max_consecutivos") or {}).items()
                }
                payload["resumen_raw"] = data
                self.finished_data.emit(payload)
                return
        except Exception as exc_api:
            logger.warning("[CatalogCache] Warmup API Render falló: %s", exc_api)
            try:
                from services.api_client import api_client as _ac
                if _ac.should_use_api():
                    return
            except Exception:
                pass

        try:
            from database.connection import db_pool
            if db_pool is None:
                return
            conn = db_pool.get_connection()
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT id, COALESCE(razon_social, ''), COALESCE(direccion, ''), COALESCE(rfc, ''), COALESCE(email, '') "
                        "FROM cat_clientes WHERE activo IS NOT FALSE ORDER BY razon_social"
                    )
                    payload["clientes"] = cur.fetchall()

                    cur.execute(
                        "SELECT id, cliente_id, COALESCE(nombre_sucursal, ''), COALESCE(direccion, '') "
                        "FROM cliente_sucursales WHERE activo IS NOT FALSE ORDER BY nombre_sucursal"
                    )
                    suc_map: dict[int, list[tuple]] = {}
                    for sid, cid, snom, sdir in cur.fetchall():
                        if cid is not None:
                            suc_map.setdefault(int(cid), []).append((sid, snom, sdir))
                    payload["sucursales_by_cliente"] = suc_map

                    cur.execute(
                        "SELECT id, COALESCE(nombre_completo, '') FROM cat_tecnicos "
                        "WHERE activo = TRUE ORDER BY nombre_completo"
                    )
                    payload["tecnicos"] = cur.fetchall()

                    cur.execute("SELECT id, COALESCE(nombre, '') FROM cat_tipo_servicio ORDER BY nombre")
                    payload["tipos_servicio"] = cur.fetchall()

                    try:
                        cur.execute("SELECT id, COALESCE(nombre, '') FROM cat_tipo_instrumento ORDER BY id")
                        payload["tipos_instrumento"] = cur.fetchall()
                    except Exception:
                        conn.rollback()
                        payload["tipos_instrumento"] = []

                    try:
                        cur.execute(
                            """
                            SELECT UPPER(COALESCE(tipo_documento, 'OS')), COALESCE(MAX(consecutivo), 0)
                            FROM ordenes_servicio
                            WHERE EXTRACT(YEAR FROM fecha) = EXTRACT(YEAR FROM CURRENT_DATE)
                            GROUP BY UPPER(COALESCE(tipo_documento, 'OS'))
                            """
                        )
                        payload["max_consecutivos"] = {str(k): int(v or 0) for k, v in cur.fetchall()}
                    except Exception:
                        conn.rollback()
                        payload["max_consecutivos"] = {}
            finally:
                db_pool.release_connection(conn)
        except Exception as exc:
            logger.debug("[CatalogCache] Warmup remoto omitido: %s", exc)
            return

        self.finished_data.emit(payload)


class CatalogCache(QObject):
    """Singleton thread-safe con acceso O(1) en memoria y TTL de 5 min para la UI de escritorio."""

    catalogs_updated = pyqtSignal()
    _TTL_SECONDS = 300.0

    def __init__(self) -> None:
        super().__init__()
        self._lock = threading.RLock()
        self._clientes: list[tuple] = []
        self._sucursales_by_cliente: dict[int, list[tuple]] = {}
        self._tecnicos: list[tuple] = []
        self._tipos_servicio: list[tuple] = []
        self._tipos_instrumento: list[tuple] = []
        self._max_consecutivos: dict[str, int] = {}
        self._resumen_raw: dict[str, Any] = {}
        self._equipos_cache: dict[tuple, list[dict]] = {}
        self._worker: _CatalogWarmupWorker | None = None
        self._ready: bool = False
        self._loaded_at: float = 0.0
        try:
            from services.api_client import api_client
            if not api_client.should_use_api():
                self._load_sqlite_fallback()
        except Exception:
            self._load_sqlite_fallback()

    def _load_sqlite_fallback(self) -> None:
        """Precarga instantánea (< 15 ms) desde SQLite local si existe."""
        try:
            from sync_manager import sync_manager
            if sync_manager is None:
                return
            with sync_manager._get_local_conn() as conn:
                cli = conn.execute(
                    "SELECT id, razon_social, COALESCE(direccion, ''), COALESCE(rfc, ''), '' "
                    "FROM cat_clientes ORDER BY razon_social"
                ).fetchall()
                tec = conn.execute(
                    "SELECT id, nombre_completo FROM cat_tecnicos WHERE activo = 1 ORDER BY nombre_completo"
                ).fetchall()
                srv = conn.execute(
                    "SELECT id, nombre FROM cat_tipo_servicio ORDER BY nombre"
                ).fetchall()
                suc_rows = conn.execute(
                    "SELECT id, id_cliente, COALESCE(nombre_sucursal, ''), COALESCE(direccion, '') "
                    "FROM cliente_sucursales ORDER BY nombre_sucursal"
                ).fetchall()
            suc_map: dict[int, list[tuple]] = {}
            for sid, cid, snom, sdir in suc_rows:
                if cid is not None:
                    suc_map.setdefault(int(cid), []).append((sid, snom, sdir))
            with self._lock:
                if cli:
                    self._clientes = [tuple(r) for r in cli]
                if tec:
                    self._tecnicos = [tuple(r) for r in tec]
                if srv:
                    self._tipos_servicio = [tuple(r) for r in srv]
                if suc_map:
                    self._sucursales_by_cliente = suc_map
        except Exception:
            pass

    def warm_up_async(self) -> None:
        """Dispara refresco asíncrono en segundo plano sin bloquear el hilo principal."""
        if self._worker is not None and self._worker.isRunning():
            return
        self._worker = _CatalogWarmupWorker()
        self._worker.finished_data.connect(self._on_worker_finished)
        self._worker.start()

    def _on_worker_finished(self, data: dict) -> None:
        if not data:
            return
        with self._lock:
            if data.get("clientes") is not None:
                self._clientes = list(data["clientes"])
            if data.get("sucursales_by_cliente") is not None:
                self._sucursales_by_cliente = dict(data["sucursales_by_cliente"])
            if data.get("tecnicos") is not None:
                self._tecnicos = list(data["tecnicos"])
            if data.get("tipos_servicio") is not None:
                self._tipos_servicio = list(data["tipos_servicio"])
            if data.get("tipos_instrumento"):
                self._tipos_instrumento = list(data["tipos_instrumento"])
            if data.get("max_consecutivos"):
                self._max_consecutivos = dict(data["max_consecutivos"])
            if data.get("resumen_raw"):
                self._resumen_raw = dict(data["resumen_raw"])
            self._ready = True
            self._loaded_at = time.monotonic()
        self.catalogs_updated.emit()

    @property
    def is_ready(self) -> bool:
        return self._ready or bool(self._clientes or self._tecnicos)

    def is_stale(self) -> bool:
        """Retorna True si el caché nunca se cargó desde PostgreSQL o expiró su TTL (5 min)."""
        with self._lock:
            if not self._ready or self._loaded_at <= 0.0:
                return True
            return (time.monotonic() - self._loaded_at) >= self._TTL_SECONDS

    def invalidate(self, refresh: bool = False) -> None:
        """Invalida el caché en memoria al crear/editar catálogos."""
        with self._lock:
            self._ready = False
            self._loaded_at = 0.0
            self._equipos_cache.clear()
        if refresh:
            self.warm_up_async()

    def ensure_fresh_async(self) -> None:
        """Recarga catálogos en segundo plano únicamente si expiró el TTL de 5 minutos."""
        if self.is_stale():
            self.warm_up_async()

    def get_clientes(self) -> list[tuple]:
        with self._lock:
            return list(self._clientes)

    def get_sucursales(self, cliente_id: int) -> list[tuple]:
        with self._lock:
            return list(self._sucursales_by_cliente.get(int(cliente_id), []))

    def get_tecnicos(self) -> list[tuple]:
        with self._lock:
            return list(self._tecnicos)

    def get_tipos_servicio(self) -> list[tuple]:
        with self._lock:
            return list(self._tipos_servicio)

    def get_tipos_instrumento(self) -> list[tuple]:
        with self._lock:
            return list(self._tipos_instrumento)

    def get_max_consecutivo(self, tipo_doc: str) -> int:
        with self._lock:
            return int(self._max_consecutivos.get(str(tipo_doc or "OS").upper(), 0))

    def get_resumen_raw(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._resumen_raw)

    def bump_consecutivo(self, tipo_doc: str, nuevo_max: int) -> None:
        key = str(tipo_doc or "OS").upper()
        with self._lock:
            self._max_consecutivos[key] = max(self._max_consecutivos.get(key, 0), int(nuevo_max))

    def get_cached_equipos(self, cliente_id: int | None, sucursal_id: int | None) -> list[dict] | None:
        with self._lock:
            return self._equipos_cache.get((cliente_id, sucursal_id))

    def set_cached_equipos(self, cliente_id: int | None, sucursal_id: int | None, items: list[dict]) -> None:
        with self._lock:
            self._equipos_cache[(cliente_id, sucursal_id)] = list(items)

    def invalidate_equipos(self, cliente_id: int | None = None, sucursal_id: int | None = None) -> None:
        with self._lock:
            if cliente_id is None and sucursal_id is None:
                self._equipos_cache.clear()
                return
            for k in list(self._equipos_cache.keys()):
                if k[0] == cliente_id or (sucursal_id is not None and k[1] == sucursal_id):
                    self._equipos_cache.pop(k, None)


catalog_cache = CatalogCache()
