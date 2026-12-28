# -*- coding: utf-8 -*-
"""
control_recepcion_service.py — Lógica de negocio, RBAC, consultas ligeras y
exportación Excel (.xlsx) del módulo "Control de Recepción" (Servicios PESA v4.1.0).

Fuente única de verdad compartida entre:
  - Backend FastAPI (pesa_api/routers/control_recepcion.py)
  - Escritorio Windows PyQt6 (servicios_pesa/ui/widgets/control_recepcion_tab.py)
  - Pruebas automatizadas

Sin dependencias de PyQt6 (100% headless-safe para Linux/Render).
"""
from __future__ import annotations

import logging
import re
import threading
import unicodedata
from collections import OrderedDict
from datetime import date, datetime, timedelta
import uuid
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

# ── Zona horaria corporativa (America/Mexico_City) ────────────────────────────
try:
    from zoneinfo import ZoneInfo
    _TZ_MX = ZoneInfo("America/Mexico_City")
except Exception:
    _TZ_MX = None


def now_mexico_naive() -> datetime:
    """Retorna fecha/hora local de Ciudad de México (naive para TIMESTAMP PostgreSQL)."""
    if _TZ_MX is not None:
        return datetime.now(_TZ_MX).replace(tzinfo=None)
    return datetime.now()


def now_mexico_iso() -> str:
    """Retorna fecha/hora actual de Ciudad de México en formato ISO."""
    if _TZ_MX is not None:
        return datetime.now(_TZ_MX).isoformat(timespec="seconds")
    return datetime.now().isoformat(timespec="seconds")


def parsear_timestamp_mexico_naive(raw: Any) -> Optional[datetime]:
    """Convierte datetime/date/ISO-8601 a datetime naive en America/Mexico_City."""
    if raw is None:
        return None
    if isinstance(raw, datetime):
        if raw.tzinfo is not None and _TZ_MX is not None:
            return raw.astimezone(_TZ_MX).replace(tzinfo=None)
        return raw.replace(tzinfo=None) if raw.tzinfo is not None else raw
    if isinstance(raw, date):
        return datetime(raw.year, raw.month, raw.day, 0, 0, 0)
    s = str(raw).strip()
    if not s or s.lower() in ("none", "null", "nat"):
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is not None:
            if _TZ_MX is not None:
                dt = dt.astimezone(_TZ_MX)
            dt = dt.replace(tzinfo=None)
        return dt
    except ValueError:
        pass
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{2}):(\d{2})(?::(\d{2}))?)?", s)
    if m:
        return datetime(
            int(m.group(1)),
            int(m.group(2)),
            int(m.group(3)),
            int(m.group(4) or 0),
            int(m.group(5) or 0),
            int(m.group(6) or 0),
        )
    return None


def formatear_timestamp_mx(raw: Any) -> Optional[str]:
    """Formatea cualquier timestamp a 'YYYY-MM-DD HH:MM' en America/Mexico_City."""
    dt = parsear_timestamp_mexico_naive(raw)
    if dt is None:
        return None
    return dt.strftime("%Y-%m-%d %H:%M")


def normalizar_criterio_fecha(criterio: Any) -> str:
    """Normaliza criterio de fecha a 'creacion' | 'firmado' | 'servicio'."""
    s = _norm_txt(criterio)
    if s and ("serv" in s or "ejecuc" in s):
        return "servicio"
    if s and ("firm" in s or "real" in s or "cierre" in s or "conclus" in s):
        return "firmado"
    return "creacion"


# ── Helpers RBAC unificados ──────────────────────────────────────────────────
_ADMIN_ROLES_SET = frozenset({
    "admin", "administrador", "superadmin", "jefe", "gerente", "gerencia", "direccion",
})
_RECEPCION_ROLES_SET = frozenset({
    "recepcion", "recepcionista", "facturacion",
})
_LOGISTICA_ROLES_SET = frozenset({
    "logistica", "logistico", "jefe_logistica", "coordinacion_logistica",
})
_GLOBAL_ADMIN_USERNAMES = frozenset({"ivancolin1207"})


def _norm_txt(val: Any) -> str:
    s = str(val or "").strip().lower()
    if not s:
        return ""
    s = "".join(
        ch for ch in unicodedata.normalize("NFD", s)
        if unicodedata.category(ch) != "Mn"
    )
    return re.sub(r"\s+", " ", s).strip()


def _extract_role_tokens(rol_o_user: Any) -> tuple[str, list[str]]:
    """Extrae (username, lista_de_roles_normalizados) de un str o dict de usuario."""
    if not rol_o_user:
        return "", []
    if isinstance(rol_o_user, dict):
        username = str(rol_o_user.get("username") or rol_o_user.get("usuario") or "").strip().lower()
        raw_list: list[str] = []
        for k in ("role", "rol"):
            v = rol_o_user.get(k)
            if v:
                raw_list.append(str(v))
        roles_raw = rol_o_user.get("roles")
        if isinstance(roles_raw, str) and roles_raw.strip():
            s = roles_raw.strip()
            if s.startswith("["):
                try:
                    import json as _json
                    parsed = _json.loads(s)
                    if isinstance(parsed, list):
                        raw_list.extend(str(x) for x in parsed if x)
                except Exception:
                    raw_list.append(s)
            elif s.startswith("{"):
                raw_list.extend(p.strip().strip('"') for p in s.strip("{}").split(",") if p.strip())
            else:
                raw_list.extend(p.strip() for p in s.split(",") if p.strip())
        elif isinstance(roles_raw, (list, tuple, set)):
            raw_list.extend(str(x) for x in roles_raw if x)
        return username, [_norm_txt(r) for r in raw_list if _norm_txt(r)]
    if not isinstance(rol_o_user, (str, list, tuple, set)):
        username = str(getattr(rol_o_user, "username", "") or getattr(rol_o_user, "usuario", "") or "").strip().lower()
        raw_list = []
        for attr in ("role", "rol"):
            v = getattr(rol_o_user, attr, None)
            if v:
                raw_list.append(str(v))
        roles_attr = getattr(rol_o_user, "roles", None)
        if isinstance(roles_attr, (list, tuple, set)):
            raw_list.extend(str(x) for x in roles_attr if x)
        if username or raw_list:
            return username, [_norm_txt(r) for r in raw_list if _norm_txt(r)]
    if isinstance(rol_o_user, (list, tuple, set)):
        return "", [_norm_txt(r) for r in rol_o_user if _norm_txt(r)]
    tok = _norm_txt(rol_o_user)
    return "", ([tok] if tok else [])


def es_admin(rol_o_user: Any) -> bool:
    """True para {'admin', 'administrador', 'superadmin', 'jefe', 'gerente'} (sin distinción de acentos)."""
    username, tokens = _extract_role_tokens(rol_o_user)
    if username in _GLOBAL_ADMIN_USERNAMES:
        return True
    return any(t in _ADMIN_ROLES_SET or "admin" in t for t in tokens)


def es_recepcion(rol_o_user: Any) -> bool:
    """True para {'recepcion', 'recepción', 'recepcionista', 'facturacion', 'facturación'}."""
    _, tokens = _extract_role_tokens(rol_o_user)
    return any(t in _RECEPCION_ROLES_SET or "recepcion" in t or "facturacion" in t for t in tokens)


def es_logistica(rol_o_user: Any) -> bool:
    """True para roles de Logística."""
    _, tokens = _extract_role_tokens(rol_o_user)
    return any(t in _LOGISTICA_ROLES_SET or "logist" in t for t in tokens)


def puede_ver_control_recepcion(rol_o_user: Any) -> bool:
    """Únicamente ADMIN y RECEPCION pueden ver y operar Control de Recepción."""
    return es_admin(rol_o_user) or es_recepcion(rol_o_user)


def puede_descargar_recepcion(rol_o_user: Any) -> bool:
    """ADMIN, RECEPCION y LOGISTICA pueden descargar PDFs y lotes ZIP desde Recepción."""
    return es_admin(rol_o_user) or es_recepcion(rol_o_user) or es_logistica(rol_o_user)


# ── DDL idempotente (PostgreSQL y SQLite) ─────────────────────────────────────
DDL_CONTROL_RECEPCION_PG = """
CREATE TABLE IF NOT EXISTS control_recepcion (
    grupo_key             TEXT PRIMARY KEY,
    factura_estatus       TEXT DEFAULT 'PENDIENTE',
    certificado_bs        TEXT,
    confirmacion_os       BOOLEAN DEFAULT FALSE,
    confirmacion_os_por   TEXT,
    confirmacion_os_fecha TIMESTAMP,
    check_escaneada_manual BOOLEAN,
    notas_recepcion       TEXT,
    updated_at            TIMESTAMP DEFAULT NOW(),
    updated_by            TEXT
)
"""

DDL_CONTROL_RECEPCION_IDX_PG = (
    "CREATE INDEX IF NOT EXISTS idx_control_recepcion_updated_at ON control_recepcion (updated_at DESC)"
)

DDL_CONTROL_RECEPCION_SQLITE = """
CREATE TABLE IF NOT EXISTS control_recepcion (
    grupo_key              TEXT PRIMARY KEY,
    factura_estatus        TEXT DEFAULT 'PENDIENTE',
    certificado_bs         TEXT,
    confirmacion_os        INTEGER DEFAULT 0,
    confirmacion_os_por    TEXT,
    confirmacion_os_fecha  TEXT,
    check_escaneada_manual INTEGER,
    notas_recepcion        TEXT,
    updated_at             TEXT,
    updated_by             TEXT
)
"""

DDL_RECEPCION_DESCARGAS_PG = """
CREATE TABLE IF NOT EXISTS recepcion_descargas (
    id SERIAL PRIMARY KEY,
    folio TEXT NOT NULL,
    grupo_key TEXT,
    tipo_descarga TEXT NOT NULL DEFAULT 'PDF',
    descargado_por TEXT NOT NULL,
    descargado_por_rol TEXT,
    descargado_at TIMESTAMP NOT NULL,
    evento_uuid TEXT,
    empresa TEXT,
    servicio TEXT,
    id_instrumento TEXT,
    cca_anotado TEXT,
    nombre_archivo TEXT,
    folios_resumen TEXT,
    cantidad_archivos INTEGER NOT NULL DEFAULT 1
)
"""

DDL_RECEPCION_DESCARGAS_MIGRATE_PG = (
    "ALTER TABLE recepcion_descargas ADD COLUMN IF NOT EXISTS evento_uuid TEXT",
    "ALTER TABLE recepcion_descargas ADD COLUMN IF NOT EXISTS empresa TEXT",
    "ALTER TABLE recepcion_descargas ADD COLUMN IF NOT EXISTS servicio TEXT",
    "ALTER TABLE recepcion_descargas ADD COLUMN IF NOT EXISTS id_instrumento TEXT",
    "ALTER TABLE recepcion_descargas ADD COLUMN IF NOT EXISTS cca_anotado TEXT",
    "ALTER TABLE recepcion_descargas ADD COLUMN IF NOT EXISTS nombre_archivo TEXT",
    "ALTER TABLE recepcion_descargas ADD COLUMN IF NOT EXISTS folios_resumen TEXT",
    "ALTER TABLE recepcion_descargas ADD COLUMN IF NOT EXISTS cantidad_archivos INTEGER NOT NULL DEFAULT 1",
    "CREATE INDEX IF NOT EXISTS idx_recepcion_descargas_folio ON recepcion_descargas(folio, descargado_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_recepcion_descargas_grupo ON recepcion_descargas(grupo_key, descargado_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_recepcion_descargas_fecha ON recepcion_descargas(descargado_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_recepcion_descargas_evento ON recepcion_descargas(evento_uuid)",
)

DDL_RECEPCION_DESCARGAS_IDX_FOLIO_PG = (
    "CREATE INDEX IF NOT EXISTS idx_recepcion_descargas_folio ON recepcion_descargas(folio, descargado_at DESC)"
)

DDL_RECEPCION_DESCARGAS_IDX_GRUPO_PG = (
    "CREATE INDEX IF NOT EXISTS idx_recepcion_descargas_grupo ON recepcion_descargas(grupo_key, descargado_at DESC)"
)

DDL_RECEPCION_DESCARGAS_SQLITE = """
CREATE TABLE IF NOT EXISTS recepcion_descargas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    folio TEXT NOT NULL,
    grupo_key TEXT,
    tipo_descarga TEXT NOT NULL DEFAULT 'PDF',
    descargado_por TEXT NOT NULL,
    descargado_por_rol TEXT,
    descargado_at TEXT NOT NULL,
    evento_uuid TEXT,
    empresa TEXT,
    servicio TEXT,
    id_instrumento TEXT,
    cca_anotado TEXT,
    nombre_archivo TEXT,
    folios_resumen TEXT,
    cantidad_archivos INTEGER NOT NULL DEFAULT 1
)
"""

SQL_BACKFILL_RECEPCION_DESCARGAS_PG = """
UPDATE recepcion_descargas rd
SET
    empresa = COALESCE(
        NULLIF(TRIM(rd.empresa), ''),
        src.empresa,
        CASE WHEN UPPER(TRIM(COALESCE(rd.tipo_descarga, ''))) = 'EXCEL' THEN 'Control de Recepción' ELSE '' END
    ),
    servicio = COALESCE(NULLIF(TRIM(rd.servicio), ''), src.servicio, ''),
    id_instrumento = COALESCE(NULLIF(TRIM(rd.id_instrumento), ''), src.id_instrumento, ''),
    cca_anotado = COALESCE(NULLIF(TRIM(rd.cca_anotado), ''), src.cca_anotado, ''),
    folios_resumen = COALESCE(NULLIF(TRIM(rd.folios_resumen), ''), NULLIF(TRIM(rd.folio), '')),
    nombre_archivo = COALESCE(
        NULLIF(TRIM(rd.nombre_archivo), ''),
        CASE WHEN UPPER(TRIM(COALESCE(rd.tipo_descarga, 'PDF'))) = 'PDF' AND COALESCE(TRIM(rd.folio), '') <> ''
             THEN TRIM(rd.folio) || '.pdf'
             ELSE NULL END
    )
FROM (
    SELECT DISTINCT ON (UPPER(TRIM(os.folio_os)))
        UPPER(TRIM(os.folio_os)) AS f_key,
        COALESCE(
            cl.razon_social,
            CASE WHEN (os.folio_os ILIKE 'OSOCC-%' OR os.folio_os ILIKE 'OSOI-%' OR os.folio_os ILIKE 'OSOCS-%')
                 THEN COALESCE(os.ubicacion, 'Stock / Taller Básculas PESA')
                 ELSE 'Sin cliente' END
        ) AS empresa,
        COALESCE(ts.nombre, os.tipo_servicio, '') AS servicio,
        COALESCE(os.id_equipo, '') AS id_instrumento,
        COALESCE(os.numero_cca, '') AS cca_anotado
    FROM ordenes_servicio os
    LEFT JOIN cat_clientes cl ON os.id_cliente = cl.id
    LEFT JOIN cat_tipo_servicio ts ON os.id_tipo_servicio = ts.id
    WHERE COALESCE(TRIM(os.folio_os), '') <> ''
    ORDER BY UPPER(TRIM(os.folio_os)), os.id DESC
) src
WHERE (rd.empresa IS NULL OR TRIM(rd.empresa) = '')
  AND UPPER(TRIM(COALESCE(rd.folio, ''))) = src.f_key
"""

SQL_BACKFILL_RECEPCION_DESCARGAS_REST_PG = """
UPDATE recepcion_descargas
SET
    empresa = COALESCE(
        NULLIF(TRIM(empresa), ''),
        CASE WHEN UPPER(TRIM(COALESCE(tipo_descarga, ''))) = 'EXCEL' THEN 'Control de Recepción' ELSE '' END
    ),
    folios_resumen = COALESCE(NULLIF(TRIM(folios_resumen), ''), NULLIF(TRIM(folio), ''))
WHERE empresa IS NULL OR folios_resumen IS NULL
"""


def asegurar_migracion_recepcion_descargas_sqlite(conn) -> None:
    """Migración idempotente + backfill de recepcion_descargas para SQLite."""
    cur = conn.cursor()
    cur.execute(DDL_RECEPCION_DESCARGAS_SQLITE)
    cols_info = cur.execute("PRAGMA table_info(recepcion_descargas)").fetchall()
    existing_cols = {str(r[1]).strip().lower() for r in cols_info}
    add_cols = (
        ("evento_uuid", "TEXT"),
        ("empresa", "TEXT"),
        ("servicio", "TEXT"),
        ("id_instrumento", "TEXT"),
        ("cca_anotado", "TEXT"),
        ("nombre_archivo", "TEXT"),
        ("folios_resumen", "TEXT"),
        ("cantidad_archivos", "INTEGER NOT NULL DEFAULT 1"),
    )
    for col_name, col_def in add_cols:
        if col_name not in existing_cols:
            cur.execute(f"ALTER TABLE recepcion_descargas ADD COLUMN {col_name} {col_def}")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_recepcion_descargas_folio ON recepcion_descargas(folio, descargado_at DESC)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_recepcion_descargas_grupo ON recepcion_descargas(grupo_key, descargado_at DESC)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_recepcion_descargas_fecha ON recepcion_descargas(descargado_at DESC)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_recepcion_descargas_evento ON recepcion_descargas(evento_uuid)")

    has_ord = cur.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ordenes_servicio'"
    ).fetchone()
    if has_ord:
        ord_cols = {
            str(r[1]).strip().lower()
            for r in cur.execute("PRAGMA table_info(ordenes_servicio)").fetchall()
        }
        emp_expr = "COALESCE(cliente_nombre, '')" if "cliente_nombre" in ord_cols else "''"
        if "empresa" in ord_cols:
            emp_expr = "COALESCE(empresa, '')"
        srv_expr = "COALESCE(tipo_servicio, '')" if "tipo_servicio" in ord_cols else "''"
        eq_expr = "COALESCE(id_equipo, '')" if "id_equipo" in ord_cols else "''"
        cca_expr = "COALESCE(numero_cca, '')" if "numero_cca" in ord_cols else "''"
        order_clause = "ORDER BY os.id DESC" if "id" in ord_cols else "ORDER BY os.rowid DESC"
        cur.execute(
            f"""
            UPDATE recepcion_descargas
            SET
                empresa = COALESCE(
                    NULLIF(TRIM(empresa), ''),
                    (SELECT {emp_expr} FROM ordenes_servicio os WHERE UPPER(TRIM(os.folio_os)) = UPPER(TRIM(recepcion_descargas.folio)) {order_clause} LIMIT 1),
                    CASE WHEN UPPER(TRIM(COALESCE(tipo_descarga, ''))) = 'EXCEL' THEN 'Control de Recepción' ELSE '' END
                ),
                servicio = COALESCE(
                    NULLIF(TRIM(servicio), ''),
                    (SELECT {srv_expr} FROM ordenes_servicio os WHERE UPPER(TRIM(os.folio_os)) = UPPER(TRIM(recepcion_descargas.folio)) {order_clause} LIMIT 1),
                    ''
                ),
                id_instrumento = COALESCE(
                    NULLIF(TRIM(id_instrumento), ''),
                    (SELECT {eq_expr} FROM ordenes_servicio os WHERE UPPER(TRIM(os.folio_os)) = UPPER(TRIM(recepcion_descargas.folio)) {order_clause} LIMIT 1),
                    ''
                ),
                cca_anotado = COALESCE(
                    NULLIF(TRIM(cca_anotado), ''),
                    (SELECT {cca_expr} FROM ordenes_servicio os WHERE UPPER(TRIM(os.folio_os)) = UPPER(TRIM(recepcion_descargas.folio)) {order_clause} LIMIT 1),
                    ''
                ),
                evento_uuid = COALESCE(
                    NULLIF(TRIM(evento_uuid), ''),
                    'legacy-' || COALESCE(CAST(id AS TEXT), CAST(rowid AS TEXT))
                ),
                folios_resumen = COALESCE(NULLIF(TRIM(folios_resumen), ''), NULLIF(TRIM(folio), '')),
                nombre_archivo = COALESCE(
                    NULLIF(TRIM(nombre_archivo), ''),
                    CASE WHEN UPPER(TRIM(COALESCE(tipo_descarga, 'PDF'))) = 'PDF' AND COALESCE(TRIM(folio), '') <> ''
                         THEN TRIM(folio) || '.pdf'
                         ELSE NULL END
                )
            WHERE evento_uuid IS NULL
               OR TRIM(evento_uuid) = ''
               OR empresa IS NULL
               OR TRIM(empresa) = ''
               OR folios_resumen IS NULL
            """
        )
    cur.execute(
        """
        UPDATE recepcion_descargas
        SET
            evento_uuid = COALESCE(NULLIF(TRIM(evento_uuid), ''), 'legacy-' || COALESCE(CAST(id AS TEXT), CAST(rowid AS TEXT))),
            folios_resumen = COALESCE(NULLIF(TRIM(folios_resumen), ''), NULLIF(TRIM(folio), '')),
            empresa = COALESCE(
                NULLIF(TRIM(empresa), ''),
                CASE WHEN UPPER(TRIM(COALESCE(tipo_descarga, ''))) = 'EXCEL' THEN 'Control de Recepción' ELSE '' END
            )
        WHERE evento_uuid IS NULL OR TRIM(evento_uuid) = '' OR folios_resumen IS NULL
        """
    )
    conn.commit()

DDL_FECHAS_TRAZABILIDAD_PG = (
    "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS creado_formato_at TIMESTAMP",
    "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS creado_por TEXT",
    "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS firmado_at TIMESTAMP",
    "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS fecha_servicio DATE",
    "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS fecha_conclusion TIMESTAMP",
    "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS fecha_servicio_origen TEXT DEFAULT 'AUTO'",
    "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS fecha_servicio_ajustada_por TEXT",
    "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS fecha_servicio_ajustada_at TIMESTAMP",
    "ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS fecha_servicio_motivo_ajuste TEXT",
    "CREATE INDEX IF NOT EXISTS idx_ordenes_creado_formato_at ON ordenes_servicio (creado_formato_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_ordenes_firmado_at ON ordenes_servicio (firmado_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_ordenes_fecha_servicio ON ordenes_servicio (fecha_servicio DESC)",
    "CREATE INDEX IF NOT EXISTS idx_ordenes_fecha_conclusion ON ordenes_servicio (fecha_conclusion DESC)",
)

SQL_BACKFILL_CREADO_PG = """
UPDATE ordenes_servicio
SET creado_formato_at = COALESCE(creado_formato_at, created_at, fecha::timestamp, NOW())
WHERE creado_formato_at IS NULL
"""

SQL_BACKFILL_CREADO_FALLBACK_PG = """
UPDATE ordenes_servicio
SET creado_formato_at = COALESCE(creado_formato_at, fecha::timestamp, NOW())
WHERE creado_formato_at IS NULL
"""

SQL_BACKFILL_FIRMADO_PG = """
UPDATE ordenes_servicio
SET firmado_at = COALESCE(fecha_cierre, updated_at, fecha::timestamp)
WHERE firmado_at IS NULL
  AND COALESCE(pendiente_firma, FALSE) = FALSE
  AND UPPER(TRIM(COALESCE(estado, ''))) NOT IN ('CANCELADA', 'CANCELADO', 'NO_UTILIZADA', 'ELIMINADO', 'ELIMINADA', 'PENDIENTE_FIRMA')
  AND UPPER(TRIM(COALESCE(estatus, ''))) NOT IN ('CANCELADA', 'CANCELADO', 'NO_UTILIZADA', 'ELIMINADO', 'ELIMINADA', 'PENDIENTE_FIRMA')
  AND (
        UPPER(TRIM(COALESCE(estado, ''))) IN ('CERRADO', 'CERRADA', 'COMPLETADA', 'COMPLETADA_DIGITAL', 'COMPLETADA_FISICA', 'ESCANEADA', 'FIRMADA', 'TERMINADA', 'FINALIZADA')
     OR UPPER(TRIM(COALESCE(estatus, ''))) IN ('CERRADO', 'CERRADA', 'COMPLETADA', 'COMPLETADO', 'FIRMADA', 'TERMINADA')
     OR COALESCE(has_pdf, FALSE) = TRUE
     OR COALESCE(pdf_generado, FALSE) = TRUE
     OR pdf_b64 IS NOT NULL
     OR pdf_base64 IS NOT NULL
  )
"""

SQL_BACKFILL_FECHA_SERVICIO_PG = """
UPDATE ordenes_servicio
SET fecha_servicio = COALESCE(fecha_servicio, fecha, creado_formato_at::date, created_at::date),
    fecha_servicio_origen = CASE
        WHEN COALESCE(NULLIF(TRIM(fecha_servicio_origen), ''), 'AUTO') = 'AUTO' THEN 'HISTORICO'
        ELSE fecha_servicio_origen
    END
WHERE fecha_servicio IS NULL
"""

SQL_BACKFILL_FECHA_SERVICIO_FALLBACK_PG = """
UPDATE ordenes_servicio
SET fecha_servicio = COALESCE(fecha_servicio, fecha, creado_formato_at::date),
    fecha_servicio_origen = CASE
        WHEN COALESCE(NULLIF(TRIM(fecha_servicio_origen), ''), 'AUTO') = 'AUTO' THEN 'HISTORICO'
        ELSE fecha_servicio_origen
    END
WHERE fecha_servicio IS NULL
"""

SQL_BACKFILL_FECHA_CONCLUSION_PG = """
UPDATE ordenes_servicio
SET fecha_conclusion = firmado_at
WHERE fecha_conclusion IS NULL
  AND firmado_at IS NOT NULL
"""


def asegurar_schema_fechas_sqlite(conn) -> None:
    """Migración idempotente + backfill de doble fecha metrológica en SQLite (pruebas)."""
    if conn is None:
        return
    cur = conn.cursor()
    for tbl in ("ordenes_servicio", "ordenes"):
        exists = cur.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (tbl,),
        ).fetchone()
        if not exists:
            continue
        cols = {
            str(r[1]).strip().lower()
            for r in cur.execute(f"PRAGMA table_info({tbl})").fetchall()
        }
        for cname, cdef in (
            ("creado_formato_at", "TEXT"),
            ("creado_por", "TEXT"),
            ("firmado_at", "TEXT"),
            ("fecha_servicio", "TEXT"),
            ("fecha_conclusion", "TEXT"),
            ("fecha_servicio_origen", "TEXT DEFAULT 'AUTO'"),
            ("fecha_servicio_ajustada_por", "TEXT"),
            ("fecha_servicio_ajustada_at", "TEXT"),
            ("fecha_servicio_motivo_ajuste", "TEXT"),
        ):
            if cname not in cols:
                cur.execute(f"ALTER TABLE {tbl} ADD COLUMN {cname} {cdef}")
        cur.execute(f"CREATE INDEX IF NOT EXISTS idx_{tbl}_fecha_servicio ON {tbl}(fecha_servicio)")
        cur.execute(f"CREATE INDEX IF NOT EXISTS idx_{tbl}_fecha_conclusion ON {tbl}(fecha_conclusion)")
        cur.execute(
            f"""
            UPDATE {tbl}
            SET fecha_servicio = COALESCE(NULLIF(TRIM(fecha_servicio), ''), NULLIF(TRIM(fecha), ''), substr(COALESCE(creado_formato_at, ''), 1, 10)),
                fecha_servicio_origen = COALESCE(NULLIF(TRIM(fecha_servicio_origen), ''), 'HISTORICO')
            WHERE fecha_servicio IS NULL OR TRIM(fecha_servicio) = ''
            """
        )
        cur.execute(
            f"""
            UPDATE {tbl}
            SET fecha_conclusion = firmado_at
            WHERE (fecha_conclusion IS NULL OR TRIM(fecha_conclusion) = '')
              AND firmado_at IS NOT NULL AND TRIM(firmado_at) <> ''
            """
        )
    try:
        conn.commit()
    except Exception:
        pass

# ── Reglas de Certificado de B&S y Etiquetas ──────────────────────────────────
_MESES_ES = (
    "ene", "feb", "mar", "abr", "may", "jun",
    "jul", "ago", "sep", "oct", "nov", "dic",
)

_CERRADAS_SET = frozenset({
    "CERRADO", "CERRADA", "COMPLETADA", "COMPLETADA_DIGITAL",
    "COMPLETADA_FISICA", "ESCANEADA", "FIRMADA", "TERMINADA",
})
_CANCELADAS_SET = frozenset({"CANCELADA", "CANCELADO", "NO_UTILIZADA"})


def formatear_fecha_corta_es(fecha_raw: Any) -> str:
    """Convierte '2026-11-30' / date -> '30-nov'."""
    if not fecha_raw:
        return "—"
    if isinstance(fecha_raw, datetime):
        d = fecha_raw.date()
    elif isinstance(fecha_raw, date):
        d = fecha_raw
    else:
        s = str(fecha_raw).strip().split("T")[0].split(" ")[0]
        m = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", s)
        if not m:
            return s or "—"
        try:
            d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return s
    return f"{d.day:02d}-{_MESES_ES[d.month - 1]}"


def normalizar_fecha_iso(fecha_raw: Any) -> str:
    """Convierte cualquier representación de fecha a 'YYYY-MM-DD'."""
    if not fecha_raw:
        return ""
    if isinstance(fecha_raw, datetime):
        return fecha_raw.date().isoformat()
    if isinstance(fecha_raw, date):
        return fecha_raw.isoformat()
    s = str(fecha_raw).strip()
    if "T" in s:
        s = s.split("T")[0]
    if " " in s:
        s = s.split(" ")[0]
    return s


def formatear_fecha_hora_corta_es(raw: Any) -> str:
    """Convierte '2026-12-06 18:15' -> '06-dic 18:15' (o '06-dic' si es solo fecha)."""
    if raw is None:
        return "—"
    raw_str = str(raw).strip()
    if not raw_str:
        return "—"
    dt = parsear_timestamp_mexico_naive(raw)
    if dt is None:
        return formatear_fecha_corta_es(raw)
    fecha_corta = f"{dt.day:02d}-{_MESES_ES[dt.month - 1]}"
    has_time = (":" in raw_str) or isinstance(raw, datetime)
    if not has_time and dt.hour == 0 and dt.minute == 0:
        return fecha_corta
    return f"{fecha_corta} {dt.strftime('%H:%M')}"


def resolver_doble_fecha_pdf(
    data: Any,
    *,
    digital: bool = False,
    modo_preview_sin_firma: bool = False,
) -> dict[str, Any]:
    """
    Resuelve de forma unificada para todos los generadores PDF:
      - `servicio_iso`: fecha real de servicio ('YYYY-MM-DD'), priorizando `fecha_servicio`
        y sin tomar nunca `fecha_cierre` / `firmado_at`.
      - `conclusion_iso`: fecha de conclusión ('YYYY-MM-DD') o `'Pendiente de firma'`.
      - `conclusion_stamp`: sello `'Firmado el YYYY-MM-DD HH:MM'` cuando el cliente firmó
        (nunca en vista previa sin firma ni en PENDIENTE_FIRMA).
    """
    import json as _json_rf

    d = dict(data) if isinstance(data, dict) else (dict(data) if hasattr(data, "keys") else {})
    dt_raw = d.get("datos_tecnicos_json")
    dt: dict[str, Any] = {}
    if isinstance(dt_raw, dict):
        dt = dt_raw
    elif isinstance(dt_raw, str) and dt_raw.strip().startswith("{"):
        try:
            dec = _json_rf.loads(dt_raw)
            if isinstance(dec, dict):
                dt = dec
        except Exception:
            dt = {}

    serv_iso = ""
    for src in (d, dt):
        for campo in ("fecha_servicio", "fecha", "fecha_ejecucion"):
            val = src.get(campo)
            cand = normalizar_fecha_iso(val)
            if cand and re.match(r"^\d{4}-\d{2}-\d{2}$", cand):
                serv_iso = cand
                break
            dt_cand = parsear_timestamp_mexico_naive(val)
            if dt_cand is not None:
                serv_iso = dt_cand.date().isoformat()
                break
        if serv_iso:
            break

    if not serv_iso and digital:
        serv_iso = now_mexico_naive().date().isoformat()

    serv_dmy = ""
    if serv_iso:
        try:
            serv_dmy = date.fromisoformat(serv_iso[:10]).strftime("%d / %m / %Y")
        except ValueError:
            serv_dmy = serv_iso

    is_preview = bool(modo_preview_sin_firma or d.get("modo_preview_sin_firma"))
    est_up = f"{d.get('estado') or ''} {d.get('estatus') or ''}".strip().upper()
    is_pend = bool(d.get("pendiente_firma")) or ("PENDIENTE_FIRMA" in est_up) or ("PENDIENTE FIRMA" in est_up)

    has_cli_sig = False
    for src in (d, dt):
        for ksig in ("firma_cliente", "firma_cliente_b64", "firma_cliente_base64", "firma_receptor_b64"):
            v = str(src.get(ksig) or "").strip()
            if len(v) >= 20:
                has_cli_sig = True
                break
        if has_cli_sig:
            break

    conc_dt: Optional[datetime] = None
    if not is_preview and not is_pend:
        for src in (d, dt):
            for kf in ("fecha_conclusion", "firmado_at"):
                v = src.get(kf)
                if v:
                    conc_dt = parsear_timestamp_mexico_naive(v)
                    if conc_dt is not None:
                        break
            if conc_dt is not None:
                break
        if conc_dt is None and (has_cli_sig or any(k in est_up for k in ("CERRAD", "COMPLET", "FIRMAD", "ESCANEAD", "TERMINAD"))):
            fc = d.get("fecha_cierre") or dt.get("fecha_cierre")
            if fc:
                conc_dt = parsear_timestamp_mexico_naive(fc)

    if conc_dt is not None:
        conc_iso = conc_dt.date().isoformat()
        conc_dmy = conc_dt.strftime("%d / %m / %Y")
        conc_stamp = f"Firmado el {conc_dt.strftime('%Y-%m-%d %H:%M')}"
        signed = True
    else:
        conc_iso = "Pendiente de firma"
        conc_dmy = "Pendiente de firma"
        conc_stamp = ""
        signed = False

    return {
        "servicio_iso": serv_iso,
        "servicio_dmy": serv_dmy,
        "conclusion_iso": conc_iso,
        "conclusion_dmy": conc_dmy,
        "conclusion_stamp": conc_stamp,
        "signed": signed,
        "is_preview": is_preview,
    }


def calcular_resumen_fechas(
    creado_at: Any,
    firmado_at: Any,
    *,
    fecha_servicio: Any = None,
    fecha_conclusion: Any = None,
    estado: Any = None,
    pendiente_firma: Any = None,
    fecha_servicio_origen: Any = None,
    fecha_servicio_ajustada_por: Any = None,
    fecha_servicio_ajustada_at: Any = None,
    fecha_servicio_motivo_ajuste: Any = None,
    hoy_ref: Optional[date] = None,
) -> dict[str, Any]:
    """
    Calcula marcas limpias en America/Mexico_City y trazabilidad de:
      - Creación del Formato vs. Realización/Firma
      - Doble Fecha Metrológica (`fecha_servicio` y `fecha_conclusion`)
    """
    creado_dt = parsear_timestamp_mexico_naive(creado_at)
    conc_raw = fecha_conclusion if fecha_conclusion not in (None, "") else firmado_at
    firmado_dt = parsear_timestamp_mexico_naive(conc_raw)
    creado_str = creado_dt.strftime("%Y-%m-%d %H:%M") if creado_dt else None
    firmado_str = firmado_dt.strftime("%Y-%m-%d %H:%M") if firmado_dt else None

    serv_iso = normalizar_fecha_iso(fecha_servicio)
    if not serv_iso and creado_dt is not None:
        serv_iso = creado_dt.date().isoformat()
    serv_date: Optional[date] = None
    if serv_iso:
        try:
            serv_date = date.fromisoformat(serv_iso[:10])
        except ValueError:
            serv_date = None
    serv_corta = formatear_fecha_corta_es(serv_iso) if serv_iso else "—"

    est_up = str(estado or "").strip().upper()
    es_pend_firma = bool(pendiente_firma) or ("PENDIENTE_FIRMA" in est_up) or ("PENDIENTE FIRMA" in est_up)

    if firmado_dt is not None:
        dias_diff = max(0, (firmado_dt.date() - creado_dt.date()).days) if creado_dt else 0
        diff_serv_firma = max(0, (firmado_dt.date() - serv_date).days) if serv_date else dias_diff
        dias_pend = 0
        if diff_serv_firma == 0:
            etiqueta = "Mismo día"
            chip_corto = "Mismo día"
            nivel = "mismo_dia"
        elif diff_serv_firma == 1:
            etiqueta = "+1 día"
            chip_corto = "+1d"
            nivel = "diferido"
        else:
            etiqueta = f"+{diff_serv_firma} días"
            chip_corto = f"+{diff_serv_firma}d"
            nivel = "diferido"
    else:
        dias_diff = None
        diff_serv_firma = None
        ref_dt_base = serv_date or (creado_dt.date() if creado_dt else None)
        hoy = hoy_ref or now_mexico_naive().date()
        dias_pend = max(0, (hoy - ref_dt_base).days) if ref_dt_base else 0
        if es_pend_firma:
            etiqueta = "Pend. firma" if dias_pend <= 1 else f"Pend. firma · +{dias_pend}d"
            chip_corto = "Pend. firma" if dias_pend <= 1 else f"+{dias_pend}d"
            nivel = "pendiente_firma"
        elif dias_pend >= 2:
            etiqueta = f"Pendiente · +{dias_pend}d"
            chip_corto = f"+{dias_pend}d"
            nivel = "retraso"
        else:
            etiqueta = "Sin firmar"
            chip_corto = "Sin firmar"
            nivel = "pendiente"

    conc_fecha = firmado_dt.date().isoformat() if firmado_dt else ""
    conc_hora = firmado_dt.strftime("%H:%M") if firmado_dt else ""
    conc_corta = formatear_fecha_corta_es(conc_fecha) if conc_fecha else "—"

    adj_por = str(fecha_servicio_ajustada_por or "").strip()
    adj_at_str = formatear_timestamp_mx(fecha_servicio_ajustada_at)
    adj_motivo = str(fecha_servicio_motivo_ajuste or "").strip()

    if serv_iso and firmado_str:
        tt_doble = f"Servicio realizado el {serv_iso} · Firmado por cliente el {firmado_str}"
    elif serv_iso and es_pend_firma:
        tt_doble = f"Servicio realizado el {serv_iso} · Pendiente de firma del cliente"
    elif serv_iso:
        tt_doble = f"Fecha de servicio: {serv_iso} · Sin firmar"
    elif firmado_str:
        tt_doble = f"Firmado por cliente el {firmado_str}"
    else:
        tt_doble = ""
    if adj_por:
        det_adj = f"Fecha ajustada por {adj_por}"
        if adj_at_str:
            det_adj += f" ({adj_at_str})"
        if adj_motivo:
            det_adj += f": {adj_motivo}"
        tt_doble = f"{tt_doble}\n{det_adj}" if tt_doble else det_adj

    return {
        "creado_at": creado_str,
        "firmado_at": firmado_str,
        "creado_fecha": creado_dt.date().isoformat() if creado_dt else "",
        "creado_hora": creado_dt.strftime("%H:%M") if creado_dt else "",
        "firmado_fecha": conc_fecha,
        "firmado_hora": conc_hora,
        "fecha_servicio": serv_iso,
        "fecha_servicio_corta": serv_corta,
        "fecha_conclusion": firmado_str,
        "fecha_conclusion_fecha": conc_fecha,
        "fecha_conclusion_hora": conc_hora,
        "fecha_conclusion_corta": conc_corta,
        "diferencia_dias_firma": diff_serv_firma,
        "es_pendiente_firma": es_pend_firma,
        "fecha_servicio_origen": str(fecha_servicio_origen or "").strip() or None,
        "fecha_servicio_ajustada_por": adj_por or None,
        "fecha_servicio_ajustada_at": adj_at_str,
        "fecha_servicio_motivo_ajuste": adj_motivo or None,
        "tooltip_doble_fecha": tt_doble,
        "dias_diferencia": dias_diff,
        "dias_pendiente": dias_pend,
        "etiqueta_delta": etiqueta,
        "chip_corto": chip_corto,
        "nivel": nivel,
    }


def requiere_certificado_bs(
    tipo_servicio: Any,
    folio_os: str = "",
    numero_cca: Any = "",
    numero_dve: Any = "",
) -> bool:
    """
    Regla oficial Básculas PESA:
      - Devuelve True si el servicio incluye Calibración, CCA, Inspección o DVE
        (o si ya posee folio CCA/DVE capturado).
      - Devuelve False para Ajuste puro, Revisión de básculas/celdas, Remisión de
        refacciones (RMA), Observaciones (OSOB/OSOCC) y Levantamientos (LP/LV).
    """
    folio_up = str(folio_os or "").strip().upper()
    if folio_up.startswith("ENT-"):
        folio_up = folio_up[4:]
    if folio_up.startswith(("RMA-", "RE-", "OSOB-", "OSOCC-", "OSOI-", "OSOCS-", "LP-", "LV-")):
        return False

    if str(numero_cca or "").strip() or str(numero_dve or "").strip():
        return True

    ts = _norm_txt(tipo_servicio)
    if not ts:
        return False

    # Palabras clave que SIEMPRE implican emisión de certificado B&S (CCA / DVE)
    if any(k in ts for k in ("calibrac", "inspecc", "verificac")):
        return True
    if re.search(r"\b(cca|dve)\b", ts):
        return True
    return False


def calcular_certificado_bs(
    valor_guardado: Any,
    tipo_servicio: Any,
    folio_os: str = "",
    numero_cca: Any = "",
    numero_dve: Any = "",
) -> str:
    """
    Calcula el valor visible/operativo de 'Certificado de B&S':
      - Si el usuario ya capturó un valor explícito en control_recepcion (folio, 'ENTREGADO', 'N/A', etc.),
        se respeta ese valor.
      - Si está vacío / NULL:
          * 'PENDIENTE' si requiere_certificado_bs(...) es True.
          * 'N/A' en caso contrario.
    """
    val = str(valor_guardado or "").strip()
    if val:
        up = val.upper()
        if up in ("N/A", "NA", "NO APLICA"):
            return "N/A"
        if up == "PENDIENTE":
            return "PENDIENTE"
        return val
    return "PENDIENTE" if requiere_certificado_bs(tipo_servicio, folio_os, numero_cca, numero_dve) else "N/A"


def normalizar_factura_estatus(valor_guardado: Any) -> str:
    """Normaliza el campo Factura (default 'PENDIENTE')."""
    val = str(valor_guardado or "").strip()
    if not val:
        return "PENDIENTE"
    up = val.upper()
    if up in ("PENDIENTE", "SIN FACTURAR"):
        return "PENDIENTE"
    if up in ("NA", "N/A", "NO APLICA"):
        return "N/A"
    return val


def formatear_tipo_servicio_recepcion(tipo_servicio: Any, folio_os: str = "") -> str:
    """Etiqueta descriptiva limpia compatible 1:1 con la hoja de Excel de Recepción."""
    folio_up = str(folio_os or "").strip().upper()
    if folio_up.startswith("ENT-"):
        folio_up = folio_up[4:]
    raw = str(tipo_servicio or "").strip()
    ts = _norm_txt(raw)

    if folio_up.startswith("RMA-") or "remision" in ts or "refaccion" in ts:
        return "Remisión Refacciones"
    if folio_up.startswith("OSOI-") or ("indicador" in ts and ("observac" in ts or "diagnost" in ts or "revis" in ts)):
        return "Revisión Indicadores"
    if folio_up.startswith("OSOCS-") or ("caja" in ts and "sumadora" in ts):
        return "Revisión Caja Sumadora"
    if folio_up.startswith("OSOCC-") or ("celda" in ts and ("observac" in ts or "diagnost" in ts or "revis" in ts)):
        return "Revisión Celdas"
    if folio_up.startswith("RE-"):
        return "Revisión básculas" if "bascula" in ts else "Revisión Celdas"
    if folio_up.startswith("OSOB-") or ("observac" in ts and "bascula" in ts):
        return "Revisión básculas"
    if folio_up.startswith("LP-"):
        return "Levantamiento Proyecto"
    if folio_up.startswith("LV-"):
        return "Levantamiento Metrológico"

    has_cal = "calibrac" in ts or bool(re.search(r"\bcca\b", ts))
    has_aju = "ajuste" in ts
    has_ins = "inspecc" in ts or bool(re.search(r"\bdve\b", ts))

    if has_cal and has_aju and has_ins:
        return "Ajuste, CCA y DVE"
    if has_cal and has_aju:
        return "Ajuste y CCA"
    if has_cal and has_ins:
        return "CCA y DVE"
    if has_aju and has_ins:
        return "Ajuste y DVE"
    if has_cal:
        return "Calibración (CCA)"
    if has_ins:
        return "Inspección (DVE)"
    if has_aju:
        return "Ajuste"
    if "revis" in ts and "bascula" in ts:
        return "Revisión básculas"
    if "revis" in ts and "celda" in ts:
        return "Revisión Celdas"
    return raw or "Servicio"


def _extraer_consecutivo_num(folio: str) -> int:
    m = re.search(r"[/\-](\d+)$", str(folio or "").strip())
    return int(m.group(1)) if m else 0


def _normalizar_modalidad_label(modalidad: Any) -> str:
    m = _norm_txt(modalidad)
    if "fisic" in m:
        return "Físico"
    if "hibrid" in m:
        return "Híbrido"
    return "Digital"


def formatear_folios_asignados(folios: list[str], modalidad: Any = "Digital") -> str:
    """
    Formatea los folios únicos del grupo respetando Lotes Homogéneos y Mixtos:
      - 1 folio (o inicio == fin): 'OS-26-887 Físico'
      - Homogéneo 2027 OS dual:    'OS-27-001/01-03 Digital'
      - Homogéneo clásico N folios: 'OS-26-892 a OS-26-893 Digital'
      - Lote Mixto:                'OS-26-956 + RMA-26-653 Digital'
    """
    from services.lote_format import _es_mismo_lote_dual, formatear_resumen_lote, ordenar_folios_lote

    seen: dict[str, str] = {}
    for f in folios:
        s = str(f or "").strip()
        if s and s.upper() not in seen:
            seen[s.upper()] = s
    limpios = ordenar_folios_lote(list(seen.values()))
    if not limpios:
        return "—"
    mod = _normalizar_modalidad_label(modalidad)
    res = formatear_resumen_lote(limpios, modalidad=mod)
    if res.get("es_lote_mixto"):
        return f"{res['folios_resumen']} {mod}"
    if len(limpios) == 1 or limpios[0].upper() == limpios[-1].upper():
        return f"{limpios[0]} {mod}"
    dual_res = _es_mismo_lote_dual(limpios)
    if dual_res:
        return f"{dual_res} {mod}"
    return f"{limpios[0]} a {limpios[-1]} {mod}"


def _es_orden_cancelada(row: dict[str, Any]) -> bool:
    est = str(row.get("estado") or "").strip().upper()
    est2 = str(row.get("estatus") or "").strip().upper()
    return est in _CANCELADAS_SET or est2 in _CANCELADAS_SET or est.startswith("CANCEL") or est2.startswith("CANCEL")


def _es_orden_cerrada(row: dict[str, Any]) -> bool:
    if _es_orden_cancelada(row):
        return False
    est = str(row.get("estado") or "").strip().upper()
    est2 = str(row.get("estatus") or "").strip().upper()
    pend_firma = bool(row.get("pendiente_firma")) or est == "PENDIENTE_FIRMA" or est2 == "PENDIENTE_FIRMA"
    if pend_firma:
        return False
    return (
        est in _CERRADAS_SET
        or est2 in _CERRADAS_SET
        or bool(row.get("tiene_pdf"))
        or bool(row.get("tiene_adjunto"))
    )


def _orden_tiene_escaneo_o_pdf(row: dict[str, Any]) -> bool:
    if _es_orden_cancelada(row):
        return False
    if bool(row.get("tiene_pdf")) or bool(row.get("tiene_adjunto")):
        return True
    if str(row.get("pdf_url") or "").strip() or str(row.get("pdf_path") or "").strip():
        return True
    return False


def _es_orden_entrenamiento(row: dict[str, Any]) -> bool:
    """True si la orden pertenece a Modo Entrenamiento (debe excluirse de Recepción)."""
    val = row.get("es_entrenamiento")
    if isinstance(val, bool) and val:
        return True
    if str(val or "").strip().lower() in ("1", "true", "t", "si", "sí", "yes"):
        return True
    folio = str(row.get("folio_os") or row.get("folio") or "").strip().upper()
    if folio.startswith("ENT-"):
        return True
    id_lote = str(row.get("id_lote") or "").strip().upper()
    if id_lote.startswith("ENT-"):
        return True
    return False


# ── Agrupación automática de órdenes -> filas de Control de Recepción ────────
def agrupar_ordenes_control_recepcion(
    ordenes_rows: list[dict[str, Any]],
    overrides_by_key: Optional[dict[str, dict[str, Any]]] = None,
    descargas_by_folio: Optional[dict[str, dict[str, Any]]] = None,
    descargas_by_grupo: Optional[dict[str, dict[str, Any]]] = None,
    criterio_fecha: str = "creacion",
    hoy_ref: Optional[date] = None,
) -> list[dict[str, Any]]:
    """
    Agrupa órdenes ligeras de PostgreSQL/SQLite por `grupo_key` (`id_lote` si pertenece
    a lote, o `folio_os` si es orden individual) y combina los campos administrativos
    guardados en `control_recepcion` + trazabilidad de descargas + fechas Creación/Firmado.

    Garantiza:
      - Deduplicación estricta por `folio_os` (evita duplicación x2 por JOINs de catálogos).
      - Exclusión total de órdenes de Modo Entrenamiento (salvo que vengan inyectadas en entorno controlado).
      - Conteos exactos (`no_os_realizadas + no_os_en_blanco <= cantidad_asignadas`).
    """
    overrides = overrides_by_key or {}
    crit = normalizar_criterio_fecha(criterio_fecha)
    d_fol_map = {str(k).strip().upper(): v for k, v in (descargas_by_folio or {}).items() if k and isinstance(v, dict)}
    d_grp_map = {str(k).strip().upper(): v for k, v in (descargas_by_grupo or {}).items() if k and isinstance(v, dict)}

    # 1) Deduplicación estricta por folio normalizado antes de agrupar
    dedup_by_folio: OrderedDict[str, dict[str, Any]] = OrderedDict()
    for r in ordenes_rows:
        if not isinstance(r, dict):
            continue
        folio = str(r.get("folio_os") or r.get("folio") or "").strip()
        if not folio:
            continue
        if _es_orden_entrenamiento(r):
            continue
        fkey = folio.upper()
        prev = dedup_by_folio.get(fkey)
        if prev is None:
            dedup_by_folio[fkey] = r
        else:
            prev_score = (
                int(bool(prev.get("tiene_pdf") or prev.get("tiene_adjunto"))),
                int(_es_orden_cerrada(prev)),
                int(prev.get("id") or 0),
            )
            cur_score = (
                int(bool(r.get("tiene_pdf") or r.get("tiene_adjunto"))),
                int(_es_orden_cerrada(r)),
                int(r.get("id") or 0),
            )
            if cur_score > prev_score:
                dedup_by_folio[fkey] = r

    grupos: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()
    for r in dedup_by_folio.values():
        folio = str(r.get("folio_os") or r.get("folio") or "").strip()
        id_lote = str(r.get("id_lote") or "").strip()
        if id_lote.lower() in ("none", "null", "0"):
            id_lote = ""
        gkey = id_lote if id_lote else folio
        grupos.setdefault(gkey, []).append(r)

    from services.lote_format import formatear_resumen_lote, ordenar_folios_lote

    filas: list[dict[str, Any]] = []
    for gkey, items in grupos.items():
        items_sorted = ordenar_folios_lote(items)
        first = items_sorted[0]
        folios_lista = [str(x.get("folio_os") or x.get("folio") or "").strip() for x in items_sorted]
        es_lote = len(folios_lista) > 1 or bool(str(first.get("id_lote") or "").strip())

        fechas_iso = [normalizar_fecha_iso(x.get("fecha")) for x in items_sorted if normalizar_fecha_iso(x.get("fecha"))]

        empresa = str(first.get("empresa") or first.get("cliente") or first.get("razon_social") or "Sin cliente").strip()
        responsable = str(first.get("responsable") or first.get("tecnico") or first.get("tecnico_nombre") or "Sin asignar").strip()
        modalidad_raw = str(first.get("modalidad") or "Digital").strip()
        modalidad_label = _normalizar_modalidad_label(modalidad_raw)

        tipos_raw = []
        servicios_labels_list = []
        for x in items_sorted:
            t_raw = str(x.get("tipo_servicio") or "").strip()
            fol_cur = str(x.get("folio_os") or x.get("folio") or "").strip()
            if t_raw and t_raw not in tipos_raw:
                tipos_raw.append(t_raw)
            lbl_cur = formatear_tipo_servicio_recepcion(t_raw, fol_cur)
            if lbl_cur and lbl_cur not in servicios_labels_list:
                servicios_labels_list.append(lbl_cur)
        tipo_raw_ref = tipos_raw[0] if tipos_raw else ""
        resumen_lote_cr = formatear_resumen_lote(items_sorted, servicios=servicios_labels_list, modalidad=modalidad_label)
        es_lote_mixto = bool(resumen_lote_cr.get("es_lote_mixto"))
        if es_lote_mixto and servicios_labels_list:
            tipo_servicio_label = " + ".join(servicios_labels_list[:3]) if len(servicios_labels_list) <= 3 else f"{' + '.join(servicios_labels_list[:2])} (+{len(servicios_labels_list) - 2})"
        else:
            tipo_servicio_label = formatear_tipo_servicio_recepcion(tipo_raw_ref, folios_lista[0] if folios_lista else "")

        alguno_requiere_bs = any(
            requiere_certificado_bs(
                x.get("tipo_servicio") or tipo_raw_ref,
                str(x.get("folio_os") or ""),
                x.get("numero_cca") or "",
                x.get("numero_dve") or "",
            )
            for x in items_sorted
        )
        cca_ref = next((str(x.get("numero_cca") or "").strip() for x in items_sorted if str(x.get("numero_cca") or "").strip()), "")
        dve_ref = next((str(x.get("numero_dve") or "").strip() for x in items_sorted if str(x.get("numero_dve") or "").strip()), "")

        ov = overrides.get(gkey) or (overrides.get(folios_lista[0]) if folios_lista else None) or {}

        factura_val = normalizar_factura_estatus(ov.get("factura_estatus"))
        cert_bs_guardado = ov.get("certificado_bs")
        if cert_bs_guardado is not None and str(cert_bs_guardado).strip():
            cert_bs_val = calcular_certificado_bs(cert_bs_guardado, tipo_raw_ref, folios_lista[0] if folios_lista else "", cca_ref, dve_ref)
        else:
            cert_bs_val = "PENDIENTE" if alguno_requiere_bs else "N/A"
        rec_meta_grp = {"certificado_bs": cert_bs_val if cert_bs_val not in ("PENDIENTE", "N/A") else (ov.get("certificado_bs") or "")}

        from services.file_naming import (
            construir_nombre_archivo_lote_zip,
            construir_nombre_archivo_pdf,
            extraer_cca_anotado,
            extraer_id_instrumento,
        )

        cantidad_asignadas = len(items_sorted)
        realizadas = 0
        canceladas = 0
        pendientes_sin_captura = 0
        pendientes_firma = 0
        escaneadas = 0
        activas = 0
        detalle_no_utilizadas: list[dict[str, str]] = []
        folios_detalle: list[dict[str, Any]] = []
        creados_dts: list[datetime] = []
        firmados_dts: list[datetime] = []
        serv_dates_iso: list[str] = []
        creado_por_grp = ""
        adj_por_grp = ""
        adj_at_grp = None
        adj_mot_grp = ""

        for x in items_sorted:
            fol_x = str(x.get("folio_os") or x.get("folio") or "").strip()
            tiene_pdf_x = _orden_tiene_escaneo_o_pdf(x)
            cre_raw_x = x.get("creado_formato_at") or x.get("created_at") or x.get("fecha")
            fir_raw_x = x.get("fecha_conclusion") or x.get("firmado_at")
            serv_raw_x = x.get("fecha_servicio") or x.get("fecha")
            serv_iso_x = normalizar_fecha_iso(serv_raw_x)
            if serv_iso_x:
                serv_dates_iso.append(serv_iso_x)
            if not adj_por_grp and x.get("fecha_servicio_ajustada_por"):
                adj_por_grp = str(x.get("fecha_servicio_ajustada_por") or "").strip()
                adj_at_grp = x.get("fecha_servicio_ajustada_at")
                adj_mot_grp = str(x.get("fecha_servicio_motivo_ajuste") or "").strip()
            res_x = calcular_resumen_fechas(
                cre_raw_x,
                fir_raw_x,
                fecha_servicio=serv_raw_x,
                fecha_conclusion=x.get("fecha_conclusion"),
                estado=x.get("estatus") or x.get("estado"),
                pendiente_firma=x.get("pendiente_firma"),
                fecha_servicio_origen=x.get("fecha_servicio_origen"),
                fecha_servicio_ajustada_por=x.get("fecha_servicio_ajustada_por"),
                fecha_servicio_ajustada_at=x.get("fecha_servicio_ajustada_at"),
                fecha_servicio_motivo_ajuste=x.get("fecha_servicio_motivo_ajuste"),
                hoy_ref=hoy_ref,
            )
            cre_dt_x = parsear_timestamp_mexico_naive(cre_raw_x)
            fir_dt_x = parsear_timestamp_mexico_naive(fir_raw_x)
            if cre_dt_x is not None:
                creados_dts.append(cre_dt_x)
            if fir_dt_x is not None:
                firmados_dts.append(fir_dt_x)
            c_por_x = str(x.get("creado_por") or "").strip()
            if c_por_x and not creado_por_grp:
                creado_por_grp = c_por_x

            d_rec = d_fol_map.get(fol_x.upper()) or {}
            u_desc_at = formatear_timestamp_mx(d_rec.get("ultimo_descargado_at"))
            u_desc_por = str(d_rec.get("ultimo_descargado_por") or "").strip()
            tot_desc_x = int(d_rec.get("total_descargas") or 0)

            id_inst_x = extraer_id_instrumento(x)
            srv_x_raw = str(x.get("tipo_servicio") or "").strip() or tipo_raw_ref
            srv_x_lbl = formatear_tipo_servicio_recepcion(srv_x_raw, fol_x)
            cca_x = extraer_cca_anotado(x, rec_meta_grp, es_lote=es_lote)
            nombre_pdf_x = construir_nombre_archivo_pdf(
                {
                    **x,
                    "folio_os": fol_x,
                    "empresa": empresa,
                    "tipo_servicio": srv_x_lbl or srv_x_raw,
                    "id_instrumento": id_inst_x or x.get("id_instrumento") or x.get("id_equipo") or "",
                },
                rec_meta_grp,
                es_lote=es_lote,
            )

            est_x = str(x.get("estatus") or x.get("estado") or "").strip() or ("Cerrado" if _es_orden_cerrada(x) else "Asignada")
            folios_detalle.append({
                "folio": fol_x,
                "tiene_pdf": tiene_pdf_x,
                "estado": est_x,
                "id_instrumento": id_inst_x,
                "tipo_servicio": srv_x_lbl or srv_x_raw,
                "cca_anotado": cca_x,
                "nombre_archivo_sugerido": nombre_pdf_x,
                "creado_at": res_x["creado_at"],
                "creado_por": c_por_x,
                "firmado_at": res_x["firmado_at"],
                "fecha_servicio": res_x["fecha_servicio"],
                "fecha_conclusion": res_x["fecha_conclusion"],
                "diferencia_dias_firma": res_x["diferencia_dias_firma"],
                "fecha_servicio_ajustada_por": res_x["fecha_servicio_ajustada_por"],
                "dias_diferencia": res_x["dias_diferencia"],
                "etiqueta_delta": res_x["etiqueta_delta"],
                "chip_corto": res_x["chip_corto"],
                "nivel_fecha": res_x["nivel"],
                "ultimo_descargado_at": u_desc_at,
                "ultimo_descargado_por": u_desc_por,
                "total_descargas": tot_desc_x,
                "fue_descargado": bool(u_desc_at or tot_desc_x > 0),
            })

            if _es_orden_cancelada(x):
                canceladas += 1
                mot_c = str(
                    x.get("motivo_no_utilizada")
                    or x.get("motivo_cancelacion")
                    or ""
                ).strip()
                por_c = str(
                    x.get("motivo_no_utilizada_por")
                    or x.get("cancelada_por")
                    or ""
                ).strip()
                fec_raw = x.get("motivo_no_utilizada_fecha") or x.get("fecha_cancelacion") or ""
                fec_c = str(fec_raw).strip()[:16] if fec_raw else ""
                if fol_x:
                    detalle_no_utilizadas.append({
                        "folio": fol_x,
                        "motivo": mot_c or "Sin motivo registrado",
                        "por": por_c,
                        "fecha": fec_c,
                    })
                continue
            activas += 1
            if tiene_pdf_x:
                escaneadas += 1
            if _es_orden_cerrada(x):
                realizadas += 1
            else:
                est_up = str(x.get("estado") or x.get("estatus") or "").strip().upper()
                if bool(x.get("pendiente_firma")) or est_up == "PENDIENTE_FIRMA":
                    pendientes_firma += 1
                else:
                    pendientes_sin_captura += 1

        no_os_en_blanco = canceladas + pendientes_sin_captura
        en_blanco_parts = []
        if canceladas:
            en_blanco_parts.append(f"{canceladas} cancelada(s)/no usada(s)")
        if pendientes_sin_captura:
            en_blanco_parts.append(f"{pendientes_sin_captura} asignada(s)/sin captura")
        if pendientes_firma:
            en_blanco_parts.append(f"{pendientes_firma} pendiente(s) de firma")
        observacion_en_blanco = " | ".join(
            f"{d['folio']}: {d['motivo']}" for d in detalle_no_utilizadas
        )
        en_blanco_desglose = " · ".join(en_blanco_parts) if en_blanco_parts else "Sin órdenes en blanco"
        if detalle_no_utilizadas:
            lineas_mot = "\n".join(f"• {d['folio']}: {d['motivo']}" for d in detalle_no_utilizadas)
            en_blanco_desglose = f"{en_blanco_desglose}\n{lineas_mot}"

        # Trazabilidad de descargas agregada a nivel grupo
        pdfs_disponibles = sum(1 for d in folios_detalle if d["tiene_pdf"])
        g_desc_rec = d_grp_map.get(gkey.upper()) or {}
        desc_cands: list[tuple[datetime, str]] = []
        if g_desc_rec.get("ultimo_descargado_at"):
            dt_g = parsear_timestamp_mexico_naive(g_desc_rec.get("ultimo_descargado_at"))
            if dt_g is not None:
                desc_cands.append((dt_g, str(g_desc_rec.get("ultimo_descargado_por") or "").strip()))
        for d in folios_detalle:
            if d.get("ultimo_descargado_at"):
                dt_d = parsear_timestamp_mexico_naive(d.get("ultimo_descargado_at"))
                if dt_d is not None:
                    desc_cands.append((dt_d, str(d.get("ultimo_descargado_por") or "").strip()))
        if desc_cands:
            desc_cands.sort(key=lambda t: t[0], reverse=True)
            grp_ult_desc_at = desc_cands[0][0].strftime("%Y-%m-%d %H:%M")
            grp_ult_desc_por = desc_cands[0][1]
        else:
            grp_ult_desc_at = None
            grp_ult_desc_por = ""
        grp_tot_desc = max(
            int(g_desc_rec.get("total_descargas") or 0),
            sum(int(d.get("total_descargas") or 0) for d in folios_detalle),
        )

        # Fechas Creación vs Servicio vs Realizado/Firmado agregadas a nivel grupo
        cre_grp_dt = min(creados_dts) if creados_dts else None
        fir_grp_dt = max(firmados_dts) if firmados_dts else None
        serv_grp_iso = max(serv_dates_iso) if serv_dates_iso else (max(fechas_iso) if fechas_iso else "")
        res_grp = calcular_resumen_fechas(
            cre_grp_dt,
            fir_grp_dt,
            fecha_servicio=serv_grp_iso,
            estado=first.get("estatus") or first.get("estado"),
            pendiente_firma=(pendientes_firma > 0 and firmados_dts == []),
            fecha_servicio_ajustada_por=adj_por_grp,
            fecha_servicio_ajustada_at=adj_at_grp,
            fecha_servicio_motivo_ajuste=adj_mot_grp,
            hoy_ref=hoy_ref,
        )
        firmados_count = len(firmados_dts)
        nivel_fecha_grp = res_grp["nivel"]
        if 0 < firmados_count < max(1, activas):
            nivel_fecha_grp = "parcial"

        firmado_rango = ""
        if firmados_dts:
            uniq_days = sorted({dt.date() for dt in firmados_dts})
            if len(uniq_days) > 1:
                firmado_rango = f"{formatear_fecha_corta_es(uniq_days[0])} a {formatear_fecha_corta_es(uniq_days[-1])}"
            else:
                firmado_rango = formatear_fecha_hora_corta_es(fir_grp_dt)

        if crit == "servicio":
            fecha_iso = serv_grp_iso or (max(fechas_iso) if fechas_iso else "")
            fecha_corta = formatear_fecha_corta_es(fecha_iso)
            es_pendiente_firma_grupo = False
        elif crit == "firmado":
            if fir_grp_dt is not None:
                fecha_iso = fir_grp_dt.date().isoformat()
                fecha_corta = formatear_fecha_corta_es(fecha_iso)
                es_pendiente_firma_grupo = False
            else:
                fecha_iso = ""
                fecha_corta = "Pendientes de realización / firma"
                es_pendiente_firma_grupo = True
        else:
            cre_dates = [d.date().isoformat() for d in creados_dts if d is not None]
            fecha_iso = max(cre_dates) if cre_dates else (max(fechas_iso) if fechas_iso else "")
            fecha_corta = formatear_fecha_corta_es(fecha_iso)
            es_pendiente_firma_grupo = False

        confirmacion_os = bool(ov.get("confirmacion_os"))
        confirmacion_por = str(ov.get("confirmacion_os_por") or "").strip()
        confirmacion_fecha = str(ov.get("confirmacion_os_fecha") or "").strip()

        check_manual = ov.get("check_escaneada_manual")
        auto_escaneada = (activas > 0 and escaneadas >= activas)
        if check_manual is None:
            check_os_escaneada = auto_escaneada
        else:
            check_os_escaneada = bool(check_manual)

        check_escaneada_label = f"{escaneadas}/{activas}" if activas > 0 else "0/0"
        tiene_pdf_any = pdfs_disponibles > 0 or escaneadas > 0
        os_ids = [int(x["id"]) for x in items_sorted if x.get("id") is not None]
        max_cons = max((_extraer_consecutivo_num(f) for f in folios_lista), default=0)
        nombre_zip_sugerido = construir_nombre_archivo_lote_zip(
            folios_lista,
            empresa,
            tipo_servicio_label,
            ccas=[d.get("cca_anotado") for d in folios_detalle] if folios_detalle else None,
        )

        filas.append({
            "grupo_key": gkey,
            "es_lote": es_lote,
            "es_lote_mixto": es_lote_mixto,
            "desglose_tipos": resumen_lote_cr.get("desglose_tipos") or "",
            "folios_resumen": resumen_lote_cr.get("folios_resumen") or "",
            "resumen_lote": resumen_lote_cr.get("etiqueta_lote") or "",
            "grupos_por_prefijo": resumen_lote_cr.get("grupos_por_prefijo") or [],
            "nombre_zip_sugerido": nombre_zip_sugerido,
            "fecha": fecha_iso,
            "fecha_corta": fecha_corta,
            "es_pendiente_firma_grupo": es_pendiente_firma_grupo,
            "criterio_fecha": crit,
            "creado_at": res_grp["creado_at"],
            "creado_por": creado_por_grp,
            "firmado_at": res_grp["firmado_at"],
            "fecha_servicio": res_grp["fecha_servicio"],
            "fecha_servicio_corta": res_grp["fecha_servicio_corta"],
            "fecha_conclusion": res_grp["fecha_conclusion"],
            "fecha_conclusion_corta": res_grp["fecha_conclusion_corta"],
            "diferencia_dias_firma": res_grp["diferencia_dias_firma"],
            "fecha_servicio_ajustada_por": res_grp["fecha_servicio_ajustada_por"],
            "fecha_servicio_ajustada_at": res_grp["fecha_servicio_ajustada_at"],
            "fecha_servicio_motivo_ajuste": res_grp["fecha_servicio_motivo_ajuste"],
            "tooltip_doble_fecha": res_grp["tooltip_doble_fecha"],
            "firmado_rango": firmado_rango,
            "firmados_count": firmados_count,
            "dias_diferencia": res_grp["dias_diferencia"],
            "dias_pendiente": res_grp["dias_pendiente"],
            "etiqueta_delta": res_grp["etiqueta_delta"],
            "chip_corto": res_grp["chip_corto"],
            "nivel_fecha": nivel_fecha_grp,
            "empresa": empresa,
            "tipo_servicio": tipo_servicio_label,
            "tipo_servicio_raw": tipo_raw_ref,
            "cantidad_asignadas": cantidad_asignadas,
            "folios_asignados": formatear_folios_asignados(folios_lista, modalidad_label),
            "folios_lista": folios_lista,
            "folios_detalle": folios_detalle,
            "pdfs_disponibles": pdfs_disponibles,
            "ultimo_descargado_at": grp_ult_desc_at,
            "ultimo_descargado_por": grp_ult_desc_por,
            "total_descargas": grp_tot_desc,
            "fue_descargado": bool(grp_ult_desc_at or grp_tot_desc > 0),
            "os_ids": os_ids,
            "modalidad": modalidad_label,
            "responsable": responsable,
            "id_tecnico": first.get("id_tecnico"),
            "factura": factura_val,
            "factura_pendiente": factura_val.upper() == "PENDIENTE",
            "certificado_bs": cert_bs_val,
            "certificado_bs_pendiente": cert_bs_val.upper() == "PENDIENTE",
            "certificado_bs_aplica": alguno_requiere_bs,
            "confirmacion_os": confirmacion_os,
            "confirmacion_os_por": confirmacion_por,
            "confirmacion_os_fecha": confirmacion_fecha,
            "check_os_escaneada": check_os_escaneada,
            "check_escaneada_manual": check_manual,
            "escaneadas_count": escaneadas,
            "activas_count": activas,
            "check_os_escaneada_label": check_escaneada_label,
            "no_os_realizadas": realizadas,
            "no_os_en_blanco": no_os_en_blanco,
            "canceladas_count": canceladas,
            "pendientes_sin_captura_count": pendientes_sin_captura,
            "pendientes_firma_count": pendientes_firma,
            "en_blanco_desglose": en_blanco_desglose,
            "detalle_no_utilizadas": detalle_no_utilizadas,
            "observacion_en_blanco": observacion_en_blanco,
            "tiene_pdf": tiene_pdf_any,
            "notas_recepcion": str(ov.get("notas_recepcion") or "").strip(),
            "updated_at": str(ov.get("updated_at") or "").strip(),
            "updated_by": str(ov.get("updated_by") or "").strip(),
            "_sort_cons": max_cons,
        })

    if crit == "firmado":
        filas.sort(
            key=lambda f: (
                1 if f.get("es_pendiente_firma_grupo") else 0,
                (f.get("creado_at") if f.get("es_pendiente_firma_grupo") else f.get("fecha")) or "",
                f["_sort_cons"],
                f["grupo_key"],
            ),
            reverse=True,
        )
    else:
        filas.sort(key=lambda f: (f["fecha"] or "", f["_sort_cons"], f["grupo_key"]), reverse=True)
    for f in filas:
        f.pop("_sort_cons", None)
    return filas


def calcular_kpis_control_recepcion(filas: list[dict[str, Any]]) -> dict[str, int]:
    """Calcula los 4 KPIs operativos del tablero Control de Recepción."""
    pend_factura = 0
    pend_cert_bs = 0
    sin_confirmar = 0
    faltan_escaneo = 0
    for f in filas:
        if f.get("factura_pendiente") or str(f.get("factura") or "").upper() == "PENDIENTE":
            pend_factura += 1
        if f.get("certificado_bs_pendiente") or str(f.get("certificado_bs") or "").upper() == "PENDIENTE":
            pend_cert_bs += 1
        if not bool(f.get("confirmacion_os")):
            sin_confirmar += 1
        if not bool(f.get("check_os_escaneada")):
            faltan_escaneo += 1
    return {
        "total_grupos": len(filas),
        "pendientes_factura": pend_factura,
        "certificados_bs_pendientes": pend_cert_bs,
        "cert_bs_pendientes": pend_cert_bs,
        "sin_confirmar_os": sin_confirmar,
        "faltan_escaneo": faltan_escaneo,
    }


def filtrar_filas_control_recepcion(
    filas: list[dict[str, Any]],
    q: str = "",
    solo_pendientes: bool = False,
    tecnico: str = "",
    kpi_filter: str = "",
) -> list[dict[str, Any]]:
    """Aplica búsqueda de texto, filtro de pendientes, técnico y filtro KPI en memoria."""
    q_norm = _norm_txt(q)
    tec_norm = _norm_txt(tecnico)
    out = []
    for f in filas:
        if solo_pendientes:
            es_pend = (
                bool(f.get("factura_pendiente"))
                or bool(f.get("certificado_bs_pendiente"))
                or not bool(f.get("confirmacion_os"))
                or not bool(f.get("check_os_escaneada"))
            )
            if not es_pend:
                continue
        if kpi_filter == "factura" and not bool(f.get("factura_pendiente")):
            continue
        if kpi_filter == "cert_bs" and not bool(f.get("certificado_bs_pendiente")):
            continue
        if kpi_filter == "confirmacion" and bool(f.get("confirmacion_os")):
            continue
        if kpi_filter == "escaneo" and bool(f.get("check_os_escaneada")):
            continue
        if tec_norm and tec_norm not in _norm_txt(f.get("responsable")):
            continue
        if q_norm:
            haystack = _norm_txt(
                f"{f.get('empresa', '')} {f.get('tipo_servicio', '')} "
                f"{f.get('folios_asignados', '')} {f.get('responsable', '')} "
                f"{f.get('factura', '')} {f.get('certificado_bs', '')} "
                f"{f.get('fecha', '')} {f.get('fecha_corta', '')} "
                f"{' '.join(f.get('folios_lista') or [])}"
            )
            if q_norm not in haystack:
                continue
        out.append(f)
    return out


# ── Exportación Excel (.xlsx) fiel 1:1 al formato de Recepción ───────────────
EXCEL_COLUMN_HEADERS = [
    "Empresa",
    "Tipo de Servicio",
    "Cantidad de OS asignadas",
    "Folio de OS asignados",
    "Responsable",
    "Factura",
    "Certificado de B&S",
    "Confirmación de OS",
    "Check OS escaneada",
    "No. OS realizadas",
    "No. OS en blanco",
    "Observación OS en blanco",
    "Fecha Creación",
    "Hora Creación",
    "Creado Por",
    "Fecha Realizado / Firmado",
    "Hora Realizado / Firmado",
    "Diferencia (días)",
]


def _extraer_campos_excel_fechas(f: dict[str, Any]) -> tuple[str, str, str, str, str, Any]:
    creado_raw = f.get("creado_at") or f.get("creado_formato_at") or f.get("created_at") or f.get("fecha")
    firmado_raw = f.get("firmado_at")
    res = calcular_resumen_fechas(creado_raw, firmado_raw)
    cre_f = res["creado_fecha"] or ""
    cre_h = res["creado_hora"] or ""
    if cre_h == "00:00" and creado_raw and ":" not in str(creado_raw):
        cre_h = ""
    cre_por = str(f.get("creado_por") or "").strip()
    fir_f = res["firmado_fecha"] or ""
    fir_h = res["firmado_hora"] or ""
    diff_val = f.get("dias_diferencia")
    if diff_val is None:
        diff_val = res["dias_diferencia"]
    diff_cell: Any = int(diff_val) if diff_val is not None else ""
    return (cre_f, cre_h, cre_por, fir_f, fir_h, diff_cell)


def exportar_control_recepcion_xlsx(filas: list[dict[str, Any]], output_path: str | Path) -> str:
    """
    Exporta las filas de Control de Recepción a un archivo Excel (.xlsx) con
    la estructura corporativa y trazabilidad de fechas Creación vs Realizado/Firmado.
    """
    import openpyxl
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Control de Recepción"
    ws.views.sheetView[0].showGridLines = True

    thin_side = Side(style="thin", color="333333")
    med_side = Side(style="medium", color="1D1D1F")
    border_cell = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)
    border_header = Border(left=thin_side, right=thin_side, top=med_side, bottom=med_side)

    fill_hdr_blue = PatternFill(start_color="BDD7EE", end_color="BDD7EE", fill_type="solid")
    fill_hdr_green = PatternFill(start_color="C6E0B4", end_color="C6E0B4", fill_type="solid")
    fill_date_lbl = PatternFill(start_color="F2F2F7", end_color="F2F2F7", fill_type="solid")
    fill_red_pend = PatternFill(start_color="E11D48", end_color="E11D48", fill_type="solid")
    fill_ok_soft = PatternFill(start_color="E8F5E9", end_color="E8F5E9", fill_type="solid")
    fill_blue_soft = PatternFill(start_color="DBEAFE", end_color="DBEAFE", fill_type="solid")

    font_header = Font(name="Calibri", size=11, bold=True, color="111827")
    font_date = Font(name="Calibri", size=11, bold=True, color="111827")
    font_data = Font(name="Calibri", size=10, bold=False, color="111827")
    font_pend_white = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
    font_na = Font(name="Calibri", size=10, bold=False, color="4B5563")
    font_ok = Font(name="Calibri", size=10, bold=True, color="166534")
    font_blue = Font(name="Calibri", size=10, bold=True, color="1D4ED8")

    align_center = Alignment(horizontal="center", vertical="center", wrap_text=True)
    align_left = Alignment(horizontal="left", vertical="center", wrap_text=True)

    # Agrupar filas por fecha manteniendo el orden recibido
    por_fecha: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()
    for f in filas:
        key_f = f.get("fecha") or (
            "PENDIENTE_FIRMA" if f.get("es_pendiente_firma_grupo") else "Sin fecha"
        )
        por_fecha.setdefault(key_f, []).append(f)

    row_idx = 1
    if not por_fecha:
        for col_i, h in enumerate(EXCEL_COLUMN_HEADERS, start=1):
            c = ws.cell(row=row_idx, column=col_i, value=h)
            c.font = font_header
            c.fill = fill_hdr_blue if col_i <= 7 or col_i >= 13 else fill_hdr_green
            c.alignment = align_center
            c.border = border_header
        ws.row_dimensions[row_idx].height = 24
    else:
        for fecha_iso, grupo_filas in por_fecha.items():
            if fecha_iso == "PENDIENTE_FIRMA":
                fecha_corta = "Pendientes de firma"
            else:
                fecha_corta = grupo_filas[0].get("fecha_corta") or formatear_fecha_corta_es(fecha_iso)

            c_lbl = ws.cell(row=row_idx, column=1, value="Fecha")
            c_val = ws.cell(row=row_idx, column=2, value=fecha_corta)
            c_lbl.font = font_date
            c_val.font = font_date
            c_lbl.fill = fill_date_lbl
            c_val.fill = fill_date_lbl
            c_lbl.alignment = align_center
            c_val.alignment = align_center
            c_lbl.border = border_cell
            c_val.border = border_cell
            ws.row_dimensions[row_idx].height = 21
            row_idx += 1

            for col_i, h in enumerate(EXCEL_COLUMN_HEADERS, start=1):
                c = ws.cell(row=row_idx, column=col_i, value=h)
                c.font = font_header
                c.fill = fill_hdr_blue if col_i <= 7 or col_i >= 13 else fill_hdr_green
                c.alignment = align_center
                c.border = border_header
            ws.row_dimensions[row_idx].height = 26
            row_idx += 1

            for f in grupo_filas:
                factura_raw = str(f.get("factura") or "PENDIENTE").strip()
                factura_pend = factura_raw.upper() == "PENDIENTE"
                cert_raw = str(f.get("certificado_bs") or "N/A").strip()
                cert_pend = cert_raw.upper() == "PENDIENTE"
                conf_ok = bool(f.get("confirmacion_os"))
                esc_ok = bool(f.get("check_os_escaneada"))
                esc_lbl = str(f.get("check_os_escaneada_label") or "")

                det_no_u = f.get("detalle_no_utilizadas") or []
                obs_blanco = str(f.get("observacion_en_blanco") or "").strip()
                if not obs_blanco and det_no_u:
                    obs_blanco = " | ".join(
                        f"{d.get('folio', '')}: {d.get('motivo', '')}"
                        for d in det_no_u
                        if isinstance(d, dict) and d.get("folio")
                    )

                cre_f, cre_h, cre_por, fir_f, fir_h, diff_cell = _extraer_campos_excel_fechas(f)

                vals = [
                    str(f.get("empresa") or ""),
                    str(f.get("tipo_servicio") or ""),
                    int(f.get("cantidad_asignadas") or 0),
                    str(f.get("folios_asignados") or ""),
                    str(f.get("responsable") or ""),
                    "Pendiente" if factura_pend else factura_raw,
                    "Pendiente" if cert_pend else cert_raw,
                    "Sí" if conf_ok else "",
                    (f"Sí ({esc_lbl})" if esc_lbl else "Sí") if esc_ok else (esc_lbl or ""),
                    int(f.get("no_os_realizadas") or 0),
                    int(f.get("no_os_en_blanco") or 0),
                    obs_blanco,
                    cre_f,
                    cre_h,
                    cre_por,
                    fir_f,
                    fir_h,
                    diff_cell,
                ]
                for col_i, val in enumerate(vals, start=1):
                    cell = ws.cell(row=row_idx, column=col_i, value=val)
                    cell.border = border_cell
                    cell.font = font_data
                    cell.alignment = align_left if col_i in (1, 2, 4, 12, 15) else align_center

                    if col_i == 6:
                        if factura_pend:
                            cell.fill = fill_red_pend
                            cell.font = font_pend_white
                        elif factura_raw.upper() == "N/A":
                            cell.font = font_na
                        else:
                            cell.fill = fill_ok_soft
                            cell.font = font_ok
                    elif col_i == 7:
                        if cert_pend:
                            cell.fill = fill_red_pend
                            cell.font = font_pend_white
                        elif cert_raw.upper() == "N/A":
                            cell.font = font_na
                        else:
                            cell.fill = fill_ok_soft
                            cell.font = font_ok
                    elif col_i == 8 and conf_ok:
                        cell.fill = fill_ok_soft
                        cell.font = font_ok
                    elif col_i == 9 and esc_ok:
                        cell.fill = fill_ok_soft
                        cell.font = font_ok
                    elif col_i == 18 and isinstance(diff_cell, int):
                        if diff_cell == 0:
                            cell.fill = fill_ok_soft
                            cell.font = font_ok
                        elif diff_cell >= 1:
                            cell.fill = fill_blue_soft
                            cell.font = font_blue

                ws.row_dimensions[row_idx].height = 24
                row_idx += 1

            row_idx += 1

    min_widths = [24, 20, 14, 28, 18, 16, 18, 16, 18, 14, 14, 28, 15, 13, 20, 22, 20, 16]
    max_widths = [42, 28, 22, 38, 26, 24, 24, 20, 22, 18, 18, 52, 18, 16, 28, 26, 24, 20]
    for col_i in range(1, len(EXCEL_COLUMN_HEADERS) + 1):
        col_letter = get_column_letter(col_i)
        best = min_widths[col_i - 1]
        for r_i in range(1, ws.max_row + 1):
            v = ws.cell(row=r_i, column=col_i).value
            if v is not None:
                best = max(best, min(max_widths[col_i - 1], len(str(v)) + 4))
        ws.column_dimensions[col_letter].width = best

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(str(out))
    return str(out)


# ══════════════════════════════════════════════════════════════════════════════
# Buscador de Facturas — Agrupación, Cascada Cliente->Planta y Exportación XLSX
# ══════════════════════════════════════════════════════════════════════════════
_NO_FACTURA_TOKENS = frozenset({"", "PENDIENTE", "SIN FACTURA", "SIN FACTURAR", "N/A", "NA", "NO APLICA", "-"})


def _resolver_planta_orden(row: dict[str, Any]) -> str:
    """Resuelve el nombre limpio de Planta / Sucursal de una orden."""
    for key in ("planta", "sucursal_nombre", "nombre_sucursal", "sucursal", "sucursal_direccion", "ubicacion", "cliente_direccion"):
        val = str(row.get(key) or "").strip()
        if val and val.lower() not in ("none", "null", "-", "sin asignar", "n/a"):
            return val
    return "Planta Principal"


def _es_factura_asignada(val: Any) -> bool:
    s = str(val or "").strip()
    if not s:
        return False
    return _norm_txt(s).upper() not in _NO_FACTURA_TOKENS and s.upper() not in _NO_FACTURA_TOKENS


def _formatear_resumen_folios_facturas(folios: list[str]) -> str:
    from services.lote_format import _es_mismo_lote_dual, formatear_resumen_lote, ordenar_folios_lote

    limpios = ordenar_folios_lote(list({str(f or "").strip() for f in folios if str(f or "").strip()}))
    if not limpios:
        return "—"
    if len(limpios) == 1:
        return limpios[0]
    dual_res = _es_mismo_lote_dual(limpios)
    if dual_res:
        return f"{dual_res} ({len(limpios)})"
    res = formatear_resumen_lote(limpios)
    if res.get("es_lote_mixto"):
        return f"{res['folios_resumen']} ({len(limpios)})"
    if len(limpios) == 2:
        return f"{limpios[0]}, {limpios[1]}"
    return f"{limpios[0]} a {limpios[-1]} ({len(limpios)})"


def construir_busqueda_facturas(
    ordenes_rows: list[dict[str, Any]],
    overrides_by_key: Optional[dict[str, dict[str, Any]]] = None,
    *,
    descargas_by_folio: Optional[dict[str, dict[str, Any]]] = None,
    descargas_by_grupo: Optional[dict[str, dict[str, Any]]] = None,
    factura: str = "",
    cliente_id: Optional[int] = None,
    cliente: str = "",
    planta: str = "",
    servicio: str = "",
    folio: str = "",
    desde: Any = None,
    hasta: Any = None,
    estado: str = "facturadas",
    page: int = 1,
    limit: int = 35,
    hoy_ref: Optional[date] = None,
) -> dict[str, Any]:
    """
    Construye el resultado agrupado del Buscador de Facturas con filtros en cascada:
      - `filtros_disponibles`: clientes con lista real de plantas + servicios únicos.
      - `resumen`: métricas reales (`total_facturas`, `total_ordenes_amparadas`, `clientes_distintos`, `con_pdf_listo`).
      - `items`: agrupados por `(factura, cliente, planta)` cuando tienen factura o por grupo si `sin_factura`.
    """
    from services.file_naming import (
        construir_nombre_archivo_lote_zip,
        construir_nombre_archivo_pdf,
        extraer_cca_anotado,
        extraer_id_instrumento,
    )

    overrides = overrides_by_key or {}
    d_fol_map = {str(k).strip().upper(): v for k, v in (descargas_by_folio or {}).items() if k and isinstance(v, dict)}
    d_grp_map = {str(k).strip().upper(): v for k, v in (descargas_by_grupo or {}).items() if k and isinstance(v, dict)}

    # 1) Deduplicar órdenes y excluir entrenamiento/eliminadas
    dedup_by_folio: OrderedDict[str, dict[str, Any]] = OrderedDict()
    for raw_r in ordenes_rows or []:
        if not isinstance(raw_r, dict):
            continue
        fol = str(raw_r.get("folio_os") or raw_r.get("folio") or "").strip()
        if not fol or _es_orden_entrenamiento(raw_r):
            continue
        est_chk = f"{raw_r.get('estado') or ''} {raw_r.get('estatus') or ''}".upper()
        if "ELIMINAD" in est_chk:
            continue
        fk = fol.upper()
        prev = dedup_by_folio.get(fk)
        if prev is None:
            dedup_by_folio[fk] = raw_r
        else:
            prev_score = (int(bool(prev.get("tiene_pdf") or prev.get("tiene_adjunto"))), int(prev.get("id") or 0))
            cur_score = (int(bool(raw_r.get("tiene_pdf") or raw_r.get("tiene_adjunto"))), int(raw_r.get("id") or 0))
            if cur_score > prev_score:
                dedup_by_folio[fk] = raw_r

    # 2) Enriquecer cada orden con override, planta, descarga y metadatos de cascada
    cliente_plantas_map: dict[str, set[str]] = {}
    servicios_set: set[str] = set()
    enriched_orders: list[dict[str, Any]] = []

    for x in dedup_by_folio.values():
        fol_x = str(x.get("folio_os") or x.get("folio") or "").strip()
        id_lote = str(x.get("id_lote") or "").strip()
        if id_lote.lower() in ("none", "null", "0"):
            id_lote = ""
        gkey = id_lote if id_lote else fol_x
        ov = overrides.get(fol_x) or (overrides.get(id_lote) if id_lote else None) or overrides.get(gkey) or {}

        empresa = str(x.get("empresa") or x.get("cliente") or x.get("razon_social") or "Sin cliente").strip()
        planta_x = _resolver_planta_orden(x)
        srv_raw = str(x.get("tipo_servicio") or "").strip()
        srv_lbl = formatear_tipo_servicio_recepcion(srv_raw, fol_x)

        if empresa:
            cliente_plantas_map.setdefault(empresa, set()).add(planta_x)
        if srv_lbl:
            servicios_set.add(srv_lbl)

        factura_val = normalizar_factura_estatus(ov.get("factura_estatus") or x.get("factura_estatus"))
        tiene_factura = _es_factura_asignada(factura_val)
        cert_bs_guardado = ov.get("certificado_bs") or x.get("certificado_bs")
        if cert_bs_guardado is not None and str(cert_bs_guardado).strip():
            cert_bs_val = calcular_certificado_bs(
                cert_bs_guardado,
                srv_raw,
                fol_x,
                x.get("numero_cca") or "",
                x.get("numero_dve") or "",
            )
        else:
            cert_bs_val = (
                "PENDIENTE"
                if requiere_certificado_bs(srv_raw, fol_x, x.get("numero_cca") or "", x.get("numero_dve") or "")
                else "N/A"
            )

        rec_meta = {"certificado_bs": cert_bs_val if cert_bs_val not in ("PENDIENTE", "N/A") else (ov.get("certificado_bs") or "")}
        fecha_orden_iso = normalizar_fecha_iso(x.get("fecha") or x.get("creado_formato_at"))
        fecha_fact_dt = parsear_timestamp_mexico_naive(ov.get("updated_at")) if tiene_factura else None
        fecha_fact_iso = fecha_fact_dt.date().isoformat() if fecha_fact_dt is not None else ""

        enriched_orders.append({
            **x,
            "_fol": fol_x,
            "_id_lote": id_lote,
            "_gkey": gkey,
            "_ov": ov,
            "_empresa": empresa,
            "_planta": planta_x,
            "_srv_raw": srv_raw,
            "_srv_lbl": srv_lbl,
            "_factura": factura_val if tiene_factura else "PENDIENTE",
            "_tiene_factura": tiene_factura,
            "_fecha_factura": fecha_fact_iso,
            "_fecha_orden": fecha_orden_iso,
            "_cert_bs": cert_bs_val,
            "_rec_meta": rec_meta,
            "_confirmada": bool(ov.get("confirmacion_os")),
        })

    filtros_clientes = [
        {"nombre": cli_name, "plantas": sorted(pl_set, key=lambda s: s.lower())}
        for cli_name, pl_set in sorted(cliente_plantas_map.items(), key=lambda kv: kv[0].lower())
    ]
    filtros_servicios = sorted(servicios_set, key=lambda s: s.lower())

    # 3) Filtrar órdenes
    est_norm = _norm_txt(estado) or "facturadas"
    if est_norm in ("sin_factura", "sin factura", "pendientes", "pendiente"):
        est_norm = "sin_factura"
    elif est_norm in ("todas", "todos", "all"):
        est_norm = "todas"
    else:
        est_norm = "facturadas"

    q_fact = _norm_txt(factura)
    q_cli = _norm_txt(cliente)
    q_pla = _norm_txt(planta)
    q_srv = _norm_txt(servicio)
    q_fol = _norm_txt(folio)
    desde_iso = normalizar_fecha_iso(desde) if desde else ""
    hasta_iso = normalizar_fecha_iso(hasta) if hasta else ""

    cid_filter: Optional[int] = None
    if cliente_id is not None and str(cliente_id).strip().isdigit():
        cid_filter = int(str(cliente_id).strip())

    # 4) Agrupar ANTES o DESPUÉS?
    # Nota: los filtros de orden (`estado`, `factura`, `cliente`, `planta`, `servicio`, `folio`, `desde`, `hasta`)
    # aplican por grupo para que si un lote comparte factura, conservar todos los folios amparados cuando busca por 1 folio o por servicio!
    # Primero agrupamos todas las órdenes válidas por (factura, cliente, planta) (si tiene_factura) o (gkey, cliente, planta) (si no).
    grupos_raw: OrderedDict[tuple[str, str, str], list[dict[str, Any]]] = OrderedDict()
    for ord_e in enriched_orders:
        if ord_e["_tiene_factura"]:
            key_t = (ord_e["_factura"].upper(), ord_e["_empresa"].lower(), ord_e["_planta"].lower())
        else:
            key_t = (f"__NOFACT__::{ord_e['_gkey'].upper()}", ord_e["_empresa"].lower(), ord_e["_planta"].lower())
        grupos_raw.setdefault(key_t, []).append(ord_e)

    items_all: list[dict[str, Any]] = []
    for key_t, grp_list in grupos_raw.items():
        grp_sorted = sorted(
            grp_list,
            key=lambda it: (_extraer_consecutivo_num(it["_fol"]), it["_fol"].upper()),
        )
        rep = grp_sorted[0]
        tiene_f = bool(rep["_tiene_factura"])
        if est_norm == "facturadas" and not tiene_f:
            continue
        if est_norm == "sin_factura" and tiene_f:
            continue

        fact_txt = rep["_factura"]
        emp_txt = rep["_empresa"]
        pla_txt = rep["_planta"]

        if q_fact and q_fact not in _norm_txt(fact_txt):
            continue
        if cid_filter is not None:
            if not any(int(it.get("id_cliente") or -1) == cid_filter for it in grp_sorted):
                continue
        if q_cli and q_cli not in _norm_txt(emp_txt):
            continue
        if q_pla and q_pla not in _norm_txt(pla_txt):
            continue

        servicios_grp: list[str] = []
        responsables_grp: list[str] = []
        for it in grp_sorted:
            if it["_srv_lbl"] and it["_srv_lbl"] not in servicios_grp:
                servicios_grp.append(it["_srv_lbl"])
            r_nom = str(it.get("responsable") or it.get("tecnico") or "").strip()
            if r_nom and r_nom not in responsables_grp:
                responsables_grp.append(r_nom)
        srv_resumen = " / ".join(servicios_grp) if servicios_grp else "Servicio"
        resp_resumen = ", ".join(responsables_grp) if responsables_grp else "Sin asignar"

        if q_srv and not any(q_srv in _norm_txt(s) for s in servicios_grp + [srv_resumen]):
            continue
        if q_fol and not any(q_fol in _norm_txt(it["_fol"]) or q_fol in _norm_txt(it["_id_lote"]) for it in grp_sorted):
            continue

        fechas_f = [it["_fecha_factura"] for it in grp_sorted if it["_fecha_factura"]]
        fechas_o = [it["_fecha_orden"] for it in grp_sorted if it["_fecha_orden"]]
        fecha_factura_grp = max(fechas_f) if fechas_f else ""
        fecha_orden_grp = max(fechas_o) if fechas_o else ""
        fecha_ref = fecha_factura_grp or fecha_orden_grp

        if desde_iso or hasta_iso:
            cands_fecha = [f for f in (fecha_factura_grp, fecha_orden_grp) if f]
            if not cands_fecha:
                continue
            ok_date = any(
                (not desde_iso or cf >= desde_iso) and (not hasta_iso or cf <= hasta_iso)
                for cf in cands_fecha
            )
            if not ok_date:
                continue

        folios_lista = [it["_fol"] for it in grp_sorted]
        es_lote_grp = len(folios_lista) > 1 or any(bool(it["_id_lote"]) for it in grp_sorted)
        folios_det: list[dict[str, Any]] = []
        desc_cands: list[tuple[datetime, str]] = []

        g_cand_keys = {it["_gkey"].upper() for it in grp_sorted if it.get("_gkey")}
        tot_desc_sum = 0
        for it in grp_sorted:
            fol_x = it["_fol"]
            tiene_pdf_x = _orden_tiene_escaneo_o_pdf(it)
            cre_raw_x = it.get("creado_formato_at") or it.get("created_at") or it.get("fecha")
            fir_raw_x = it.get("firmado_at")
            res_x = calcular_resumen_fechas(cre_raw_x, fir_raw_x, hoy_ref=hoy_ref)
            d_rec = d_fol_map.get(fol_x.upper()) or {}
            u_desc_at = formatear_timestamp_mx(d_rec.get("ultimo_descargado_at"))
            u_desc_por = str(d_rec.get("ultimo_descargado_por") or "").strip()
            tot_desc_x = int(d_rec.get("total_descargas") or 0)
            tot_desc_sum += tot_desc_x
            if u_desc_at:
                dt_d = parsear_timestamp_mexico_naive(u_desc_at)
                if dt_d is not None:
                    desc_cands.append((dt_d, u_desc_por))

            id_inst_x = extraer_id_instrumento(it)
            cca_x = extraer_cca_anotado(it, it["_rec_meta"], es_lote=es_lote_grp)
            nom_pdf_x = construir_nombre_archivo_pdf(
                {
                    **it,
                    "folio_os": fol_x,
                    "empresa": emp_txt,
                    "tipo_servicio": it["_srv_lbl"] or it["_srv_raw"],
                    "id_instrumento": id_inst_x or it.get("id_instrumento") or it.get("id_equipo") or "",
                },
                it["_rec_meta"],
                es_lote=es_lote_grp,
            )
            est_x = str(it.get("estatus") or it.get("estado") or "").strip() or ("Cerrado" if _es_orden_cerrada(it) else "Asignada")
            folios_det.append({
                "folio": fol_x,
                "grupo_key": it["_gkey"],
                "id_instrumento": id_inst_x,
                "tipo_servicio": it["_srv_lbl"] or it["_srv_raw"],
                "responsable": str(it.get("responsable") or it.get("tecnico") or "").strip(),
                "cca_anotado": cca_x,
                "cert_bs": it["_cert_bs"],
                "nombre_archivo_sugerido": nom_pdf_x,
                "tiene_pdf": tiene_pdf_x,
                "estado": est_x,
                "creado_at": res_x["creado_at"],
                "firmado_at": res_x["firmado_at"],
                "fue_descargado": bool(u_desc_at or tot_desc_x > 0),
                "ultimo_descargado_at": u_desc_at,
                "ultimo_descargado_por": u_desc_por,
                "total_descargas": tot_desc_x,
            })

        g_tot_max = tot_desc_sum
        for gk_u in g_cand_keys:
            gd = d_grp_map.get(gk_u) or {}
            if gd.get("ultimo_descargado_at"):
                dt_g = parsear_timestamp_mexico_naive(gd.get("ultimo_descargado_at"))
                if dt_g is not None:
                    desc_cands.append((dt_g, str(gd.get("ultimo_descargado_por") or "").strip()))
            g_tot_max = max(g_tot_max, int(gd.get("total_descargas") or 0))

        if desc_cands:
            desc_cands.sort(key=lambda t: t[0], reverse=True)
            grp_desc_at = desc_cands[0][0].strftime("%Y-%m-%d %H:%M")
            grp_desc_por = desc_cands[0][1]
        else:
            grp_desc_at = None
            grp_desc_por = ""

        pdfs_disp = sum(1 for d in folios_det if d["tiene_pdf"])
        certs_non_na = [it["_cert_bs"] for it in grp_sorted if str(it["_cert_bs"] or "").upper() not in ("", "N/A")]
        if any(str(c).upper() == "PENDIENTE" for c in certs_non_na):
            cert_bs_resumen = "PENDIENTE"
        elif certs_non_na:
            uniq_certs = []
            for c_v in certs_non_na:
                if c_v not in uniq_certs:
                    uniq_certs.append(c_v)
            cert_bs_resumen = ", ".join(uniq_certs[:2]) + ("…" if len(uniq_certs) > 2 else "")
        else:
            cert_bs_resumen = "N/A"

        confirmada_grp = all(it["_confirmada"] for it in grp_sorted)
        nombre_zip = construir_nombre_archivo_lote_zip(
            folios_lista,
            emp_txt,
            srv_resumen,
            ccas=[d.get("cca_anotado") for d in folios_det] if folios_det else None,
        )
        max_id = max((int(it.get("id") or 0) for it in grp_sorted), default=0)

        items_all.append({
            "grupo_key": rep["_gkey"],
            "factura": fact_txt,
            "tiene_factura": tiene_f,
            "fecha_factura": fecha_factura_grp,
            "fecha_orden": fecha_orden_grp,
            "fecha_ref": fecha_ref,
            "cliente": emp_txt,
            "planta": pla_txt,
            "servicio": srv_resumen,
            "responsable": resp_resumen,
            "total_ordenes": len(folios_det),
            "pdfs_disponibles": pdfs_disp,
            "folios_resumen": _formatear_resumen_folios_facturas(folios_lista),
            "folios_lista": folios_lista,
            "folios_detalle": folios_det,
            "cert_bs_resumen": cert_bs_resumen,
            "confirmada": confirmada_grp,
            "nombre_zip_sugerido": nombre_zip,
            "fue_descargado": bool(grp_desc_at or g_tot_max > 0),
            "ultimo_descargado_at": grp_desc_at,
            "ultimo_descargado_por": grp_desc_por,
            "total_descargas": g_tot_max,
            "_sort_id": max_id,
        })

    items_all.sort(
        key=lambda it: (
            str(it.get("fecha_ref") or ""),
            int(it.get("_sort_id") or 0),
            str(it.get("factura") or "").upper(),
        ),
        reverse=True,
    )
    for it in items_all:
        it.pop("_sort_id", None)

    resumen = {
        "total_facturas": len(items_all),
        "total_facturas_distintas": len({str(it["factura"]).upper() for it in items_all if it.get("tiene_factura")}),
        "total_ordenes_amparadas": sum(int(it.get("total_ordenes") or 0) for it in items_all),
        "clientes_distintos": len({str(it.get("cliente") or "").lower() for it in items_all if it.get("cliente")}),
        "con_pdf_listo": sum(1 for it in items_all if int(it.get("pdfs_disponibles") or 0) > 0),
    }

    p_size = max(1, min(int(limit or 35), 200))
    total_items = len(items_all)
    total_pages = max(1, (total_items + p_size - 1) // p_size)
    p_cur = max(1, min(int(page or 1), total_pages))
    start = (p_cur - 1) * p_size
    items_page = items_all[start:start + p_size]

    return {
        "ok": True,
        "estado": est_norm,
        "total": total_items,
        "page": p_cur,
        "limit": p_size,
        "total_pages": total_pages,
        "resumen": resumen,
        "filtros_disponibles": {
            "clientes": filtros_clientes,
            "servicios": filtros_servicios,
        },
        "items": items_page,
    }


def exportar_buscador_facturas_xlsx(
    items: list[dict[str, Any]],
    output_path: str | Path,
    filtros_resumen: str = "",
) -> str:
    """Exporta resultados del Buscador de Facturas a un libro Excel (.xlsx) corporativo."""
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
        from openpyxl.utils import get_column_letter
    except ImportError as exc:
        raise RuntimeError("Se requiere openpyxl para exportar el Buscador de Facturas.") from exc

    wb = Workbook()
    ws = wb.active
    ws.title = "Buscador de Facturas"
    ws.views.sheetView[0].showGridLines = True

    thin = Side(border_style="thin", color="D1D5DB")
    brd = Border(left=thin, right=thin, top=thin, bottom=thin)

    ws.merge_cells("A1:K1")
    ws["A1"] = "BÁSCULAS PESA · BUSCADOR DE FACTURAS Y ÓRDENES AMPARADAS"
    ws["A1"].font = Font(name="Calibri", size=14, bold=True, color="FFFFFF")
    ws["A1"].fill = PatternFill("solid", fgColor="1F2937")
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 28

    sub_txt = f"Exportado: {now_mexico_naive().strftime('%Y-%m-%d %H:%M')} · {len(items)} grupo(s)"
    if filtros_resumen:
        sub_txt += f" · Filtros: {filtros_resumen}"
    ws.merge_cells("A2:K2")
    ws["A2"] = sub_txt
    ws["A2"].font = Font(name="Calibri", size=10, italic=True, color="4B5563")
    ws["A2"].fill = PatternFill("solid", fgColor="F3F4F6")
    ws["A2"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[2].height = 20

    headers = [
        "FACTURA",
        "FECHA FACTURA",
        "CLIENTE",
        "PLANTA / SUCURSAL",
        "FOLIOS AMPARADOS",
        "TOTAL ÓRDENES",
        "SERVICIO",
        "RESPONSABLE",
        "CERT. B&S",
        "CONFIRMADA OS",
        "DESCARGA",
    ]
    row_hdr = 4
    ws.row_dimensions[row_hdr].height = 24
    for col_i, h_txt in enumerate(headers, start=1):
        c = ws.cell(row=row_hdr, column=col_i, value=h_txt)
        c.font = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="C8102E")
        c.border = brd
        c.alignment = Alignment(horizontal="center" if col_i in (1, 2, 6, 9, 10, 11) else "left", vertical="center")

    fill_alt = PatternFill("solid", fgColor="F9FAFB")
    fill_ok = PatternFill("solid", fgColor="DCFCE7")
    fill_pend = PatternFill("solid", fgColor="FEF3C7")

    for idx, it in enumerate(items or [], start=1):
        r_i = row_hdr + idx
        folios_str = ", ".join(it.get("folios_lista") or []) or str(it.get("folios_resumen") or "—")
        dl_txt = (
            f"✓ {it.get('ultimo_descargado_at') or 'Descargado'}"
            if it.get("fue_descargado")
            else ("Sin descargar" if int(it.get("pdfs_disponibles") or 0) > 0 else "Sin PDF")
        )
        vals = [
            str(it.get("factura") or "PENDIENTE"),
            str(it.get("fecha_factura") or it.get("fecha_orden") or "—"),
            str(it.get("cliente") or ""),
            str(it.get("planta") or ""),
            folios_str,
            int(it.get("total_ordenes") or 0),
            str(it.get("servicio") or ""),
            str(it.get("responsable") or ""),
            str(it.get("cert_bs_resumen") or "N/A"),
            "Sí" if it.get("confirmada") else "No",
            dl_txt,
        ]
        for col_i, v in enumerate(vals, start=1):
            c = ws.cell(row=r_i, column=col_i, value=v)
            c.font = Font(name="Calibri", size=10, bold=(col_i == 1), color="111827")
            c.border = brd
            c.alignment = Alignment(
                horizontal="center" if col_i in (1, 2, 6, 9, 10, 11) else "left",
                vertical="center",
                wrap_text=True,
            )
            if idx % 2 == 0:
                c.fill = fill_alt
            if col_i == 11 and it.get("fue_descargado"):
                c.fill = fill_ok
            elif col_i == 1 and not it.get("tiene_factura"):
                c.fill = fill_pend
        ws.row_dimensions[r_i].height = 24

    widths = [18, 15, 32, 28, 34, 14, 22, 22, 18, 15, 22]
    for col_i, w_val in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(col_i)].width = w_val

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(str(out))
    return str(out)


def exportar_buscador_facturas_xlsx_bytes(
    items: list[dict[str, Any]],
    filtros_resumen: str = "",
) -> bytes:
    """Genera el Excel (.xlsx) del Buscador de Facturas en memoria."""
    import tempfile

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_xlsx = Path(tmpdir) / "buscador_facturas.xlsx"
        exportar_buscador_facturas_xlsx(items, tmp_xlsx, filtros_resumen=filtros_resumen)
        return tmp_xlsx.read_bytes()


def exportar_control_recepcion_xlsx_bytes(filas: list[dict[str, Any]]) -> bytes:
    """Genera el libro .xlsx en memoria (mediante archivo temporal aislado) para descarga vía API."""
    import tempfile

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_xlsx = Path(tmpdir) / "control_recepcion.xlsx"
        exportar_control_recepcion_xlsx(filas, tmp_xlsx)
        return tmp_xlsx.read_bytes()


# ── Bitácora de Historial de Descargas (PDF, Lote ZIP deduplicado y Excel) ────
def _limpiar_cca_hist(val: Any) -> str:
    s = str(val or "").strip()
    if not s or _norm_txt(s) in {"pendiente", "n/a", "na", "no aplica", "sin asignar", "entregado", "listo", "emitido", "-"}:
        return ""
    return s


def _formatear_folios_resumen_hist(
    tipo: str,
    folios_lista: list[str],
    resumen_guardado: str,
    cant_archivos: int,
) -> str:
    t_up = str(tipo or "PDF").strip().upper()
    if t_up == "EXCEL":
        return resumen_guardado or "Control de Recepción (.xlsx)"
    if t_up == "ZIP":
        if folios_lista:
            if len(folios_lista) == 1:
                return f"{folios_lista[0]} (1 PDF)"
            from services.lote_format import _es_mismo_lote_dual, formatear_resumen_lote
            res = formatear_resumen_lote(folios_lista)
            if res.get("es_lote_mixto"):
                return f"{res['folios_resumen']} ({len(folios_lista)} PDFs)"
            dual_res = _es_mismo_lote_dual(res.get("folios_ordenados") or folios_lista)
            if dual_res:
                return f"{dual_res} ({len(folios_lista)} PDFs)"
            return f"{folios_lista[0]} a {folios_lista[-1]} ({len(folios_lista)} PDFs)"
        return resumen_guardado or f"Lote ZIP ({max(1, cant_archivos)} PDFs)"
    return (folios_lista[0] if folios_lista else "") or resumen_guardado or ""


def agrupar_y_filtrar_historial_descargas(
    raw_rows: list[dict[str, Any]],
    *,
    periodo: str = "mes",
    usuario: str = "",
    tipo: str = "todos",
    folio: str = "",
    q: str = "",
    page: int = 1,
    limit: int = 35,
    hoy_ref: Optional[date] = None,
) -> dict[str, Any]:
    """Agrupa registros de recepcion_descargas por evento (deduplicando ZIPs), filtra y pagina."""
    hoy = hoy_ref or now_mexico_naive().date()
    per = _norm_txt(periodo) or "mes"
    if per in ("este mes", "mensual"):
        per = "mes"
    elif per in ("esta semana", "semanal"):
        per = "semana"
    elif per in ("all", "todos"):
        per = "todo"

    if per == "hoy":
        d_ini: Optional[date] = hoy
        d_fin: Optional[date] = hoy
    elif per == "semana":
        d_ini = hoy - timedelta(days=hoy.weekday())
        d_fin = hoy
    elif per == "mes":
        d_ini = hoy.replace(day=1)
        d_fin = hoy
    else:
        d_ini = None
        d_fin = None

    grouped: OrderedDict[str, dict[str, Any]] = OrderedDict()
    for idx_r, raw in enumerate(raw_rows or []):
        r = dict(raw)
        rid = int(r.get("id") or 0)
        tipo_r = str(r.get("tipo_descarga") or "PDF").strip().upper() or "PDF"
        if tipo_r not in ("PDF", "ZIP", "EXCEL"):
            tipo_r = "ZIP" if "ZIP" in tipo_r else ("EXCEL" if "XLS" in tipo_r or "EXCEL" in tipo_r else "PDF")

        fol_r = str(r.get("folio") or "").strip()
        gkey_r = str(r.get("grupo_key") or "").strip()
        por_r = str(r.get("descargado_por") or "").strip() or "Recepción"
        rol_r = str(r.get("descargado_por_rol") or "").strip().upper()
        ev_uuid = str(r.get("evento_uuid") or "").strip()
        emp_r = str(r.get("empresa") or "").strip()
        srv_r = str(r.get("servicio") or "").strip()
        cca_r = _limpiar_cca_hist(r.get("cca_anotado"))
        fname_r = str(r.get("nombre_archivo") or "").strip()
        f_res_r = str(r.get("folios_resumen") or "").strip()
        try:
            cant_r = max(1, int(r.get("cantidad_archivos") or 1))
        except Exception:
            cant_r = 1

        dt = parsear_timestamp_mexico_naive(r.get("descargado_at"))
        ts_str = dt.strftime("%Y-%m-%d %H:%M") if dt else str(r.get("descargado_at") or "")[:16]

        if ev_uuid:
            ev_key = f"UUID:{ev_uuid}"
        elif tipo_r == "ZIP":
            g_part = _norm_txt(gkey_r or fname_r or emp_r)
            ev_key = f"ZIP:{g_part}|{_norm_txt(por_r)}|{ts_str}"
        else:
            ev_key = f"ROW:{rid if rid > 0 else idx_r}"

        ev = grouped.get(ev_key)
        if ev is None:
            fecha_iso = dt.date().isoformat() if dt else ""
            dia_leg = f"{dt.day:02d}-{_MESES_ES[dt.month - 1]}-{dt.year}" if dt else ""
            hora_s = dt.strftime("%H:%M") if dt else ""
            ev = {
                "id": rid,
                "evento_uuid": ev_uuid,
                "descargado_at_dt": dt,
                "descargado_at_str": ts_str,
                "fecha_iso": fecha_iso,
                "dia_legible": dia_leg,
                "hora_str": hora_s,
                "descargado_por": por_r,
                "descargado_por_rol": rol_r,
                "tipo_descarga": tipo_r,
                "grupo_key": gkey_r,
                "folios_lista": [],
                "ccas_lista": [],
                "empresa": emp_r,
                "servicio": srv_r,
                "cca_anotado": cca_r,
                "nombre_archivo": fname_r,
                "folios_resumen_raw": f_res_r,
                "cantidad_archivos": cant_r,
            }
            grouped[ev_key] = ev
        else:
            if rid > int(ev.get("id") or 0):
                ev["id"] = rid
            if not ev["empresa"] and emp_r:
                ev["empresa"] = emp_r
            if not ev["servicio"] and srv_r:
                ev["servicio"] = srv_r
            if not ev["nombre_archivo"] and fname_r:
                ev["nombre_archivo"] = fname_r
            if not ev["descargado_por_rol"] and rol_r:
                ev["descargado_por_rol"] = rol_r
            ev["cantidad_archivos"] = max(int(ev.get("cantidad_archivos") or 1), cant_r)

        if fol_r and fol_r.upper() != "EXCEL" and fol_r not in ev["folios_lista"]:
            ev["folios_lista"].append(fol_r)
        if cca_r and cca_r not in ev["ccas_lista"]:
            ev["ccas_lista"].append(cca_r)

    all_events: list[dict[str, Any]] = []
    for ev in grouped.values():
        f_list = ev.pop("folios_lista")
        ccas_list = ev.pop("ccas_lista")
        raw_res = ev.pop("folios_resumen_raw", "")
        dt_obj = ev.pop("descargado_at_dt", None)
        ev["folios_lista"] = f_list
        if ccas_list:
            ev["cca_anotado"] = ", ".join(ccas_list)
        if ev["tipo_descarga"] == "ZIP":
            ev["cantidad_archivos"] = max(int(ev.get("cantidad_archivos") or 1), len(f_list) or 1)
        ev["folios_resumen"] = _formatear_folios_resumen_hist(
            ev["tipo_descarga"], f_list, raw_res, ev["cantidad_archivos"]
        )
        if not ev["nombre_archivo"] and f_list and ev["tipo_descarga"] == "PDF":
            from services.folio_2027_service import sanitizar_folio_archivo
            ev["nombre_archivo"] = f"{sanitizar_folio_archivo(f_list[0])}.pdf"
        if not ev["empresa"] and ev["tipo_descarga"] == "EXCEL":
            ev["empresa"] = "Control de Recepción"
        ev["_dt"] = dt_obj or datetime.min
        all_events.append(ev)

    all_events.sort(key=lambda e: (e["_dt"], int(e.get("id") or 0)), reverse=True)
    usuarios_unicos = sorted({str(e["descargado_por"]).strip() for e in all_events if str(e.get("descargado_por") or "").strip()})

    # Filtrar por período
    in_period: list[dict[str, Any]] = []
    for ev in all_events:
        if d_ini is not None and d_fin is not None:
            dt_ev = ev["_dt"]
            if dt_ev == datetime.min:
                continue
            d_ev = dt_ev.date()
            if d_ev < d_ini or d_ev > d_fin:
                continue
        in_period.append(ev)

    # Filtro rápido por folio/lote (opcional)
    folio_norm = _norm_txt(folio)
    if folio_norm:
        in_period_fol: list[dict[str, Any]] = []
        for ev in in_period:
            fol_hay = _norm_txt(
                f"{ev.get('grupo_key', '')} {ev.get('folios_resumen', '')} {' '.join(ev.get('folios_lista') or [])}"
            )
            if folio_norm in fol_hay or any(folio_norm == _norm_txt(fl) for fl in (ev.get("folios_lista") or [])):
                in_period_fol.append(ev)
        base_summary = in_period_fol
    else:
        base_summary = in_period

    # Resumen KPIs sobre período (+ folio si viene activo)
    total_pdfs = sum(1 for e in base_summary if e["tipo_descarga"] == "PDF")
    total_zips = sum(1 for e in base_summary if e["tipo_descarga"] == "ZIP")
    total_excels = sum(1 for e in base_summary if e["tipo_descarga"] == "EXCEL")
    eventos_hoy = sum(
        1 for e in base_summary
        if e["_dt"] != datetime.min and e["_dt"].date() == hoy
    )
    ult_ev = base_summary[0] if base_summary else None
    resumen = {
        "total_eventos": len(base_summary),
        "eventos_hoy": eventos_hoy,
        "total_pdfs": total_pdfs,
        "total_zips": total_zips,
        "total_excels": total_excels,
        "ultimo_usuario": ult_ev["descargado_por"] if ult_ev else "",
        "ultima_fecha_hora": ult_ev["descargado_at_str"] if ult_ev else "",
    }

    # Aplicar filtros de usuario, tipo y búsqueda libre
    usr_norm = _norm_txt(usuario)
    tipo_norm = str(tipo or "").strip().upper()
    if tipo_norm in ("", "TODOS", "ALL"):
        tipo_norm = ""
    elif "ZIP" in tipo_norm or "LOTE" in tipo_norm:
        tipo_norm = "ZIP"
    elif "XLS" in tipo_norm or "EXCEL" in tipo_norm:
        tipo_norm = "EXCEL"
    elif "PDF" in tipo_norm:
        tipo_norm = "PDF"
    q_norm = _norm_txt(q)

    filtrados: list[dict[str, Any]] = []
    for ev in base_summary:
        if usr_norm and usr_norm not in _norm_txt(ev.get("descargado_por")):
            continue
        if tipo_norm and str(ev.get("tipo_descarga") or "").upper() != tipo_norm:
            continue
        if q_norm:
            hay = _norm_txt(
                f"{ev.get('descargado_por', '')} {ev.get('descargado_por_rol', '')} "
                f"{ev.get('tipo_descarga', '')} {ev.get('folios_resumen', '')} "
                f"{' '.join(ev.get('folios_lista') or [])} {ev.get('grupo_key', '')} "
                f"{ev.get('empresa', '')} {ev.get('servicio', '')} "
                f"{ev.get('cca_anotado', '')} {ev.get('nombre_archivo', '')} "
                f"{ev.get('descargado_at_str', '')}"
            )
            if q_norm not in hay:
                continue
        ev_clean = dict(ev)
        ev_clean.pop("_dt", None)
        filtrados.append(ev_clean)

    lim = max(1, min(int(limit or 35), 200))
    total_items = len(filtrados)
    total_pages = max(1, (total_items + lim - 1) // lim)
    pg = max(1, min(int(page or 1), total_pages))
    start_i = (pg - 1) * lim
    items_out = filtrados[start_i:start_i + lim]

    return {
        "ok": True,
        "resumen": resumen,
        "usuarios": usuarios_unicos,
        "items": items_out,
        "total": total_items,
        "page": pg,
        "limit": lim,
        "total_pages": total_pages,
    }


def exportar_historial_descargas_xlsx(items: list[dict[str, Any]], output_path: str | Path) -> str:
    """Exporta la bitácora filtrada de Historial de Descargas a un archivo Excel (.xlsx)."""
    import openpyxl
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Historial Descargas"
    ws.views.sheetView[0].showGridLines = True

    headers = [
        "Fecha y Hora",
        "Quién Descargó",
        "Rol",
        "Tipo",
        "Folio(s)",
        "Empresa",
        "Servicio",
        "CCA Anotado",
        "Cant. Archivos",
        "Archivo Descargado",
    ]
    thin = Side(style="thin", color="D1D5DB")
    med = Side(style="medium", color="1D1D1F")
    brd_c = Border(left=thin, right=thin, top=thin, bottom=thin)
    brd_h = Border(left=thin, right=thin, top=med, bottom=med)
    fill_h = PatternFill(start_color="F3F4F6", end_color="F3F4F6", fill_type="solid")
    fill_pdf = PatternFill(start_color="DBEAFE", end_color="DBEAFE", fill_type="solid")
    fill_zip = PatternFill(start_color="FEF3C7", end_color="FEF3C7", fill_type="solid")
    fill_xls = PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid")
    f_h = Font(name="Calibri", size=11, bold=True, color="111827")
    f_d = Font(name="Calibri", size=10, bold=False, color="111827")

    for col_i, h in enumerate(headers, start=1):
        c = ws.cell(row=1, column=col_i, value=h)
        c.font = f_h
        c.fill = fill_h
        c.border = brd_h
        c.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 24

    for r_i, it in enumerate(items or [], start=2):
        t_val = str(it.get("tipo_descarga") or "PDF").upper()
        t_lbl = "Lote ZIP" if t_val == "ZIP" else ("Excel" if t_val == "EXCEL" else "PDF")
        fol_txt = str(it.get("folios_resumen") or "")
        if it.get("folios_lista") and len(it["folios_lista"]) > 1:
            fol_txt = f"{fol_txt} [{', '.join(it['folios_lista'])}]"
        vals = [
            str(it.get("descargado_at_str") or ""),
            str(it.get("descargado_por") or ""),
            str(it.get("descargado_por_rol") or ""),
            t_lbl,
            fol_txt,
            str(it.get("empresa") or ""),
            str(it.get("servicio") or ""),
            str(it.get("cca_anotado") or ""),
            int(it.get("cantidad_archivos") or 1),
            str(it.get("nombre_archivo") or ""),
        ]
        for col_i, val in enumerate(vals, start=1):
            c = ws.cell(row=r_i, column=col_i, value=val)
            c.font = f_d
            c.border = brd_c
            c.alignment = Alignment(
                horizontal="center" if col_i in (1, 3, 4, 8, 9) else "left",
                vertical="center",
                wrap_text=True,
            )
            if col_i == 4:
                c.font = Font(name="Calibri", size=10, bold=True, color="111827")
                if t_val == "ZIP":
                    c.fill = fill_zip
                elif t_val == "EXCEL":
                    c.fill = fill_xls
                else:
                    c.fill = fill_pdf
        ws.row_dimensions[r_i].height = 22

    widths = [18, 22, 14, 13, 30, 30, 20, 16, 14, 48]
    for col_i, w_val in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(col_i)].width = w_val

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(str(out))
    return str(out)

# ── Repositorio síncrono PostgreSQL / API (Windows PyQt6 en QThreadPool) ─────
_SQL_ORDENES_CONTROL_PG = """
SELECT sub.id,
       sub.folio_os,
       sub.fecha,
       sub.creado_formato_at,
       sub.creado_por,
       sub.firmado_at,
       sub.id_lote,
       sub.modalidad,
       sub.estado,
       sub.estatus,
       sub.pendiente_firma,
       sub.es_entrenamiento,
       sub.id_tecnico,
       sub.responsable,
       sub.empresa,
       sub.tipo_servicio,
       sub.id_equipo,
       sub.modelo,
       sub.datos_tecnicos_json,
       sub.numero_cca,
       sub.numero_dve,
       sub.tiene_pdf,
       sub.tiene_adjunto,
       sub.pdf_path,
       sub.pdf_url,
       sub.motivo_no_utilizada,
       sub.motivo_no_utilizada_por,
       sub.motivo_no_utilizada_fecha
FROM (
    SELECT DISTINCT ON (os.folio_os)
        os.id,
        os.folio_os,
        os.fecha,
        COALESCE(os.creado_formato_at, os.created_at, os.fecha::timestamp)::text AS creado_formato_at,
        COALESCE(os.creado_por, '') AS creado_por,
        os.firmado_at::text AS firmado_at,
        os.id_lote,
        os.modalidad,
        os.estado,
        COALESCE(os.estatus, os.estado) AS estatus,
        COALESCE(os.pendiente_firma, FALSE) AS pendiente_firma,
        COALESCE(os.es_entrenamiento, FALSE) AS es_entrenamiento,
        os.id_tecnico,
        COALESCE(tc.nombre_completo, 'Sin asignar') AS responsable,
        COALESCE(cl.razon_social, CASE WHEN (os.folio_os ILIKE 'OSOCC-%%' OR os.folio_os ILIKE 'OSOI-%%' OR os.folio_os ILIKE 'OSOCS-%%') THEN COALESCE(os.ubicacion, 'Stock / Taller Básculas PESA') ELSE 'Sin cliente' END) AS empresa,
        COALESCE(ts.nombre, os.tipo_servicio, '') AS tipo_servicio,
        COALESCE(os.id_equipo, '') AS id_equipo,
        COALESCE(os.modelo, '') AS modelo,
        os.datos_tecnicos_json,
        COALESCE(os.numero_cca, '') AS numero_cca,
        COALESCE(os.numero_dve, '') AS numero_dve,
        (COALESCE(os.has_pdf, FALSE) OR COALESCE(os.pdf_generado, FALSE)
         OR os.pdf_b64 IS NOT NULL OR os.pdf_base64 IS NOT NULL) AS tiene_pdf,
        EXISTS(SELECT 1 FROM adjuntos_os adj WHERE adj.id_os = os.id) AS tiene_adjunto,
        os.pdf_path,
        os.pdf_url,
        COALESCE(NULLIF(TRIM(os.motivo_no_utilizada), ''), NULLIF(TRIM(os.motivo_cancelacion), ''), '') AS motivo_no_utilizada,
        COALESCE(NULLIF(TRIM(os.motivo_no_utilizada_por), ''), NULLIF(TRIM(os.cancelada_por), ''), '') AS motivo_no_utilizada_por,
        COALESCE(os.motivo_no_utilizada_fecha, os.fecha_cancelacion)::text AS motivo_no_utilizada_fecha
    FROM ordenes_servicio os
    LEFT JOIN (SELECT DISTINCT ON (id) id, razon_social FROM cat_clientes ORDER BY id) cl ON os.id_cliente = cl.id
    LEFT JOIN (SELECT DISTINCT ON (id) id, nombre_completo FROM cat_tecnicos ORDER BY id) tc ON os.id_tecnico = tc.id
    LEFT JOIN (SELECT DISTINCT ON (id) id, nombre FROM cat_tipo_servicio ORDER BY id) ts ON os.id_tipo_servicio = ts.id
    WHERE COALESCE(os.es_entrenamiento, FALSE) = FALSE
      AND UPPER(TRIM(COALESCE(os.folio_os, ''))) NOT LIKE 'ENT-%%'
      AND (os.estado IS NULL OR UPPER(TRIM(os.estado)) NOT IN ('ELIMINADO', 'ELIMINADA'))
      AND (os.estatus IS NULL OR UPPER(TRIM(os.estatus)) NOT IN ('ELIMINADO', 'ELIMINADA'))
      {extra_where}
    ORDER BY os.folio_os, os.id DESC
) sub
ORDER BY sub.fecha DESC NULLS LAST, sub.id DESC
LIMIT %s
"""


class ControlRecepcionDesktopRepo:
    """Acceso ligero y thread-safe a API Render / PostgreSQL para Control de Recepción en Windows."""

    _ddl_done: bool = False
    _backfill_done: bool = False
    _ddl_lock = threading.Lock()

    @classmethod
    def asegurar_tabla(cls, conn) -> None:
        if cls._ddl_done and cls._backfill_done:
            return
        with cls._ddl_lock:
            if cls._ddl_done and cls._backfill_done:
                return
            try:
                conn.rollback()
            except Exception:
                pass
            with conn.cursor() as cur:
                if not cls._ddl_done:
                    cur.execute("ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS es_entrenamiento BOOLEAN DEFAULT FALSE")
                    cur.execute("ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS motivo_no_utilizada TEXT")
                    cur.execute("ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS motivo_no_utilizada_por TEXT")
                    cur.execute("ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS motivo_no_utilizada_fecha TIMESTAMP")
                    cur.execute("ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS aviso_no_utilizada_enviado BOOLEAN DEFAULT FALSE")
                    cur.execute("CREATE INDEX IF NOT EXISTS idx_ordenes_entrenamiento ON ordenes_servicio(es_entrenamiento, fecha DESC)")
                    cur.execute(DDL_CONTROL_RECEPCION_PG)
                    cur.execute(DDL_CONTROL_RECEPCION_IDX_PG)
                    cur.execute(DDL_RECEPCION_DESCARGAS_PG)
                    cur.execute(DDL_RECEPCION_DESCARGAS_IDX_FOLIO_PG)
                    cur.execute(DDL_RECEPCION_DESCARGAS_IDX_GRUPO_PG)
                    for ddl_m in DDL_RECEPCION_DESCARGAS_MIGRATE_PG:
                        cur.execute(ddl_m)
                    for ddl_f in DDL_FECHAS_TRAZABILIDAD_PG:
                        cur.execute(ddl_f)
                    conn.commit()
                    cls._ddl_done = True
                if not cls._backfill_done:
                    try:
                        cur.execute("SAVEPOINT sp_backfill_creado")
                        cur.execute(SQL_BACKFILL_CREADO_PG)
                        cur.execute("RELEASE SAVEPOINT sp_backfill_creado")
                    except Exception:
                        try:
                            cur.execute("ROLLBACK TO SAVEPOINT sp_backfill_creado")
                            cur.execute(SQL_BACKFILL_CREADO_FALLBACK_PG)
                        except Exception:
                            conn.rollback()
                    try:
                        cur.execute("SAVEPOINT sp_backfill_fir")
                        cur.execute(SQL_BACKFILL_FIRMADO_PG)
                        cur.execute("RELEASE SAVEPOINT sp_backfill_fir")
                    except Exception as exc_bf:
                        try:
                            cur.execute("ROLLBACK TO SAVEPOINT sp_backfill_fir")
                        except Exception:
                            conn.rollback()
                        logger.debug("Backfill firmado_at omitido en desktop: %s", exc_bf)
                    try:
                        cur.execute("SAVEPOINT sp_backfill_desc")
                        cur.execute(SQL_BACKFILL_RECEPCION_DESCARGAS_PG)
                        cur.execute(SQL_BACKFILL_RECEPCION_DESCARGAS_REST_PG)
                        cur.execute("RELEASE SAVEPOINT sp_backfill_desc")
                    except Exception as exc_bd:
                        try:
                            cur.execute("ROLLBACK TO SAVEPOINT sp_backfill_desc")
                        except Exception:
                            conn.rollback()
                        logger.debug("Backfill recepcion_descargas omitido en desktop: %s", exc_bd)
                    cls._backfill_done = True
            conn.commit()

    @classmethod
    def fetch_control(
        cls,
        desde: Optional[str] = None,
        hasta: Optional[str] = None,
        q: str = "",
        solo_pendientes: bool = False,
        tecnico: str = "",
        kpi_filter: str = "",
        limit: int = 1200,
        periodo: Optional[str] = None,
        page: Optional[int] = None,
        page_size: int = 35,
        criterio_fecha: str = "creacion",
    ) -> dict[str, Any]:
        crit = normalizar_criterio_fecha(criterio_fecha)
        from services.api_client import api_client
        if api_client.should_use_api():
            params: dict[str, Any] = {
                "q": q or "",
                "solo_pendientes": bool(solo_pendientes),
                "tecnico": tecnico or "",
                "kpi_filter": kpi_filter or "",
                "limit": int(limit),
                "criterio_fecha": crit,
            }
            if periodo:
                params["periodo"] = str(periodo).strip().lower()
            if desde:
                params["desde"] = str(desde)[:10]
            if hasta:
                params["hasta"] = str(hasta)[:10]
            if page is not None:
                params["page"] = int(page)
                params["page_size"] = int(page_size)
            resp = api_client.get("/api/recepcion/control", params=params, timeout=(10.0, 35.0))
            code = int(getattr(resp, "status_code", 0) or 0)
            if code != 200:
                detail = ""
                try:
                    detail = str((resp.json() or {}).get("detail") or "")
                except Exception:
                    detail = str(getattr(resp, "text", "") or "")[:240]
                logger.error(
                    "Error Control de Recepción API GET /api/recepcion/control params=%s HTTP %s: %s",
                    params,
                    code,
                    detail or str(getattr(resp, "text", "") or "")[:300],
                )
                if code == 403:
                    raise PermissionError(f"HTTP 403: {detail or 'Acceso denegado.'}")
                raise RuntimeError(f"HTTP {code}: {detail or 'Error al cargar Control de Recepción'}")
            payload = resp.json() or {}
            filas_res = list(payload.get("filas") or payload.get("items") or [])
            tec_res = list(payload.get("tecnicos") or payload.get("responsables") or [])
            payload.setdefault("filas", filas_res)
            payload.setdefault("items", filas_res)
            payload.setdefault("tecnicos", tec_res)
            payload.setdefault("responsables", tec_res)
            payload.setdefault("criterio_fecha", crit)
            return payload

        from database.connection import db_pool

        conn = db_pool.get_connection()
        try:
            cls.asegurar_tabla(conn)
            where_parts: list[str] = []
            params: list[Any] = []
            if crit == "firmado":
                if desde and hasta:
                    where_parts.append(
                        "(os.firmado_at IS NULL OR (os.firmado_at::date >= %s::date AND os.firmado_at::date <= %s::date))"
                    )
                    params.extend([str(desde)[:10], str(hasta)[:10]])
                elif desde:
                    where_parts.append("(os.firmado_at IS NULL OR os.firmado_at::date >= %s::date)")
                    params.append(str(desde)[:10])
                elif hasta:
                    where_parts.append("(os.firmado_at IS NULL OR os.firmado_at::date <= %s::date)")
                    params.append(str(hasta)[:10])
            else:
                if desde:
                    where_parts.append("COALESCE(os.creado_formato_at::date, os.fecha::date) >= %s::date")
                    params.append(str(desde)[:10])
                if hasta:
                    where_parts.append("COALESCE(os.creado_formato_at::date, os.fecha::date) <= %s::date")
                    params.append(str(hasta)[:10])
            extra_where = ("AND " + " AND ".join(where_parts)) if where_parts else ""
            params.append(int(limit))

            with conn.cursor() as cur:
                cur.execute(_SQL_ORDENES_CONTROL_PG.format(extra_where=extra_where), tuple(params))
                cols = [d[0] for d in cur.description]
                ordenes_rows = [dict(zip(cols, row)) for row in cur.fetchall()]

                cur.execute(
                    """
                    SELECT grupo_key, factura_estatus, certificado_bs, confirmacion_os,
                           confirmacion_os_por, confirmacion_os_fecha, check_escaneada_manual,
                           notas_recepcion, updated_at, updated_by
                    FROM control_recepcion
                    """
                )
                ov_cols = [d[0] for d in cur.description]
                overrides = {
                    str(r[0]): dict(zip(ov_cols, r))
                    for r in cur.fetchall()
                    if r and r[0]
                }

                descargas_by_folio: dict[str, dict[str, Any]] = {}
                descargas_by_grupo: dict[str, dict[str, Any]] = {}
                try:
                    cur.execute(
                        """
                        SELECT UPPER(TRIM(folio)) AS k,
                               MAX(descargado_at)::text AS ultimo_descargado_at,
                               (ARRAY_AGG(descargado_por ORDER BY descargado_at DESC, id DESC))[1] AS ultimo_descargado_por,
                               COUNT(*)::int AS total_descargas
                        FROM recepcion_descargas
                        WHERE COALESCE(TRIM(folio), '') <> ''
                          AND UPPER(COALESCE(tipo_descarga, 'PDF')) <> 'EXCEL'
                        GROUP BY UPPER(TRIM(folio))
                        """
                    )
                    for r in cur.fetchall():
                        descargas_by_folio[str(r[0])] = {
                            "ultimo_descargado_at": r[1],
                            "ultimo_descargado_por": r[2] or "",
                            "total_descargas": int(r[3] or 0),
                        }
                    cur.execute(
                        """
                        SELECT UPPER(TRIM(grupo_key)) AS k,
                               MAX(descargado_at)::text AS ultimo_descargado_at,
                               (ARRAY_AGG(descargado_por ORDER BY descargado_at DESC, id DESC))[1] AS ultimo_descargado_por,
                               COUNT(DISTINCT COALESCE(NULLIF(TRIM(evento_uuid), ''), id::text))::int AS total_descargas
                        FROM recepcion_descargas
                        WHERE COALESCE(TRIM(grupo_key), '') <> ''
                          AND UPPER(COALESCE(tipo_descarga, 'PDF')) <> 'EXCEL'
                        GROUP BY UPPER(TRIM(grupo_key))
                        """
                    )
                    for r in cur.fetchall():
                        descargas_by_grupo[str(r[0])] = {
                            "ultimo_descargado_at": r[1],
                            "ultimo_descargado_por": r[2] or "",
                            "total_descargas": int(r[3] or 0),
                        }
                except Exception as exc_d:
                    logger.debug("Consulta recepcion_descargas omitida: %s", exc_d)

            all_filas = agrupar_ordenes_control_recepcion(
                ordenes_rows,
                overrides,
                descargas_by_folio=descargas_by_folio,
                descargas_by_grupo=descargas_by_grupo,
                criterio_fecha=crit,
            )
            kpis = calcular_kpis_control_recepcion(all_filas)
            tecnicos_unicos = sorted({f["responsable"] for f in all_filas if f.get("responsable")})
            filas_filtradas = filtrar_filas_control_recepcion(
                all_filas,
                q=q,
                solo_pendientes=solo_pendientes,
                tecnico=tecnico,
                kpi_filter=kpi_filter,
            )
            p_size = max(1, int(page_size or 35))
            total_f = len(filas_filtradas)
            total_pages = max(1, (total_f + p_size - 1) // p_size)
            if page is not None:
                p_cur = max(1, min(int(page), total_pages))
                start = (p_cur - 1) * p_size
                filas_out = filas_filtradas[start:start + p_size]
            else:
                p_cur = 1
                filas_out = filas_filtradas
            return {
                "ok": True,
                "criterio_fecha": crit,
                "total": total_f,
                "total_sin_filtro": len(all_filas),
                "page": p_cur,
                "page_size": p_size,
                "total_pages": total_pages,
                "kpis": kpis,
                "tecnicos": tecnicos_unicos,
                "responsables": tecnicos_unicos,
                "filas": filas_out,
                "items": filas_out,
            }
        finally:
            db_pool.release_connection(conn)

    @classmethod
    def descargar_pdf_folio(
        cls,
        folio: str,
        grupo_key: Optional[str] = None,
        updated_by: str = "",
        user_role: str = "",
    ) -> tuple[bytes, dict[str, str]]:
        fol = str(folio or "").strip()
        if not fol:
            raise ValueError("folio vacío")

        from services.api_client import api_client
        if api_client.should_use_api():
            from urllib.parse import quote
            params = {"grupo_key": grupo_key} if grupo_key else None
            resp = api_client.get(
                f"/api/recepcion/descargar/pdf/{quote(fol, safe='')}",
                params=params,
                timeout=(10.0, 60.0),
            )
            code = int(getattr(resp, "status_code", 0) or 0)
            if code != 200:
                detail = ""
                try:
                    detail = str((resp.json() or {}).get("detail") or "")
                except Exception:
                    detail = str(getattr(resp, "text", "") or "")[:240]
                if code == 403:
                    raise PermissionError(f"HTTP 403: {detail or 'Sin permiso para descargar'}")
                raise RuntimeError(f"HTTP {code}: {detail or f'No se pudo descargar PDF de {fol}'}")
            raw = bytes(getattr(resp, "content", b"") or b"")
            if not raw:
                raise RuntimeError(f"PDF vacío recibido para {fol}")
            hdrs = getattr(resp, "headers", {}) or {}
            meta = {
                "descargado_at": str(hdrs.get("X-Descargado-At") or now_mexico_naive().strftime("%Y-%m-%d %H:%M")),
                "descargado_por": str(hdrs.get("X-Descargado-Por") or updated_by or "Recepción"),
                "suggested_filename": str(hdrs.get("X-Suggested-Filename") or "").strip(),
            }
            return raw, meta

        import base64
        from database.connection import db_pool
        from services.file_naming import construir_nombre_archivo_pdf

        conn = db_pool.get_connection()
        try:
            cls.asegurar_tabla(conn)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT os.id, os.folio_os, os.pdf_b64, os.pdf_base64, os.pdf_path,
                           COALESCE(cl.razon_social, CASE WHEN (os.folio_os ILIKE 'OSOCC-%%' OR os.folio_os ILIKE 'OSOI-%%' OR os.folio_os ILIKE 'OSOCS-%%') THEN COALESCE(os.ubicacion, 'Stock / Taller Básculas PESA') ELSE 'Sin cliente' END) AS empresa,
                           COALESCE(os.id_equipo, '') AS id_equipo,
                           COALESCE(os.modelo, '') AS modelo,
                           COALESCE(ts.nombre, os.tipo_servicio, '') AS tipo_servicio,
                           COALESCE(os.numero_cca, '') AS numero_cca,
                           os.datos_tecnicos_json,
                           os.id_lote
                    FROM ordenes_servicio os
                    LEFT JOIN cat_clientes cl ON os.id_cliente = cl.id
                    LEFT JOIN cat_tipo_servicio ts ON os.id_tipo_servicio = ts.id
                    WHERE UPPER(TRIM(os.folio_os)) = UPPER(TRIM(%s))
                    ORDER BY os.id DESC LIMIT 1
                    """,
                    (fol,),
                )
                row = cur.fetchone()
                if not row:
                    raise RuntimeError(f"Orden '{fol}' no encontrada")
                actual_fol = str(row[1] or fol).strip()
                raw_bytes: Optional[bytes] = None
                for b64_cand in (row[2], row[3]):
                    if b64_cand:
                        try:
                            raw_bytes = base64.b64decode(str(b64_cand).strip())
                            if raw_bytes:
                                break
                        except Exception:
                            raw_bytes = None
                if not raw_bytes and row[4] and Path(str(row[4])).is_file():
                    raw_bytes = Path(str(row[4])).read_bytes()
                if not raw_bytes:
                    raise RuntimeError(f"PDF no disponible para '{actual_fol}'")
                cert_bs_rec = None
                try:
                    cur.execute(
                        """
                        SELECT certificado_bs FROM control_recepcion
                        WHERE grupo_key = ANY(%s)
                        ORDER BY updated_at DESC NULLS LAST LIMIT 1
                        """,
                        ([k for k in (grupo_key, row[11], actual_fol) if k],),
                    )
                    r_cr = cur.fetchone()
                    if r_cr:
                        cert_bs_rec = r_cr[0]
                except Exception:
                    pass
                srv_lbl_fn = formatear_tipo_servicio_recepcion(row[8], actual_fol)
                ord_meta_pdf = {
                    "folio_os": actual_fol,
                    "empresa": row[5],
                    "id_equipo": row[6],
                    "modelo": row[7],
                    "tipo_servicio": srv_lbl_fn,
                    "numero_cca": row[9],
                    "datos_tecnicos_json": row[10],
                }
                from services.file_naming import extraer_cca_anotado, extraer_id_instrumento
                suggested_fn = construir_nombre_archivo_pdf(
                    ord_meta_pdf,
                    {"certificado_bs": cert_bs_rec},
                    es_lote=bool(row[11]),
                )
                id_inst_fn = extraer_id_instrumento(ord_meta_pdf)
                cca_fn = extraer_cca_anotado(ord_meta_pdf, {"certificado_bs": cert_bs_rec}, es_lote=bool(row[11]))
                ev_uuid = uuid.uuid4().hex
                now_mx = now_mexico_naive()
                por_nom = str(updated_by or "Recepción").strip() or "Recepción"
                cur.execute(
                    """
                    INSERT INTO recepcion_descargas (
                        folio, grupo_key, tipo_descarga, descargado_por, descargado_por_rol, descargado_at,
                        evento_uuid, empresa, servicio, id_instrumento, cca_anotado, nombre_archivo,
                        folios_resumen, cantidad_archivos
                    ) VALUES (%s, %s, 'PDF', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        actual_fol,
                        grupo_key or actual_fol,
                        por_nom,
                        user_role or None,
                        now_mx,
                        ev_uuid,
                        str(row[5] or ""),
                        srv_lbl_fn,
                        id_inst_fn,
                        cca_fn,
                        suggested_fn,
                        actual_fol,
                        1,
                    ),
                )
            conn.commit()
            return raw_bytes, {
                "descargado_at": now_mx.strftime("%Y-%m-%d %H:%M"),
                "descargado_por": por_nom,
                "suggested_filename": suggested_fn,
            }
        finally:
            db_pool.release_connection(conn)

    @classmethod
    def descargar_lote_zip(
        cls,
        folios: list[str],
        grupo_key: Optional[str] = None,
        empresa: str = "",
        servicio: str = "",
        updated_by: str = "",
        user_role: str = "",
    ) -> tuple[bytes, dict[str, Any]]:
        clean_folios = [str(f or "").strip() for f in (folios or []) if str(f or "").strip()]
        if not clean_folios:
            raise ValueError("Lista de folios vacía")

        from services.api_client import api_client
        if api_client.should_use_api():
            resp = api_client.post(
                "/api/recepcion/descargar/lote-zip",
                json_body={
                    "folios": clean_folios,
                    "grupo_key": grupo_key,
                    "empresa": empresa,
                },
                timeout=(10.0, 90.0),
            )
            code = int(getattr(resp, "status_code", 0) or 0)
            if code != 200:
                detail = ""
                try:
                    detail = str((resp.json() or {}).get("detail") or "")
                except Exception:
                    detail = str(getattr(resp, "text", "") or "")[:240]
                if code == 403:
                    raise PermissionError(f"HTTP 403: {detail or 'Sin permiso para descargar lote'}")
                raise RuntimeError(f"HTTP {code}: {detail or 'Error generando .zip del lote'}")
            raw = bytes(getattr(resp, "content", b"") or b"")
            hdrs = getattr(resp, "headers", {}) or {}
            inc_raw = str(hdrs.get("X-Folios-Incluidos") or "")
            incluidos = [x.strip() for x in inc_raw.split(",") if x.strip()] or clean_folios
            meta = {
                "descargado_at": str(hdrs.get("X-Descargado-At") or now_mexico_naive().strftime("%Y-%m-%d %H:%M")),
                "descargado_por": str(hdrs.get("X-Descargado-Por") or updated_by or "Recepción"),
                "folios_incluidos": incluidos,
                "suggested_filename": str(hdrs.get("X-Suggested-Filename") or "").strip(),
            }
            return raw, meta

        import base64
        import io
        import zipfile
        from database.connection import db_pool
        from services.file_naming import (
            construir_nombre_archivo_lote_zip,
            construir_nombre_archivo_pdf,
            desambiguar_nombre_en_zip,
            extraer_cca_anotado,
        )

        conn = db_pool.get_connection()
        try:
            cls.asegurar_tabla(conn)
            buf = io.BytesIO()
            incluidos: list[str] = []
            ccas_zip: list[Optional[str]] = []
            emp_eff = str(empresa or "").strip()
            srv_eff = str(servicio or "").strip()
            usados_zip: dict[str, int] = {}
            now_mx = now_mexico_naive()
            por_nom = str(updated_by or "Recepción").strip() or "Recepción"
            with conn.cursor() as cur:
                cert_bs_rec = None
                try:
                    cur.execute(
                        """
                        SELECT certificado_bs FROM control_recepcion
                        WHERE grupo_key = ANY(%s)
                        ORDER BY updated_at DESC NULLS LAST LIMIT 1
                        """,
                        ([k for k in (grupo_key, clean_folios[0]) if k],),
                    )
                    r_cr = cur.fetchone()
                    if r_cr:
                        cert_bs_rec = r_cr[0]
                except Exception:
                    pass
                rec_meta = {"certificado_bs": cert_bs_rec}
                es_lote_f = len(clean_folios) > 1 or bool(grupo_key)

                meta_zip_items: list[dict[str, str]] = []
                with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                    for fol in clean_folios:
                        cur.execute(
                            """
                            SELECT os.folio_os, os.pdf_b64, os.pdf_base64, os.pdf_path,
                                   COALESCE(cl.razon_social, CASE WHEN (os.folio_os ILIKE 'OSOCC-%%' OR os.folio_os ILIKE 'OSOI-%%' OR os.folio_os ILIKE 'OSOCS-%%') THEN COALESCE(os.ubicacion, 'Stock / Taller Básculas PESA') ELSE 'Sin cliente' END) AS empresa,
                                   COALESCE(os.id_equipo, '') AS id_equipo,
                                   COALESCE(os.modelo, '') AS modelo,
                                   COALESCE(ts.nombre, os.tipo_servicio, '') AS tipo_servicio,
                                   COALESCE(os.numero_cca, '') AS numero_cca,
                                   os.datos_tecnicos_json
                            FROM ordenes_servicio os
                            LEFT JOIN cat_clientes cl ON os.id_cliente = cl.id
                            LEFT JOIN cat_tipo_servicio ts ON os.id_tipo_servicio = ts.id
                            WHERE UPPER(TRIM(os.folio_os)) = UPPER(TRIM(%s))
                            ORDER BY os.id DESC LIMIT 1
                            """,
                            (fol,),
                        )
                        row = cur.fetchone()
                        if not row:
                            continue
                        actual_fol = str(row[0] or fol).strip()
                        raw_bytes: Optional[bytes] = None
                        for b64_cand in (row[1], row[2]):
                            if b64_cand:
                                try:
                                    raw_bytes = base64.b64decode(str(b64_cand).strip())
                                    if raw_bytes:
                                        break
                                except Exception:
                                    raw_bytes = None
                        if not raw_bytes and row[3] and Path(str(row[3])).is_file():
                            raw_bytes = Path(str(row[3])).read_bytes()
                        if raw_bytes:
                            if not emp_eff:
                                emp_eff = str(row[4] or "").strip()
                            srv_fol = formatear_tipo_servicio_recepcion(row[7], actual_fol)
                            if not srv_eff:
                                srv_eff = srv_fol
                            ord_meta = {
                                "folio_os": actual_fol,
                                "empresa": emp_eff or row[4],
                                "id_equipo": row[5],
                                "modelo": row[6],
                                "tipo_servicio": srv_fol,
                                "numero_cca": row[8],
                                "datos_tecnicos_json": row[9],
                            }
                            inner_name = desambiguar_nombre_en_zip(
                                construir_nombre_archivo_pdf(ord_meta, rec_meta, es_lote=es_lote_f),
                                usados_zip,
                            )
                            zf.writestr(inner_name, raw_bytes)
                            incluidos.append(actual_fol)
                            cca_val_x = extraer_cca_anotado(ord_meta, rec_meta, es_lote=es_lote_f) or ""
                            ccas_zip.append(cca_val_x or None)
                            from services.file_naming import extraer_id_instrumento
                            meta_zip_items.append({
                                "folio": actual_fol,
                                "empresa": str(ord_meta["empresa"] or emp_eff or ""),
                                "servicio": srv_fol,
                                "id_instrumento": extraer_id_instrumento(ord_meta),
                                "cca_anotado": cca_val_x,
                            })
                if not incluidos:
                    raise RuntimeError("Ninguno de los folios del lote tiene PDF disponible.")
                from services.lote_format import formatear_resumen_lote
                res_zip_l = formatear_resumen_lote(incluidos)
                zip_sug = construir_nombre_archivo_lote_zip(incluidos, emp_eff, srv_eff, ccas=ccas_zip)
                ev_uuid = uuid.uuid4().hex
                if len(incluidos) > 1:
                    fol_resumen = (
                        f"{res_zip_l['folios_resumen']} ({len(incluidos)} PDFs)"
                        if res_zip_l.get("es_lote_mixto")
                        else f"{incluidos[0]} a {incluidos[-1]} ({len(incluidos)} PDFs)"
                    )
                else:
                    fol_resumen = f"{incluidos[0]} (1 PDF)"
                for m_item in meta_zip_items:
                    cur.execute(
                        """
                        INSERT INTO recepcion_descargas (
                            folio, grupo_key, tipo_descarga, descargado_por, descargado_por_rol, descargado_at,
                            evento_uuid, empresa, servicio, id_instrumento, cca_anotado, nombre_archivo,
                            folios_resumen, cantidad_archivos
                        ) VALUES (%s, %s, 'ZIP', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            m_item["folio"],
                            grupo_key or clean_folios[0],
                            por_nom,
                            user_role or None,
                            now_mx,
                            ev_uuid,
                            m_item["empresa"] or emp_eff,
                            m_item["servicio"] or srv_eff,
                            m_item["id_instrumento"],
                            m_item["cca_anotado"],
                            zip_sug,
                            fol_resumen,
                            len(incluidos),
                        ),
                    )
            conn.commit()
            return buf.getvalue(), {
                "descargado_at": now_mx.strftime("%Y-%m-%d %H:%M"),
                "descargado_por": por_nom,
                "folios_incluidos": incluidos,
                "suggested_filename": zip_sug,
            }
        finally:
            db_pool.release_connection(conn)

    @classmethod
    def patch_grupo(
        cls,
        grupo_key: str,
        updates: dict[str, Any],
        updated_by: str,
    ) -> dict[str, Any]:
        gkey = str(grupo_key or "").strip()
        if not gkey:
            raise ValueError("grupo_key vacío")

        from services.api_client import api_client
        if api_client.should_use_api():
            from urllib.parse import quote
            path = f"/api/recepcion/control/{quote(gkey, safe='')}"
            resp = api_client.patch(
                path,
                json_body=dict(updates or {}),
                timeout=(10.0, 30.0),
            )
            code = int(getattr(resp, "status_code", 0) or 0)
            if code != 200:
                detail = ""
                try:
                    detail = str((resp.json() or {}).get("detail") or "")
                except Exception:
                    detail = str(getattr(resp, "text", "") or "")[:240]
                logger.error(
                    "Error Control de Recepción API PATCH %s HTTP %s: %s",
                    path,
                    code,
                    detail or str(getattr(resp, "text", "") or "")[:300],
                )
                if code == 403:
                    raise PermissionError(f"HTTP 403: {detail or 'Acceso denegado.'}")
                raise RuntimeError(f"HTTP {code}: {detail or 'Error actualizando grupo'}")
            return resp.json() or {}

        from database.connection import db_pool

        now_mx = now_mexico_naive()
        conn = db_pool.get_connection()
        try:
            cls.asegurar_tabla(conn)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT factura_estatus, certificado_bs, confirmacion_os,
                           confirmacion_os_por, confirmacion_os_fecha,
                           check_escaneada_manual, notas_recepcion
                    FROM control_recepcion
                    WHERE grupo_key = %s
                    """,
                    (gkey,),
                )
                prev = cur.fetchone()
                cur_factura = prev[0] if prev else "PENDIENTE"
                cur_cert = prev[1] if prev else None
                cur_conf = bool(prev[2]) if prev else False
                cur_conf_por = prev[3] if prev else None
                cur_conf_fecha = prev[4] if prev else None
                cur_chk = prev[5] if prev else None
                cur_notas = prev[6] if prev else None

                if "factura_estatus" in updates:
                    cur_factura = normalizar_factura_estatus(updates["factura_estatus"])
                if "certificado_bs" in updates:
                    raw_c = updates["certificado_bs"]
                    cur_cert = (str(raw_c).strip() or None) if raw_c is not None else None
                if "confirmacion_os" in updates:
                    cur_conf = bool(updates["confirmacion_os"])
                    if cur_conf:
                        cur_conf_por = updated_by
                        cur_conf_fecha = now_mx
                    else:
                        cur_conf_por = None
                        cur_conf_fecha = None
                if "check_escaneada_manual" in updates:
                    raw_chk = updates["check_escaneada_manual"]
                    cur_chk = None if raw_chk is None else bool(raw_chk)
                if "notas_recepcion" in updates:
                    raw_n = updates["notas_recepcion"]
                    cur_notas = str(raw_n).strip() if raw_n is not None else ""

                cur.execute(
                    """
                    INSERT INTO control_recepcion (
                        grupo_key, factura_estatus, certificado_bs,
                        confirmacion_os, confirmacion_os_por, confirmacion_os_fecha,
                        check_escaneada_manual, notas_recepcion, updated_at, updated_by
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (grupo_key) DO UPDATE SET
                        factura_estatus        = EXCLUDED.factura_estatus,
                        certificado_bs         = EXCLUDED.certificado_bs,
                        confirmacion_os        = EXCLUDED.confirmacion_os,
                        confirmacion_os_por    = EXCLUDED.confirmacion_os_por,
                        confirmacion_os_fecha  = EXCLUDED.confirmacion_os_fecha,
                        check_escaneada_manual = EXCLUDED.check_escaneada_manual,
                        notas_recepcion        = EXCLUDED.notas_recepcion,
                        updated_at             = EXCLUDED.updated_at,
                        updated_by             = EXCLUDED.updated_by
                    """,
                    (
                        gkey, cur_factura, cur_cert,
                        cur_conf, cur_conf_por, cur_conf_fecha,
                        cur_chk, cur_notas, now_mx, updated_by,
                    ),
                )
            conn.commit()
            return {
                "ok": True,
                "grupo_key": gkey,
                "factura_estatus": cur_factura,
                "certificado_bs": cur_cert,
                "confirmacion_os": cur_conf,
                "confirmacion_os_por": cur_conf_por or "",
                "confirmacion_os_fecha": cur_conf_fecha.isoformat(timespec="seconds") if cur_conf_fecha else "",
                "check_escaneada_manual": cur_chk,
                "notas_recepcion": cur_notas or "",
                "updated_at": now_mx.isoformat(timespec="seconds"),
                "updated_by": updated_by,
            }
        finally:
            db_pool.release_connection(conn)

    @classmethod
    def fetch_historial_descargas(
        cls,
        *,
        periodo: str = "mes",
        usuario: str = "",
        tipo: str = "todos",
        folio: str = "",
        q: str = "",
        page: int = 1,
        limit: int = 35,
    ) -> dict[str, Any]:
        from services.api_client import api_client
        if api_client.should_use_api():
            params: dict[str, Any] = {
                "periodo": str(periodo or "mes").strip().lower(),
                "usuario": usuario or "",
                "tipo": str(tipo or "todos").strip().upper() if str(tipo or "").strip().upper() != "TODOS" else "todos",
                "folio": folio or "",
                "q": q or "",
                "page": int(page or 1),
                "limit": int(limit or 35),
            }
            resp = api_client.get(
                "/api/recepcion/historial-descargas",
                params=params,
                timeout=(10.0, 35.0),
            )
            code = int(getattr(resp, "status_code", 0) or 0)
            if code != 200:
                detail = ""
                try:
                    detail = str((resp.json() or {}).get("detail") or "")
                except Exception:
                    detail = str(getattr(resp, "text", "") or "")[:240]
                if code == 403:
                    raise PermissionError(f"HTTP 403: {detail or 'Acceso denegado.'}")
                raise RuntimeError(f"HTTP {code}: {detail or 'Error cargando Historial de Descargas'}")
            return dict(resp.json() or {})

        from database.connection import db_pool
        conn = db_pool.get_connection()
        try:
            cls.asegurar_tabla(conn)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, folio, grupo_key, tipo_descarga, descargado_por, descargado_por_rol,
                           descargado_at::text AS descargado_at,
                           evento_uuid, empresa, servicio, id_instrumento, cca_anotado,
                           nombre_archivo, folios_resumen, cantidad_archivos
                    FROM recepcion_descargas
                    ORDER BY descargado_at DESC, id DESC
                    LIMIT 3000
                    """
                )
                cols = [d[0] for d in cur.description]
                rows = [dict(zip(cols, r)) for r in cur.fetchall()]
            return agrupar_y_filtrar_historial_descargas(
                rows,
                periodo=periodo,
                usuario=usuario,
                tipo=tipo,
                folio=folio,
                q=q,
                page=page,
                limit=limit,
            )
        finally:
            db_pool.release_connection(conn)

    @classmethod
    def registrar_export_excel(
        cls,
        *,
        nombre_archivo: str,
        folios_resumen: str = "",
        cantidad_archivos: int = 1,
        empresa: str = "Control de Recepción",
        servicio: str = "Exportación Excel (.xlsx)",
        updated_by: str = "",
        user_role: str = "",
    ) -> dict[str, Any]:
        from services.api_client import api_client
        payload_body = {
            "nombre_archivo": str(nombre_archivo or "").strip() or f"Control_Recepcion_PESA_{now_mexico_naive().date().isoformat()}.xlsx",
            "folios_resumen": str(folios_resumen or "").strip() or "Control de Recepción (.xlsx)",
            "cantidad_archivos": max(1, int(cantidad_archivos or 1)),
            "empresa": str(empresa or "Control de Recepción").strip(),
            "servicio": str(servicio or "Exportación Excel (.xlsx)").strip(),
        }
        if api_client.should_use_api():
            resp = api_client.post(
                "/api/recepcion/historial-descargas/registrar-excel",
                json_body=payload_body,
                timeout=(10.0, 20.0),
            )
            code = int(getattr(resp, "status_code", 0) or 0)
            if code != 200:
                detail = ""
                try:
                    detail = str((resp.json() or {}).get("detail") or "")
                except Exception:
                    detail = str(getattr(resp, "text", "") or "")[:240]
                if code == 403:
                    raise PermissionError(f"HTTP 403: {detail or 'Acceso denegado.'}")
                raise RuntimeError(f"HTTP {code}: {detail or 'Error registrando exportación Excel'}")
            return dict(resp.json() or {})

        from database.connection import db_pool
        conn = db_pool.get_connection()
        now_mx = now_mexico_naive()
        ev_uuid = uuid.uuid4().hex
        por_nom = str(updated_by or "Recepción").strip() or "Recepción"
        try:
            cls.asegurar_tabla(conn)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO recepcion_descargas (
                        folio, grupo_key, tipo_descarga, descargado_por, descargado_por_rol, descargado_at,
                        evento_uuid, empresa, servicio, id_instrumento, cca_anotado, nombre_archivo,
                        folios_resumen, cantidad_archivos
                    ) VALUES (%s, %s, 'EXCEL', %s, %s, %s, %s, %s, %s, '', '', %s, %s, %s)
                    """,
                    (
                        "EXCEL",
                        payload_body["folios_resumen"],
                        por_nom,
                        user_role or None,
                        now_mx,
                        ev_uuid,
                        payload_body["empresa"],
                        payload_body["servicio"],
                        payload_body["nombre_archivo"],
                        payload_body["folios_resumen"],
                        payload_body["cantidad_archivos"],
                    ),
                )
            conn.commit()
            return {"ok": True, "evento_uuid": ev_uuid, "descargado_at": now_mx.strftime("%Y-%m-%d %H:%M")}
        finally:
            db_pool.release_connection(conn)

    @classmethod
    def registrar_descarga_externa(
        cls,
        folios: list[str],
        *,
        tipo_descarga: str = "PDF",
        grupo_key: Optional[str] = None,
        nombre_archivo: Optional[str] = None,
        empresa: str = "",
        servicio: str = "",
        updated_by: str = "",
        user_role: str = "",
    ) -> dict[str, Any]:
        """Registra descargas PDF/ZIP realizadas desde Dashboard o Buscar/Historial en recepcion_descargas."""
        clean_folios = [str(f or "").strip() for f in (folios or []) if str(f or "").strip()]
        if not clean_folios:
            return {"ok": False, "folios": [], "total_registrados": 0}

        tipo = str(tipo_descarga or "PDF").strip().upper()
        if tipo not in ("PDF", "ZIP"):
            tipo = "ZIP" if len(clean_folios) > 1 else "PDF"

        from services.api_client import api_client
        if api_client.should_use_api():
            resp = api_client.post(
                "/api/recepcion/registrar-descarga",
                json_body={
                    "folios": clean_folios,
                    "tipo_descarga": tipo,
                    "grupo_key": grupo_key,
                    "nombre_archivo": nombre_archivo,
                    "empresa": empresa or None,
                    "servicio": servicio or None,
                },
                timeout=(8.0, 20.0),
            )
            code = int(getattr(resp, "status_code", 0) or 0)
            if code == 200:
                return dict(resp.json() or {})
            detail = ""
            try:
                detail = str((resp.json() or {}).get("detail") or "")
            except Exception:
                detail = str(getattr(resp, "text", "") or "")[:200]
            if code == 403:
                return {"ok": False, "forbidden": True, "detail": detail}
            raise RuntimeError(f"HTTP {code}: {detail or 'Error registrando descarga externa'}")

        from database.connection import db_pool
        from services.file_naming import (
            construir_nombre_archivo_pdf,
            extraer_cca_anotado,
            extraer_id_instrumento,
        )

        now_mx = now_mexico_naive()
        ev_uuid = uuid.uuid4().hex
        por_nom = str(updated_by or "Usuario").strip() or "Usuario"
        folios_resumen = (
            f"{clean_folios[0]} a {clean_folios[-1]} ({len(clean_folios)} PDFs)"
            if len(clean_folios) > 1
            else clean_folios[0]
        )
        conn = db_pool.get_connection()
        try:
            cls.asegurar_tabla(conn)
            with conn.cursor() as cur:
                for fol in clean_folios:
                    cur.execute(
                        """
                        SELECT os.folio_os, os.id_lote, os.ubicacion, os.id_equipo, os.modelo,
                               os.tipo_servicio, os.numero_cca, os.datos_tecnicos_json,
                               cl.razon_social, ts.nombre
                        FROM ordenes_servicio os
                        LEFT JOIN cat_clientes cl ON cl.id = os.id_cliente
                        LEFT JOIN cat_tipo_servicio ts ON ts.id = os.id_tipo_servicio
                        WHERE UPPER(TRIM(os.folio_os)) = UPPER(TRIM(%s))
                        ORDER BY os.id DESC LIMIT 1
                        """,
                        (fol,),
                    )
                    r = cur.fetchone()
                    actual_fol = str(r[0] or fol).strip() if r else fol
                    emp_nom = str(empresa or (r[8] if r else "") or (r[2] if r else "") or "").strip()
                    srv_raw = str(servicio or (r[9] if r else "") or (r[5] if r else "") or "").strip()
                    srv_nom = formatear_tipo_servicio_recepcion(srv_raw, actual_fol)
                    gkey_eff = str(grupo_key or (r[1] if r else "") or actual_fol).strip()
                    ord_m = {
                        "folio_os": actual_fol,
                        "empresa": emp_nom,
                        "id_equipo": (r[3] if r else "") or "",
                        "modelo": (r[4] if r else "") or "",
                        "tipo_servicio": srv_nom,
                        "numero_cca": (r[6] if r else "") or "",
                        "datos_tecnicos_json": (r[7] if r else None),
                    }
                    id_inst = extraer_id_instrumento(ord_m) if r else ""
                    es_lote_f = bool(r and str(r[1] or "").strip()) or len(clean_folios) > 1
                    cca_val = (extraer_cca_anotado(ord_m, {}, es_lote=es_lote_f) or "") if r else ""
                    fname_eff = str(nombre_archivo or "").strip() or (
                        construir_nombre_archivo_pdf(ord_m, {}, es_lote=es_lote_f) if r else f"{actual_fol}.pdf"
                    )
                    cur.execute(
                        """
                        INSERT INTO recepcion_descargas (
                            folio, grupo_key, tipo_descarga, descargado_por, descargado_por_rol, descargado_at,
                            evento_uuid, empresa, servicio, id_instrumento, cca_anotado, nombre_archivo,
                            folios_resumen, cantidad_archivos
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            actual_fol, gkey_eff, tipo, por_nom, user_role or None, now_mx,
                            ev_uuid, emp_nom, srv_nom, id_inst, cca_val, fname_eff,
                            folios_resumen, len(clean_folios),
                        ),
                    )
            conn.commit()
            return {
                "ok": True,
                "folios": clean_folios,
                "descargado_at": now_mx.strftime("%Y-%m-%d %H:%M"),
                "descargado_por": por_nom,
                "total_registrados": len(clean_folios),
            }
        finally:
            db_pool.release_connection(conn)

    @classmethod
    def buscar_facturas(
        cls,
        *,
        factura: str = "",
        cliente_id: Optional[int] = None,
        cliente: str = "",
        planta: str = "",
        servicio: str = "",
        folio: str = "",
        desde: Optional[str] = None,
        hasta: Optional[str] = None,
        estado: str = "facturadas",
        page: int = 1,
        limit: int = 35,
    ) -> dict[str, Any]:
        """Consulta agrupada del Buscador de Facturas 100% vía API Render (fallback PG local)."""
        from services.api_client import api_client

        params: dict[str, Any] = {
            "factura": str(factura or "").strip(),
            "cliente": str(cliente or "").strip(),
            "planta": str(planta or "").strip(),
            "servicio": str(servicio or "").strip(),
            "folio": str(folio or "").strip(),
            "estado": str(estado or "facturadas").strip().lower(),
            "page": max(1, int(page or 1)),
            "limit": max(1, min(int(limit or 35), 200)),
        }
        if cliente_id is not None:
            params["cliente_id"] = int(cliente_id)
        if desde:
            params["desde"] = str(desde).strip()[:10]
        if hasta:
            params["hasta"] = str(hasta).strip()[:10]

        if api_client.should_use_api():
            resp = api_client.get(
                "/api/recepcion/buscar-facturas",
                params=params,
                timeout=(10.0, 35.0),
            )
            code = int(getattr(resp, "status_code", 0) or 0)
            if code != 200:
                detail = ""
                try:
                    detail = str((resp.json() or {}).get("detail") or "")
                except Exception:
                    detail = str(getattr(resp, "text", "") or "")[:240]
                if code == 403:
                    raise PermissionError(f"HTTP 403: {detail or 'Acceso denegado.'}")
                raise RuntimeError(f"HTTP {code}: {detail or 'Error buscando facturas'}")
            return dict(resp.json() or {})

        from database.connection import db_pool

        conn = db_pool.get_connection()
        try:
            cls.asegurar_tabla(conn)
            sql_fact = """
            SELECT sub.*
            FROM (
                SELECT DISTINCT ON (os.folio_os)
                    os.id,
                    os.folio_os,
                    os.fecha,
                    COALESCE(os.creado_formato_at, os.created_at, os.fecha::timestamp)::text AS creado_formato_at,
                    COALESCE(os.creado_por, '') AS creado_por,
                    os.firmado_at::text AS firmado_at,
                    os.id_lote,
                    os.modalidad,
                    os.estado,
                    COALESCE(os.estatus, os.estado) AS estatus,
                    COALESCE(os.pendiente_firma, FALSE) AS pendiente_firma,
                    COALESCE(os.es_entrenamiento, FALSE) AS es_entrenamiento,
                    os.id_tecnico,
                    os.id_cliente,
                    os.sucursal_id,
                    COALESCE(tc.nombre_completo, 'Sin asignar') AS responsable,
                    COALESCE(
                        cl.razon_social,
                        CASE WHEN (os.folio_os ILIKE 'OSOCC-%%' OR os.folio_os ILIKE 'OSOI-%%' OR os.folio_os ILIKE 'OSOCS-%%')
                             THEN COALESCE(os.ubicacion, 'Stock / Taller Básculas PESA')
                             ELSE 'Sin cliente' END
                    ) AS empresa,
                    COALESCE(suc.nombre_sucursal, '') AS sucursal_nombre,
                    COALESCE(suc.direccion, '') AS sucursal_direccion,
                    COALESCE(cl.direccion, '') AS cliente_direccion,
                    COALESCE(os.ubicacion, '') AS ubicacion,
                    COALESCE(ts.nombre, os.tipo_servicio, '') AS tipo_servicio,
                    COALESCE(os.id_equipo, '') AS id_equipo,
                    COALESCE(os.modelo, '') AS modelo,
                    os.datos_tecnicos_json,
                    COALESCE(os.numero_cca, '') AS numero_cca,
                    COALESCE(os.numero_dve, '') AS numero_dve,
                    (COALESCE(os.has_pdf, FALSE) OR COALESCE(os.pdf_generado, FALSE)
                     OR os.pdf_b64 IS NOT NULL OR os.pdf_base64 IS NOT NULL) AS tiene_pdf,
                    EXISTS(SELECT 1 FROM adjuntos_os adj WHERE adj.id_os = os.id) AS tiene_adjunto,
                    os.pdf_path,
                    os.pdf_url
                FROM ordenes_servicio os
                LEFT JOIN (SELECT DISTINCT ON (id) id, razon_social, direccion FROM cat_clientes ORDER BY id) cl ON os.id_cliente = cl.id
                LEFT JOIN (SELECT DISTINCT ON (id) id, nombre_sucursal, direccion FROM cliente_sucursales ORDER BY id) suc ON os.sucursal_id = suc.id
                LEFT JOIN (SELECT DISTINCT ON (id) id, nombre_completo FROM cat_tecnicos ORDER BY id) tc ON os.id_tecnico = tc.id
                LEFT JOIN (SELECT DISTINCT ON (id) id, nombre FROM cat_tipo_servicio ORDER BY id) ts ON os.id_tipo_servicio = ts.id
                WHERE COALESCE(os.es_entrenamiento, FALSE) = FALSE
                  AND UPPER(TRIM(COALESCE(os.folio_os, ''))) NOT LIKE 'ENT-%%'
                  AND (os.estado IS NULL OR UPPER(TRIM(os.estado)) NOT IN ('ELIMINADO', 'ELIMINADA'))
                  AND (os.estatus IS NULL OR UPPER(TRIM(os.estatus)) NOT IN ('ELIMINADO', 'ELIMINADA'))
                ORDER BY os.folio_os, os.id DESC
            ) sub
            ORDER BY sub.fecha DESC NULLS LAST, sub.id DESC
            LIMIT 3000
            """
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT grupo_key, factura_estatus, certificado_bs, confirmacion_os,
                           confirmacion_os_por, confirmacion_os_fecha::text AS confirmacion_os_fecha,
                           check_escaneada_manual, notas_recepcion,
                           updated_at::text AS updated_at, updated_by
                    FROM control_recepcion
                    """
                )
                ov_cols = [d[0] for d in cur.description]
                overrides = {
                    str(d_ov["grupo_key"]): d_ov
                    for d_ov in (dict(zip(ov_cols, r)) for r in cur.fetchall())
                    if d_ov.get("grupo_key")
                }

                desc_fol: dict[str, dict[str, Any]] = {}
                cur.execute(
                    """
                    SELECT UPPER(TRIM(folio)) AS k,
                           MAX(descargado_at)::text AS ultimo_descargado_at,
                           (ARRAY_AGG(descargado_por ORDER BY descargado_at DESC, id DESC))[1] AS ultimo_descargado_por,
                           COUNT(*)::int AS total_descargas
                    FROM recepcion_descargas
                    WHERE COALESCE(TRIM(folio), '') <> ''
                      AND UPPER(COALESCE(tipo_descarga, 'PDF')) <> 'EXCEL'
                    GROUP BY UPPER(TRIM(folio))
                    """
                )
                for rk, u_at, u_por, tot_d in cur.fetchall() or []:
                    if rk:
                        desc_fol[str(rk)] = {
                            "ultimo_descargado_at": u_at,
                            "ultimo_descargado_por": u_por or "",
                            "total_descargas": int(tot_d or 0),
                        }

                cur.execute(sql_fact)
                cols_o = [d[0] for d in cur.description]
                ordenes_rows = [dict(zip(cols_o, r)) for r in cur.fetchall()]

            return construir_busqueda_facturas(
                ordenes_rows,
                overrides,
                descargas_by_folio=desc_fol,
                factura=factura,
                cliente_id=cliente_id,
                cliente=cliente,
                planta=planta,
                servicio=servicio,
                folio=folio,
                desde=desde,
                hasta=hasta,
                estado=estado,
                page=page,
                limit=limit,
            )
        finally:
            db_pool.release_connection(conn)

    @classmethod
    def descargar_excel_facturas(
        cls,
        *,
        factura: str = "",
        cliente_id: Optional[int] = None,
        cliente: str = "",
        planta: str = "",
        servicio: str = "",
        folio: str = "",
        desde: Optional[str] = None,
        hasta: Optional[str] = None,
        estado: str = "facturadas",
    ) -> bytes:
        """Descarga Excel (.xlsx) del Buscador de Facturas desde API Render o genera local."""
        from services.api_client import api_client

        if api_client.should_use_api():
            params: dict[str, Any] = {
                "factura": str(factura or "").strip(),
                "cliente": str(cliente or "").strip(),
                "planta": str(planta or "").strip(),
                "servicio": str(servicio or "").strip(),
                "folio": str(folio or "").strip(),
                "estado": str(estado or "facturadas").strip().lower(),
            }
            if cliente_id is not None:
                params["cliente_id"] = int(cliente_id)
            if desde:
                params["desde"] = str(desde).strip()[:10]
            if hasta:
                params["hasta"] = str(hasta).strip()[:10]
            resp = api_client.get(
                "/api/recepcion/buscar-facturas/exportar-excel",
                params=params,
                timeout=(10.0, 45.0),
            )
            code = int(getattr(resp, "status_code", 0) or 0)
            if code != 200:
                detail = ""
                try:
                    detail = str((resp.json() or {}).get("detail") or "")
                except Exception:
                    detail = str(getattr(resp, "text", "") or "")[:240]
                if code == 403:
                    raise PermissionError(f"HTTP 403: {detail or 'Acceso denegado.'}")
                raise RuntimeError(f"HTTP {code}: {detail or 'Error exportando facturas a Excel'}")
            return bytes(getattr(resp, "content", b"") or b"")

        res = cls.buscar_facturas(
            factura=factura,
            cliente_id=cliente_id,
            cliente=cliente,
            planta=planta,
            servicio=servicio,
            folio=folio,
            desde=desde,
            hasta=hasta,
            estado=estado,
            page=1,
            limit=200,
        )
        return exportar_buscador_facturas_xlsx_bytes(list(res.get("items") or []))
