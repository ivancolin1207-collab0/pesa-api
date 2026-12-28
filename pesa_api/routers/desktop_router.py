# -*- coding: utf-8 -*-
"""
pesa_api/routers/desktop_router.py — Endpoints unificados para cliente portátil Windows (.exe).

Permite que Servicios_PESA.exe opere al 100% contra Render Cloud sin `.env` ni
PostgreSQL local:
  - GET  /api/v1/desktop/dashboard
  - GET  /api/v1/desktop/orden/{ref}
  - GET  /api/v1/desktop/consecutivos
  - PUT  /api/v1/desktop/consecutivos                  (ADMIN)
  - GET  /api/v1/desktop/catalogos/resumen
  - CRUD /api/v1/desktop/catalogos/tecnicos            (ADMIN)
  - DEL/POST /api/v1/desktop/catalogos/clientes...     (ADMIN | LOGISTICA)
  - DEL/POST /api/v1/desktop/catalogos/sucursales...   (ADMIN | LOGISTICA)
  - CRUD /api/v1/desktop/catalogos/equipos-sucursal    (ADMIN | LOGISTICA)
  - CRUD /api/v1/desktop/catalogos/tipos-servicio      (ADMIN)
  - CRUD /api/v1/desktop/catalogos/tipos-instrumento   (ADMIN)
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel

_SERVICIOS_DIR_DESK = str(Path(__file__).resolve().parents[2] / "servicios_pesa")
if _SERVICIOS_DIR_DESK not in sys.path:
    sys.path.insert(0, _SERVICIOS_DIR_DESK)

from nom010_engine import normalizar_intervalos, parse_intervalos_lista  # noqa: E402
from services.folio_2027_service import normalizar_folio_param  # noqa: E402

from services.control_recepcion_service import (  # noqa: E402
    DDL_CONTROL_RECEPCION_PG,
    DDL_FECHAS_TRAZABILIDAD_PG,
    SQL_BACKFILL_CREADO_FALLBACK_PG,
    SQL_BACKFILL_CREADO_PG,
    SQL_BACKFILL_FECHA_CONCLUSION_PG,
    SQL_BACKFILL_FECHA_SERVICIO_FALLBACK_PG,
    SQL_BACKFILL_FECHA_SERVICIO_PG,
    SQL_BACKFILL_FIRMADO_PG,
    calcular_resumen_fechas,
    formatear_timestamp_mx,
    normalizar_criterio_fecha,
)

from pesa_api.core.database import get_db
from pesa_api.core.security import (
    es_admin,
    es_logistica,
    es_recepcion,
    get_current_user,
    id_tecnico_de,
    require_roles,
)

router = APIRouter()
logger = logging.getLogger("pesa_api.desktop")

_ADMIN_ONLY = Depends(require_roles("admin", "administrador"))
_ADMIN_OR_LOG = Depends(require_roles("admin", "administrador", "logistica"))


def _json_scalar(val: Any) -> Any:
    if isinstance(val, datetime):
        return val.isoformat()
    if isinstance(val, date):
        return val.isoformat()[:10]
    return val


def _row_to_dict(row: Any) -> dict[str, Any]:
    return {k: _json_scalar(v) for k, v in dict(row).items()}


def _es_acceso_global_dash(user: dict) -> bool:
    return bool(es_admin(user) or es_logistica(user) or es_recepcion(user))


_FECHAS_COLS_DESKTOP_ENSURED = False


async def _ensure_fechas_cols_desktop(db) -> None:
    global _FECHAS_COLS_DESKTOP_ENSURED
    if _FECHAS_COLS_DESKTOP_ENSURED:
        return
    try:
        await db.execute(DDL_CONTROL_RECEPCION_PG)
        for ddl_f in DDL_FECHAS_TRAZABILIDAD_PG:
            await db.execute(ddl_f)
        try:
            await db.execute(SQL_BACKFILL_CREADO_PG)
        except Exception:
            await db.execute(SQL_BACKFILL_CREADO_FALLBACK_PG)
        try:
            await db.execute(SQL_BACKFILL_FIRMADO_PG)
        except Exception:
            pass
        try:
            await db.execute(SQL_BACKFILL_FECHA_SERVICIO_PG)
        except Exception:
            try:
                await db.execute(SQL_BACKFILL_FECHA_SERVICIO_FALLBACK_PG)
            except Exception:
                pass
        try:
            await db.execute(SQL_BACKFILL_FECHA_CONCLUSION_PG)
        except Exception:
            pass
    except Exception as exc_d:
        logger.debug("DDL fechas desktop omitido: %s", exc_d)
    _FECHAS_COLS_DESKTOP_ENSURED = True


# ---------------------------------------------------------------------------
# 1. Dashboard unificado (KPIs + Técnicos filtro + Entrenamiento + 38 cols)
# ---------------------------------------------------------------------------
@router.get("/dashboard", summary="Tablero y búsqueda Dashboard unificada para cliente Windows")
async def get_desktop_dashboard(
    fecha_desde: Optional[str] = Query(None),
    fecha_hasta: Optional[str] = Query(None),
    tecnico_id: Optional[int] = Query(None),
    estado: Optional[str] = Query(None),
    q: str = Query(""),
    modo_entrenamiento: bool = Query(False),
    criterio_fecha: str = Query("firmado", description="servicio | firmado | conclusion | creacion"),
    limit: int = Query(500, ge=1, le=1000),
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    await _ensure_fechas_cols_desktop(db)
    crit = normalizar_criterio_fecha(criterio_fecha)
    es_global = _es_acceso_global_dash(current_user)
    mi_tec_id = id_tecnico_de(current_user) or current_user.get("id")

    fd_obj: Optional[date] = None
    fh_obj: Optional[date] = None
    if fecha_desde:
        try:
            fd_obj = date.fromisoformat(str(fecha_desde)[:10])
        except ValueError:
            raise HTTPException(status_code=400, detail="fecha_desde inválida (YYYY-MM-DD).")
    if fecha_hasta:
        try:
            fh_obj = date.fromisoformat(str(fecha_hasta)[:10])
        except ValueError:
            raise HTTPException(status_code=400, detail="fecha_hasta inválida (YYYY-MM-DD).")

    if crit == "servicio":
        fecha_expr = "COALESCE(os.fecha_servicio, os.fecha::date)"
    elif crit == "creacion":
        fecha_expr = "COALESCE(os.creado_formato_at::date, os.fecha::date)"
    else:
        fecha_expr = "COALESCE(os.fecha_conclusion::date, os.firmado_at::date, os.fecha::date)"

    # --- A) KPIs del periodo (mismo universo que tabla) ---
    kpi_conds: list[str] = []
    kpi_params: list[Any] = []
    p_idx = 1

    if fd_obj and fh_obj and not modo_entrenamiento:
        kpi_conds.append(f"{fecha_expr} >= ${p_idx} AND {fecha_expr} <= ${p_idx + 1}")
        kpi_params.extend([fd_obj, fh_obj])
        p_idx += 2

    if not es_global:
        if mi_tec_id:
            kpi_conds.append(f"(os.id_tecnico = ${p_idx} OR os.tecnico_recaba_firma_id = ${p_idx})")
            kpi_params.append(int(mi_tec_id))
            p_idx += 1
    else:
        if modo_entrenamiento:
            kpi_conds.append("(COALESCE(os.es_entrenamiento, FALSE) = TRUE OR UPPER(TRIM(COALESCE(os.folio_os, ''))) LIKE 'ENT-%')")
        else:
            kpi_conds.append("COALESCE(os.es_entrenamiento, FALSE) = FALSE AND UPPER(TRIM(COALESCE(os.folio_os, ''))) NOT LIKE 'ENT-%'")

    if tecnico_id:
        kpi_conds.append(f"(os.id_tecnico = ${p_idx} OR os.tecnico_recaba_firma_id = ${p_idx})")
        kpi_params.append(int(tecnico_id))
        p_idx += 1

    q_clean = str(q or "").strip()
    if q_clean:
        pat = f"%{q_clean}%"
        kpi_conds.append(
            f"(COALESCE(os.folio_os, '') ILIKE ${p_idx} OR COALESCE(os.cliente, '') ILIKE ${p_idx} "
            f"OR COALESCE(os.tecnico, '') ILIKE ${p_idx} OR COALESCE(os.ns, '') ILIKE ${p_idx} "
            f"OR COALESCE(os.id_equipo::text, '') ILIKE ${p_idx} "
            f"OR COALESCE(os.numero_cca, '') ILIKE ${p_idx} OR COALESCE(os.numero_dve, '') ILIKE ${p_idx} "
            f"OR COALESCE(os.marca, '') ILIKE ${p_idx} OR COALESCE(os.modelo, '') ILIKE ${p_idx} "
            f"OR COALESCE(os.ubicacion, '') ILIKE ${p_idx} "
            f"OR EXISTS ("
            f"  SELECT 1 FROM control_recepcion cr "
            f"  WHERE (cr.grupo_key = os.folio_os "
            f"     OR (COALESCE(TRIM(os.id_lote), '') <> '' AND cr.grupo_key = os.id_lote)) "
            f"    AND COALESCE(cr.factura_estatus, '') ILIKE ${p_idx}"
            f"))"
        )
        kpi_params.append(pat)
        p_idx += 1

    kpi_where = " AND ".join(kpi_conds) if kpi_conds else "TRUE"

    try:
        ent_count = int(
            await db.fetchval(
                "SELECT COUNT(*) FROM ordenes_servicio "
                "WHERE COALESCE(es_entrenamiento, FALSE) = TRUE OR UPPER(TRIM(COALESCE(folio_os, ''))) LIKE 'ENT-%'"
            )
            or 0
        )
    except Exception:
        ent_count = 0

    kpi_row = await db.fetchrow(
        f"""
        SELECT
            COUNT(*) AS total_periodo,
            COUNT(*) FILTER (
                WHERE UPPER(TRIM(COALESCE(os.estatus, ''))) NOT IN ('CANCELADA', 'CANCELADO')
                  AND UPPER(TRIM(COALESCE(os.estado, ''))) NOT IN ('CANCELADA', 'CANCELADO')
                  AND (
                       os.estado ILIKE '%proceso%'
                    OR os.estado ILIKE 'abiert%'
                    OR os.estado ILIKE 'pendiente%'
                    OR os.estado ILIKE 'asignad%'
                    OR COALESCE(NULLIF(TRIM(os.estado), ''), '') = ''
                  )
            ) AS en_proceso,
            COUNT(*) FILTER (
                WHERE os.estado ILIKE '%cerrad%' OR os.estado ILIKE '%finaliz%'
                   OR os.estado ILIKE '%complet%' OR os.estado ILIKE 'escaneada'
                   OR os.estado ILIKE '%firmad%' OR os.estatus ILIKE '%cerrad%'
                   OR os.estado ILIKE '%terminad%'
            ) AS cerrados,
            COUNT(*) FILTER (WHERE os.modalidad ILIKE '%fisic%') AS formatos_fisicos
        FROM ordenes_servicio os
        WHERE {kpi_where}
        """,
        *kpi_params,
    )
    kpis = {
        "total": int((kpi_row or {}).get("total_periodo") or 0),
        "proceso": int((kpi_row or {}).get("en_proceso") or 0),
        "cerrados": int((kpi_row or {}).get("cerrados") or 0),
        "fisicos": int((kpi_row or {}).get("formatos_fisicos") or 0),
    }

    # --- B) Técnicos para combo de filtros ---
    tec_rows = await db.fetch(
        "SELECT id, COALESCE(nombre_completo, '') AS nombre_completo "
        "FROM cat_tecnicos WHERE COALESCE(activo, TRUE) = TRUE ORDER BY nombre_completo"
    )
    tecnicos = [{"id": int(r["id"]), "nombre_completo": str(r["nombre_completo"])} for r in tec_rows]

    # --- C) Filas exactas de 38 columnas ---
    tbl_conds: list[str] = []
    tbl_params: list[Any] = []
    t_idx = 1

    if not es_global and mi_tec_id:
        tbl_conds.append(f"(os.id_tecnico = ${t_idx} OR os.tecnico_recaba_firma_id = ${t_idx})")
        tbl_params.append(int(mi_tec_id))
        t_idx += 1
    elif es_global:
        if modo_entrenamiento:
            tbl_conds.append("(COALESCE(os.es_entrenamiento, FALSE) = TRUE OR UPPER(TRIM(COALESCE(os.folio_os, ''))) LIKE 'ENT-%')")
        else:
            tbl_conds.append("COALESCE(os.es_entrenamiento, FALSE) = FALSE AND UPPER(TRIM(COALESCE(os.folio_os, ''))) NOT LIKE 'ENT-%'")

    if fd_obj and fh_obj and not modo_entrenamiento:
        tbl_conds.append(f"{fecha_expr} >= ${t_idx} AND {fecha_expr} <= ${t_idx + 1}")
        tbl_params.extend([fd_obj, fh_obj])
        t_idx += 2

    if tecnico_id:
        tbl_conds.append(f"(os.id_tecnico = ${t_idx} OR os.tecnico_recaba_firma_id = ${t_idx})")
        tbl_params.append(int(tecnico_id))
        t_idx += 1

    if estado:
        ef_up = str(estado).strip().upper()
        if ef_up == "PENDIENTE_FIRMA":
            tbl_conds.append("(COALESCE(os.pendiente_firma, FALSE) = TRUE OR UPPER(TRIM(COALESCE(os.estado, ''))) = 'PENDIENTE_FIRMA')")
        else:
            tbl_conds.append(f"os.estado = ${t_idx}")
            tbl_params.append(str(estado))
            t_idx += 1

    if q_clean:
        pat = f"%{q_clean}%"
        tbl_conds.append(
            f"(COALESCE(os.folio_os, '') ILIKE ${t_idx} "
            f"OR COALESCE(cl.razon_social, os.cliente, '') ILIKE ${t_idx} "
            f"OR COALESCE(tc.nombre_completo, os.tecnico, '') ILIKE ${t_idx} "
            f"OR COALESCE(os.ns, '') ILIKE ${t_idx} "
            f"OR COALESCE(os.id_equipo::text, '') ILIKE ${t_idx} "
            f"OR COALESCE(os.numero_cca, '') ILIKE ${t_idx} "
            f"OR COALESCE(os.numero_dve, '') ILIKE ${t_idx} "
            f"OR COALESCE(os.marca, '') ILIKE ${t_idx} "
            f"OR COALESCE(os.modelo, '') ILIKE ${t_idx} "
            f"OR COALESCE(os.ubicacion, '') ILIKE ${t_idx} "
            f"OR EXISTS ("
            f"  SELECT 1 FROM control_recepcion cr "
            f"  WHERE (cr.grupo_key = os.folio_os "
            f"     OR (COALESCE(TRIM(os.id_lote), '') <> '' AND cr.grupo_key = os.id_lote)) "
            f"    AND COALESCE(cr.factura_estatus, '') ILIKE ${t_idx}"
            f"))"
        )
        tbl_params.append(pat)
        t_idx += 1

    where_sql = ("AND " + " AND ".join(tbl_conds)) if tbl_conds else ""
    tbl_params.append(int(limit))

    sql = f"""
        SELECT
            folio_os, fecha_str, razon_social, ubicacion_final, nombre_completo,
            tipo_servicio_final, modalidad, estado_final, id, id_lote,
            tiene_adjunto, sync_status, rango_lote, sync_check_status, db_has_pdf,
            pdf_path, pdf_url, datos_tecnicos_json, estatus_real, tipo_instrumento,
            marca, modelo, email_enviado, correo_cliente, fecha_envio_email,
            ns, id_equipo, ubicacion_equipo, numero_cca, numero_dve,
            correo_cc, motivo_cancelacion, cancelada_por, fecha_cancelacion,
            pendiente_firma, tecnico_recaba_firma_id, tecnico_recaba_firma_nombre,
            firma_recabada_por, creado_formato_at, creado_por, firmado_at,
            fecha_servicio, fecha_conclusion, fecha_servicio_origen,
            fecha_servicio_ajustada_por, fecha_servicio_ajustada_at, fecha_servicio_motivo_ajuste
        FROM (
            SELECT DISTINCT ON (COALESCE(os.id::text, 'F:' || os.folio_os))
                os.folio_os,
                os.fecha::text AS fecha_str,
                COALESCE(
                    cl.razon_social,
                    CASE
                        WHEN os.folio_os ~* '^(ENT-)?(OSOCC|OSOI|OSOCS)-' THEN COALESCE(NULLIF(TRIM(os.ubicacion), ''), 'Stock / Taller Básculas PESA')
                        ELSE NULL
                    END,
                    os.cliente,
                    ''
                ) AS razon_social,
                COALESCE(
                    NULLIF(TRIM(suc.nombre_sucursal || ' — ' || suc.direccion), ' — '),
                    NULLIF(TRIM(suc.nombre_sucursal), ''),
                    NULLIF(TRIM(os.ubicacion), ''),
                    NULLIF(TRIM(cl.direccion || ', ' || cl.municipio || ', ' || cl.estado_rep), ', , '),
                    NULLIF(TRIM(cl.direccion), ''),
                    NULLIF(TRIM(cl.municipio || ', ' || cl.estado_rep), ', '),
                    cl.razon_social,
                    ''
                ) AS ubicacion_final,
                COALESCE(tc.nombre_completo, os.tecnico, '') AS nombre_completo,
                CASE
                    WHEN os.folio_os ~* '^(ENT-)?OSOI-' THEN 'Revisión Indicadores'
                    WHEN os.folio_os ~* '^(ENT-)?OSOCS-' THEN 'Revisión Caja Sumadora'
                    WHEN os.folio_os ~* '^(ENT-)?OSOCC-' THEN 'Observaciones Celda'
                    WHEN os.folio_os ~* '^(ENT-)?OSOB-' THEN 'Observaciones'
                    WHEN os.folio_os ~* '^(ENT-)?RMA-' THEN 'Remisión de Material'
                    ELSE COALESCE(ts.nombre, os.tipo_servicio, '')
                END AS tipo_servicio_final,
                COALESCE(os.modalidad, '') AS modalidad,
                COALESCE(NULLIF(os.estado, ''), 'Proceso') AS estado_final,
                os.id,
                os.id_lote,
                CASE WHEN adj.id IS NOT NULL THEN TRUE ELSE FALSE END AS tiene_adjunto,
                COALESCE(os.sync_status, 'SYNCED') AS sync_status,
                os.rango_lote,
                COALESCE(os.sync_check_status, 'ASIGNADA') AS sync_check_status,
                (COALESCE(os.has_pdf, FALSE) OR os.pdf_generado IS TRUE OR os.pdf_b64 IS NOT NULL OR os.pdf_base64 IS NOT NULL) AS db_has_pdf,
                os.pdf_path,
                os.pdf_url,
                os.datos_tecnicos_json,
                COALESCE(os.estatus, os.estado) AS estatus_real,
                COALESCE(NULLIF(TRIM(os.tipo_instrumento), ''), ti.nombre, '') AS tipo_instrumento,
                COALESCE(os.marca, '') AS marca,
                COALESCE(os.modelo, '') AS modelo,
                COALESCE(os.correo_enviado, os.email_enviado, FALSE) AS email_enviado,
                COALESCE(NULLIF(os.correo_destino, ''), os.correo_cliente, '') AS correo_cliente,
                COALESCE(os.fecha_envio_correo, os.fecha_envio_email)::text AS fecha_envio_email,
                COALESCE(os.ns, '') AS ns,
                COALESCE(os.id_equipo::text, '') AS id_equipo,
                COALESCE(os.ubicacion, '') AS ubicacion_equipo,
                COALESCE(os.numero_cca, '') AS numero_cca,
                COALESCE(os.numero_dve, '') AS numero_dve,
                CASE
                    WHEN COALESCE(os.es_entrenamiento, FALSE) IS TRUE
                      OR UPPER(TRIM(COALESCE(os.folio_os, ''))) LIKE 'ENT-%'
                    THEN COALESCE(os.correo_cc, '')
                    ELSE COALESCE(NULLIF(os.correo_cc, ''), 'recepcion@basculaspesa.com.mx')
                END AS correo_cc,
                COALESCE(NULLIF(TRIM(os.motivo_no_utilizada), ''), NULLIF(TRIM(os.motivo_cancelacion), ''), '') AS motivo_cancelacion,
                COALESCE(NULLIF(TRIM(os.motivo_no_utilizada_por), ''), NULLIF(TRIM(os.cancelada_por), ''), '') AS cancelada_por,
                COALESCE(os.motivo_no_utilizada_fecha, os.fecha_cancelacion)::text AS fecha_cancelacion,
                COALESCE(os.pendiente_firma, FALSE) AS pendiente_firma,
                os.tecnico_recaba_firma_id AS tecnico_recaba_firma_id,
                COALESCE(os.tecnico_recaba_firma_nombre, '') AS tecnico_recaba_firma_nombre,
                COALESCE(os.firma_recabada_por, '') AS firma_recabada_por,
                COALESCE(os.creado_formato_at, os.created_at, os.fecha::timestamp)::text AS creado_formato_at,
                COALESCE(os.creado_por, '') AS creado_por,
                os.firmado_at::text AS firmado_at,
                COALESCE(os.fecha_servicio, os.fecha::date)::text AS fecha_servicio,
                COALESCE(os.fecha_conclusion, os.firmado_at)::text AS fecha_conclusion,
                COALESCE(os.fecha_servicio_origen, 'AUTO') AS fecha_servicio_origen,
                COALESCE(os.fecha_servicio_ajustada_por, '') AS fecha_servicio_ajustada_por,
                os.fecha_servicio_ajustada_at::text AS fecha_servicio_ajustada_at,
                COALESCE(os.fecha_servicio_motivo_ajuste, '') AS fecha_servicio_motivo_ajuste,
                os.fecha,
                COALESCE(os.fecha_servicio, os.fecha::date)::timestamp AS _serv_sort,
                os.creado_formato_at AS _cre_sort,
                COALESCE(os.fecha_conclusion, os.firmado_at) AS _fir_sort
            FROM ordenes_servicio os
            LEFT JOIN cat_clientes cl ON os.id_cliente = cl.id
            LEFT JOIN cat_tecnicos tc ON os.id_tecnico = tc.id
            LEFT JOIN cat_tipo_servicio ts ON os.id_tipo_servicio = ts.id
            LEFT JOIN cliente_sucursales suc ON os.sucursal_id = suc.id
            LEFT JOIN cat_tipo_instrumento ti ON os.id_tipo_instrumento = ti.id
            LEFT JOIN LATERAL (
                SELECT id FROM adjuntos_os WHERE id_os = os.id LIMIT 1
            ) adj ON TRUE
            WHERE 1=1 {where_sql}
        ) sub
        ORDER BY
            {"COALESCE(sub._serv_sort, sub.fecha::timestamp)" if crit == "servicio" else ("COALESCE(sub._cre_sort, sub.fecha::timestamp)" if crit == "creacion" else "COALESCE(sub._fir_sort, sub.fecha::timestamp)")} DESC NULLS LAST,
            sub.id DESC,
            CASE WHEN sub.folio_os ~ '-[0-9]+$'
                 THEN CAST(REGEXP_REPLACE(sub.folio_os, '^.*-([0-9]+)$', '\\1') AS INTEGER)
                 ELSE 0
            END DESC
        LIMIT ${t_idx}
    """

    rows_rec = await db.fetch(sql, *tbl_params)
    col_order = (
        "folio_os", "fecha_str", "razon_social", "ubicacion_final", "nombre_completo",
        "tipo_servicio_final", "modalidad", "estado_final", "id", "id_lote",
        "tiene_adjunto", "sync_status", "rango_lote", "sync_check_status", "db_has_pdf",
        "pdf_path", "pdf_url", "datos_tecnicos_json", "estatus_real", "tipo_instrumento",
        "marca", "modelo", "email_enviado", "correo_cliente", "fecha_envio_email",
        "ns", "id_equipo", "ubicacion_equipo", "numero_cca", "numero_dve",
        "correo_cc", "motivo_cancelacion", "cancelada_por", "fecha_cancelacion",
        "pendiente_firma", "tecnico_recaba_firma_id", "tecnico_recaba_firma_nombre",
        "firma_recabada_por",
    )
    rows_out = [[_json_scalar(r[c]) for c in col_order] for r in rows_rec]

    # Enriquecer en 1 viaje SQL con trazabilidad agregada de recepcion_descargas (0 N+1)
    descargas_map: dict[str, dict[str, Any]] = {}
    folios_keys = sorted({
        str(dict(r).get("folio_os") or "").strip().upper()
        for r in rows_rec
        if dict(r).get("folio_os")
    })
    if folios_keys:
        try:
            desc_rows = await db.fetch(
                """
                SELECT UPPER(TRIM(folio)) AS k,
                       MAX(descargado_at)::text AS ultimo_descargado_at,
                       (ARRAY_AGG(descargado_por ORDER BY descargado_at DESC, id DESC))[1] AS ultimo_descargado_por,
                       COUNT(*)::int AS total_descargas
                FROM recepcion_descargas
                WHERE UPPER(TRIM(folio)) = ANY($1::text[])
                  AND UPPER(COALESCE(tipo_descarga, 'PDF')) <> 'EXCEL'
                GROUP BY UPPER(TRIM(folio))
                """,
                folios_keys,
            )
            for dr in desc_rows or []:
                dd = dict(dr)
                k_f = str(dd.get("k") or "").strip().upper()
                if not k_f:
                    continue
                ult_at = formatear_timestamp_mx(dd.get("ultimo_descargado_at")) if dd.get("ultimo_descargado_at") else None
                ult_por = str(dd.get("ultimo_descargado_por") or "").strip() or None
                tot_d = int(dd.get("total_descargas") or 0)
                descargas_map[k_f] = {
                    "fue_descargado": tot_d > 0 or bool(ult_at),
                    "ultimo_descargado_at": ult_at,
                    "ultimo_descargado_por": ult_por,
                    "total_descargas": tot_d,
                }
        except Exception as exc_desc:
            logger.debug("Consulta recepcion_descargas desktop omitida: %s", exc_desc)

    facturas_map: dict[str, str] = {}
    lookup_keys = sorted({
        k_val
        for r in rows_rec
        for k_val in (
            str(dict(r).get("folio_os") or "").strip(),
            str(dict(r).get("id_lote") or "").strip(),
        )
        if k_val
    })
    if lookup_keys:
        try:
            cr_rows = await db.fetch(
                """
                SELECT grupo_key, COALESCE(factura_estatus, '') AS factura_estatus
                FROM control_recepcion
                WHERE grupo_key = ANY($1::text[])
                """,
                lookup_keys,
            )
            for cr_r in cr_rows or []:
                crd = dict(cr_r)
                gk = str(crd.get("grupo_key") or "").strip()
                fv = str(crd.get("factura_estatus") or "").strip()
                if gk and fv:
                    facturas_map[gk] = fv
                    facturas_map[gk.upper()] = fv
        except Exception as exc_cr:
            logger.debug("Consulta control_recepcion desktop omitida: %s", exc_cr)

    fechas_meta: dict[str, dict[str, Any]] = {}
    descargas_meta: dict[str, dict[str, Any]] = {}
    registros: list[dict[str, Any]] = []
    for r in rows_rec:
        rd = dict(r)
        fol_k = str(rd.get("folio_os") or "").strip()
        lote_k = str(rd.get("id_lote") or "").strip()
        cre_eff = rd.get("creado_formato_at") or rd.get("fecha_str")
        fir_eff = rd.get("fecha_conclusion") or rd.get("firmado_at")
        res_f = calcular_resumen_fechas(
            cre_eff,
            fir_eff,
            fecha_servicio=rd.get("fecha_servicio") or rd.get("fecha_str"),
            fecha_conclusion=rd.get("fecha_conclusion"),
            estado=rd.get("estatus_real") or rd.get("estado_final"),
            pendiente_firma=rd.get("pendiente_firma"),
            fecha_servicio_origen=rd.get("fecha_servicio_origen"),
            fecha_servicio_ajustada_por=rd.get("fecha_servicio_ajustada_por"),
            fecha_servicio_ajustada_at=rd.get("fecha_servicio_ajustada_at"),
            fecha_servicio_motivo_ajuste=rd.get("fecha_servicio_motivo_ajuste"),
        )
        d_info = descargas_map.get(fol_k.upper()) or {}
        fue_desc = bool(d_info.get("fue_descargado"))
        ult_desc_at = d_info.get("ultimo_descargado_at")
        ult_desc_por = d_info.get("ultimo_descargado_por")
        tot_desc = int(d_info.get("total_descargas") or 0)
        fact_est = (
            facturas_map.get(fol_k)
            or facturas_map.get(fol_k.upper())
            or (facturas_map.get(lote_k) or facturas_map.get(lote_k.upper()) if lote_k else "")
            or ""
        )
        meta_item = {
            "folio_os": fol_k,
            "creado_formato_at": res_f["creado_at"],
            "creado_por": str(rd.get("creado_por") or "").strip(),
            "firmado_at": res_f["firmado_at"],
            "fecha_servicio": res_f["fecha_servicio"],
            "fecha_servicio_corta": res_f["fecha_servicio_corta"],
            "fecha_conclusion": res_f["fecha_conclusion"],
            "fecha_conclusion_fecha": res_f["fecha_conclusion_fecha"],
            "fecha_conclusion_corta": res_f["fecha_conclusion_corta"],
            "diferencia_dias_firma": res_f["diferencia_dias_firma"],
            "es_pendiente_firma": res_f["es_pendiente_firma"],
            "fecha_servicio_origen": res_f["fecha_servicio_origen"],
            "fecha_servicio_ajustada_por": res_f["fecha_servicio_ajustada_por"],
            "fecha_servicio_ajustada_at": res_f["fecha_servicio_ajustada_at"],
            "fecha_servicio_motivo_ajuste": res_f["fecha_servicio_motivo_ajuste"],
            "tooltip_doble_fecha": res_f["tooltip_doble_fecha"],
            "dias_diferencia": res_f["dias_diferencia"],
            "etiqueta_delta": res_f["etiqueta_delta"],
            "chip_corto": res_f["chip_corto"],
            "nivel_fecha": res_f["nivel"],
            "fue_descargado": fue_desc,
            "descargado": fue_desc,
            "ultimo_descargado_at": ult_desc_at,
            "ultimo_descargado_por": ult_desc_por,
            "total_descargas": tot_desc,
            "factura_estatus": fact_est,
        }
        if fol_k:
            fechas_meta[fol_k] = meta_item
            fechas_meta[fol_k.upper()] = meta_item
            d_only = {
                "folio_os": fol_k,
                "fue_descargado": fue_desc,
                "descargado": fue_desc,
                "ultimo_descargado_at": ult_desc_at,
                "ultimo_descargado_por": ult_desc_por,
                "total_descargas": tot_desc,
            }
            descargas_meta[fol_k] = d_only
            descargas_meta[fol_k.upper()] = d_only
        registros.append(meta_item)

    return {
        "criterio_fecha": crit,
        "kpis": kpis,
        "ent_count": ent_count,
        "tecnicos": tecnicos,
        "rows": rows_out,
        "fechas_meta": fechas_meta,
        "descargas_meta": descargas_meta,
        "registros": registros,
    }


# ---------------------------------------------------------------------------
# 2. Detalle de orden (para ScannerWidget / OrdenServicioRepository)
# ---------------------------------------------------------------------------
@router.get("/orden/{ref:path}", summary="Obtener orden por ID o folio para cliente Windows")
async def get_desktop_orden(
    ref: str,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    ref_clean = normalizar_folio_param(ref)
    if not ref_clean:
        raise HTTPException(status_code=400, detail="Referencia vacía.")

    base_sql = """
        SELECT os.*,
               COALESCE(NULLIF(TRIM(cl.razon_social), ''), os.cliente, '') AS cliente,
               COALESCE(NULLIF(TRIM(tc.nombre_completo), ''), os.tecnico, '') AS tecnico,
               COALESCE(ts.nombre, os.tipo_servicio, '') AS tipo_servicio,
               COALESCE(cs.nombre_sucursal, '') AS sucursal_nombre
        FROM ordenes_servicio os
        LEFT JOIN cat_clientes cl ON cl.id = os.id_cliente
        LEFT JOIN cat_tecnicos tc ON tc.id = os.id_tecnico
        LEFT JOIN cat_tipo_servicio ts ON ts.id = os.id_tipo_servicio
        LEFT JOIN cliente_sucursales cs ON cs.id = os.sucursal_id
    """
    if ref_clean.isdigit():
        row = await db.fetchrow(base_sql + " WHERE os.id = $1 LIMIT 1", int(ref_clean))
    else:
        row = await db.fetchrow(
            base_sql + " WHERE UPPER(TRIM(os.folio_os)) = UPPER(TRIM($1)) LIMIT 1",
            ref_clean,
        )
    if not row:
        raise HTTPException(status_code=404, detail=f"Orden '{ref_clean}' no encontrada.")
    d = _row_to_dict(row)
    for big in ("pdf_base64", "pdf_b64"):
        d.pop(big, None)
    if (
        str(d.get("tipo_documento") or "").strip().upper() == "RMA"
        or str(d.get("folio_os") or "").strip().upper().startswith(("RMA-", "ENT-RMA-"))
    ):
        try:
            from services.rma_utils import normalizar_datos_rma
            _rma_d = normalizar_datos_rma(d)
            if _rma_d.get("observaciones"):
                d["observaciones"] = _rma_d["observaciones"]
            d["partidas"] = _rma_d.get("partidas") or []
            d["refacciones"] = d["partidas"]
            d["items"] = d["partidas"]
            if _rma_d.get("nombre_receptor") and not d.get("nombre_receptor"):
                d["nombre_receptor"] = _rma_d["nombre_receptor"]
            if _rma_d.get("puesto_receptor") and not d.get("puesto_receptor"):
                d["puesto_receptor"] = _rma_d["puesto_receptor"]
            if _rma_d.get("datos_tecnicos_json"):
                import json as _json_dr
                d["datos_tecnicos_json"] = _json_dr.dumps(_rma_d["datos_tecnicos_json"], ensure_ascii=False)
        except Exception:
            pass
    res_f = calcular_resumen_fechas(
        d.get("creado_formato_at") or d.get("created_at") or d.get("fecha"),
        d.get("fecha_conclusion") or d.get("firmado_at"),
        fecha_servicio=d.get("fecha_servicio") or d.get("fecha"),
        fecha_conclusion=d.get("fecha_conclusion"),
        estado=d.get("estatus") or d.get("estado"),
        pendiente_firma=d.get("pendiente_firma"),
        fecha_servicio_origen=d.get("fecha_servicio_origen"),
        fecha_servicio_ajustada_por=d.get("fecha_servicio_ajustada_por"),
        fecha_servicio_ajustada_at=d.get("fecha_servicio_ajustada_at"),
        fecha_servicio_motivo_ajuste=d.get("fecha_servicio_motivo_ajuste"),
    )
    d["creado_formato_at"] = res_f["creado_at"]
    d["creado_por"] = str(d.get("creado_por") or "").strip()
    d["firmado_at"] = res_f["firmado_at"]
    d["fecha_servicio"] = res_f["fecha_servicio"]
    d["fecha_conclusion"] = res_f["fecha_conclusion"]
    d["diferencia_dias_firma"] = res_f["diferencia_dias_firma"]
    d["fecha_servicio_ajustada_por"] = res_f["fecha_servicio_ajustada_por"]
    d["fecha_servicio_ajustada_at"] = res_f["fecha_servicio_ajustada_at"]
    d["fecha_servicio_motivo_ajuste"] = res_f["fecha_servicio_motivo_ajuste"]
    d["tooltip_doble_fecha"] = res_f["tooltip_doble_fecha"]
    d["dias_diferencia"] = res_f["dias_diferencia"]
    d["etiqueta_delta"] = res_f["etiqueta_delta"]
    d["chip_corto"] = res_f["chip_corto"]
    d["nivel_fecha"] = res_f["nivel"]
    fol_ord = str(d.get("folio_os") or "").strip()
    d["fue_descargado"] = False
    d["descargado"] = False
    d["ultimo_descargado_at"] = None
    d["ultimo_descargado_por"] = None
    d["total_descargas"] = 0
    if fol_ord:
        try:
            dr = await db.fetchrow(
                """
                SELECT MAX(descargado_at)::text AS ultimo_descargado_at,
                       (ARRAY_AGG(descargado_por ORDER BY descargado_at DESC, id DESC))[1] AS ultimo_descargado_por,
                       COUNT(*)::int AS total_descargas
                FROM recepcion_descargas
                WHERE UPPER(TRIM(folio)) = UPPER(TRIM($1))
                  AND UPPER(COALESCE(tipo_descarga, 'PDF')) <> 'EXCEL'
                """,
                fol_ord,
            )
            if dr:
                dr_d = dict(dr)
                tot_o = int(dr_d.get("total_descargas") or 0)
                ult_o = formatear_timestamp_mx(dr_d.get("ultimo_descargado_at")) if dr_d.get("ultimo_descargado_at") else None
                d["fue_descargado"] = tot_o > 0 or bool(ult_o)
                d["descargado"] = d["fue_descargado"]
                d["ultimo_descargado_at"] = ult_o
                d["ultimo_descargado_por"] = str(dr_d.get("ultimo_descargado_por") or "").strip() or None
                d["total_descargas"] = tot_o
        except Exception:
            pass
    return d


# ---------------------------------------------------------------------------
# 3. Consecutivos OS / RE / RMA (control_folios)
# ---------------------------------------------------------------------------
@router.get("/consecutivos", summary="Leer consecutivos actuales OS/RE/RMA")
async def get_consecutivos_desktop(
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    anio = datetime.now().year
    res = {"anio": anio, "OS": 0, "RE": 0, "RMA": 0}
    try:
        rows = await db.fetch(
            "SELECT UPPER(TRIM(tipo_folio)) AS tf, ultimo_consecutivo FROM control_folios WHERE anio = $1",
            anio,
        )
        for r in rows:
            tf = str(r["tf"] or "")
            if tf in res:
                res[tf] = int(r["ultimo_consecutivo"] or 0)
    except Exception:
        pass
    return res


class ConsecutivosUpdateBody(BaseModel):
    OS: int = 0
    RE: int = 0
    RMA: int = 0


@router.put("/consecutivos", summary="Actualizar consecutivos OS/RE/RMA (Solo Admin)")
async def put_consecutivos_desktop(
    body: ConsecutivosUpdateBody,
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    anio = datetime.now().year
    for tipo, val in (("OS", int(body.OS)), ("RE", int(body.RE)), ("RMA", int(body.RMA))):
        if val < 0:
            raise HTTPException(status_code=400, detail=f"El consecutivo {tipo} no puede ser negativo.")
        upd = await db.execute(
            """
            UPDATE control_folios
            SET tipo_folio = $1, ultimo_consecutivo = $3, updated_at = NOW()
            WHERE UPPER(TRIM(tipo_folio)) = $1 AND anio = $2
            """,
            tipo,
            anio,
            val,
        )
        if str(upd or "").strip().endswith(" 0"):
            await db.execute(
                """
                INSERT INTO control_folios (tipo_folio, anio, ultimo_consecutivo, updated_at)
                VALUES ($1, $2, $3, NOW())
                """,
                tipo,
                anio,
                val,
            )
    return {"ok": True, "anio": anio, "OS": int(body.OS), "RE": int(body.RE), "RMA": int(body.RMA)}


# ---------------------------------------------------------------------------
# 4. Resumen completo de catálogos (1 viaje HTTP para Desktop)
# ---------------------------------------------------------------------------
@router.get("/catalogos/resumen", summary="Todos los catálogos maestros para cliente Windows")
async def get_catalogos_resumen_desktop(
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    clientes_rows = await db.fetch(
        """
        SELECT id, COALESCE(razon_social, '') AS razon_social, COALESCE(rfc, '') AS rfc,
               COALESCE(direccion, '') AS direccion, COALESCE(municipio, '') AS municipio,
               COALESCE(estado_rep, '') AS estado_rep, COALESCE(telefono, '') AS telefono,
               COALESCE(email, '') AS email, COALESCE(activo, TRUE) AS activo
        FROM cat_clientes
        WHERE COALESCE(activo, TRUE) = TRUE
        ORDER BY razon_social ASC
        """
    )
    clientes = [_row_to_dict(r) for r in clientes_rows]

    try:
        suc_rows = await db.fetch(
            """
            SELECT id, cliente_id, COALESCE(nombre_sucursal, '') AS nombre_sucursal,
                   COALESCE(direccion, '') AS direccion,
                   COALESCE(contacto_nombre, '') AS contacto_nombre,
                   COALESCE(contacto_telefono, '') AS contacto_telefono,
                   COALESCE(contacto_telefono, '') AS telefono,
                   COALESCE(email, '') AS email,
                   COALESCE(activo, TRUE) AS activo
            FROM cliente_sucursales
            WHERE COALESCE(activo, TRUE) = TRUE
            ORDER BY cliente_id ASC, nombre_sucursal ASC
            """
        )
        sucursales = [_row_to_dict(r) for r in suc_rows]
    except Exception as exc_suc:
        logger.warning("get_catalogos_resumen_desktop sucursales fallback: %s", exc_suc)
        sucursales = []

    try:
        eq_rows = await db.fetch(
            """
            SELECT ce.*, cs.cliente_id, COALESCE(cs.nombre_sucursal, '') AS nombre_sucursal
            FROM cliente_equipos ce
            LEFT JOIN cliente_sucursales cs ON cs.id = ce.sucursal_id
            WHERE COALESCE(ce.activo, TRUE) = TRUE
            ORDER BY ce.numero_serie ASC
            """
        )
        equipos_sucursal = []
        for r in eq_rows:
            rd = _row_to_dict(r)
            iv_r = parse_intervalos_lista(rd.get("intervalos_json") or rd.get("intervalos"))
            mi_r = bool(rd.get("es_multi_intervalo")) and len(iv_r) >= 2
            rd["es_multi_intervalo"] = mi_r
            rd["intervalos"] = iv_r if mi_r else []
            equipos_sucursal.append(rd)
    except Exception:
        equipos_sucursal = []

    tec_rows = await db.fetch(
        """
        SELECT id, COALESCE(nombre_completo, '') AS nombre_completo,
               COALESCE(usuario, '') AS usuario,
               COALESCE(rol, 'Técnico') AS rol,
               to_jsonb(cat_tecnicos)->>'roles' AS roles,
               COALESCE(to_jsonb(cat_tecnicos)->>'puesto_firma', '') AS puesto_firma,
               COALESCE(telefono, '') AS telefono,
               COALESCE(email, '') AS email,
               COALESCE(activo, TRUE) AS activo
        FROM cat_tecnicos
        WHERE COALESCE(activo, TRUE) = TRUE
        ORDER BY nombre_completo ASC
        """
    )
    tecnicos = [_row_to_dict(r) for r in tec_rows]

    ts_rows = await db.fetch(
        "SELECT DISTINCT ON (id) id, COALESCE(nombre, '') AS nombre, COALESCE(descripcion, '') AS descripcion "
        "FROM cat_tipo_servicio ORDER BY id ASC"
    )
    tipos_servicio = sorted([_row_to_dict(r) for r in ts_rows], key=lambda x: str(x["nombre"]).lower())

    tipos_instrumento: list[dict[str, Any]] = []
    for tbl in ("cat_tipo_instrumento", "tipos_instrumento"):
        try:
            ti_rows = await db.fetch(
                f"SELECT DISTINCT ON (id) id, COALESCE(nombre, '') AS nombre, COALESCE(descripcion, '') AS descripcion "
                f"FROM {tbl} WHERE COALESCE(activo, TRUE) = TRUE ORDER BY id ASC"
            )
            tipos_instrumento = [_row_to_dict(r) for r in ti_rows]
            if tipos_instrumento:
                break
        except Exception:
            continue

    marcas_modelos: list[list[str]] = []
    try:
        mm_rows = await db.fetch(
            "SELECT DISTINCT COALESCE(marca, '') AS m, COALESCE(modelo, '') AS md "
            "FROM catalogo_marcas_modelos WHERE COALESCE(TRIM(marca), '') <> '' ORDER BY m ASC, md ASC"
        )
        marcas_modelos = [[str(r["m"]).strip(), str(r["md"]).strip()] for r in mm_rows]
    except Exception:
        marcas_modelos = []

    # Correos frecuentes por cliente/sucursal (poka-yoke)
    rx_em = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")
    excl = {"ivancolin1207@gmail.com", "recepcion@basculaspesa.com.mx"}
    correos_map: dict[str, list[str]] = {}

    def _add_em(k_str: str, raw_em: Any) -> None:
        if not raw_em or not k_str:
            return
        lst = correos_map.setdefault(k_str, [])
        seen = {x.lower() for x in lst}
        for tok in re.split(r"[,;\s]+", str(raw_em).strip()):
            cand = tok.strip().strip("<>\"'()")
            low = cand.lower()
            if cand and low not in excl and not low.startswith("pendiente") and rx_em.match(cand) and low not in seen and len(lst) < 8:
                seen.add(low)
                lst.append(cand)

    for c in clientes:
        if c.get("id") and c.get("email"):
            _add_em(f"cli:{c['id']}", c["email"])
    for s in sucursales:
        if s.get("email"):
            if s.get("id"):
                _add_em(f"suc:{s['id']}", s["email"])
            if s.get("cliente_id"):
                _add_em(f"cli:{s['cliente_id']}", s["email"])
    try:
        os_em = await db.fetch(
            """
            SELECT id_cliente, sucursal_id,
                   COALESCE(NULLIF(TRIM(correo_destino), ''), NULLIF(TRIM(correo_cliente), '')) AS em
            FROM ordenes_servicio
            WHERE (correo_destino LIKE '%@%' OR correo_cliente LIKE '%@%')
            ORDER BY id DESC LIMIT 1000
            """
        )
        for r in os_em:
            if r["sucursal_id"]:
                _add_em(f"suc:{int(r['sucursal_id'])}", r["em"])
            if r["id_cliente"]:
                _add_em(f"cli:{int(r['id_cliente'])}", r["em"])
    except Exception:
        pass

    max_consecutivos: dict[str, int] = {}
    try:
        mc_rows = await db.fetch(
            """
            SELECT UPPER(COALESCE(tipo_documento, 'OS')) AS td, COALESCE(MAX(consecutivo), 0) AS mx
            FROM ordenes_servicio
            WHERE EXTRACT(YEAR FROM fecha) = EXTRACT(YEAR FROM CURRENT_DATE)
            GROUP BY UPPER(COALESCE(tipo_documento, 'OS'))
            """
        )
        max_consecutivos = {str(r["td"]): int(r["mx"] or 0) for r in mc_rows}
    except Exception:
        max_consecutivos = {}

    vendedores: list[dict[str, Any]] = []
    try:
        v_rows = await db.fetch(
            "SELECT id, nombre, activo, orden FROM vendedores_solicitantes "
            "WHERE COALESCE(activo, TRUE) = TRUE ORDER BY orden ASC, id ASC"
        )
        vendedores = [_row_to_dict(r) for r in v_rows]
    except Exception:
        vendedores = []
    if not vendedores:
        vendedores = [
            {"id": 1, "nombre": "César Colín", "activo": True, "orden": 1},
            {"id": 2, "nombre": "Iván Colín", "activo": True, "orden": 2},
            {"id": 3, "nombre": "Jessica Colín", "activo": True, "orden": 3},
            {"id": 4, "nombre": "Dulce Arias", "activo": True, "orden": 4},
        ]

    return {
        "clientes": clientes,
        "sucursales": sucursales,
        "equipos_sucursal": equipos_sucursal,
        "tecnicos": tecnicos,
        "tipos_servicio": tipos_servicio,
        "tipos_instrumento": tipos_instrumento,
        "marcas_modelos": marcas_modelos,
        "correos": correos_map,
        "max_consecutivos": max_consecutivos,
        "vendedores": vendedores,
    }


# ---------------------------------------------------------------------------
# 5. CRUD Catálogos para modo portátil Windows (con RBAC)
# ---------------------------------------------------------------------------
class TecnicoUpsertBody(BaseModel):
    nombre_completo: str
    usuario: str
    rol: str = "Técnico"
    roles: Optional[str] = None
    puesto_firma: Optional[str] = None
    password: Optional[str] = None
    telefono: Optional[str] = None
    email: Optional[str] = None


def _hash_sha256(plain: str) -> str:
    return hashlib.sha256(plain.encode("utf-8")).hexdigest()


def _limpiar_usuario_login(raw: Any) -> str:
    return re.sub(r"\s+", "", str(raw or "")).strip()


async def _asegurar_seq_y_cols_tecnicos(db) -> None:
    for ddl in (
        "ALTER TABLE cat_tecnicos ADD COLUMN IF NOT EXISTS puesto_firma TEXT",
        "ALTER TABLE cat_tecnicos ADD COLUMN IF NOT EXISTS roles TEXT",
        "ALTER TABLE cat_tecnicos ADD COLUMN IF NOT EXISTS activo BOOLEAN DEFAULT TRUE",
    ):
        try:
            await db.execute(ddl)
        except Exception:
            pass
    try:
        await db.execute(
            "SELECT setval(pg_get_serial_sequence('cat_tecnicos', 'id'), (SELECT COALESCE(MAX(id), 1) FROM cat_tecnicos))"
        )
    except Exception:
        pass


async def crear_usuario_tecnico_async(db, body: TecnicoUpsertBody) -> dict[str, Any]:
    """Crea un usuario/técnico en cat_tecnicos con contraseña hasheada, activo=TRUE y sync a KPI Global."""
    nom = str(body.nombre_completo or "").strip()
    usr = _limpiar_usuario_login(body.usuario)
    if not nom or not usr:
        raise HTTPException(status_code=400, detail="Nombre completo y usuario son obligatorios.")
    rol_val = str(body.rol or "").strip() or "Técnico"
    puesto_f = (body.puesto_firma or "").strip() or None
    tel_val = (body.telefono or "").strip() or None
    email_val = (body.email or "").strip() or None
    pwd_clean = str(body.password or "").strip()
    await _asegurar_seq_y_cols_tecnicos(db)
    pwd_hash = _hash_sha256(pwd_clean) if pwd_clean else None
    try:
        next_id = int(await db.fetchval("SELECT COALESCE(MAX(id), 0) + 1 FROM cat_tecnicos") or 1)
        if pwd_hash:
            row = await db.fetchrow(
                """
                INSERT INTO cat_tecnicos (id, nombre_completo, usuario, rol, roles, puesto_firma, password_hash, telefono, email, activo)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, TRUE)
                RETURNING id, nombre_completo, usuario, rol, COALESCE(puesto_firma, '') AS puesto_firma, telefono, email, COALESCE(activo, TRUE) AS activo
                """,
                next_id, nom, usr, rol_val, body.roles, puesto_f, pwd_hash, tel_val, email_val,
            )
        else:
            row = await db.fetchrow(
                """
                INSERT INTO cat_tecnicos (id, nombre_completo, usuario, rol, roles, puesto_firma, telefono, email, activo)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, TRUE)
                RETURNING id, nombre_completo, usuario, rol, COALESCE(puesto_firma, '') AS puesto_firma, telefono, email, COALESCE(activo, TRUE) AS activo
                """,
                next_id, nom, usr, rol_val, body.roles, puesto_f, tel_val, email_val,
            )
        try:
            await db.execute(
                "SELECT setval(pg_get_serial_sequence('cat_tecnicos', 'id'), (SELECT COALESCE(MAX(id), 1) FROM cat_tecnicos))"
            )
        except Exception:
            pass
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"No se pudo crear usuario: {exc}")

    try:
        from services.kpi_global_service import sincronizar_tecnicos_default_kpi_global_async
        await sincronizar_tecnicos_default_kpi_global_async(db)
    except Exception:
        pass
    out = _row_to_dict(row) if row else {}
    out.setdefault("activo", True)
    return out


async def eliminar_usuario_tecnico_async(db, tid: int, *, hard: bool = False) -> dict[str, Any]:
    """Desactiva o elimina permanentemente un usuario/técnico (con limpieza en kpi_global_personal)."""
    tid_i = int(tid)
    if hard:
        try:
            await db.execute("DELETE FROM kpi_global_personal WHERE usuario_id = $1", tid_i)
        except Exception:
            pass
        res = await db.execute("DELETE FROM cat_tecnicos WHERE id = $1", tid_i)
        if res == "DELETE 0":
            raise HTTPException(status_code=404, detail="Usuario no encontrado.")
        return {"ok": True, "deleted": True, "id": tid_i}
    row = await db.fetchrow("UPDATE cat_tecnicos SET activo = FALSE WHERE id = $1 RETURNING id", tid_i)
    if not row:
        raise HTTPException(status_code=404, detail="Usuario no encontrado.")
    return {"ok": True, "deleted": False, "id": tid_i}


@router.post("/catalogos/tecnicos", status_code=201, summary="Crear técnico/usuario (Solo Admin)")
async def post_tecnico_desktop(
    body: TecnicoUpsertBody,
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    return await crear_usuario_tecnico_async(db, body)


@router.put("/catalogos/tecnicos/{tid}", summary="Actualizar técnico/usuario (Solo Admin)")
async def put_tecnico_desktop(
    tid: int,
    body: TecnicoUpsertBody,
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    nom = str(body.nombre_completo or "").strip()
    usr = _limpiar_usuario_login(body.usuario)
    if not nom or not usr:
        raise HTTPException(status_code=400, detail="Nombre completo y usuario son obligatorios.")
    rol_val = str(body.rol or "").strip() or "Técnico"
    puesto_f = (body.puesto_firma or "").strip() or None
    tel_val = (body.telefono or "").strip() or None
    email_val = (body.email or "").strip() or None
    pwd_clean = str(body.password or "").strip()
    await _asegurar_seq_y_cols_tecnicos(db)
    if pwd_clean:
        row = await db.fetchrow(
            """
            UPDATE cat_tecnicos
            SET nombre_completo = $1, usuario = $2, rol = $3, roles = $4,
                puesto_firma = $5, password_hash = $6, telefono = $7, email = $8
            WHERE id = $9
            RETURNING id, nombre_completo, usuario, rol, COALESCE(puesto_firma, '') AS puesto_firma, telefono, email, COALESCE(activo, TRUE) AS activo
            """,
            nom, usr, rol_val, body.roles,
            puesto_f, _hash_sha256(pwd_clean), tel_val, email_val, int(tid),
        )
    else:
        row = await db.fetchrow(
            """
            UPDATE cat_tecnicos
            SET nombre_completo = $1, usuario = $2, rol = $3, roles = $4,
                puesto_firma = $5, telefono = $6, email = $7
            WHERE id = $8
            RETURNING id, nombre_completo, usuario, rol, COALESCE(puesto_firma, '') AS puesto_firma, telefono, email, COALESCE(activo, TRUE) AS activo
            """,
            nom, usr, rol_val, body.roles,
            puesto_f, tel_val, email_val, int(tid),
        )
    if not row:
        raise HTTPException(status_code=404, detail="Usuario no encontrado.")
    try:
        from services.kpi_global_service import sincronizar_tecnicos_default_kpi_global_async
        await sincronizar_tecnicos_default_kpi_global_async(db)
    except Exception:
        pass
    return _row_to_dict(row)


@router.delete("/catalogos/tecnicos/{tid}", summary="Desactivar técnico/usuario (Solo Admin)")
async def delete_tecnico_desktop(
    tid: int,
    hard: bool = Query(False),
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    return await eliminar_usuario_tecnico_async(db, tid, hard=hard)


class FusionBody(BaseModel):
    keep_id: int
    remove_id: int


@router.delete("/catalogos/clientes/{cid}", summary="Desactivar o eliminar cliente")
async def delete_cliente_desktop(
    cid: int,
    hard: bool = Query(False),
    db=Depends(get_db),
    current_user: dict = _ADMIN_OR_LOG,
):
    if hard:
        if not es_admin(current_user):
            raise HTTPException(status_code=403, detail="Solo Admin puede eliminar definitivamente.")
        await db.execute("DELETE FROM cat_clientes WHERE id = $1", int(cid))
    else:
        await db.execute("UPDATE cat_clientes SET activo = FALSE WHERE id = $1", int(cid))
    return {"ok": True}


@router.post("/catalogos/clientes/fusionar", summary="Fusionar clientes duplicados")
async def merge_clientes_desktop(
    body: FusionBody,
    db=Depends(get_db),
    current_user: dict = _ADMIN_OR_LOG,
):
    keep_id, rem_id = int(body.keep_id), int(body.remove_id)
    if keep_id == rem_id:
        raise HTTPException(status_code=400, detail="IDs idénticos.")
    await db.execute("UPDATE ordenes_servicio SET id_cliente = $1 WHERE id_cliente = $2", keep_id, rem_id)
    await db.execute("UPDATE cliente_sucursales SET cliente_id = $1 WHERE cliente_id = $2", keep_id, rem_id)
    await db.execute("UPDATE cat_clientes SET activo = FALSE WHERE id = $1", rem_id)
    return {"ok": True, "keep_id": keep_id, "removed_id": rem_id}


@router.delete("/catalogos/sucursales/{sid}", summary="Desactivar o eliminar sucursal")
async def delete_sucursal_desktop(
    sid: int,
    hard: bool = Query(False),
    db=Depends(get_db),
    current_user: dict = _ADMIN_OR_LOG,
):
    if hard:
        if not es_admin(current_user):
            raise HTTPException(status_code=403, detail="Solo Admin puede eliminar definitivamente.")
        await db.execute("DELETE FROM cliente_sucursales WHERE id = $1", int(sid))
    else:
        await db.execute("UPDATE cliente_sucursales SET activo = FALSE WHERE id = $1", int(sid))
    return {"ok": True}


@router.post("/catalogos/sucursales/fusionar", summary="Fusionar sucursales duplicadas")
async def merge_sucursales_desktop(
    body: FusionBody,
    db=Depends(get_db),
    current_user: dict = _ADMIN_OR_LOG,
):
    keep_id, rem_id = int(body.keep_id), int(body.remove_id)
    if keep_id == rem_id:
        raise HTTPException(status_code=400, detail="IDs idénticos.")
    await db.execute("UPDATE ordenes_servicio SET sucursal_id = $1 WHERE sucursal_id = $2", keep_id, rem_id)
    try:
        await db.execute("UPDATE cliente_equipos SET sucursal_id = $1 WHERE sucursal_id = $2", keep_id, rem_id)
    except Exception:
        pass
    await db.execute("UPDATE cliente_sucursales SET activo = FALSE WHERE id = $1", rem_id)
    return {"ok": True, "keep_id": keep_id, "removed_id": rem_id}


class EquipoSucursalBody(BaseModel):
    sucursal_id: int
    tipo_bascula: Optional[str] = None
    id_indicador_equipo: Optional[str] = None
    tipo_instrumento: Optional[str] = None
    marca: Optional[str] = None
    modelo: Optional[str] = None
    numero_serie: Optional[str] = None
    capacidad_maxima: Optional[float] = None
    division_minima: Optional[float] = None
    div_verificacion: Optional[float] = None
    unidad: str = "kg"
    ubicacion_interna: Optional[str] = None
    es_multi_intervalo: Optional[bool] = False
    intervalos: Optional[list[dict[str, Any]]] = None
    intervalos_json: Optional[str] = None


def _hidrata_cliente_equipo_dict(row: Any) -> dict[str, Any]:
    d = _row_to_dict(row) if row else {}
    iv_l = parse_intervalos_lista(d.get("intervalos_json") or d.get("intervalos"))
    mi_l = bool(d.get("es_multi_intervalo")) and len(iv_l) >= 2
    d["es_multi_intervalo"] = mi_l
    d["intervalos"] = iv_l if mi_l else []
    d["intervalos_json"] = json.dumps(iv_l, ensure_ascii=False) if mi_l else "[]"
    return d


@router.get("/catalogos/equipos-sucursal", summary="Listar equipos registrados en cliente_equipos")
async def get_equipos_sucursal_desktop(
    sucursal_id: Optional[int] = Query(None),
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    try:
        if sucursal_id is not None:
            rows = await db.fetch(
                "SELECT * FROM cliente_equipos WHERE sucursal_id = $1 AND COALESCE(activo, TRUE) = TRUE ORDER BY numero_serie",
                int(sucursal_id),
            )
        else:
            rows = await db.fetch("SELECT * FROM cliente_equipos WHERE COALESCE(activo, TRUE) = TRUE ORDER BY numero_serie")
        return [_hidrata_cliente_equipo_dict(r) for r in rows]
    except Exception:
        return []


@router.post("/catalogos/equipos-sucursal", status_code=201, summary="Crear equipo de sucursal")
async def post_equipo_sucursal_desktop(
    body: EquipoSucursalBody,
    db=Depends(get_db),
    current_user: dict = _ADMIN_OR_LOG,
):
    iv_in = body.intervalos if body.intervalos is not None else body.intervalos_json
    try:
        iv_n = normalizar_intervalos(
            bool(body.es_multi_intervalo),
            iv_in,
            capacidad_max=body.capacidad_maxima,
            division_min=body.division_minima,
        )
    except ValueError as e_iv:
        raise HTTPException(status_code=400, detail=str(e_iv))
    es_mi = bool(iv_n.get("es_multi_intervalo"))
    iv_j = json.dumps(iv_n["intervalos"], ensure_ascii=False) if es_mi else "[]"
    cap_eff = float(iv_n["capacidad_max"]) if es_mi else body.capacidad_maxima
    div_eff = float(iv_n["division_min"]) if es_mi else body.division_minima
    try:
        row = await db.fetchrow(
            """
            INSERT INTO cliente_equipos (
                sucursal_id, tipo_bascula, id_indicador_equipo, tipo_instrumento,
                marca, modelo, numero_serie, capacidad_maxima, division_minima,
                div_verificacion, unidad, ubicacion_interna,
                es_multi_intervalo, intervalos_json, activo
            )
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, TRUE)
            RETURNING *
            """,
            int(body.sucursal_id), body.tipo_bascula, body.id_indicador_equipo, body.tipo_instrumento,
            body.marca, body.modelo, body.numero_serie, cap_eff, div_eff,
            body.div_verificacion or div_eff, body.unidad or "kg", body.ubicacion_interna,
            es_mi, iv_j,
        )
    except Exception:
        row = await db.fetchrow(
            """
            INSERT INTO cliente_equipos (
                sucursal_id, tipo_bascula, id_indicador_equipo, tipo_instrumento,
                marca, modelo, numero_serie, capacidad_maxima, division_minima,
                div_verificacion, unidad, ubicacion_interna, activo
            )
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, TRUE)
            RETURNING *
            """,
            int(body.sucursal_id), body.tipo_bascula, body.id_indicador_equipo, body.tipo_instrumento,
            body.marca, body.modelo, body.numero_serie, cap_eff, div_eff,
            body.div_verificacion or div_eff, body.unidad or "kg", body.ubicacion_interna,
        )
    return _hidrata_cliente_equipo_dict(row) if row else {}


@router.put("/catalogos/equipos-sucursal/{eid}", summary="Actualizar equipo de sucursal")
async def put_equipo_sucursal_desktop(
    eid: int,
    body: EquipoSucursalBody,
    db=Depends(get_db),
    current_user: dict = _ADMIN_OR_LOG,
):
    iv_in = body.intervalos if body.intervalos is not None else body.intervalos_json
    try:
        iv_n = normalizar_intervalos(
            bool(body.es_multi_intervalo),
            iv_in,
            capacidad_max=body.capacidad_maxima,
            division_min=body.division_minima,
        )
    except ValueError as e_iv:
        raise HTTPException(status_code=400, detail=str(e_iv))
    es_mi = bool(iv_n.get("es_multi_intervalo"))
    iv_j = json.dumps(iv_n["intervalos"], ensure_ascii=False) if es_mi else "[]"
    cap_eff = float(iv_n["capacidad_max"]) if es_mi else body.capacidad_maxima
    div_eff = float(iv_n["division_min"]) if es_mi else body.division_minima
    try:
        row = await db.fetchrow(
            """
            UPDATE cliente_equipos
            SET tipo_bascula = $1, id_indicador_equipo = $2, tipo_instrumento = $3,
                marca = $4, modelo = $5, numero_serie = $6, capacidad_maxima = $7,
                division_minima = $8, div_verificacion = $9, unidad = $10, ubicacion_interna = $11,
                es_multi_intervalo = $13, intervalos_json = $14
            WHERE id = $12
            RETURNING *
            """,
            body.tipo_bascula, body.id_indicador_equipo, body.tipo_instrumento,
            body.marca, body.modelo, body.numero_serie, cap_eff,
            div_eff, body.div_verificacion or div_eff, body.unidad or "kg",
            body.ubicacion_interna, int(eid), es_mi, iv_j,
        )
    except Exception:
        row = await db.fetchrow(
            """
            UPDATE cliente_equipos
            SET tipo_bascula = $1, id_indicador_equipo = $2, tipo_instrumento = $3,
                marca = $4, modelo = $5, numero_serie = $6, capacidad_maxima = $7,
                division_minima = $8, div_verificacion = $9, unidad = $10, ubicacion_interna = $11
            WHERE id = $12
            RETURNING *
            """,
            body.tipo_bascula, body.id_indicador_equipo, body.tipo_instrumento,
            body.marca, body.modelo, body.numero_serie, cap_eff,
            div_eff, body.div_verificacion or div_eff, body.unidad or "kg",
            body.ubicacion_interna, int(eid),
        )
    if not row:
        raise HTTPException(status_code=404, detail="Equipo no encontrado.")
    return _hidrata_cliente_equipo_dict(row)


@router.delete("/catalogos/equipos-sucursal/{eid}", summary="Desactivar equipo de sucursal")
async def delete_equipo_sucursal_desktop(
    eid: int,
    hard: bool = Query(False),
    db=Depends(get_db),
    current_user: dict = _ADMIN_OR_LOG,
):
    if hard and es_admin(current_user):
        await db.execute("DELETE FROM cliente_equipos WHERE id = $1", int(eid))
    else:
        await db.execute("UPDATE cliente_equipos SET activo = FALSE WHERE id = $1", int(eid))
    return {"ok": True}


class SimpleCatalogBody(BaseModel):
    nombre: str
    descripcion: Optional[str] = None


@router.post("/catalogos/tipos-servicio", status_code=201, summary="Crear tipo de servicio (Solo Admin)")
async def post_tipo_servicio_desktop(
    body: SimpleCatalogBody,
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    nom = str(body.nombre or "").strip()
    if not nom:
        raise HTTPException(status_code=400, detail="Nombre obligatorio.")
    row = await db.fetchrow(
        "INSERT INTO cat_tipo_servicio (nombre, descripcion) VALUES ($1, $2) RETURNING id, nombre, descripcion",
        nom, body.descripcion,
    )
    return _row_to_dict(row) if row else {}


@router.put("/catalogos/tipos-servicio/{item_id}", summary="Editar tipo de servicio (Solo Admin)")
async def put_tipo_servicio_desktop(
    item_id: int,
    body: SimpleCatalogBody,
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    nom = str(body.nombre or "").strip()
    if not nom:
        raise HTTPException(status_code=400, detail="Nombre obligatorio.")
    row = await db.fetchrow(
        "UPDATE cat_tipo_servicio SET nombre = $1, descripcion = $2 WHERE id = $3 RETURNING id, nombre, descripcion",
        nom, body.descripcion, int(item_id),
    )
    if not row:
        raise HTTPException(status_code=404, detail="Tipo de servicio no encontrado.")
    return _row_to_dict(row)


@router.delete("/catalogos/tipos-servicio/{item_id}", summary="Eliminar tipo de servicio (Solo Admin)")
async def delete_tipo_servicio_desktop(
    item_id: int,
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    await db.execute("DELETE FROM cat_tipo_servicio WHERE id = $1", int(item_id))
    return {"ok": True}


@router.post("/catalogos/tipos-instrumento", status_code=201, summary="Crear tipo de instrumento (Solo Admin)")
async def post_tipo_instrumento_desktop(
    body: SimpleCatalogBody,
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    nom = str(body.nombre or "").strip()
    if not nom:
        raise HTTPException(status_code=400, detail="Nombre obligatorio.")
    row = await db.fetchrow(
        "INSERT INTO cat_tipo_instrumento (nombre, descripcion, activo) VALUES ($1, $2, TRUE) RETURNING id, nombre, descripcion",
        nom, body.descripcion,
    )
    return _row_to_dict(row) if row else {}


@router.put("/catalogos/tipos-instrumento/{item_id}", summary="Editar tipo de instrumento (Solo Admin)")
async def put_tipo_instrumento_desktop(
    item_id: int,
    body: SimpleCatalogBody,
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    nom = str(body.nombre or "").strip()
    if not nom:
        raise HTTPException(status_code=400, detail="Nombre obligatorio.")
    row = await db.fetchrow(
        "UPDATE cat_tipo_instrumento SET nombre = $1, descripcion = $2 WHERE id = $3 RETURNING id, nombre, descripcion",
        nom, body.descripcion, int(item_id),
    )
    if not row:
        raise HTTPException(status_code=404, detail="Tipo de instrumento no encontrado.")
    return _row_to_dict(row)


@router.delete("/catalogos/tipos-instrumento/{item_id}", summary="Desactivar tipo de instrumento (Solo Admin)")
async def delete_tipo_instrumento_desktop(
    item_id: int,
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    await db.execute("UPDATE cat_tipo_instrumento SET activo = FALSE WHERE id = $1", int(item_id))
    return {"ok": True}
