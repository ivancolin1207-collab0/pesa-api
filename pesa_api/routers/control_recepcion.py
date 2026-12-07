"""
pesa_api/routers/control_recepcion.py — Endpoints ligeros del módulo Control de Recepción (v4.1.0).

Autorización estricta:
  - ÚNICAMENTE `ADMIN` y `RECEPCION` (HTTP 403 Forbidden para técnicos y otros roles).
  - Consultas ligeras sin blobs `pdf_base64` ni `pdf_b64` ni firmas, comprimidas con GZip.
"""
from __future__ import annotations

import asyncio
import logging
import math
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel

from pesa_api.core.database import get_db
from pesa_api.core.security import (
    get_current_user,
    puede_ver_control_recepcion,
    require_control_recepcion,
)

# Asegurar importación headless del motor compartido en ./servicios_pesa/services
_SERVICIOS_DIR = str(Path(__file__).resolve().parents[2] / "servicios_pesa")
if _SERVICIOS_DIR not in sys.path:
    sys.path.insert(0, _SERVICIOS_DIR)

from services.control_recepcion_service import (  # noqa: E402
    DDL_CONTROL_RECEPCION_IDX_PG,
    DDL_CONTROL_RECEPCION_PG,
    agrupar_ordenes_control_recepcion,
    calcular_kpis_control_recepcion,
    exportar_control_recepcion_xlsx_bytes,
    filtrar_filas_control_recepcion,
    normalizar_factura_estatus,
    now_mexico_naive,
)

logger = logging.getLogger("pesa_api.control_recepcion")
router = APIRouter()


class ControlRecepcionPatchBody(BaseModel):
    factura_estatus: Optional[str] = None
    certificado_bs: Optional[str] = None
    confirmacion_os: Optional[bool] = None
    check_escaneada_manual: Optional[bool] = None
    notas_recepcion: Optional[str] = None


async def _asegurar_tabla_control_recepcion(db) -> None:
    try:
        await db.execute("ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS es_entrenamiento BOOLEAN DEFAULT FALSE")
        await db.execute("ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS motivo_no_utilizada TEXT")
        await db.execute("ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS motivo_no_utilizada_por TEXT")
        await db.execute("ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS motivo_no_utilizada_fecha TIMESTAMP")
        await db.execute("ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS aviso_no_utilizada_enviado BOOLEAN DEFAULT FALSE")
        await db.execute("CREATE INDEX IF NOT EXISTS idx_ordenes_entrenamiento ON ordenes_servicio(es_entrenamiento, fecha DESC)")
        await db.execute(DDL_CONTROL_RECEPCION_PG)
        await db.execute(DDL_CONTROL_RECEPCION_IDX_PG)
    except Exception as exc:
        logger.debug("DDL control_recepcion omitido/ya existe: %s", exc)


def _parse_iso_date_param(raw: Any, field_name: str) -> Optional[date]:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    s = str(raw or "").strip()
    if not s:
        return None
    try:
        return date.fromisoformat(s[:10])
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Parámetro '{field_name}' inválido (se esperaba YYYY-MM-DD).",
        ) from exc


def _resolver_rango_periodo(periodo: Optional[str]) -> tuple[Optional[date], Optional[date]]:
    p = str(periodo or "").strip().lower()
    if not p or p == "todo":
        return None, None
    hoy = now_mexico_naive().date()
    if p == "hoy":
        return hoy, hoy
    if p == "semana":
        return hoy - timedelta(days=hoy.weekday()), hoy
    if p == "mes":
        return hoy.replace(day=1), hoy
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="Parámetro 'periodo' inválido (use hoy, semana, mes o todo).",
    )


async def ejecutar_get_control_recepcion(
    db,
    current_user: dict,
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
) -> dict[str, Any]:
    if not puede_ver_control_recepcion(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Acceso denegado: Control de Recepción es exclusivo para Administrador y Recepción.",
        )

    await _asegurar_tabla_control_recepcion(db)

    desde_dt = _parse_iso_date_param(desde, "desde")
    hasta_dt = _parse_iso_date_param(hasta, "hasta")
    if desde_dt is None and hasta_dt is None and periodo:
        desde_dt, hasta_dt = _resolver_rango_periodo(periodo)

    where_parts: list[str] = [
        "COALESCE(os.es_entrenamiento, FALSE) = FALSE",
        "UPPER(TRIM(COALESCE(os.folio_os, ''))) NOT LIKE 'ENT-%'",
        "(os.estado IS NULL OR UPPER(TRIM(os.estado)) NOT IN ('ELIMINADO', 'ELIMINADA'))",
        "(os.estatus IS NULL OR UPPER(TRIM(os.estatus)) NOT IN ('ELIMINADO', 'ELIMINADA'))",
    ]
    params: list[Any] = []
    idx = 1
    if desde_dt is not None:
        where_parts.append(f"os.fecha::date >= ${idx}")
        params.append(desde_dt)
        idx += 1
    if hasta_dt is not None:
        where_parts.append(f"os.fecha::date <= ${idx}")
        params.append(hasta_dt)
        idx += 1
    where_sql = "WHERE " + " AND ".join(where_parts)
    params.append(max(1, min(int(limit), 3000)))

    # Deduplicación estricta: cat_clientes tiene IDs repetidos en BD, por lo que
    # cada catálogo se reduce con DISTINCT ON (id) y la consulta externa garantiza
    # DISTINCT ON (os.folio_os) para que ningún folio se cuente dos veces.
    sql = f"""
        SELECT sub.id,
               sub.folio_os,
               sub.fecha,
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
                os.fecha AS _fecha_sort,
                os.fecha::text AS fecha,
                os.id_lote,
                os.modalidad,
                os.estado,
                COALESCE(os.estatus, os.estado) AS estatus,
                COALESCE(os.pendiente_firma, FALSE) AS pendiente_firma,
                COALESCE(os.es_entrenamiento, FALSE) AS es_entrenamiento,
                os.id_tecnico,
                COALESCE(tc.nombre_completo, 'Sin asignar') AS responsable,
                COALESCE(
                    cl.razon_social,
                    CASE WHEN os.folio_os ILIKE 'OSOCC-%'
                         THEN COALESCE(os.ubicacion, 'Stock / Taller Básculas PESA')
                         ELSE 'Sin cliente' END
                ) AS empresa,
                COALESCE(ts.nombre, os.tipo_servicio, '') AS tipo_servicio,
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
            {where_sql}
            ORDER BY os.folio_os, os.id DESC
        ) sub
        ORDER BY sub._fecha_sort DESC NULLS LAST, sub.id DESC
        LIMIT ${idx}
    """
    rows_raw = await db.fetch(sql, *params)
    ordenes_rows = [dict(r) for r in rows_raw]

    ov_raw = await db.fetch(
        """
        SELECT grupo_key, factura_estatus, certificado_bs, confirmacion_os,
               confirmacion_os_por, confirmacion_os_fecha::text AS confirmacion_os_fecha,
               check_escaneada_manual, notas_recepcion,
               updated_at::text AS updated_at, updated_by
        FROM control_recepcion
        """
    )
    overrides = {str(r["grupo_key"]): dict(r) for r in ov_raw if r and r.get("grupo_key")}

    all_filas = agrupar_ordenes_control_recepcion(ordenes_rows, overrides)
    kpis = calcular_kpis_control_recepcion(all_filas)
    tecnicos_unicos = sorted({f["responsable"] for f in all_filas if f.get("responsable")})
    filas_filtradas = filtrar_filas_control_recepcion(
        all_filas,
        q=q,
        solo_pendientes=solo_pendientes,
        tecnico=tecnico,
        kpi_filter=kpi_filter,
    )
    p_size = max(1, min(int(page_size or 35), 200))
    total_f = len(filas_filtradas)
    total_pages = max(1, math.ceil(total_f / p_size))
    if page is not None:
        p_cur = max(1, min(int(page), total_pages))
        start = (p_cur - 1) * p_size
        filas_out = filas_filtradas[start:start + p_size]
    else:
        p_cur = 1
        filas_out = filas_filtradas
    return {
        "ok": True,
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


async def ejecutar_patch_control_recepcion(
    grupo_key: str,
    body: ControlRecepcionPatchBody,
    db,
    current_user: dict,
) -> dict[str, Any]:
    if not puede_ver_control_recepcion(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Acceso denegado: Control de Recepción es exclusivo para Administrador y Recepción.",
        )

    gkey = str(grupo_key or "").strip()
    if not gkey:
        raise HTTPException(status_code=400, detail="grupo_key requerido")

    await _asegurar_tabla_control_recepcion(db)

    updates = body.model_dump(exclude_unset=True)
    updated_by = str(
        current_user.get("nombre_completo")
        or current_user.get("username")
        or "Recepción"
    ).strip()
    now_mx = now_mexico_naive()

    prev = await db.fetchrow(
        """
        SELECT factura_estatus, certificado_bs, confirmacion_os,
               confirmacion_os_por, confirmacion_os_fecha,
               check_escaneada_manual, notas_recepcion
        FROM control_recepcion
        WHERE grupo_key = $1
        """,
        gkey,
    )
    cur_factura = prev["factura_estatus"] if prev else "PENDIENTE"
    cur_cert = prev["certificado_bs"] if prev else None
    cur_conf = bool(prev["confirmacion_os"]) if prev else False
    cur_conf_por = prev["confirmacion_os_por"] if prev else None
    cur_conf_fecha = prev["confirmacion_os_fecha"] if prev else None
    cur_chk = prev["check_escaneada_manual"] if prev else None
    cur_notas = prev["notas_recepcion"] if prev else None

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

    await db.execute(
        """
        INSERT INTO control_recepcion (
            grupo_key, factura_estatus, certificado_bs,
            confirmacion_os, confirmacion_os_por, confirmacion_os_fecha,
            check_escaneada_manual, notas_recepcion, updated_at, updated_by
        ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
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
        gkey,
        cur_factura,
        cur_cert,
        cur_conf,
        cur_conf_por,
        cur_conf_fecha,
        cur_chk,
        cur_notas,
        now_mx,
        updated_by,
    )

    return {
        "ok": True,
        "grupo_key": gkey,
        "factura_estatus": cur_factura,
        "certificado_bs": cur_cert,
        "confirmacion_os": cur_conf,
        "confirmacion_os_por": cur_conf_por or "",
        "confirmacion_os_fecha": cur_conf_fecha.isoformat(timespec="seconds") if hasattr(cur_conf_fecha, "isoformat") else str(cur_conf_fecha or ""),
        "check_escaneada_manual": cur_chk,
        "notas_recepcion": cur_notas or "",
        "updated_at": now_mx.isoformat(timespec="seconds"),
        "updated_by": updated_by,
    }


@router.get("/control", summary="Listado operativo agrupado de Control de Recepción (ADMIN / RECEPCION)")
async def get_control_recepcion(
    desde: Optional[str] = Query(default=None, description="Fecha inicial YYYY-MM-DD"),
    hasta: Optional[str] = Query(default=None, description="Fecha final YYYY-MM-DD"),
    periodo: Optional[str] = Query(default=None, description="hoy | semana | mes | todo"),
    q: str = Query(default="", description="Búsqueda por empresa, folio, servicio o responsable"),
    solo_pendientes: bool = Query(default=False, description="Mostrar solo filas con algún pendiente"),
    tecnico: str = Query(default="", description="Filtrar por nombre de responsable"),
    kpi_filter: str = Query(default="", description="factura | cert_bs | confirmacion | escaneo"),
    page: Optional[int] = Query(default=None, ge=1, description="Página opcional (1-indexed)"),
    page_size: int = Query(default=35, ge=1, le=200),
    limit: int = Query(default=1200, ge=1, le=3000),
    db=Depends(get_db),
    current_user: dict = Depends(require_control_recepcion),
):
    return await ejecutar_get_control_recepcion(
        db=db,
        current_user=current_user,
        desde=desde,
        hasta=hasta,
        q=q,
        solo_pendientes=solo_pendientes,
        tecnico=tecnico,
        kpi_filter=kpi_filter,
        limit=limit,
        periodo=periodo,
        page=page,
        page_size=page_size,
    )


async def ejecutar_export_control_recepcion_excel(
    db,
    current_user: dict,
    desde: Optional[str] = None,
    hasta: Optional[str] = None,
    periodo: Optional[str] = None,
    q: str = "",
    solo_pendientes: bool = False,
    tecnico: str = "",
    kpi_filter: str = "",
    limit: int = 1500,
) -> bytes:
    data = await ejecutar_get_control_recepcion(
        db=db,
        current_user=current_user,
        desde=desde,
        hasta=hasta,
        q=q,
        solo_pendientes=solo_pendientes,
        tecnico=tecnico,
        kpi_filter=kpi_filter,
        limit=limit,
        periodo=periodo,
        page=None,
    )
    return await asyncio.to_thread(exportar_control_recepcion_xlsx_bytes, data.get("filas") or [])


@router.get("/control/excel", summary="Exportar Control de Recepción a Excel (.xlsx) (ADMIN / RECEPCION)")
async def export_control_recepcion_excel(
    desde: Optional[str] = Query(default=None, description="Fecha inicial YYYY-MM-DD"),
    hasta: Optional[str] = Query(default=None, description="Fecha final YYYY-MM-DD"),
    periodo: Optional[str] = Query(default=None, description="hoy | semana | mes | todo"),
    q: str = Query(default=""),
    solo_pendientes: bool = Query(default=False),
    tecnico: str = Query(default=""),
    kpi_filter: str = Query(default=""),
    limit: int = Query(default=1500, ge=1, le=3000),
    db=Depends(get_db),
    current_user: dict = Depends(require_control_recepcion),
):
    xlsx_bytes = await ejecutar_export_control_recepcion_excel(
        db=db,
        current_user=current_user,
        desde=desde,
        hasta=hasta,
        periodo=periodo,
        q=q,
        solo_pendientes=solo_pendientes,
        tecnico=tecnico,
        kpi_filter=kpi_filter,
        limit=limit,
    )
    fname = f"Control_Recepcion_PESA_{now_mexico_naive().date().isoformat()}.xlsx"
    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f'attachment; filename="{fname}"',
            "Cache-Control": "no-store",
        },
    )


@router.patch("/control/{grupo_key:path}", summary="Actualizar Factura, Certificado B&S, Confirmación o Check de Escaneo")
@router.post("/control/{grupo_key:path}", include_in_schema=False)
async def patch_control_recepcion(
    grupo_key: str,
    body: ControlRecepcionPatchBody,
    db=Depends(get_db),
    current_user: dict = Depends(require_control_recepcion),
):
    return await ejecutar_patch_control_recepcion(
        grupo_key=grupo_key,
        body=body,
        db=db,
        current_user=current_user,
    )
