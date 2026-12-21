# -*- coding: utf-8 -*-
"""Servicio de Auditoría Visual y KPI de Calidad de PDFs (Exclusivo Admin).

Consolida todos los PDFs emitidos en órdenes reales (`ORDEN`: OS, RE, RMA, OSOB,
OSOCC, LP, LV) e Informes de Ajuste reales (`INFORME`: INFORME_AJUSTE), excluyendo
siempre registros de Modo Entrenamiento (`es_entrenamiento = TRUE` / `ENT-*`).
"""
from __future__ import annotations

import base64
import logging
import os
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

logger = logging.getLogger("kpi_calidad_service")

MEXICO_TZ = ZoneInfo("America/Mexico_City")

ESTATUS_PENDIENTE = "PENDIENTE"
ESTATUS_BIEN = "BIEN"
ESTATUS_CON_FALLAS = "CON_FALLAS"

ESTATUS_AUDITADOS_VALIDOS = frozenset({ESTATUS_BIEN, ESTATUS_CON_FALLAS})

CHIPS_FALLAS_SUGERIDAS = (
    "Datos incompletos del equipo",
    "Firma incorrecta o faltante",
    "Error en lecturas/mediciones",
    "Faltan observaciones técnicas",
    "Formato/ortografía incorrecta",
)

DDL_AUDITORIA_KPI_PG = """
CREATE TABLE IF NOT EXISTS auditoria_pdf_kpi (
    id SERIAL PRIMARY KEY,
    origen TEXT NOT NULL,
    folio TEXT NOT NULL,
    tipo_documento TEXT NOT NULL,
    tecnico_id INTEGER,
    tecnico_nombre TEXT,
    cliente_nombre TEXT,
    fecha_documento TEXT,
    estatus_auditoria TEXT NOT NULL DEFAULT 'PENDIENTE',
    observaciones_falla TEXT,
    auditado_por TEXT,
    auditado_at TIMESTAMP,
    leido_tecnico BOOLEAN NOT NULL DEFAULT FALSE,
    leido_tecnico_at TIMESTAMP,
    UNIQUE (origen, folio)
);
"""

DDL_AUDITORIA_KPI_MIG_PG = (
    "ALTER TABLE auditoria_pdf_kpi ADD COLUMN IF NOT EXISTS leido_tecnico BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE auditoria_pdf_kpi ADD COLUMN IF NOT EXISTS leido_tecnico_at TIMESTAMP",
)

DDL_AUDITORIA_KPI_IDX_PG = """
CREATE INDEX IF NOT EXISTS idx_auditoria_kpi_estatus
    ON auditoria_pdf_kpi (estatus_auditoria, tecnico_nombre);
"""

DDL_AUDITORIA_KPI_TEC_IDX_PG = """
CREATE INDEX IF NOT EXISTS idx_auditoria_kpi_tecnico_leido
    ON auditoria_pdf_kpi (tecnico_id, estatus_auditoria, leido_tecnico);
"""

DDL_AUDITORIA_KPI_SQLITE = """
CREATE TABLE IF NOT EXISTS auditoria_pdf_kpi (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    origen TEXT NOT NULL,
    folio TEXT NOT NULL,
    tipo_documento TEXT NOT NULL,
    tecnico_id INTEGER,
    tecnico_nombre TEXT,
    cliente_nombre TEXT,
    fecha_documento TEXT,
    estatus_auditoria TEXT NOT NULL DEFAULT 'PENDIENTE',
    observaciones_falla TEXT,
    auditado_por TEXT,
    auditado_at TEXT,
    leido_tecnico INTEGER NOT NULL DEFAULT 0,
    leido_tecnico_at TEXT,
    UNIQUE (origen, folio)
);
"""


def asegurar_tabla_auditoria_kpi_sync(conn) -> None:
    """Crea y migra `auditoria_pdf_kpi` de manera idempotente en PostgreSQL o SQLite."""
    if isinstance(conn, sqlite3.Connection):
        conn.execute(DDL_AUDITORIA_KPI_SQLITE)
        cols = {str(r[1]).lower() for r in conn.execute("PRAGMA table_info(auditoria_pdf_kpi)").fetchall()}
        if "leido_tecnico" not in cols:
            conn.execute("ALTER TABLE auditoria_pdf_kpi ADD COLUMN leido_tecnico INTEGER NOT NULL DEFAULT 0")
        if "leido_tecnico_at" not in cols:
            conn.execute("ALTER TABLE auditoria_pdf_kpi ADD COLUMN leido_tecnico_at TEXT")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_auditoria_kpi_estatus ON auditoria_pdf_kpi(estatus_auditoria, tecnico_nombre)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_auditoria_kpi_tecnico_leido ON auditoria_pdf_kpi(tecnico_id, estatus_auditoria, leido_tecnico)"
        )
        conn.commit()
        return

    with conn.cursor() as cur:
        cur.execute(DDL_AUDITORIA_KPI_PG)
        for mig in DDL_AUDITORIA_KPI_MIG_PG:
            cur.execute(mig)
        cur.execute(DDL_AUDITORIA_KPI_IDX_PG)
        cur.execute(DDL_AUDITORIA_KPI_TEC_IDX_PG)


async def asegurar_tabla_auditoria_kpi_async(db) -> None:
    """Crea y migra `auditoria_pdf_kpi` de manera idempotente vía asyncpg."""
    await db.execute(DDL_AUDITORIA_KPI_PG)
    for mig in DDL_AUDITORIA_KPI_MIG_PG:
        await db.execute(mig)
    await db.execute(DDL_AUDITORIA_KPI_IDX_PG)
    await db.execute(DDL_AUDITORIA_KPI_TEC_IDX_PG)


def ahora_mexico_naive() -> datetime:
    """Retorna datetime naive con hora oficial America/Mexico_City."""
    return datetime.now(MEXICO_TZ).replace(tzinfo=None)


def resolver_rango_periodo(
    periodo: str = "todo",
    desde: str = "",
    hasta: str = "",
) -> Tuple[str, str]:
    """Convierte periodo ('hoy' | 'semana' | 'mes' | 'todo') o fechas ISO a tupla (desde_iso, hasta_iso)."""
    d_in = str(desde or "").strip()[:10]
    h_in = str(hasta or "").strip()[:10]
    if d_in or h_in:
        return d_in, h_in

    hoy = datetime.now(MEXICO_TZ).date()
    p = str(periodo or "todo").strip().lower()
    if p == "hoy":
        s = hoy.isoformat()
        return s, s
    if p == "semana":
        lunes = hoy - timedelta(days=hoy.weekday())
        return lunes.isoformat(), hoy.isoformat()
    if p == "mes":
        return hoy.replace(day=1).isoformat(), hoy.isoformat()
    return "", ""


def normalizar_estatus_auditoria(estatus: Any) -> str:
    s = str(estatus or "").strip().upper()
    if s in ("BIEN", "APROBADO", "OK"):
        return ESTATUS_BIEN
    if s in ("CON_FALLAS", "CON FALLAS", "FALLAS", "FALLA", "RECHAZADO"):
        return ESTATUS_CON_FALLAS
    return ESTATUS_PENDIENTE


def validar_evaluacion_kpi(estatus_auditoria: Any, observaciones_falla: Any) -> Tuple[str, str]:
    """Valida estatus ('BIEN' | 'CON_FALLAS') y observación obligatoria (>= 5 chars) cuando hay fallas."""
    est = str(estatus_auditoria or "").strip().upper()
    if est not in ESTATUS_AUDITADOS_VALIDOS:
        raise ValueError("estatus_auditoria debe ser 'BIEN' o 'CON_FALLAS'.")
    obs = " ".join(str(observaciones_falla or "").strip().split())
    if est == ESTATUS_CON_FALLAS and len(obs) < 5:
        raise ValueError("Cuando marcas el PDF como CON_FALLAS debes capturar la observación (mínimo 5 caracteres).")
    return est, obs


def normalizar_tipo_documento_kpi(folio: Any, tipo_raw: Any = "") -> str:
    fol = str(folio or "").strip().upper()
    if fol.startswith("ENT-"):
        fol = fol[4:]
    if fol.startswith("INF-") or "INFORME" in str(tipo_raw or "").strip().upper():
        return "INFORME_AJUSTE"
    tr = str(tipo_raw or "").strip().upper()
    for pref in ("OSOI", "OSOCS", "OSOCC", "OSOB", "RMA", "RE", "LP", "LV", "OS"):
        if tr == pref or fol.startswith(f"{pref}-"):
            return pref
    return tr or "OS"


def _norm_txt_tec(val: Any) -> str:
    s = str(val or "").strip().lower()
    for a, b in (("á", "a"), ("é", "e"), ("í", "i"), ("ó", "o"), ("ú", "u"), ("ü", "u"), ("ñ", "n")):
        s = s.replace(a, b)
    return " ".join(s.split())


def es_registro_entrenamiento(folio: Any, es_ent_flag: Any = False) -> bool:
    if bool(es_ent_flag):
        return True
    return str(folio or "").strip().upper().startswith("ENT-")


def deduplicar_documentos_kpi(registros: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Deduplica estrictamente por `(origen, folio)` conservando el primer registro válido."""
    out: List[Dict[str, Any]] = []
    vistos: set[Tuple[str, str]] = set()
    for r in registros or []:
        if not isinstance(r, dict):
            continue
        fol = str(r.get("folio") or "").strip().upper()
        if not fol:
            continue
        orig = str(r.get("origen") or "ORDEN").strip().upper()
        clave = (orig, fol)
        if clave in vistos:
            continue
        vistos.add(clave)
        out.append(r)
    return out


def filtrar_documentos_kpi(
    registros: List[Dict[str, Any]],
    *,
    desde: str = "",
    hasta: str = "",
    tecnico: str = "",
    tipo: str = "",
    estatus_auditoria: str = "",
    q: str = "",
) -> List[Dict[str, Any]]:
    """Aplica filtros consistentes a una lista de documentos de calidad KPI (siempre excluye entrenamiento)."""
    d_min = str(desde or "").strip()[:10]
    h_max = str(hasta or "").strip()[:10]
    tec_norm = _norm_txt_tec(tecnico)
    tipo_up = str(tipo or "").strip().upper()
    est_up = str(estatus_auditoria or "").strip().upper()
    q_low = str(q or "").strip().lower()

    out: List[Dict[str, Any]] = []
    for r in deduplicar_documentos_kpi(registros or []):
        if es_registro_entrenamiento(r.get("folio"), r.get("es_entrenamiento")):
            continue
        f_doc = str(r.get("fecha_documento") or "")[:10]
        if d_min and f_doc and f_doc < d_min:
            continue
        if h_max and f_doc and f_doc > h_max:
            continue
        if tec_norm and tec_norm not in ("todos", "todos los tecnicos"):
            if _norm_txt_tec(r.get("tecnico_nombre")) != tec_norm:
                continue
        if tipo_up and tipo_up not in ("TODOS", "ALL"):
            t_doc = normalizar_tipo_documento_kpi(r.get("folio"), r.get("tipo_documento"))
            if t_doc != tipo_up:
                continue
        if est_up and est_up not in ("TODOS", "ALL"):
            e_doc = normalizar_estatus_auditoria(r.get("estatus_auditoria"))
            if e_doc != normalizar_estatus_auditoria(est_up):
                continue
        if q_low and not any(
            q_low in str(r.get(k) or "").lower()
            for k in ("folio", "cliente_nombre", "tecnico_nombre", "tipo_documento", "observaciones_falla")
        ):
            continue
        out.append(r)
    return out


def calcular_resumen_kpi(registros: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Calcula KPIs globales y Scorecard por técnico a partir de documentos reales (no entrenamiento)."""
    reales = [
        r for r in deduplicar_documentos_kpi(registros or [])
        if not es_registro_entrenamiento(r.get("folio"), r.get("es_entrenamiento"))
    ]

    total_pdfs = len(reales)
    pendientes = 0
    bien = 0
    con_fallas = 0
    por_tec: Dict[str, Dict[str, Any]] = {}

    for r in reales:
        est = normalizar_estatus_auditoria(r.get("estatus_auditoria"))
        if est == ESTATUS_BIEN:
            bien += 1
        elif est == ESTATUS_CON_FALLAS:
            con_fallas += 1
        else:
            pendientes += 1

        tec_nom = str(r.get("tecnico_nombre") or "Sin técnico asignado").strip() or "Sin técnico asignado"
        t_bucket = por_tec.setdefault(
            tec_nom,
            {
                "tecnico_nombre": tec_nom,
                "tecnico_id": r.get("tecnico_id"),
                "total_pdfs": 0,
                "pendientes": 0,
                "auditados": 0,
                "bien": 0,
                "con_fallas": 0,
                "porcentaje_calidad": 0.0,
                "fallas_recientes": [],
            },
        )
        if t_bucket.get("tecnico_id") is None and r.get("tecnico_id") is not None:
            t_bucket["tecnico_id"] = r.get("tecnico_id")
        t_bucket["total_pdfs"] += 1
        if est == ESTATUS_BIEN:
            t_bucket["bien"] += 1
            t_bucket["auditados"] += 1
        elif est == ESTATUS_CON_FALLAS:
            t_bucket["con_fallas"] += 1
            t_bucket["auditados"] += 1
            obs = str(r.get("observaciones_falla") or "").strip()
            if len(t_bucket["fallas_recientes"]) < 5:
                t_bucket["fallas_recientes"].append({
                    "folio": str(r.get("folio") or ""),
                    "observacion": obs,
                    "fecha": str(r.get("fecha_documento") or "")[:10],
                })
        else:
            t_bucket["pendientes"] += 1

    auditados = bien + con_fallas
    pct_global = round((bien / auditados) * 100.0, 1) if auditados > 0 else 0.0

    tecnicos_lista: List[Dict[str, Any]] = []
    for tb in por_tec.values():
        aud_t = tb["auditados"]
        tb["porcentaje_calidad"] = round((tb["bien"] / aud_t) * 100.0, 1) if aud_t > 0 else 0.0
        tecnicos_lista.append(tb)

    tecnicos_lista.sort(
        key=lambda x: (
            -(x["porcentaje_calidad"] if x["auditados"] > 0 else -1.0),
            -x["total_pdfs"],
            _norm_txt_tec(x["tecnico_nombre"]),
        )
    )

    return {
        "total_pdfs": total_pdfs,
        "pendientes_auditar": pendientes,
        "auditados": auditados,
        "aprobados_bien": bien,
        "con_fallas": con_fallas,
        "porcentaje_calidad": pct_global,
        "por_tecnico": tecnicos_lista,
    }


def pertenece_auditoria_a_tecnico(
    row: Dict[str, Any],
    user_id: Optional[int],
    user_nombre: str = "",
) -> bool:
    """Valida pertenencia estricta de un registro de auditoría al técnico autenticado."""
    if not isinstance(row, dict):
        return False
    raw_tid = row.get("tecnico_id")
    if raw_tid is not None and str(raw_tid).strip() != "":
        try:
            row_tid = int(raw_tid)
        except (TypeError, ValueError):
            row_tid = None
        if row_tid is not None and row_tid > 0:
            if user_id is not None and int(user_id) > 0:
                return row_tid == int(user_id)
            return False

    u_norm = _norm_txt_tec(user_nombre)
    r_norm = _norm_txt_tec(row.get("tecnico_nombre"))
    return bool(u_norm and r_norm and u_norm == r_norm)


def calcular_resumen_tecnico(registros: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Calcula el medidor personal de calidad y conteos no leídos para un técnico."""
    auditados_list = [
        r for r in deduplicar_documentos_kpi(registros or [])
        if not es_registro_entrenamiento(r.get("folio"), r.get("es_entrenamiento"))
        and normalizar_estatus_auditoria(r.get("estatus_auditoria")) in ESTATUS_AUDITADOS_VALIDOS
    ]
    bien = 0
    con_fallas = 0
    no_leidas_fallas = 0
    no_leidas_total = 0

    for r in auditados_list:
        est = normalizar_estatus_auditoria(r.get("estatus_auditoria"))
        leido = bool(r.get("leido_tecnico"))
        if est == ESTATUS_BIEN:
            bien += 1
        elif est == ESTATUS_CON_FALLAS:
            con_fallas += 1
            if not leido:
                no_leidas_fallas += 1
        if not leido:
            no_leidas_total += 1

    total_aud = bien + con_fallas
    pct = round((bien / total_aud) * 100.0, 1) if total_aud > 0 else 0.0
    return {
        "total_auditados": total_aud,
        "bien": bien,
        "con_fallas": con_fallas,
        "porcentaje_calidad": pct,
        "no_leidas_fallas": no_leidas_fallas,
        "no_leidas_total": no_leidas_total,
    }


def filtrar_observaciones_tecnico(
    registros: List[Dict[str, Any]],
    *,
    filtro: str = "TODAS",
    solo_no_leidas: bool = False,
) -> List[Dict[str, Any]]:
    """Filtra observaciones del técnico por estatus ('CON_FALLAS'|'BIEN'|'TODAS') y estado de lectura."""
    flt = str(filtro or "TODAS").strip().upper()
    out: List[Dict[str, Any]] = []
    for r in deduplicar_documentos_kpi(registros or []):
        if es_registro_entrenamiento(r.get("folio"), r.get("es_entrenamiento")):
            continue
        est = normalizar_estatus_auditoria(r.get("estatus_auditoria"))
        if est not in ESTATUS_AUDITADOS_VALIDOS:
            continue
        if flt == ESTATUS_CON_FALLAS and est != ESTATUS_CON_FALLAS:
            continue
        if flt == ESTATUS_BIEN and est != ESTATUS_BIEN:
            continue
        if solo_no_leidas and bool(r.get("leido_tecnico")):
            continue
        out.append(r)
    return out


def sql_universo_documentos_kpi_pg() -> str:
    """SQL unificado y deduplicado (sin pdf_base64 ni registros de entrenamiento) para PostgreSQL y asyncpg."""
    return """
    WITH universo AS (
        SELECT
            'ORDEN'::text AS origen,
            UPPER(TRIM(os.folio_os)) AS folio_key,
            TRIM(os.folio_os) AS folio,
            UPPER(COALESCE(
                NULLIF(TRIM(os.tipo_documento), ''),
                CASE
                    WHEN os.folio_os LIKE 'OSOI-%' OR os.folio_os LIKE 'ENT-OSOI-%' THEN 'OSOI'
                    WHEN os.folio_os LIKE 'OSOCS-%' OR os.folio_os LIKE 'ENT-OSOCS-%' THEN 'OSOCS'
                    WHEN os.folio_os LIKE 'OSOCC-%' THEN 'OSOCC'
                    WHEN os.folio_os LIKE 'OSOB-%' THEN 'OSOB'
                    WHEN os.folio_os LIKE 'RMA-%' THEN 'RMA'
                    WHEN os.folio_os LIKE 'RE-%' THEN 'RE'
                    WHEN os.folio_os LIKE 'LP-%' THEN 'LP'
                    WHEN os.folio_os LIKE 'LV-%' THEN 'LV'
                    ELSE 'OS'
                END
            )) AS tipo_documento,
            os.id_tecnico AS tecnico_id,
            COALESCE(NULLIF(TRIM(t.nombre_completo), ''), NULLIF(TRIM(os.tecnico), ''), 'Sin técnico') AS tecnico_nombre,
            COALESCE(NULLIF(TRIM(c.razon_social), ''), NULLIF(TRIM(os.cliente), ''), '') AS cliente_nombre,
            COALESCE(TO_CHAR(os.fecha, 'YYYY-MM-DD'), LEFT(COALESCE(os.created_at::text, ''), 10), '') AS fecha_documento,
            COALESCE(os.es_entrenamiento, FALSE) AS es_entrenamiento,
            os.id AS sort_id
        FROM ordenes_servicio os
        LEFT JOIN (
            SELECT DISTINCT ON (id) id, nombre_completo
            FROM cat_tecnicos
            ORDER BY id
        ) t ON t.id = os.id_tecnico
        LEFT JOIN (
            SELECT DISTINCT ON (id) id, razon_social
            FROM cat_clientes
            ORDER BY id
        ) c ON c.id = os.id_cliente
        WHERE os.folio_os IS NOT NULL
          AND TRIM(os.folio_os) <> ''
          AND COALESCE(os.es_entrenamiento, FALSE) = FALSE
          AND UPPER(os.folio_os) NOT LIKE 'ENT-%'
          AND LOWER(COALESCE(os.estado, '')) NOT IN ('cancelada', 'cancelado', 'anulada', 'no_utilizada')
          AND (
              UPPER(COALESCE(os.estado, '')) IN ('FIRMADA', 'CERRADA', 'CERRADO', 'COMPLETADA', 'COMPLETADA_DIGITAL', 'COMPLETADA_FISICA', 'FINALIZADA', 'ESCANEADA', 'TERMINADA')
              OR COALESCE(os.pdf_generado, FALSE) = TRUE
              OR COALESCE(os.has_pdf, FALSE) = TRUE
              OR (os.pdf_b64 IS NOT NULL AND TRIM(os.pdf_b64) <> '')
              OR (os.pdf_base64 IS NOT NULL AND TRIM(os.pdf_base64) <> '')
          )
        UNION ALL
        SELECT
            'INFORME'::text AS origen,
            UPPER(TRIM(inf.numero_informe)) AS folio_key,
            TRIM(inf.numero_informe) AS folio,
            'INFORME_AJUSTE'::text AS tipo_documento,
            inf.tecnico_id AS tecnico_id,
            COALESCE(NULLIF(TRIM(inf.tecnico_nombre), ''), 'Sin técnico') AS tecnico_nombre,
            COALESCE(NULLIF(TRIM(inf.cliente_nombre), ''), '') AS cliente_nombre,
            COALESCE(TO_CHAR(COALESCE(inf.fecha_servicio, inf.fecha_emision), 'YYYY-MM-DD'), LEFT(COALESCE(inf.created_at::text, ''), 10), '') AS fecha_documento,
            COALESCE(inf.es_entrenamiento, FALSE) AS es_entrenamiento,
            inf.id AS sort_id
        FROM informes_servicio inf
        WHERE inf.numero_informe IS NOT NULL
          AND TRIM(inf.numero_informe) <> ''
          AND COALESCE(inf.es_entrenamiento, FALSE) = FALSE
          AND UPPER(inf.numero_informe) NOT LIKE 'ENT-%'
    ),
    dedup AS (
        SELECT DISTINCT ON (u.origen, u.folio_key)
            u.origen,
            u.folio,
            u.tipo_documento,
            u.tecnico_id,
            u.tecnico_nombre,
            u.cliente_nombre,
            u.fecha_documento,
            u.es_entrenamiento,
            COALESCE(a.estatus_auditoria, 'PENDIENTE') AS estatus_auditoria,
            COALESCE(a.observaciones_falla, '') AS observaciones_falla,
            COALESCE(a.auditado_por, '') AS auditado_por,
            a.auditado_at,
            COALESCE(a.leido_tecnico, FALSE) AS leido_tecnico,
            a.leido_tecnico_at,
            u.sort_id
        FROM universo u
        LEFT JOIN auditoria_pdf_kpi a
          ON a.origen = u.origen AND UPPER(TRIM(a.folio)) = u.folio_key
        ORDER BY u.origen, u.folio_key, u.sort_id DESC, a.auditado_at DESC NULLS LAST
    )
    SELECT *
    FROM dedup
    ORDER BY fecha_documento DESC, sort_id DESC
    """


class KpiCalidadDesktopRepo:
    """Acceso directo PostgreSQL para el módulo Admin KPI Calidad PDF en Windows."""

    def __init__(self, db_conn=None) -> None:
        self._db = db_conn
        self._schema_ready = False

    def _get_pg_conn(self):
        if self._db is None:
            from database.connection import db_pool
            self._db = db_pool
        try:
            conn = self._db.get_connection()
            if not self._schema_ready:
                conn.autocommit = True
                asegurar_tabla_auditoria_kpi_sync(conn)
                conn.autocommit = False
                self._schema_ready = True
            return conn
        except Exception:
            return None

    def _put_pg_conn(self, conn) -> None:
        if conn is not None and self._db is not None:
            try:
                self._db.release_connection(conn)
            except Exception:
                pass

    def _cargar_universo_sync(self) -> List[Dict[str, Any]]:
        conn = self._get_pg_conn()
        if conn is None:
            return []
        try:
            with conn.cursor() as cur:
                cur.execute(sql_universo_documentos_kpi_pg())
                cols = [d[0] for d in cur.description]
                out: List[Dict[str, Any]] = []
                for row in cur.fetchall():
                    item = dict(zip(cols, row))
                    if hasattr(item.get("auditado_at"), "isoformat"):
                        item["auditado_at"] = item["auditado_at"].isoformat()
                    if hasattr(item.get("leido_tecnico_at"), "isoformat"):
                        item["leido_tecnico_at"] = item["leido_tecnico_at"].isoformat()
                    item["leido_tecnico"] = bool(item.get("leido_tecnico", False))
                    item["tipo_documento"] = normalizar_tipo_documento_kpi(item.get("folio"), item.get("tipo_documento"))
                    item["estatus_auditoria"] = normalizar_estatus_auditoria(item.get("estatus_auditoria"))
                    out.append(item)
                return deduplicar_documentos_kpi(out)
        finally:
            self._put_pg_conn(conn)

    def obtener_resumen(
        self,
        *,
        desde: str = "",
        hasta: str = "",
        tecnico: str = "",
        tipo: str = "",
    ) -> Dict[str, Any]:
        from services.api_client import api_client
        if api_client.should_use_api():
            resp = api_client.get(
                "/api/admin/kpi-calidad/resumen",
                params={"desde": desde, "hasta": hasta, "tecnico": tecnico, "tipo": tipo},
                timeout=(10.0, 35.0),
            )
            if getattr(resp, "status_code", 0) != 200:
                detail = ""
                try:
                    detail = str((resp.json() or {}).get("detail") or "")
                except Exception:
                    detail = str(getattr(resp, "text", "") or "")[:200]
                if getattr(resp, "status_code", 0) == 403:
                    raise PermissionError(detail or "Acceso denegado.")
                raise RuntimeError(detail or f"Error KPI Calidad (HTTP {getattr(resp, 'status_code', 0)})")
            return resp.json() or {}

        universo = self._cargar_universo_sync()
        filtrados = filtrar_documentos_kpi(universo, desde=desde, hasta=hasta, tecnico=tecnico, tipo=tipo)
        res = calcular_resumen_kpi(filtrados)
        res["tecnicos_disponibles"] = sorted(
            {str(r.get("tecnico_nombre") or "").strip() for r in universo if str(r.get("tecnico_nombre") or "").strip()},
            key=_norm_txt_tec,
        )
        return res

    def listar_documentos(
        self,
        *,
        desde: str = "",
        hasta: str = "",
        tecnico: str = "",
        tipo: str = "",
        estatus_auditoria: str = "",
        q: str = "",
        page: int = 1,
        limit: int = 35,
    ) -> Dict[str, Any]:
        from services.api_client import api_client
        if api_client.should_use_api():
            eff_limit = max(1, min(35, int(limit or 35)))
            resp = api_client.get(
                "/api/admin/kpi-calidad/documentos",
                params={
                    "desde": desde,
                    "hasta": hasta,
                    "tecnico": tecnico,
                    "tipo": tipo,
                    "estatus_auditoria": estatus_auditoria,
                    "q": q,
                    "page": max(1, int(page or 1)),
                    "limit": eff_limit,
                },
                timeout=(10.0, 35.0),
            )
            if getattr(resp, "status_code", 0) != 200:
                detail = ""
                try:
                    detail = str((resp.json() or {}).get("detail") or "")
                except Exception:
                    detail = str(getattr(resp, "text", "") or "")[:200]
                if getattr(resp, "status_code", 0) == 403:
                    raise PermissionError(detail or "Acceso denegado.")
                raise RuntimeError(detail or f"Error KPI Calidad (HTTP {getattr(resp, 'status_code', 0)})")
            return resp.json() or {}

        universo = self._cargar_universo_sync()
        para_kpi = filtrar_documentos_kpi(universo, desde=desde, hasta=hasta, tecnico=tecnico, tipo=tipo)
        resumen = calcular_resumen_kpi(para_kpi)
        resumen["tecnicos_disponibles"] = sorted(
            {str(r.get("tecnico_nombre") or "").strip() for r in universo if str(r.get("tecnico_nombre") or "").strip()},
            key=_norm_txt_tec,
        )

        filtrados = filtrar_documentos_kpi(
            para_kpi,
            estatus_auditoria=estatus_auditoria,
            q=q,
        )
        eff_limit = max(1, min(35, int(limit or 35)))
        total = len(filtrados)
        total_pages = max(1, (total + eff_limit - 1) // eff_limit)
        eff_page = max(1, min(int(page or 1), total_pages))
        start = (eff_page - 1) * eff_limit
        return {
            "items": filtrados[start : start + eff_limit],
            "total": total,
            "page": eff_page,
            "limit": eff_limit,
            "total_pages": total_pages,
            "resumen": resumen,
        }

    def evaluar_documento(
        self,
        *,
        origen: str,
        folio: str,
        tipo_documento: str = "",
        tecnico_id: Optional[int] = None,
        tecnico_nombre: str = "",
        cliente_nombre: str = "",
        fecha_documento: str = "",
        estatus_auditoria: str,
        observaciones_falla: str = "",
        auditado_por: str = "Administrador",
    ) -> Dict[str, Any]:
        est_norm, obs_norm = validar_evaluacion_kpi(estatus_auditoria, observaciones_falla)
        orig_norm = str(origen or "ORDEN").strip().upper()
        if orig_norm not in ("ORDEN", "INFORME"):
            orig_norm = "INFORME" if str(folio or "").strip().upper().startswith("INF-") else "ORDEN"
        fol_clean = str(folio or "").strip()
        if not fol_clean:
            raise ValueError("El folio del documento es obligatorio.")
        tipo_norm = normalizar_tipo_documento_kpi(fol_clean, tipo_documento)
        from services.api_client import api_client
        if api_client.should_use_api():
            resp = api_client.post(
                "/api/admin/kpi-calidad/evaluar",
                json_body={
                    "origen": orig_norm,
                    "folio": fol_clean,
                    "tipo_documento": tipo_norm,
                    "tecnico_id": tecnico_id,
                    "tecnico_nombre": str(tecnico_nombre or "").strip(),
                    "cliente_nombre": str(cliente_nombre or "").strip(),
                    "fecha_documento": str(fecha_documento or "")[:10],
                    "estatus_auditoria": est_norm,
                    "observaciones_falla": obs_norm if est_norm == ESTATUS_CON_FALLAS else (obs_norm or ""),
                },
                timeout=(10.0, 30.0),
            )
            if getattr(resp, "status_code", 0) != 200:
                detail = ""
                try:
                    detail = str((resp.json() or {}).get("detail") or "")
                except Exception:
                    detail = str(getattr(resp, "text", "") or "")[:200]
                if getattr(resp, "status_code", 0) == 400:
                    raise ValueError(detail or "Datos inválidos al evaluar PDF.")
                if getattr(resp, "status_code", 0) == 403:
                    raise PermissionError(detail or "Acceso denegado.")
                raise RuntimeError(detail or f"Error evaluando PDF (HTTP {getattr(resp, 'status_code', 0)})")
            return resp.json() or {}

        now_dt = ahora_mexico_naive()

        conn = self._get_pg_conn()
        if conn is None:
            raise RuntimeError("Sin conexión a PostgreSQL.")
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO auditoria_pdf_kpi (
                        origen, folio, tipo_documento, tecnico_id, tecnico_nombre,
                        cliente_nombre, fecha_documento, estatus_auditoria,
                        observaciones_falla, auditado_por, auditado_at,
                        leido_tecnico, leido_tecnico_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, FALSE, NULL)
                    ON CONFLICT (origen, folio) DO UPDATE SET
                        tipo_documento = EXCLUDED.tipo_documento,
                        tecnico_id = COALESCE(EXCLUDED.tecnico_id, auditoria_pdf_kpi.tecnico_id),
                        tecnico_nombre = COALESCE(NULLIF(EXCLUDED.tecnico_nombre, ''), auditoria_pdf_kpi.tecnico_nombre),
                        cliente_nombre = COALESCE(NULLIF(EXCLUDED.cliente_nombre, ''), auditoria_pdf_kpi.cliente_nombre),
                        fecha_documento = COALESCE(NULLIF(EXCLUDED.fecha_documento, ''), auditoria_pdf_kpi.fecha_documento),
                        estatus_auditoria = EXCLUDED.estatus_auditoria,
                        observaciones_falla = EXCLUDED.observaciones_falla,
                        auditado_por = EXCLUDED.auditado_por,
                        auditado_at = EXCLUDED.auditado_at,
                        leido_tecnico = FALSE,
                        leido_tecnico_at = NULL
                    """,
                    (
                        orig_norm,
                        fol_clean,
                        tipo_norm,
                        tecnico_id,
                        str(tecnico_nombre or "").strip(),
                        str(cliente_nombre or "").strip(),
                        str(fecha_documento or "")[:10],
                        est_norm,
                        obs_norm if est_norm == ESTATUS_CON_FALLAS else (obs_norm or ""),
                        str(auditado_por or "Administrador").strip(),
                        now_dt,
                    ),
                )
                conn.commit()
        finally:
            self._put_pg_conn(conn)

        return {
            "ok": True,
            "origen": orig_norm,
            "folio": fol_clean,
            "estatus_auditoria": est_norm,
            "observaciones_falla": obs_norm,
            "auditado_por": str(auditado_por or "Administrador").strip(),
            "auditado_at": now_dt.isoformat(),
            "leido_tecnico": False,
            "leido_tecnico_at": None,
        }

    def obtener_pdf_bytes(self, origen: str, folio: str) -> bytes:
        orig_norm = str(origen or "ORDEN").strip().upper()
        fol_clean = str(folio or "").strip()
        if not fol_clean:
            raise ValueError("Folio vacío.")

        from services.api_client import api_client
        if api_client.should_use_api():
            from urllib.parse import quote
            resp = api_client.get(
                f"/api/admin/kpi-calidad/pdf/{quote(orig_norm, safe='')}/{quote(fol_clean, safe='')}",
                timeout=(10.0, 40.0),
            )
            if getattr(resp, "status_code", 0) == 404:
                raise FileNotFoundError(f"PDF no disponible para {fol_clean}.")
            if getattr(resp, "status_code", 0) != 200:
                raise RuntimeError(f"Error descargando PDF KPI (HTTP {getattr(resp, 'status_code', 0)})")
            content = resp.content or b""
            if not content.startswith(b"%PDF"):
                raise RuntimeError(f"El servidor no devolvió un PDF válido para {fol_clean}.")
            return content

        conn = self._get_pg_conn()
        if conn is None:
            raise RuntimeError("Sin conexión a PostgreSQL.")
        try:
            with conn.cursor() as cur:
                if orig_norm == "INFORME" or fol_clean.upper().startswith("INF-"):
                    cur.execute(
                        "SELECT id, COALESCE(pdf_base64, '') FROM informes_servicio WHERE UPPER(TRIM(numero_informe)) = UPPER(TRIM(%s)) LIMIT 1",
                        (fol_clean,),
                    )
                    r = cur.fetchone()
                    if not r:
                        raise FileNotFoundError(f"Informe {fol_clean} no encontrado.")
                    b64 = str(r[1] or "").strip()
                    if b64:
                        raw = base64.b64decode(b64.split(",", 1)[-1].strip())
                        if raw.startswith(b"%PDF"):
                            return raw
                    from services.informe_ajuste_service import InformeAjusteDesktopRepo
                    pdf_bytes, _ = InformeAjusteDesktopRepo(self._db).obtener_pdf_bytes(int(r[0]))
                    return pdf_bytes

                cur.execute(
                    """
                    SELECT id, COALESCE(pdf_b64, pdf_base64, ''), COALESCE(pdf_path, '')
                    FROM ordenes_servicio
                    WHERE UPPER(TRIM(folio_os)) = UPPER(TRIM(%s))
                    LIMIT 1
                    """,
                    (fol_clean,),
                )
                r = cur.fetchone()
                if not r:
                    raise FileNotFoundError(f"Orden {fol_clean} no encontrada.")
                os_id, b64_raw, p_disk = int(r[0]), str(r[1] or "").strip(), str(r[2] or "").strip()
                if b64_raw:
                    raw = base64.b64decode(b64_raw.split(",", 1)[-1].strip())
                    if raw.startswith(b"%PDF"):
                        return raw
                if p_disk and os.path.exists(p_disk):
                    raw = Path(p_disk).read_bytes()
                    if raw.startswith(b"%PDF"):
                        return raw
                from services.pdf_router import PdfRouter
                gen_path = PdfRouter.regenerar_pdf(os_id, fol_clean, force=True)
                if gen_path and os.path.exists(gen_path):
                    return Path(gen_path).read_bytes()
                raise FileNotFoundError(f"No se encontró o pudo generar el PDF para {fol_clean}.")
        finally:
            self._put_pg_conn(conn)
