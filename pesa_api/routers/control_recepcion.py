"""
pesa_api/routers/control_recepcion.py — Endpoints ligeros del módulo Control de Recepción (v4.1.0).

Autorización estricta:
  - ÚNICAMENTE `ADMIN` y `RECEPCION` (HTTP 403 Forbidden para técnicos y otros roles).
  - Consultas ligeras sin blobs `pdf_base64` ni `pdf_b64` ni firmas, comprimidas con GZip.
"""
from __future__ import annotations

import asyncio
import base64
import io
import logging
import math
import os
import sys
import unicodedata
import uuid
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel

from pesa_api.core.database import get_db
from pesa_api.core.security import (
    get_current_user,
    puede_descargar_recepcion,
    puede_ver_control_recepcion,
    require_control_recepcion,
    require_descarga_recepcion,
)

# Asegurar importación headless del motor compartido en ./servicios_pesa/services
_SERVICIOS_DIR = str(Path(__file__).resolve().parents[2] / "servicios_pesa")
if _SERVICIOS_DIR not in sys.path:
    sys.path.insert(0, _SERVICIOS_DIR)

from services.control_recepcion_service import (  # noqa: E402
    DDL_CONTROL_RECEPCION_IDX_PG,
    DDL_CONTROL_RECEPCION_PG,
    DDL_FECHAS_TRAZABILIDAD_PG,
    DDL_RECEPCION_DESCARGAS_IDX_FOLIO_PG,
    DDL_RECEPCION_DESCARGAS_IDX_GRUPO_PG,
    DDL_RECEPCION_DESCARGAS_MIGRATE_PG,
    DDL_RECEPCION_DESCARGAS_PG,
    SQL_BACKFILL_CREADO_FALLBACK_PG,
    SQL_BACKFILL_CREADO_PG,
    SQL_BACKFILL_FECHA_CONCLUSION_PG,
    SQL_BACKFILL_FECHA_SERVICIO_FALLBACK_PG,
    SQL_BACKFILL_FECHA_SERVICIO_PG,
    SQL_BACKFILL_FIRMADO_PG,
    SQL_BACKFILL_RECEPCION_DESCARGAS_PG,
    SQL_BACKFILL_RECEPCION_DESCARGAS_REST_PG,
    agrupar_ordenes_control_recepcion,
    agrupar_y_filtrar_historial_descargas,
    calcular_kpis_control_recepcion,
    construir_busqueda_facturas,
    exportar_buscador_facturas_xlsx_bytes,
    exportar_control_recepcion_xlsx_bytes,
    filtrar_filas_control_recepcion,
    formatear_tipo_servicio_recepcion,
    normalizar_criterio_fecha,
    normalizar_factura_estatus,
    now_mexico_naive,
)
from services.file_naming import (  # noqa: E402
    construir_content_disposition,
    construir_nombre_archivo_lote_zip,
    construir_nombre_archivo_pdf,
    desambiguar_nombre_en_zip,
    extraer_cca_anotado,
    extraer_id_instrumento,
)
from services.folio_2027_service import normalizar_folio_param, sanitizar_folio_archivo  # noqa: E402

from pesa_api.core.data_safety import (
    clean_non_empty_b64,
    es_estado_cerrado_o_firmado,
    recuperar_respaldo_desde_boveda,
    regenerar_pdf_en_memoria_solo_lectura,
    resolver_pdf_os_digital_vigente,
)

logger = logging.getLogger("pesa_api.control_recepcion")
router = APIRouter()


def _safe_header_ascii(val: Any) -> str:
    """Normaliza encabezados HTTP a ASCII seguro evitando UnicodeDecodeError en clientes UTF-8."""
    txt = str(val or "").strip()
    return unicodedata.normalize("NFKD", txt).encode("ascii", "ignore").decode("ascii")


class ControlRecepcionPatchBody(BaseModel):
    factura_estatus: Optional[str] = None
    certificado_bs: Optional[str] = None
    confirmacion_os: Optional[bool] = None
    check_escaneada_manual: Optional[bool] = None
    notas_recepcion: Optional[str] = None


class DescargarLoteZipBody(BaseModel):
    folios: list[str]
    grupo_key: Optional[str] = None
    empresa: Optional[str] = None


class RegistrarExportExcelBody(BaseModel):
    nombre_archivo: Optional[str] = None
    folios_resumen: Optional[str] = None
    cantidad_archivos: int = 1
    empresa: Optional[str] = "Control de Recepción"
    servicio: Optional[str] = "Exportación Excel (.xlsx)"


class RegistrarDescargaExternaBody(BaseModel):
    folios: list[str]
    tipo_descarga: str = "PDF"
    grupo_key: Optional[str] = None
    nombre_archivo: Optional[str] = None
    empresa: Optional[str] = None
    servicio: Optional[str] = None


_FECHAS_BACKFILL_EJECUTADO = False


async def _asegurar_tabla_control_recepcion(db) -> None:
    global _FECHAS_BACKFILL_EJECUTADO
    try:
        await db.execute("ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS es_entrenamiento BOOLEAN DEFAULT FALSE")
        await db.execute("ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS motivo_no_utilizada TEXT")
        await db.execute("ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS motivo_no_utilizada_por TEXT")
        await db.execute("ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS motivo_no_utilizada_fecha TIMESTAMP")
        await db.execute("ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS aviso_no_utilizada_enviado BOOLEAN DEFAULT FALSE")
        await db.execute("CREATE INDEX IF NOT EXISTS idx_ordenes_entrenamiento ON ordenes_servicio(es_entrenamiento, fecha DESC)")
        await db.execute(DDL_CONTROL_RECEPCION_PG)
        await db.execute(DDL_CONTROL_RECEPCION_IDX_PG)
        await db.execute(DDL_RECEPCION_DESCARGAS_PG)
        await db.execute(DDL_RECEPCION_DESCARGAS_IDX_FOLIO_PG)
        await db.execute(DDL_RECEPCION_DESCARGAS_IDX_GRUPO_PG)
        for ddl_m in DDL_RECEPCION_DESCARGAS_MIGRATE_PG:
            await db.execute(ddl_m)
        for ddl_f in DDL_FECHAS_TRAZABILIDAD_PG:
            await db.execute(ddl_f)
        if not _FECHAS_BACKFILL_EJECUTADO:
            _FECHAS_BACKFILL_EJECUTADO = True
            try:
                await db.execute(SQL_BACKFILL_CREADO_PG)
            except Exception:
                await db.execute(SQL_BACKFILL_CREADO_FALLBACK_PG)
            try:
                await db.execute(SQL_BACKFILL_FIRMADO_PG)
            except Exception as exc_bf:
                logger.debug("Backfill firmado_at omitido: %s", exc_bf)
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
            try:
                await db.execute(SQL_BACKFILL_RECEPCION_DESCARGAS_PG)
                await db.execute(SQL_BACKFILL_RECEPCION_DESCARGAS_REST_PG)
            except Exception as exc_bd:
                logger.debug("Backfill recepcion_descargas omitido: %s", exc_bd)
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
    criterio_fecha: str = "creacion",
) -> dict[str, Any]:
    if not puede_ver_control_recepcion(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Acceso denegado: Control de Recepción es exclusivo para Administrador y Recepción.",
        )

    crit = normalizar_criterio_fecha(criterio_fecha)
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
    if crit == "servicio":
        if desde_dt is not None:
            where_parts.append(f"(COALESCE(os.fecha_servicio, os.fecha::date) >= ${idx})")
            params.append(desde_dt)
            idx += 1
        if hasta_dt is not None:
            where_parts.append(f"(COALESCE(os.fecha_servicio, os.fecha::date) <= ${idx})")
            params.append(hasta_dt)
            idx += 1
    elif crit == "firmado":
        if desde_dt is not None and hasta_dt is not None:
            where_parts.append(
                f"(COALESCE(os.fecha_conclusion, os.firmado_at) IS NULL OR (COALESCE(os.fecha_conclusion, os.firmado_at)::date >= ${idx} AND COALESCE(os.fecha_conclusion, os.firmado_at)::date <= ${idx + 1}))"
            )
            params.extend([desde_dt, hasta_dt])
            idx += 2
        elif desde_dt is not None:
            where_parts.append(f"(COALESCE(os.fecha_conclusion, os.firmado_at) IS NULL OR COALESCE(os.fecha_conclusion, os.firmado_at)::date >= ${idx})")
            params.append(desde_dt)
            idx += 1
        elif hasta_dt is not None:
            where_parts.append(f"(COALESCE(os.fecha_conclusion, os.firmado_at) IS NULL OR COALESCE(os.fecha_conclusion, os.firmado_at)::date <= ${idx})")
            params.append(hasta_dt)
            idx += 1
    else:
        if desde_dt is not None:
            where_parts.append(
                f"((os.creado_formato_at IS NOT NULL AND os.creado_formato_at::date >= ${idx}) "
                f"OR (os.creado_formato_at IS NULL AND os.fecha::date >= ${idx}))"
            )
            params.append(desde_dt)
            idx += 1
        if hasta_dt is not None:
            where_parts.append(
                f"((os.creado_formato_at IS NOT NULL AND os.creado_formato_at::date <= ${idx}) "
                f"OR (os.creado_formato_at IS NULL AND os.fecha::date <= ${idx}))"
            )
            params.append(hasta_dt)
            idx += 1
    where_sql = "WHERE " + " AND ".join(where_parts)
    params.append(max(1, min(int(limit), 3000)))

    def _build_main_sql(include_created_at: bool = True) -> str:
        creado_expr = (
            "COALESCE(os.creado_formato_at, os.created_at, os.fecha::timestamp)::text"
            if include_created_at
            else "COALESCE(os.creado_formato_at, os.fecha::timestamp)::text"
        )
        return f"""
        SELECT sub.id,
               sub.folio_os,
               sub.fecha,
               sub.fecha_servicio,
               sub.fecha_conclusion,
               sub.fecha_servicio_origen,
               sub.fecha_servicio_ajustada_por,
               sub.fecha_servicio_ajustada_at,
               sub.fecha_servicio_motivo_ajuste,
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
                os.fecha AS _fecha_sort,
                os.fecha::text AS fecha,
                COALESCE(os.fecha_servicio, os.fecha::date)::text AS fecha_servicio,
                COALESCE(os.fecha_conclusion, os.firmado_at)::text AS fecha_conclusion,
                COALESCE(os.fecha_servicio_origen, 'AUTO') AS fecha_servicio_origen,
                COALESCE(os.fecha_servicio_ajustada_por, '') AS fecha_servicio_ajustada_por,
                os.fecha_servicio_ajustada_at::text AS fecha_servicio_ajustada_at,
                COALESCE(os.fecha_servicio_motivo_ajuste, '') AS fecha_servicio_motivo_ajuste,
                {creado_expr} AS creado_formato_at,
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
                COALESCE(
                    cl.razon_social,
                    CASE WHEN (os.folio_os ILIKE 'OSOCC-%' OR os.folio_os ILIKE 'OSOI-%' OR os.folio_os ILIKE 'OSOCS-%')
                         THEN COALESCE(os.ubicacion, 'Stock / Taller Básculas PESA')
                         ELSE 'Sin cliente' END
                ) AS empresa,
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
            {where_sql}
            ORDER BY os.folio_os, os.id DESC
        ) sub
        ORDER BY sub._fecha_sort DESC NULLS LAST, sub.id DESC
        LIMIT ${idx}
        """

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

    descargas_by_folio: dict[str, dict[str, Any]] = {}
    descargas_by_grupo: dict[str, dict[str, Any]] = {}
    try:
        df_raw = await db.fetch(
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
        for r in df_raw or []:
            rd = dict(r)
            if "k" not in rd:
                continue
            descargas_by_folio[str(rd["k"])] = {
                "ultimo_descargado_at": rd.get("ultimo_descargado_at"),
                "ultimo_descargado_por": rd.get("ultimo_descargado_por") or "",
                "total_descargas": int(rd.get("total_descargas") or 0),
            }
        dg_raw = await db.fetch(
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
        for r in dg_raw or []:
            rd = dict(r)
            if "k" not in rd:
                continue
            descargas_by_grupo[str(rd["k"])] = {
                "ultimo_descargado_at": rd.get("ultimo_descargado_at"),
                "ultimo_descargado_por": rd.get("ultimo_descargado_por") or "",
                "total_descargas": int(rd.get("total_descargas") or 0),
            }
    except Exception as exc_d:
        logger.debug("Consulta recepcion_descargas omitida: %s", exc_d)

    try:
        rows_raw = await db.fetch(_build_main_sql(True), *params)
    except Exception:
        rows_raw = await db.fetch(_build_main_sql(False), *params)
    ordenes_rows = [dict(r) for r in rows_raw]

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

    gkey = normalizar_folio_param(grupo_key)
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


def _imagen_a_pdf_bytes(img_bytes: bytes) -> Optional[bytes]:
    """Convierte imagen JPEG/PNG a una página PDF en memoria cuando el escaneo adjunto no es PDF."""
    try:
        from PIL import Image
        with Image.open(io.BytesIO(img_bytes)) as im:
            rgb = im.convert("RGB")
            buf = io.BytesIO()
            rgb.save(buf, format="PDF")
            return buf.getvalue()
    except Exception:
        return None


async def _resolver_pdf_y_meta_folio(
    db,
    folio: str,
    grupo_key: Optional[str] = None,
) -> tuple[Optional[str], Optional[bytes], dict[str, Any], dict[str, Any]]:
    """Resuelve PDF bytes y metadatos reales de la orden + Control de Recepción para nombrado."""
    clean_folio = str(folio or "").strip()
    if not clean_folio:
        return None, None, {}, {}
    row = await db.fetchrow(
        """
        SELECT id, folio_os, estado, estatus, modalidad, pdf_b64, pdf_base64, pdf_path, pdf_url,
               id_lote, id_cliente, id_tipo_servicio, ubicacion,
               id_equipo, modelo, tipo_servicio, tipo_documento, observaciones,
               numero_cca, datos_tecnicos_json
        FROM ordenes_servicio
        WHERE UPPER(TRIM(folio_os)) = UPPER(TRIM($1)) OR id::text = $1
        ORDER BY id DESC LIMIT 1
        """,
        clean_folio,
    )
    if row is None:
        return None, None, {}, {}
    r = dict(row)
    actual_folio = str(r.get("folio_os") or clean_folio).strip()
    est_up = f"{r.get('estado') or ''} {r.get('estatus') or ''}".upper()
    if "CANCEL" in est_up or "NO_UTILIZADA" in est_up or "ELIMINAD" in est_up:
        return actual_folio, None, r, {}

    # Enriquecer empresa / tipo_servicio desde catálogos si no vienen ya en el row
    if not str(r.get("empresa") or "").strip():
        emp_val = ""
        if r.get("id_cliente"):
            try:
                cr = await db.fetchrow("SELECT razon_social FROM cat_clientes WHERE id = $1", r["id_cliente"])
                if cr:
                    emp_val = str(dict(cr).get("razon_social") or "").strip()
            except Exception:
                pass
        if not emp_val and actual_folio.upper().startswith(("OSOCC-", "OSOI-", "OSOCS-")):
            emp_val = str(r.get("ubicacion") or "Stock / Taller Básculas PESA").strip()
        r["empresa"] = emp_val or str(r.get("cliente") or "").strip()

    if r.get("id_tipo_servicio") and not str(r.get("tipo_servicio") or "").strip():
        try:
            tr = await db.fetchrow("SELECT nombre FROM cat_tipo_servicio WHERE id = $1", r["id_tipo_servicio"])
            if tr:
                r["tipo_servicio"] = str(dict(tr).get("nombre") or "").strip()
        except Exception:
            pass
    elif r.get("id_tipo_servicio"):
        try:
            tr = await db.fetchrow("SELECT nombre FROM cat_tipo_servicio WHERE id = $1", r["id_tipo_servicio"])
            if tr and dict(tr).get("nombre"):
                r["tipo_servicio"] = str(dict(tr)["nombre"]).strip()
        except Exception:
            pass
    r["tipo_servicio"] = formatear_tipo_servicio_recepcion(r.get("tipo_servicio"), actual_folio)

    recep_meta: dict[str, Any] = {}
    cand_keys = [k for k in (str(grupo_key or "").strip(), str(r.get("id_lote") or "").strip(), actual_folio) if k]
    if cand_keys:
        try:
            cr_rec = await db.fetchrow(
                """
                SELECT certificado_bs, factura_estatus
                FROM control_recepcion
                WHERE grupo_key = ANY($1::text[])
                ORDER BY updated_at DESC NULLS LAST LIMIT 1
                """,
                cand_keys,
            )
            if cr_rec:
                recep_meta = dict(cr_rec)
        except Exception:
            pass

    pdf_bytes: Optional[bytes] = None
    desde_adjunto = False
    for b64_key in ("pdf_b64", "pdf_base64"):
        raw_b64 = r.get(b64_key)
        if raw_b64:
            try:
                decoded = base64.b64decode(str(raw_b64).strip())
                if decoded:
                    pdf_bytes = decoded
                    break
            except Exception:
                pass

    upload_dir = Path(os.environ.get("UPLOAD_DIR", "uploads"))
    if pdf_bytes is None:
        cands: list[Path] = []
        if r.get("pdf_path"):
            cands.append(Path(str(r["pdf_path"])))
        pdf_url = str(r.get("pdf_url") or "").strip()
        if pdf_url.startswith("/uploads/"):
            cands.append(upload_dir / Path(pdf_url).name)
        folio_fs = sanitizar_folio_archivo(actual_folio)
        if folio_fs:
            cands.append(upload_dir / f"{folio_fs}.pdf")
        cands.append(upload_dir / f"{actual_folio}.pdf")

        for p_cand in cands:
            try:
                if p_cand.is_file():
                    data_b = p_cand.read_bytes()
                    if data_b[:4] == b"%PDF":
                        pdf_bytes = data_b
                        break
                    if p_cand.suffix.lower() in (".jpg", ".jpeg", ".png", ".tif", ".tiff"):
                        conv = _imagen_a_pdf_bytes(data_b)
                        if conv:
                            pdf_bytes = conv
                            break
            except Exception:
                pass

    if pdf_bytes is None and r.get("id") is not None:
        try:
            adj = await db.fetchrow(
                """
                SELECT ruta_completa, nombre_archivo
                FROM adjuntos_os
                WHERE id_os = $1
                ORDER BY fecha_adjunto DESC NULLS LAST
                LIMIT 1
                """,
                r["id"],
            )
            if adj:
                ad = dict(adj)
                for p_str in (ad.get("ruta_completa"), str(upload_dir / str(ad.get("nombre_archivo") or ""))):
                    if not p_str:
                        continue
                    ap = Path(str(p_str))
                    if ap.is_file():
                        data_a = ap.read_bytes()
                        if data_a[:4] == b"%PDF":
                            pdf_bytes = data_a
                            desde_adjunto = True
                            break
                        if ap.suffix.lower() in (".jpg", ".jpeg", ".png", ".tif", ".tiff"):
                            conv = _imagen_a_pdf_bytes(data_a)
                            if conv:
                                pdf_bytes = conv
                                desde_adjunto = True
                                break
        except Exception:
            pass

    if pdf_bytes is None and r.get("id") is not None:
        try:
            vault_backup = await recuperar_respaldo_desde_boveda(db, actual_folio, r.get("id"))
            if vault_backup and clean_non_empty_b64(vault_backup.get("pdf_b64")):
                dec_v = base64.b64decode(str(vault_backup["pdf_b64"]).strip())
                if dec_v[:4] == b"%PDF":
                    pdf_bytes = dec_v
            if pdf_bytes is None and (
                es_estado_cerrado_o_firmado(r.get("estado"), r.get("estatus"))
                or vault_backup is not None
            ):
                full_row = await db.fetchrow(
                    """
                    SELECT o.*, t.nombre_completo AS tecnico_nombre,
                           c.razon_social AS cliente_razon, cs.direccion AS sucursal_direccion
                    FROM ordenes_servicio o
                    LEFT JOIN cat_tecnicos t ON o.id_tecnico = t.id
                    LEFT JOIN cat_clientes c ON o.id_cliente = c.id
                    LEFT JOIN cliente_sucursales cs ON o.sucursal_id = cs.id
                    WHERE o.id = $1
                    """,
                    r["id"],
                )
                rep_ro = [dict(x) for x in await db.fetch("SELECT * FROM det_repetibilidad WHERE id_os = $1 ORDER BY posicion_id", r["id"])]
                exc_ro = [dict(x) for x in await db.fetch("SELECT * FROM det_excentricidad WHERE id_os = $1 ORDER BY posicion_id", r["id"])]
                exac_ro = [dict(x) for x in await db.fetch("SELECT * FROM det_exactitud WHERE id_os = $1 ORDER BY punto_id", r["id"])]
                pdf_bytes = regenerar_pdf_en_memoria_solo_lectura(
                    dict(full_row or r),
                    rep=rep_ro,
                    exc=exc_ro,
                    exac=exac_ro,
                    vault_backup=vault_backup,
                )
        except Exception as exc_rec_ro:
            logger.debug("[RECEPCION PDF READONLY] No se pudo regenerar en memoria %s: %s", actual_folio, exc_rec_ro)

    if pdf_bytes:
        try:
            pdf_upd, _ = await resolver_pdf_os_digital_vigente(
                db,
                r,
                pdf_bytes,
                actual_folio=actual_folio,
                desde_adjunto=desde_adjunto,
            )
            if pdf_upd:
                pdf_bytes = pdf_upd
        except Exception as exc_vig:
            logger.debug("[RECEPCION PDF READONLY] No se pudo verificar plantilla vigente %s: %s", actual_folio, exc_vig)

    return actual_folio, pdf_bytes, r, recep_meta


async def _resolver_pdf_bytes_folio(db, folio: str) -> tuple[Optional[str], Optional[bytes]]:
    """Compatibilidad: retorna únicamente (actual_folio, pdf_bytes)."""
    actual_folio, pdf_bytes, _, _ = await _resolver_pdf_y_meta_folio(db, folio)
    return actual_folio, pdf_bytes


async def ejecutar_descargar_pdf_recepcion(
    folio: str,
    db,
    current_user: dict,
    grupo_key: Optional[str] = None,
) -> Response:
    if not puede_descargar_recepcion(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Acceso denegado: Solo Admin, Recepción o Logística pueden descargar documentos.",
        )

    await _asegurar_tabla_control_recepcion(db)
    actual_folio, pdf_bytes, ord_meta, recep_meta = await _resolver_pdf_y_meta_folio(db, folio, grupo_key=grupo_key)
    if actual_folio is None:
        raise HTTPException(status_code=404, detail=f"Orden '{folio}' no encontrada.")
    if not pdf_bytes:
        raise HTTPException(
            status_code=404,
            detail=f"PDF de '{actual_folio}' aún no disponible.",
        )

    now_mx = now_mexico_naive()
    por_nom = str(
        current_user.get("nombre_completo")
        or current_user.get("nombre")
        or current_user.get("username")
        or "Recepción"
    ).strip()
    por_rol = str(current_user.get("role") or current_user.get("rol") or "").strip() or None
    gkey_eff = str(grupo_key or "").strip() or actual_folio

    es_lote_flag = bool(str(ord_meta.get("id_lote") or "").strip()) or (
        bool(grupo_key) and str(grupo_key).strip().upper() != actual_folio.upper()
    )
    suggested_name = construir_nombre_archivo_pdf(ord_meta, recep_meta, es_lote=es_lote_flag)
    emp_nom = str(ord_meta.get("empresa") or "").strip()
    srv_nom = str(ord_meta.get("tipo_servicio") or "").strip()
    id_inst = extraer_id_instrumento(ord_meta)
    cca_val = extraer_cca_anotado(ord_meta, recep_meta, es_lote=es_lote_flag) or ""
    ev_uuid = uuid.uuid4().hex

    await db.execute(
        """
        INSERT INTO recepcion_descargas (
            folio, grupo_key, tipo_descarga, descargado_por, descargado_por_rol, descargado_at,
            evento_uuid, empresa, servicio, id_instrumento, cca_anotado, nombre_archivo,
            folios_resumen, cantidad_archivos
        ) VALUES ($1, $2, 'PDF', $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13)
        """,
        actual_folio,
        gkey_eff,
        por_nom,
        por_rol,
        now_mx,
        ev_uuid,
        emp_nom,
        srv_nom,
        id_inst,
        cca_val,
        suggested_name,
        actual_folio,
        1,
    )
    ts_str = now_mx.strftime("%Y-%m-%d %H:%M")
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": construir_content_disposition(suggested_name),
            "X-Suggested-Filename": suggested_name,
            "Cache-Control": "no-store",
            "X-Descargado-At": ts_str,
            "X-Descargado-Por": _safe_header_ascii(por_nom),
        },
    )


async def ejecutar_descargar_lote_zip_recepcion(
    body: DescargarLoteZipBody,
    db,
    current_user: dict,
) -> Response:
    if not puede_descargar_recepcion(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Acceso denegado: Solo Admin, Recepción o Logística pueden descargar lotes ZIP.",
        )

    clean_folios = [str(f or "").strip() for f in (body.folios or []) if str(f or "").strip()]
    if not clean_folios:
        raise HTTPException(status_code=400, detail="Debes indicar al menos un folio para comprimir.")

    await _asegurar_tabla_control_recepcion(db)

    buf = io.BytesIO()
    incluidos: list[str] = []
    ccas_lote: list[Optional[str]] = []
    empresa_eff = str(body.empresa or "").strip()
    servicio_eff = ""
    usados_zip: dict[str, int] = {}
    es_lote_flag = len(clean_folios) > 1 or bool(str(body.grupo_key or "").strip())

    zip_meta_items: list[dict[str, str]] = []
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for fol in clean_folios:
            actual_folio, pdf_bytes, ord_meta, recep_meta = await _resolver_pdf_y_meta_folio(
                db, fol, grupo_key=body.grupo_key
            )
            if actual_folio and pdf_bytes:
                if not empresa_eff:
                    empresa_eff = str(ord_meta.get("empresa") or "").strip()
                if not servicio_eff:
                    servicio_eff = str(ord_meta.get("tipo_servicio") or "").strip()
                if not str(ord_meta.get("empresa") or "").strip() and empresa_eff:
                    ord_meta["empresa"] = empresa_eff
                inner_name = desambiguar_nombre_en_zip(
                    construir_nombre_archivo_pdf(ord_meta, recep_meta, es_lote=es_lote_flag),
                    usados_zip,
                )
                zf.writestr(inner_name, pdf_bytes)
                incluidos.append(actual_folio)
                cca_val_x = extraer_cca_anotado(ord_meta, recep_meta, es_lote=es_lote_flag) or ""
                ccas_lote.append(cca_val_x or None)
                zip_meta_items.append({
                    "folio": actual_folio,
                    "empresa": str(ord_meta.get("empresa") or empresa_eff or "").strip(),
                    "servicio": str(ord_meta.get("tipo_servicio") or servicio_eff or "").strip(),
                    "id_instrumento": extraer_id_instrumento(ord_meta),
                    "cca_anotado": cca_val_x,
                })

    if not incluidos:
        raise HTTPException(
            status_code=400,
            detail="Ninguno de los folios seleccionados tiene un PDF disponible para descargar.",
        )

    now_mx = now_mexico_naive()
    por_nom = str(
        current_user.get("nombre_completo")
        or current_user.get("nombre")
        or current_user.get("username")
        or "Recepción"
    ).strip()
    por_rol = str(current_user.get("role") or current_user.get("rol") or "").strip() or None
    gkey_eff = str(body.grupo_key or "").strip() or incluidos[0]
    zip_name = construir_nombre_archivo_lote_zip(
        incluidos,
        empresa_eff,
        servicio_eff,
        ccas=ccas_lote,
    )
    ev_uuid = uuid.uuid4().hex
    from services.lote_format import formatear_resumen_lote
    _res_z = formatear_resumen_lote(incluidos)
    if len(incluidos) > 1:
        folios_resumen_zip = (
            f"{_res_z['folios_resumen']} ({len(incluidos)} PDFs)"
            if _res_z.get("es_lote_mixto")
            else f"{incluidos[0]} a {incluidos[-1]} ({len(incluidos)} PDFs)"
        )
    else:
        folios_resumen_zip = f"{incluidos[0]} (1 PDF)"

    for z_item in zip_meta_items:
        await db.execute(
            """
            INSERT INTO recepcion_descargas (
                folio, grupo_key, tipo_descarga, descargado_por, descargado_por_rol, descargado_at,
                evento_uuid, empresa, servicio, id_instrumento, cca_anotado, nombre_archivo,
                folios_resumen, cantidad_archivos
            ) VALUES ($1, $2, 'ZIP', $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13)
            """,
            z_item["folio"],
            gkey_eff,
            por_nom,
            por_rol,
            now_mx,
            ev_uuid,
            z_item["empresa"] or empresa_eff,
            z_item["servicio"] or servicio_eff,
            z_item["id_instrumento"],
            z_item["cca_anotado"],
            zip_name,
            folios_resumen_zip,
            len(incluidos),
        )

    ts_str = now_mx.strftime("%Y-%m-%d %H:%M")
    return Response(
        content=buf.getvalue(),
        media_type="application/zip",
        headers={
            "Content-Disposition": construir_content_disposition(zip_name),
            "X-Suggested-Filename": zip_name,
            "Cache-Control": "no-store",
            "X-Folios-Incluidos": ",".join(incluidos),
            "X-Descargado-At": ts_str,
            "X-Descargado-Por": _safe_header_ascii(por_nom),
        },
    )


@router.get("/control", summary="Listado operativo agrupado de Control de Recepción (ADMIN / RECEPCION)")
@router.get("/seguimiento", include_in_schema=False)
async def get_control_recepcion(
    desde: Optional[str] = Query(default=None, description="Fecha inicial YYYY-MM-DD"),
    hasta: Optional[str] = Query(default=None, description="Fecha final YYYY-MM-DD"),
    periodo: Optional[str] = Query(default=None, description="hoy | semana | mes | todo"),
    criterio_fecha: str = Query(default="creacion", description="creacion | firmado"),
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
        criterio_fecha=criterio_fecha,
    )


async def ejecutar_export_control_recepcion_excel(
    db,
    current_user: dict,
    desde: Optional[str] = None,
    hasta: Optional[str] = None,
    periodo: Optional[str] = None,
    criterio_fecha: str = "creacion",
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
        criterio_fecha=criterio_fecha,
    )
    return await asyncio.to_thread(exportar_control_recepcion_xlsx_bytes, data.get("filas") or [])


@router.get("/control/excel", summary="Exportar Control de Recepción a Excel (.xlsx) (ADMIN / RECEPCION)")
async def export_control_recepcion_excel(
    desde: Optional[str] = Query(default=None, description="Fecha inicial YYYY-MM-DD"),
    hasta: Optional[str] = Query(default=None, description="Fecha final YYYY-MM-DD"),
    periodo: Optional[str] = Query(default=None, description="hoy | semana | mes | todo"),
    criterio_fecha: str = Query(default="creacion", description="creacion | firmado"),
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
        criterio_fecha=criterio_fecha,
        q=q,
        solo_pendientes=solo_pendientes,
        tecnico=tecnico,
        kpi_filter=kpi_filter,
        limit=limit,
    )
    fname = f"Control_Recepcion_PESA_{now_mexico_naive().date().isoformat()}.xlsx"
    try:
        por_nom = str(
            current_user.get("nombre_completo")
            or current_user.get("nombre")
            or current_user.get("username")
            or "Recepción"
        ).strip()
        por_rol = str(current_user.get("role") or current_user.get("rol") or "").strip() or None
        now_mx = now_mexico_naive()
        ev_uuid = uuid.uuid4().hex
        per_lbl = str(periodo or "todo").strip().capitalize()
        resumen_xls = f"Control Recepción ({per_lbl})"
        await db.execute(
            """
            INSERT INTO recepcion_descargas (
                folio, grupo_key, tipo_descarga, descargado_por, descargado_por_rol, descargado_at,
                evento_uuid, empresa, servicio, id_instrumento, cca_anotado, nombre_archivo,
                folios_resumen, cantidad_archivos
            ) VALUES ($1, $2, 'EXCEL', $3, $4, $5, $6, $7, $8, '', '', $9, $10, $11)
            """,
            "EXCEL",
            resumen_xls,
            por_nom,
            por_rol,
            now_mx,
            ev_uuid,
            "Control de Recepción",
            "Exportación Excel (.xlsx)",
            fname,
            resumen_xls,
            1,
        )
    except Exception as exc_xls_log:
        logger.debug("Registro automático Excel omitido: %s", exc_xls_log)
    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f'attachment; filename="{fname}"',
            "Cache-Control": "no-store",
        },
    )


async def ejecutar_registrar_export_excel(
    body: RegistrarExportExcelBody,
    db,
    current_user: dict,
) -> dict[str, Any]:
    if not puede_descargar_recepcion(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Acceso denegado: Solo Admin, Recepción o Logística pueden registrar exportaciones.",
        )

    await _asegurar_tabla_control_recepcion(db)
    now_mx = now_mexico_naive()
    por_nom = str(
        current_user.get("nombre_completo")
        or current_user.get("nombre")
        or current_user.get("username")
        or "Recepción"
    ).strip()
    por_rol = str(current_user.get("role") or current_user.get("rol") or "").strip() or None
    fname = str(body.nombre_archivo or "").strip() or f"Control_Recepcion_PESA_{now_mx.date().isoformat()}.xlsx"
    resumen_xls = str(body.folios_resumen or "").strip() or "Control de Recepción (.xlsx)"
    emp_xls = str(body.empresa or "Control de Recepción").strip()
    srv_xls = str(body.servicio or "Exportación Excel (.xlsx)").strip()
    cant = max(1, int(body.cantidad_archivos or 1))
    ev_uuid = uuid.uuid4().hex

    await db.execute(
        """
        INSERT INTO recepcion_descargas (
            folio, grupo_key, tipo_descarga, descargado_por, descargado_por_rol, descargado_at,
            evento_uuid, empresa, servicio, id_instrumento, cca_anotado, nombre_archivo,
            folios_resumen, cantidad_archivos
        ) VALUES ($1, $2, 'EXCEL', $3, $4, $5, $6, $7, $8, '', '', $9, $10, $11)
        """,
        "EXCEL",
        resumen_xls,
        por_nom,
        por_rol,
        now_mx,
        ev_uuid,
        emp_xls,
        srv_xls,
        fname,
        resumen_xls,
        cant,
    )
    return {
        "ok": True,
        "evento_uuid": ev_uuid,
        "tipo_descarga": "EXCEL",
        "descargado_por": por_nom,
        "descargado_por_rol": por_rol or "",
        "descargado_at_str": now_mx.strftime("%Y-%m-%d %H:%M"),
        "nombre_archivo": fname,
        "folios_resumen": resumen_xls,
    }


async def ejecutar_get_historial_descargas(
    db,
    current_user: dict,
    periodo: str = "mes",
    usuario: str = "",
    tipo: str = "todos",
    folio: str = "",
    q: str = "",
    page: int = 1,
    limit: int = 35,
) -> dict[str, Any]:
    if not puede_descargar_recepcion(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Acceso denegado: Historial de Descargas es exclusivo para Admin, Recepción o Logística.",
        )

    await _asegurar_tabla_control_recepcion(db)
    rows = await db.fetch(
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
    raw_list = [dict(r) for r in (rows or [])]
    return agrupar_y_filtrar_historial_descargas(
        raw_list,
        periodo=periodo,
        usuario=usuario,
        tipo=tipo,
        folio=folio,
        q=q,
        page=page,
        limit=limit,
    )


@router.get(
    "/historial-descargas",
    summary="Bitácora paginada de Historial de Descargas (PDF, Lote ZIP y Excel) (ADMIN / RECEPCION / LOGISTICA)",
)
async def get_historial_descargas_recepcion(
    periodo: str = Query(default="mes", description="hoy | semana | mes | todo"),
    usuario: str = Query(default="", description="Filtrar por usuario que descargó"),
    tipo: str = Query(default="todos", description="PDF | ZIP | EXCEL | todos"),
    folio: str = Query(default="", description="Filtrar por folio o grupo"),
    q: str = Query(default="", description="Búsqueda por empresa, folio, usuario o archivo"),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=35, ge=1, le=200),
    db=Depends(get_db),
    current_user: dict = Depends(require_descarga_recepcion),
):
    return await ejecutar_get_historial_descargas(
        db=db,
        current_user=current_user,
        periodo=periodo,
        usuario=usuario,
        tipo=tipo,
        folio=folio,
        q=q,
        page=page,
        limit=limit,
    )


@router.post(
    "/historial-descargas/registrar-excel",
    summary="Registrar exportación Excel (.xlsx) en la bitácora de Recepción",
)
@router.post(
    "/registrar-export-excel",
    include_in_schema=False,
)
async def registrar_export_excel_recepcion(
    body: RegistrarExportExcelBody,
    db=Depends(get_db),
    current_user: dict = Depends(require_descarga_recepcion),
):
    return await ejecutar_registrar_export_excel(
        body=body,
        db=db,
        current_user=current_user,
    )


@router.get(
    "/descargar/pdf/{folio:path}",
    summary="Descargar PDF oficial con registro de trazabilidad (ADMIN / RECEPCION / LOGISTICA)",
)
async def descargar_pdf_recepcion(
    folio: str,
    grupo_key: Optional[str] = Query(default=None, description="Identificador de lote o grupo opcional"),
    db=Depends(get_db),
    current_user: dict = Depends(require_descarga_recepcion),
):
    return await ejecutar_descargar_pdf_recepcion(
        folio=normalizar_folio_param(folio),
        db=db,
        current_user=current_user,
        grupo_key=grupo_key,
    )


@router.post(
    "/descargar/lote-zip",
    summary="Descargar lote de PDFs comprimido en .zip con trazabilidad (ADMIN / RECEPCION / LOGISTICA)",
)
async def descargar_lote_zip_recepcion(
    body: DescargarLoteZipBody,
    db=Depends(get_db),
    current_user: dict = Depends(require_descarga_recepcion),
):
    return await ejecutar_descargar_lote_zip_recepcion(
        body=body,
        db=db,
        current_user=current_user,
    )


async def ejecutar_registrar_descarga_externa(
    body: RegistrarDescargaExternaBody,
    db,
    current_user: dict,
) -> dict[str, Any]:
    if not puede_descargar_recepcion(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Acceso denegado: Solo Admin, Recepción o Logística pueden registrar descargas.",
        )
    folios_clean = [str(f or "").strip() for f in (body.folios or []) if str(f or "").strip()]
    if not folios_clean:
        raise HTTPException(status_code=400, detail="Debes indicar al menos un folio descargado.")

    await _asegurar_tabla_control_recepcion(db)
    now_mx = now_mexico_naive()
    por_nom = str(
        current_user.get("nombre_completo")
        or current_user.get("nombre")
        or current_user.get("username")
        or "Usuario"
    ).strip()
    por_rol = str(current_user.get("role") or current_user.get("rol") or "").strip() or None
    tipo = str(body.tipo_descarga or "PDF").strip().upper()
    if tipo not in ("PDF", "ZIP"):
        tipo = "ZIP" if len(folios_clean) > 1 else "PDF"
    ev_uuid = uuid.uuid4().hex
    fname = str(body.nombre_archivo or "").strip()
    from services.lote_format import formatear_resumen_lote
    _res_ext = formatear_resumen_lote(folios_clean)
    if len(folios_clean) > 1:
        folios_resumen = (
            f"{_res_ext['folios_resumen']} ({len(folios_clean)} PDFs)"
            if _res_ext.get("es_lote_mixto")
            else f"{folios_clean[0]} a {folios_clean[-1]} ({len(folios_clean)} PDFs)"
        )
    else:
        folios_resumen = folios_clean[0]

    registrados: list[str] = []
    for fol in folios_clean:
        row_ord = await db.fetchrow(
            """
            SELECT os.folio_os, os.id_lote, os.ubicacion, os.id_equipo, os.modelo,
                   os.tipo_servicio, os.numero_cca, os.datos_tecnicos_json,
                   cl.razon_social AS cliente_razon,
                   ts.nombre AS tipo_srv_cat
            FROM ordenes_servicio os
            LEFT JOIN cat_clientes cl ON cl.id = os.id_cliente
            LEFT JOIN cat_tipo_servicio ts ON ts.id = os.id_tipo_servicio
            WHERE UPPER(TRIM(os.folio_os)) = UPPER(TRIM($1))
            ORDER BY os.id DESC LIMIT 1
            """,
            fol,
        )
        rd = dict(row_ord) if row_ord else {}
        actual_fol = str(rd.get("folio_os") or fol).strip()
        emp_nom = str(
            body.empresa
            or rd.get("cliente_razon")
            or ("Stock / Taller Básculas PESA" if actual_fol.upper().startswith(("OSOCC-", "OSOI-", "OSOCS-")) and not rd.get("ubicacion") else rd.get("ubicacion") or "")
        ).strip()
        srv_raw = str(body.servicio or rd.get("tipo_srv_cat") or rd.get("tipo_servicio") or "").strip()
        srv_nom = formatear_tipo_servicio_recepcion(srv_raw, actual_fol)
        gkey_eff = str(body.grupo_key or rd.get("id_lote") or actual_fol).strip()
        id_inst = extraer_id_instrumento(rd) if rd else ""
        es_lote_f = bool(str(rd.get("id_lote") or "").strip()) or len(folios_clean) > 1
        cca_val = (extraer_cca_anotado(rd, {}, es_lote=es_lote_f) or "") if rd else ""
        fname_eff = fname or (
            construir_nombre_archivo_pdf(
                {**rd, "folio_os": actual_fol, "empresa": emp_nom, "tipo_servicio": srv_nom},
                {},
                es_lote=es_lote_f,
            )
            if rd
            else f"{actual_fol}.pdf"
        )
        await db.execute(
            """
            INSERT INTO recepcion_descargas (
                folio, grupo_key, tipo_descarga, descargado_por, descargado_por_rol, descargado_at,
                evento_uuid, empresa, servicio, id_instrumento, cca_anotado, nombre_archivo,
                folios_resumen, cantidad_archivos
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
            """,
            actual_fol,
            gkey_eff,
            tipo,
            por_nom,
            por_rol,
            now_mx,
            ev_uuid,
            emp_nom,
            srv_nom,
            id_inst,
            cca_val,
            fname_eff,
            folios_resumen,
            len(folios_clean),
        )
        registrados.append(actual_fol)

    return {
        "ok": True,
        "folios": registrados,
        "tipo_descarga": tipo,
        "descargado_at": now_mx.strftime("%Y-%m-%d %H:%M"),
        "descargado_por": por_nom,
        "total_registrados": len(registrados),
    }


@router.post(
    "/registrar-descarga",
    summary="Registrar descarga PDF/ZIP realizada desde Dashboard o Buscar/Historial (ADMIN / RECEPCION / LOGISTICA)",
)
async def registrar_descarga_externa_recepcion(
    body: RegistrarDescargaExternaBody,
    db=Depends(get_db),
    current_user: dict = Depends(require_descarga_recepcion),
):
    return await ejecutar_registrar_descarga_externa(
        body=body,
        db=db,
        current_user=current_user,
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


async def ejecutar_buscar_facturas(
    db,
    current_user: dict,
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
    """Lógica compartida del endpoint GET /api/recepcion/buscar-facturas."""
    if not puede_descargar_recepcion(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Acceso denegado: Buscador de Facturas es exclusivo para Admin, Recepción o Logística.",
        )

    await _asegurar_tabla_control_recepcion(db)
    desde_dt = _parse_iso_date_param(desde, "desde")
    hasta_dt = _parse_iso_date_param(hasta, "hasta")

    ov_raw = await db.fetch(
        """
        SELECT grupo_key, factura_estatus, certificado_bs, confirmacion_os,
               confirmacion_os_por, confirmacion_os_fecha::text AS confirmacion_os_fecha,
               check_escaneada_manual, notas_recepcion,
               updated_at::text AS updated_at, updated_by
        FROM control_recepcion
        """
    )
    overrides = {str(r["grupo_key"]): dict(r) for r in (ov_raw or []) if r and r.get("grupo_key")}

    descargas_by_folio: dict[str, dict[str, Any]] = {}
    descargas_by_grupo: dict[str, dict[str, Any]] = {}
    try:
        df_raw = await db.fetch(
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
        for r in df_raw or []:
            rd = dict(r)
            if rd.get("k"):
                descargas_by_folio[str(rd["k"])] = {
                    "ultimo_descargado_at": rd.get("ultimo_descargado_at"),
                    "ultimo_descargado_por": rd.get("ultimo_descargado_por") or "",
                    "total_descargas": int(rd.get("total_descargas") or 0),
                }
        dg_raw = await db.fetch(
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
        for r in dg_raw or []:
            rd = dict(r)
            if rd.get("k"):
                descargas_by_grupo[str(rd["k"])] = {
                    "ultimo_descargado_at": rd.get("ultimo_descargado_at"),
                    "ultimo_descargado_por": rd.get("ultimo_descargado_por") or "",
                    "total_descargas": int(rd.get("total_descargas") or 0),
                }
    except Exception as exc_d:
        logger.debug("Consulta recepcion_descargas en buscar-facturas omitida: %s", exc_d)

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
                os.fecha AS _fecha_sort,
                os.fecha::text AS fecha,
                COALESCE(os.fecha_servicio, os.fecha::date)::text AS fecha_servicio,
                COALESCE(os.fecha_conclusion, os.firmado_at)::text AS fecha_conclusion,
                COALESCE(os.fecha_servicio_origen, 'AUTO') AS fecha_servicio_origen,
                COALESCE(os.fecha_servicio_ajustada_por, '') AS fecha_servicio_ajustada_por,
                os.fecha_servicio_ajustada_at::text AS fecha_servicio_ajustada_at,
                COALESCE(os.fecha_servicio_motivo_ajuste, '') AS fecha_servicio_motivo_ajuste,
                {creado_expr} AS creado_formato_at,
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
                    CASE WHEN (os.folio_os ILIKE 'OSOCC-%' OR os.folio_os ILIKE 'OSOI-%' OR os.folio_os ILIKE 'OSOCS-%')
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
              AND UPPER(TRIM(COALESCE(os.folio_os, ''))) NOT LIKE 'ENT-%'
              AND (os.estado IS NULL OR UPPER(TRIM(os.estado)) NOT IN ('ELIMINADO', 'ELIMINADA'))
              AND (os.estatus IS NULL OR UPPER(TRIM(os.estatus)) NOT IN ('ELIMINADO', 'ELIMINADA'))
            ORDER BY os.folio_os, os.id DESC
        ) sub
        ORDER BY sub._fecha_sort DESC NULLS LAST, sub.id DESC
        LIMIT 3000
        """

    try:
        rows_raw = await db.fetch(_build_sql(True))
    except Exception:
        rows_raw = await db.fetch(_build_sql(False))
    ordenes_rows = [dict(r) for r in (rows_raw or [])]

    return construir_busqueda_facturas(
        ordenes_rows,
        overrides,
        descargas_by_folio=descargas_by_folio,
        descargas_by_grupo=descargas_by_grupo,
        factura=factura,
        cliente_id=cliente_id,
        cliente=cliente,
        planta=planta,
        servicio=servicio,
        folio=folio,
        desde=desde_dt,
        hasta=hasta_dt,
        estado=estado,
        page=page,
        limit=limit,
    )


@router.get(
    "/buscar-facturas",
    summary="Buscador de Facturas agrupado por (factura, cliente, planta) con cascada Cliente -> Planta (ADMIN / RECEPCION / LOGISTICA)",
)
@router.get("/buscador-facturas", include_in_schema=False)
async def buscar_facturas_recepcion(
    factura: str = Query(default="", description="Búsqueda parcial por número de factura"),
    cliente_id: Optional[int] = Query(default=None),
    cliente: str = Query(default=""),
    planta: str = Query(default=""),
    servicio: str = Query(default=""),
    folio: str = Query(default=""),
    desde: Optional[str] = Query(default=None),
    hasta: Optional[str] = Query(default=None),
    estado: str = Query(default="facturadas", description="facturadas | sin_factura | todas"),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=35, ge=1, le=200),
    db=Depends(get_db),
    current_user: dict = Depends(require_descarga_recepcion),
):
    return await ejecutar_buscar_facturas(
        db=db,
        current_user=current_user,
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


@router.get(
    "/buscar-facturas/exportar-excel",
    summary="Exportar resultados del Buscador de Facturas a Excel (.xlsx)",
)
async def exportar_buscar_facturas_excel_recepcion(
    factura: str = Query(default=""),
    cliente_id: Optional[int] = Query(default=None),
    cliente: str = Query(default=""),
    planta: str = Query(default=""),
    servicio: str = Query(default=""),
    folio: str = Query(default=""),
    desde: Optional[str] = Query(default=None),
    hasta: Optional[str] = Query(default=None),
    estado: str = Query(default="facturadas"),
    db=Depends(get_db),
    current_user: dict = Depends(require_descarga_recepcion),
):
    res = await ejecutar_buscar_facturas(
        db=db,
        current_user=current_user,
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
    items = list(res.get("items") or [])
    filtros_p = [p for p in (
        f"Factura: {factura}" if factura else "",
        f"Cliente: {cliente}" if cliente else "",
        f"Planta: {planta}" if planta else "",
        f"Servicio: {servicio}" if servicio else "",
        f"Folio: {folio}" if folio else "",
        f"Estado: {estado}" if estado else "",
    ) if p]
    xlsx_bytes = await asyncio.to_thread(
        exportar_buscador_facturas_xlsx_bytes,
        items,
        " | ".join(filtros_p),
    )
    fname = f"Facturas_PESA_{now_mexico_naive().date().isoformat()}.xlsx"
    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f'attachment; filename="{fname}"',
            "Cache-Control": "no-store",
        },
    )
