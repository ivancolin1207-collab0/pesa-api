"""
pesa_api/routers/dashboard_vendedores_router.py — Endpoints internos de Dashboard Vendedores.

Autorización estricta:
  - Consulta y Excel: `ADMIN`, `RECEPCION`, `LOGISTICA` o usuarios vinculados
    a alguno de los 4 vendedores solicitantes (`César Colín`, `Iván Colín`,
    `Jessica Colín`, `Dulce Arias`). HTTP 403 para técnicos operativos ajenos.
  - Reasignación (`PUT /reasignar`): exclusivo `ADMIN` (HTTP 403 otros roles).
  - Read-only sobre firmas, PDFs y mediciones (`NEVER-WIPE`).
"""
from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel

from pesa_api.core.database import get_db
from pesa_api.core.security import es_admin, get_current_user, require_dashboard_vendedores

_SERVICIOS_DIR = str(Path(__file__).resolve().parents[2] / "servicios_pesa")
if _SERVICIOS_DIR not in sys.path:
    sys.path.insert(0, _SERVICIOS_DIR)

from services.control_recepcion_service import (  # noqa: E402
    DDL_CONTROL_RECEPCION_PG,
    _norm_txt,
    normalizar_criterio_fecha,
    normalizar_factura_estatus,
    now_mexico_naive,
)
from services.dashboard_vendedores_service import (  # noqa: E402
    DDL_VENDEDORES_PG,
    VENDEDORES_NOMBRES,
    _rango_fechas_filtro,
    construir_dashboard_vendedores_payload,
    generar_excel_dashboard_vendedores,
    normalizar_vendedor_solicitante,
)
from services.file_naming import construir_content_disposition, construir_nombre_archivo_pdf  # noqa: E402
from services.folio_2027_service import normalizar_folio_param  # noqa: E402

logger = logging.getLogger("pesa_api.dashboard_vendedores")
router = APIRouter()

_SCHEMA_VENDEDORES_READY = False


async def _asegurar_schema_vendedores(db) -> None:
    global _SCHEMA_VENDEDORES_READY
    if _SCHEMA_VENDEDORES_READY:
        return
    try:
        for ddl in DDL_VENDEDORES_PG:
            try:
                await db.execute(ddl)
            except Exception as exc_ddl:
                logger.debug("[DashboardVendedores DDL] Omitido: %s", exc_ddl)
        _SCHEMA_VENDEDORES_READY = True
    except Exception as exc:
        logger.debug("[DashboardVendedores DDL] Error general: %s", exc)


class ReasignarVendedorBody(BaseModel):
    folios: list[str]
    vendedor_solicitante: str


class ActualizarFacturaVendedoresBody(BaseModel):
    folios: list[str] = []
    factura: Optional[str] = None
    grupo_key: Optional[str] = None


async def _consultar_payload_vendedores(
    db,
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
) -> dict[str, Any]:
    await _asegurar_schema_vendedores(db)
    desde_dt, hasta_dt = _rango_fechas_filtro(periodo, desde=desde, hasta=hasta)
    crit = normalizar_criterio_fecha(campo_fecha)

    where_parts = [
        "(os.estado IS NULL OR UPPER(TRIM(os.estado)) NOT IN ('ELIMINADO', 'ELIMINADA'))",
        "(os.estatus IS NULL OR UPPER(TRIM(os.estatus)) NOT IN ('ELIMINADO', 'ELIMINADA'))",
    ]
    if es_entrenamiento:
        where_parts.append(
            "(COALESCE(os.es_entrenamiento, FALSE) = TRUE OR LEFT(UPPER(TRIM(COALESCE(os.folio_os, ''))), 4) = 'ENT-')"
        )
    else:
        where_parts.append(
            "(COALESCE(os.es_entrenamiento, FALSE) = FALSE AND LEFT(UPPER(TRIM(COALESCE(os.folio_os, ''))), 4) <> 'ENT-')"
        )

    params: list[Any] = []
    idx_p = 1
    if desde_dt is not None and hasta_dt is not None:
        p1, p2 = f"${idx_p}", f"${idx_p + 1}"
        idx_p += 2
        params.extend([desde_dt, hasta_dt])
        if crit == "servicio":
            where_parts.append(
                f"(COALESCE(os.fecha_servicio, os.fecha::date) >= {p1} AND COALESCE(os.fecha_servicio, os.fecha::date) <= {p2})"
            )
        elif crit == "firmado":
            where_parts.append(
                f"(COALESCE(os.fecha_conclusion, os.firmado_at) IS NOT NULL AND COALESCE(os.fecha_conclusion, os.firmado_at)::date >= {p1} AND COALESCE(os.fecha_conclusion, os.firmado_at)::date <= {p2})"
            )
        else:
            where_parts.append(
                f"((os.creado_formato_at IS NOT NULL AND os.creado_formato_at::date >= {p1} AND os.creado_formato_at::date <= {p2}) "
                f"OR (os.creado_formato_at IS NULL AND os.fecha::date >= {p1} AND os.fecha::date <= {p2}))"
            )
    elif desde_dt is not None:
        p1 = f"${idx_p}"
        idx_p += 1
        params.append(desde_dt)
        if crit == "servicio":
            where_parts.append(f"(COALESCE(os.fecha_servicio, os.fecha::date) >= {p1})")
        elif crit == "firmado":
            where_parts.append(f"(COALESCE(os.fecha_conclusion, os.firmado_at) IS NOT NULL AND COALESCE(os.fecha_conclusion, os.firmado_at)::date >= {p1})")
        else:
            where_parts.append(
                f"((os.creado_formato_at IS NOT NULL AND os.creado_formato_at::date >= {p1}) "
                f"OR (os.creado_formato_at IS NULL AND os.fecha::date >= {p1}))"
            )
    elif hasta_dt is not None:
        p1 = f"${idx_p}"
        idx_p += 1
        params.append(hasta_dt)
        if crit == "servicio":
            where_parts.append(f"(COALESCE(os.fecha_servicio, os.fecha::date) <= {p1})")
        elif crit == "firmado":
            where_parts.append(f"(COALESCE(os.fecha_conclusion, os.firmado_at) IS NOT NULL AND COALESCE(os.fecha_conclusion, os.firmado_at)::date <= {p1})")
        else:
            where_parts.append(
                f"((os.creado_formato_at IS NOT NULL AND os.creado_formato_at::date <= {p1}) "
                f"OR (os.creado_formato_at IS NULL AND os.fecha::date <= {p1}))"
            )

    where_sql = "WHERE " + " AND ".join(where_parts)
    sql = f"""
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
                COALESCE(NULLIF(TRIM(os.vendedor_solicitante), ''), 'Iván Colín') AS vendedor_solicitante,
                COALESCE(tc.nombre_completo, 'Sin asignar') AS tecnico,
                COALESCE(cl.razon_social, os.cliente, 'Sin cliente') AS cliente,
                COALESCE(NULLIF(TRIM(cs.nombre_sucursal), ''), NULLIF(TRIM(cs.direccion), ''), '') AS sucursal,
                COALESCE(NULLIF(TRIM(os.tipo_servicio), ''), NULLIF(TRIM(ts.nombre), ''), '') AS tipo_servicio,
                COALESCE(os.marca, '') AS marca,
                COALESCE(os.modelo, '') AS modelo,
                COALESCE(os.ns, '') AS serie,
                COALESCE(os.id_equipo, '') AS id_equipo,
                COALESCE(os.numero_cca, '') AS numero_cca,
                os.datos_tecnicos_json,
                os.fecha::text AS fecha,
                COALESCE(os.fecha_servicio, os.fecha::date)::text AS fecha_servicio,
                COALESCE(os.fecha_conclusion, os.firmado_at)::text AS fecha_conclusion,
                COALESCE(os.fecha_servicio_origen, 'AUTO') AS fecha_servicio_origen,
                COALESCE(os.fecha_servicio_ajustada_por, '') AS fecha_servicio_ajustada_por,
                os.fecha_servicio_ajustada_at::text AS fecha_servicio_ajustada_at,
                COALESCE(os.fecha_servicio_motivo_ajuste, '') AS fecha_servicio_motivo_ajuste,
                COALESCE(os.creado_formato_at, os.created_at, os.fecha::timestamp)::text AS creado_formato_at,
                os.firmado_at::text AS firmado_at,
                COALESCE(os.pdf_descargado, FALSE) AS pdf_descargado,
                (COALESCE(os.has_pdf, FALSE) OR COALESCE(os.pdf_generado, FALSE)
                 OR os.pdf_b64 IS NOT NULL OR os.pdf_base64 IS NOT NULL
                 OR COALESCE(TRIM(os.pdf_path), '') <> '' OR COALESCE(TRIM(os.pdf_url), '') <> '') AS tiene_pdf,
                os.pdf_path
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
    rows = await db.fetch(sql, *params)

    recep_rows: list[Any] = []
    desc_rows: list[Any] = []
    ent_total = 0
    try:
        recep_rows = await db.fetch("SELECT grupo_key, factura_estatus FROM control_recepcion")
    except Exception:
        recep_rows = []
    try:
        desc_rows = await db.fetch("SELECT DISTINCT folio, grupo_key FROM recepcion_descargas")
    except Exception:
        desc_rows = []
    try:
        erow = await db.fetchrow(
            "SELECT COUNT(DISTINCT UPPER(TRIM(folio_os))) AS c FROM ordenes_servicio "
            "WHERE (COALESCE(es_entrenamiento, FALSE) = TRUE OR LEFT(UPPER(TRIM(COALESCE(folio_os, ''))), 4) = 'ENT-') "
            "AND (estado IS NULL OR UPPER(TRIM(estado)) NOT IN ('ELIMINADO', 'ELIMINADA'))"
        )
        ent_total = int((erow or {}).get("c") or 0)
    except Exception:
        ent_total = 0

    return construir_dashboard_vendedores_payload(
        [dict(r) for r in (rows or [])],
        recepcion_rows=[dict(r) for r in (recep_rows or [])],
        descargas_rows=[dict(r) for r in (desc_rows or [])],
        vendedor=vendedor,
        cliente=cliente,
        planta=planta,
        tipo_documento=tipo_documento,
        servicio=servicio,
        tecnico=tecnico,
        estatus=estatus,
        facturacion=facturacion,
        q=q,
        es_entrenamiento=es_entrenamiento,
        total_entrenamiento_override=ent_total,
    )


@router.get(
    "",
    summary="Tablero Dashboard Vendedores con comparativo de 4 vendedores y filtros en cascada",
)
async def get_dashboard_vendedores(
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
    db=Depends(get_db),
    current_user: dict = Depends(require_dashboard_vendedores),
) -> dict[str, Any]:
    return await _consultar_payload_vendedores(
        db,
        vendedor=vendedor,
        periodo=periodo,
        desde=desde,
        hasta=hasta,
        campo_fecha=campo_fecha,
        cliente=cliente,
        planta=planta,
        tipo_documento=tipo_documento,
        servicio=servicio,
        tecnico=tecnico,
        estatus=estatus,
        facturacion=facturacion,
        es_entrenamiento=es_entrenamiento,
        q=q,
    )


@router.put(
    "/reasignar",
    summary="Reasignar vendedor solicitante de una orden o lote completo (Exclusivo ADMIN · NEVER-WIPE)",
)
async def reasignar_vendedor_ordenes(
    body: ReasignarVendedorBody,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
) -> dict[str, Any]:
    if not es_admin(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Solo el Administrador puede reasignar el vendedor solicitante.",
        )

    await _asegurar_schema_vendedores(db)
    folios_clean = [str(f or "").strip().upper() for f in (body.folios or []) if str(f or "").strip()]
    if not folios_clean:
        raise HTTPException(status_code=400, detail="Debes indicar al menos un folio.")

    vend_norm = normalizar_vendedor_solicitante(body.vendedor_solicitante, default=None)
    if not vend_norm:
        raise HTTPException(status_code=422, detail="Vendedor solicitante inválido.")

    # Verificar contra catálogo activo (o lista oficial)
    valid_names = set(VENDEDORES_NOMBRES)
    try:
        vrows = await db.fetch(
            "SELECT nombre FROM vendedores_solicitantes WHERE COALESCE(activo, TRUE) = TRUE"
        )
        valid_names |= {str(r["nombre"]).strip() for r in (vrows or []) if r and r.get("nombre")}
    except Exception:
        pass
    if vend_norm not in valid_names:
        raise HTTPException(status_code=422, detail=f"Vendedor '{vend_norm}' no reconocido en catálogo.")

    async with db.transaction():
        upd_rows = await db.fetch(
            """
            UPDATE ordenes_servicio
            SET vendedor_solicitante = $1
            WHERE UPPER(TRIM(folio_os)) = ANY($2::text[])
            RETURNING folio_os
            """,
            vend_norm,
            folios_clean,
        )
    actualizados = [str(r["folio_os"]).strip() for r in (upd_rows or []) if r and r.get("folio_os")]
    if not actualizados:
        raise HTTPException(status_code=404, detail="No se encontraron órdenes coincidentes para reasignar.")

    return {
        "ok": True,
        "vendedor_solicitante": vend_norm,
        "folios_actualizados": actualizados,
        "total_actualizados": len(actualizados),
    }


@router.put(
    "/factura",
    summary="Asignar o editar factura desde Dashboard Vendedores sincronizada con Control de Recepción (Exclusivo ADMIN · NEVER-WIPE)",
)
async def actualizar_factura_vendedores(
    body: ActualizarFacturaVendedoresBody,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
) -> dict[str, Any]:
    if not es_admin(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Solo el Administrador puede capturar o editar facturas desde Dashboard Vendedores.",
        )

    raw_folios = [str(f or "").strip() for f in (body.folios or []) if str(f or "").strip()]
    gkey_in = str(body.grupo_key or "").strip()
    if not raw_folios and not gkey_in:
        raise HTTPException(status_code=400, detail="Debes indicar al menos un folio o grupo_key.")

    await _asegurar_schema_vendedores(db)
    try:
        await db.execute(DDL_CONTROL_RECEPCION_PG)
    except Exception:
        pass

    factura_norm = normalizar_factura_estatus(body.factura)
    facturada = factura_norm.upper() not in ("PENDIENTE", "N/A")
    actor = str(
        current_user.get("nombre_completo")
        or current_user.get("nombre")
        or current_user.get("username")
        or "Administrador"
    ).strip() or "Administrador"
    now_mx = now_mexico_naive()

    target_keys: list[str] = []
    if gkey_in:
        target_keys.append(gkey_in)

    folios_upper = [f.upper() for f in raw_folios]
    if folios_upper:
        try:
            ord_rows = await db.fetch(
                """
                SELECT folio_os, id_lote
                FROM ordenes_servicio
                WHERE UPPER(TRIM(folio_os)) = ANY($1::text[])
                """,
                folios_upper,
            )
            for rr in (ord_rows or []):
                f_os = str(rr.get("folio_os") or "").strip()
                lid = str(rr.get("id_lote") or "").strip()
                if lid.lower() in ("none", "null", "0"):
                    lid = ""
                gk = lid or f_os
                if gk and gk not in target_keys:
                    target_keys.append(gk)
        except Exception as exc_q:
            logger.debug("[FACTURA VENDEDORES] Lookup ordenes omitido: %s", exc_q)

    if not target_keys:
        for f in raw_folios:
            if f and f not in target_keys:
                target_keys.append(f)

    async with db.transaction():
        for gk in target_keys:
            await db.execute(
                """
                INSERT INTO control_recepcion (
                    grupo_key, factura_estatus, updated_at, updated_by
                ) VALUES ($1, $2, $3, $4)
                ON CONFLICT (grupo_key) DO UPDATE SET
                    factura_estatus = EXCLUDED.factura_estatus,
                    updated_at      = EXCLUDED.updated_at,
                    updated_by      = EXCLUDED.updated_by
                """,
                gk,
                factura_norm,
                now_mx,
                actor,
            )

    return {
        "ok": True,
        "grupo_keys": target_keys,
        "grupo_key": target_keys[0] if target_keys else "",
        "folios": raw_folios,
        "factura": "Pendiente" if factura_norm.upper() == "PENDIENTE" else factura_norm,
        "factura_estatus": factura_norm,
        "facturada": facturada,
        "updated_at": now_mx.isoformat(timespec="seconds"),
        "updated_by": actor,
    }


@router.get(
    "/export/excel",
    summary="Exportar Excel corporativo (.xlsx) de Dashboard Vendedores",
)
async def exportar_excel_dashboard_vendedores(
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
    db=Depends(get_db),
    current_user: dict = Depends(require_dashboard_vendedores),
) -> Response:
    payload = await _consultar_payload_vendedores(
        db,
        vendedor=vendedor,
        periodo=periodo,
        desde=desde,
        hasta=hasta,
        campo_fecha=campo_fecha,
        cliente=cliente,
        planta=planta,
        tipo_documento=tipo_documento,
        servicio=servicio,
        tecnico=tecnico,
        estatus=estatus,
        facturacion=facturacion,
        es_entrenamiento=es_entrenamiento,
        q=q,
    )
    xlsx_bytes = generar_excel_dashboard_vendedores(payload)
    ts_lbl = now_mexico_naive().strftime("%Y%m%d_%H%M")
    vend_slug = (vendedor or "Todos").strip().replace(" ", "_")
    fname = f"Dashboard_Vendedores_{vend_slug}_{ts_lbl}.xlsx"
    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": construir_content_disposition(fname),
            "Cache-Control": "no-store",
        },
    )


@router.get(
    "/{folio:path}/pdf",
    summary="Descargar PDF oficial en solo lectura desde Dashboard Vendedores",
)
async def descargar_pdf_dashboard_vendedores(
    folio: str,
    db=Depends(get_db),
    current_user: dict = Depends(require_dashboard_vendedores),
) -> Response:
    from pesa_api.routers.control_recepcion import _resolver_pdf_y_meta_folio, _safe_header_ascii

    folio_clean = normalizar_folio_param(folio)
    actual_folio, pdf_bytes, ord_meta, recep_meta = await _resolver_pdf_y_meta_folio(db, folio_clean)
    if actual_folio is None:
        raise HTTPException(status_code=404, detail=f"Orden '{folio}' no encontrada.")
    if not pdf_bytes:
        raise HTTPException(status_code=404, detail=f"PDF de '{actual_folio}' aún no disponible.")

    es_lote_flag = bool(str((ord_meta or {}).get("id_lote") or "").strip())
    suggested_name = construir_nombre_archivo_pdf(
        ord_meta or {"folio_os": actual_folio},
        recep_meta or {},
        es_lote=es_lote_flag,
    )
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": construir_content_disposition(suggested_name),
            "X-Suggested-Filename": _safe_header_ascii(suggested_name),
            "Cache-Control": "no-store",
        },
    )
