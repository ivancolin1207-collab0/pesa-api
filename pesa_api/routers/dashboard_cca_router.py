"""
pesa_api/routers/dashboard_cca_router.py — Endpoints del módulo Dashboard CCA.

Autorización estricta:
  - Exclusivo para `ADMIN` y `Alan Guevara` (`Alan Alexis Guevara Villanueva` /
    `acceso_dashboard_cca = TRUE`).
  - HTTP 403 Forbidden para cualquier otro usuario (`TECNICO`, `RECEPCION`, `LOGISTICA`).
  - Muestra todos los lotes y OS individuales con calibración/CCA de TODOS los técnicos.
"""
from __future__ import annotations

import logging
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel

from pesa_api.core.database import get_db
from pesa_api.core.security import get_current_user, require_dashboard_cca

_SERVICIOS_DIR = str(Path(__file__).resolve().parents[2] / "servicios_pesa")
if _SERVICIOS_DIR not in sys.path:
    sys.path.insert(0, _SERVICIOS_DIR)

from services.dashboard_cca_service import (  # noqa: E402
    DDL_DASHBOARD_CCA_PG,
    construir_dashboard_cca_payload,
    es_orden_cca,
)
from services.control_recepcion_service import now_mexico_naive  # noqa: E402
from services.file_naming import construir_content_disposition, construir_nombre_archivo_pdf  # noqa: E402
from services.folio_2027_service import normalizar_folio_param  # noqa: E402

logger = logging.getLogger("pesa_api.dashboard_cca")
router = APIRouter()

_SCHEMA_CCA_READY = False


async def _asegurar_schema_dashboard_cca(db) -> None:
    global _SCHEMA_CCA_READY
    if _SCHEMA_CCA_READY:
        return
    try:
        for ddl in DDL_DASHBOARD_CCA_PG:
            try:
                await db.execute(ddl)
            except Exception as exc_ddl:
                logger.debug("[DashboardCCA DDL] Omitido: %s", exc_ddl)
        _SCHEMA_CCA_READY = True
    except Exception as exc:
        logger.debug("[DashboardCCA DDL] Error general: %s", exc)


class RevisarCcaFolioBody(BaseModel):
    revisado: bool
    nota: Optional[str] = None


class RevisarCcaLoteBody(BaseModel):
    folios: list[str]
    revisado: bool
    nota: Optional[str] = None


def _resolver_rango_periodo_cca(periodo: Optional[str]) -> tuple[Optional[date], Optional[date]]:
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


def _nombre_revisor(current_user: dict[str, Any]) -> str:
    return (
        str(
            current_user.get("nombre_completo")
            or current_user.get("nombre")
            or current_user.get("username")
            or "Revisor"
        ).strip()
        or "Revisor"
    )


@router.get(
    "",
    summary="Listar lotes y OS individuales de calibración / CCA de todos los técnicos",
)
async def get_dashboard_cca(
    periodo: str = Query(default="mes"),
    campo_fecha: str = Query(default="servicio"),
    tecnico: str = Query(default=""),
    servicio: str = Query(default=""),
    estatus_os: str = Query(default=""),
    estado_cca: str = Query(default="todos"),
    es_entrenamiento: bool = Query(default=False),
    q: str = Query(default=""),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=50, ge=1, le=500),
    db=Depends(get_db),
    current_user: dict = Depends(require_dashboard_cca),
) -> dict[str, Any]:
    """
    Devuelve resumen, filtros y grupos/órdenes de calibración de TODOS los técnicos.
    Nunca filtra por `id_tecnico` del solicitante (incluso si el usuario es Alan Guevara).
    """
    await _asegurar_schema_dashboard_cca(db)
    desde_dt, hasta_dt = _resolver_rango_periodo_cca(periodo)
    from services.control_recepcion_service import normalizar_criterio_fecha
    crit = normalizar_criterio_fecha(campo_fecha)

    where_parts: list[str] = [
        "(os.estado IS NULL OR UPPER(TRIM(os.estado)) NOT IN ('ELIMINADO', 'ELIMINADA'))",
        "(os.estatus IS NULL OR UPPER(TRIM(os.estatus)) NOT IN ('ELIMINADO', 'ELIMINADA'))",
    ]
    if es_entrenamiento:
        where_parts.append(
            "(COALESCE(os.es_entrenamiento, FALSE) = TRUE OR UPPER(TRIM(COALESCE(os.folio_os, ''))) LIKE 'ENT-%')"
        )
    else:
        where_parts.append(
            "(COALESCE(os.es_entrenamiento, FALSE) = FALSE AND UPPER(TRIM(COALESCE(os.folio_os, ''))) NOT LIKE 'ENT-%')"
        )

    params: list[Any] = []
    idx = 1
    if desde_dt is not None and hasta_dt is not None:
        if crit == "servicio":
            where_parts.append(
                f"(COALESCE(os.fecha_servicio, os.fecha::date) >= ${idx} AND COALESCE(os.fecha_servicio, os.fecha::date) <= ${idx + 1})"
            )
            params.extend([desde_dt, hasta_dt])
            idx += 2
        elif crit == "firmado":
            where_parts.append(
                f"(COALESCE(os.fecha_conclusion, os.firmado_at) IS NOT NULL AND COALESCE(os.fecha_conclusion, os.firmado_at)::date >= ${idx} AND COALESCE(os.fecha_conclusion, os.firmado_at)::date <= ${idx + 1})"
            )
            params.extend([desde_dt, hasta_dt])
            idx += 2
        else:
            where_parts.append(
                f"((os.creado_formato_at IS NOT NULL AND os.creado_formato_at::date >= ${idx} AND os.creado_formato_at::date <= ${idx + 1}) "
                f"OR (os.creado_formato_at IS NULL AND os.fecha::date >= ${idx} AND os.fecha::date <= ${idx + 1}))"
            )
            params.extend([desde_dt, hasta_dt])
            idx += 2

    where_sql = "WHERE " + " AND ".join(where_parts)

    def _build_sql(include_created_at: bool = True) -> str:
        creado_expr = (
            "COALESCE(os.creado_formato_at, os.created_at, os.fecha::timestamp)::text"
            if include_created_at
            else "COALESCE(os.creado_formato_at, os.fecha::timestamp)::text"
        )
        return f"""
        SELECT sub.*
        FROM (
            SELECT DISTINCT ON (os.folio_os)
                os.id,
                os.folio_os,
                os.id_lote,
                os.orden_en_lote,
                os.tipo_documento,
                os.modalidad,
                os.estado,
                COALESCE(os.estatus, os.estado) AS estatus,
                COALESCE(os.pendiente_firma, FALSE) AS pendiente_firma,
                COALESCE(os.es_entrenamiento, FALSE) AS es_entrenamiento,
                COALESCE(tc.nombre_completo, 'Sin asignar') AS tecnico,
                COALESCE(cl.razon_social, os.cliente, 'Sin cliente') AS cliente,
                COALESCE(NULLIF(TRIM(cs.nombre_sucursal), ''), NULLIF(TRIM(cs.direccion), ''), '') AS sucursal,
                COALESCE(NULLIF(TRIM(os.tipo_servicio), ''), NULLIF(TRIM(ts.nombre), ''), '') AS tipo_servicio,
                COALESCE(os.marca, '') AS marca,
                COALESCE(os.modelo, '') AS modelo,
                COALESCE(os.ns, '') AS serie,
                COALESCE(os.id_equipo, '') AS id_equipo,
                COALESCE(os.ubicacion, '') AS ubicacion,
                COALESCE(os.numero_cca, '') AS numero_cca,
                os.datos_tecnicos_json,
                os.fecha::text AS fecha,
                COALESCE(os.fecha_servicio, os.fecha::date)::text AS fecha_servicio,
                COALESCE(os.fecha_conclusion, os.firmado_at)::text AS fecha_conclusion,
                COALESCE(os.fecha_servicio_origen, 'AUTO') AS fecha_servicio_origen,
                COALESCE(os.fecha_servicio_ajustada_por, '') AS fecha_servicio_ajustada_por,
                os.fecha_servicio_ajustada_at::text AS fecha_servicio_ajustada_at,
                COALESCE(os.fecha_servicio_motivo_ajuste, '') AS fecha_servicio_motivo_ajuste,
                {creado_expr} AS creado_formato_at,
                os.firmado_at::text AS firmado_at,
                (COALESCE(os.has_pdf, FALSE) OR COALESCE(os.pdf_generado, FALSE)
                 OR os.pdf_b64 IS NOT NULL OR os.pdf_base64 IS NOT NULL
                 OR COALESCE(TRIM(os.pdf_path), '') <> '' OR COALESCE(TRIM(os.pdf_url), '') <> '') AS tiene_pdf,
                os.pdf_path,
                os.pdf_url,
                COALESCE(os.cca_revisado, FALSE) AS cca_revisado,
                os.cca_revisado_at::text AS cca_revisado_at,
                COALESCE(os.cca_revisado_por, '') AS cca_revisado_por,
                COALESCE(os.cca_revisado_nota, '') AS cca_revisado_nota
            FROM ordenes_servicio os
            LEFT JOIN (SELECT DISTINCT ON (id) id, razon_social FROM cat_clientes ORDER BY id) cl ON cl.id = os.id_cliente
            LEFT JOIN (SELECT DISTINCT ON (id) id, nombre_sucursal, direccion FROM cliente_sucursales ORDER BY id) cs ON cs.id = os.sucursal_id
            LEFT JOIN (SELECT DISTINCT ON (id) id, nombre_completo FROM cat_tecnicos ORDER BY id) tc ON tc.id = os.id_tecnico
            LEFT JOIN (SELECT DISTINCT ON (id) id, nombre FROM cat_tipo_servicio ORDER BY id) ts ON ts.id = os.id_tipo_servicio
            {where_sql}
            ORDER BY os.folio_os, os.id DESC
        ) sub
        ORDER BY sub.creado_formato_at DESC NULLS LAST, sub.id DESC
        """

    try:
        rows_raw = await db.fetch(_build_sql(True), *params)
    except Exception:
        rows_raw = await db.fetch(_build_sql(False), *params)

    rows = [dict(r) for r in (rows_raw or [])]
    return construir_dashboard_cca_payload(
        rows,
        tecnico=tecnico,
        servicio=servicio,
        estatus_os=estatus_os,
        estado_cca=estado_cca,
        q=q,
        es_entrenamiento=es_entrenamiento,
        page=page,
        limit=limit,
    )


@router.put(
    "/lote/revisar",
    summary="Confirmar o desmarcar revisión CCA de todas las órdenes de un lote en una sola transacción",
)
async def revisar_lote_dashboard_cca(
    body: RevisarCcaLoteBody,
    db=Depends(get_db),
    current_user: dict = Depends(require_dashboard_cca),
) -> dict[str, Any]:
    await _asegurar_schema_dashboard_cca(db)
    folios_clean = [str(f or "").strip().upper() for f in (body.folios or []) if str(f or "").strip()]
    if not folios_clean:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Debes indicar al menos un folio del lote.",
        )

    rows = await db.fetch(
        """
        SELECT DISTINCT ON (UPPER(TRIM(os.folio_os)))
               os.folio_os,
               COALESCE(NULLIF(TRIM(os.tipo_servicio), ''), NULLIF(TRIM(ts.nombre), ''), '') AS tipo_servicio,
               os.numero_cca,
               os.datos_tecnicos_json
        FROM ordenes_servicio os
        LEFT JOIN (SELECT DISTINCT ON (id) id, nombre FROM cat_tipo_servicio ORDER BY id) ts ON ts.id = os.id_tipo_servicio
        WHERE UPPER(TRIM(os.folio_os)) = ANY($1::text[])
        ORDER BY UPPER(TRIM(os.folio_os)), os.id DESC
        """,
        folios_clean,
    )
    cca_folios = [
        str(r["folio_os"]).strip()
        for r in (rows or [])
        if es_orden_cca(dict(r))
    ]
    if not cca_folios:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No se encontraron órdenes de calibración/CCA en los folios indicados.",
        )

    revisado = bool(body.revisado)
    now_mx = now_mexico_naive() if revisado else None
    por_nom = _nombre_revisor(current_user) if revisado else None
    nota_clean = str(body.nota).strip() if body.nota is not None else None
    cca_folios_upper = [f.upper() for f in cca_folios]

    async with db.transaction():
        if revisado:
            if nota_clean is not None:
                await db.execute(
                    """
                    UPDATE ordenes_servicio
                    SET cca_revisado = TRUE,
                        cca_revisado_at = $1,
                        cca_revisado_por = $2,
                        cca_revisado_nota = $3
                    WHERE UPPER(TRIM(folio_os)) = ANY($4::text[])
                    """,
                    now_mx,
                    por_nom,
                    nota_clean,
                    cca_folios_upper,
                )
            else:
                await db.execute(
                    """
                    UPDATE ordenes_servicio
                    SET cca_revisado = TRUE,
                        cca_revisado_at = $1,
                        cca_revisado_por = $2
                    WHERE UPPER(TRIM(folio_os)) = ANY($3::text[])
                    """,
                    now_mx,
                    por_nom,
                    cca_folios_upper,
                )
        else:
            if nota_clean is not None:
                await db.execute(
                    """
                    UPDATE ordenes_servicio
                    SET cca_revisado = FALSE,
                        cca_revisado_at = NULL,
                        cca_revisado_por = NULL,
                        cca_revisado_nota = $1
                    WHERE UPPER(TRIM(folio_os)) = ANY($2::text[])
                    """,
                    nota_clean,
                    cca_folios_upper,
                )
            else:
                await db.execute(
                    """
                    UPDATE ordenes_servicio
                    SET cca_revisado = FALSE,
                        cca_revisado_at = NULL,
                        cca_revisado_por = NULL
                    WHERE UPPER(TRIM(folio_os)) = ANY($1::text[])
                    """,
                    cca_folios_upper,
                )

    return {
        "ok": True,
        "revisado": revisado,
        "folios_actualizados": cca_folios,
        "total_actualizados": len(cca_folios),
        "cca_revisado_at": now_mx.strftime("%Y-%m-%d %H:%M") if now_mx else None,
        "cca_revisado_por": por_nom,
        "cca_revisado_nota": nota_clean,
    }


@router.put(
    "/{folio:path}/revisar",
    summary="Confirmar o desmarcar revisión CCA de una orden individual (NEVER-WIPE)",
)
async def revisar_folio_dashboard_cca(
    folio: str,
    body: RevisarCcaFolioBody,
    db=Depends(get_db),
    current_user: dict = Depends(require_dashboard_cca),
) -> dict[str, Any]:
    await _asegurar_schema_dashboard_cca(db)
    clean_folio = normalizar_folio_param(folio)
    if not clean_folio:
        raise HTTPException(status_code=400, detail="Folio requerido.")

    row = await db.fetchrow(
        """
        SELECT os.folio_os,
               COALESCE(NULLIF(TRIM(os.tipo_servicio), ''), NULLIF(TRIM(ts.nombre), ''), '') AS tipo_servicio,
               os.numero_cca,
               os.datos_tecnicos_json
        FROM ordenes_servicio os
        LEFT JOIN (SELECT DISTINCT ON (id) id, nombre FROM cat_tipo_servicio ORDER BY id) ts ON ts.id = os.id_tipo_servicio
        WHERE UPPER(TRIM(os.folio_os)) = UPPER(TRIM($1))
        ORDER BY os.id DESC LIMIT 1
        """,
        clean_folio,
    )
    if not row:
        raise HTTPException(status_code=404, detail=f"Orden '{clean_folio}' no encontrada.")
    actual_folio = str(row["folio_os"]).strip()
    revisado = bool(body.revisado)
    now_mx = now_mexico_naive() if revisado else None
    por_nom = _nombre_revisor(current_user) if revisado else None
    nota_clean = str(body.nota).strip() if body.nota is not None else None

    if revisado:
        if nota_clean is not None:
            upd = await db.fetchrow(
                """
                UPDATE ordenes_servicio
                SET cca_revisado = TRUE,
                    cca_revisado_at = $1,
                    cca_revisado_por = $2,
                    cca_revisado_nota = $3
                WHERE UPPER(TRIM(folio_os)) = UPPER(TRIM($4))
                RETURNING cca_revisado, cca_revisado_at::text AS cca_revisado_at,
                          cca_revisado_por, COALESCE(cca_revisado_nota, '') AS cca_revisado_nota
                """,
                now_mx,
                por_nom,
                nota_clean,
                actual_folio,
            )
        else:
            upd = await db.fetchrow(
                """
                UPDATE ordenes_servicio
                SET cca_revisado = TRUE,
                    cca_revisado_at = $1,
                    cca_revisado_por = $2
                WHERE UPPER(TRIM(folio_os)) = UPPER(TRIM($3))
                RETURNING cca_revisado, cca_revisado_at::text AS cca_revisado_at,
                          cca_revisado_por, COALESCE(cca_revisado_nota, '') AS cca_revisado_nota
                """,
                now_mx,
                por_nom,
                actual_folio,
            )
    else:
        if nota_clean is not None:
            upd = await db.fetchrow(
                """
                UPDATE ordenes_servicio
                SET cca_revisado = FALSE,
                    cca_revisado_at = NULL,
                    cca_revisado_por = NULL,
                    cca_revisado_nota = $1
                WHERE UPPER(TRIM(folio_os)) = UPPER(TRIM($2))
                RETURNING cca_revisado, cca_revisado_at::text AS cca_revisado_at,
                          cca_revisado_por, COALESCE(cca_revisado_nota, '') AS cca_revisado_nota
                """,
                nota_clean,
                actual_folio,
            )
        else:
            upd = await db.fetchrow(
                """
                UPDATE ordenes_servicio
                SET cca_revisado = FALSE,
                    cca_revisado_at = NULL,
                    cca_revisado_por = NULL
                WHERE UPPER(TRIM(folio_os)) = UPPER(TRIM($1))
                RETURNING cca_revisado, cca_revisado_at::text AS cca_revisado_at,
                          cca_revisado_por, COALESCE(cca_revisado_nota, '') AS cca_revisado_nota
                """,
                actual_folio,
            )

    ud = dict(upd) if upd else {}
    return {
        "ok": True,
        "folio": actual_folio,
        "cca_revisado": bool(ud.get("cca_revisado", revisado)),
        "cca_revisado_at": now_mx.strftime("%Y-%m-%d %H:%M") if now_mx else None,
        "cca_revisado_por": ud.get("cca_revisado_por") if revisado else None,
        "cca_revisado_nota": str(ud.get("cca_revisado_nota") or ""),
    }


@router.get(
    "/{folio:path}/pdf",
    summary="Obtener PDF oficial en solo lectura para revisión en Dashboard CCA",
)
async def descargar_pdf_dashboard_cca(
    folio: str,
    db=Depends(get_db),
    current_user: dict = Depends(require_dashboard_cca),
) -> Response:
    from pesa_api.routers.control_recepcion import _resolver_pdf_y_meta_folio, _safe_header_ascii

    folio_clean = normalizar_folio_param(folio)
    actual_folio, pdf_bytes, ord_meta, recep_meta = await _resolver_pdf_y_meta_folio(db, folio_clean)
    if actual_folio is None:
        raise HTTPException(status_code=404, detail=f"Orden '{folio}' no encontrada.")
    if not pdf_bytes:
        raise HTTPException(status_code=404, detail=f"PDF de '{actual_folio}' aún no disponible.")

    es_lote_flag = bool(str((ord_meta or {}).get("id_lote") or "").strip())
    suggested_name = construir_nombre_archivo_pdf(ord_meta or {"folio_os": actual_folio}, recep_meta or {}, es_lote=es_lote_flag)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": construir_content_disposition(suggested_name),
            "X-Suggested-Filename": _safe_header_ascii(suggested_name),
            "Cache-Control": "no-store",
        },
    )
