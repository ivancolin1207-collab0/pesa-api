# -*- coding: utf-8 -*-
"""Router FastAPI exclusivo ADMIN: Auditoría Visual y KPI Calidad PDF."""
from __future__ import annotations

import base64
import logging
import os
import sys
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel

from pesa_api.core.data_safety import es_estado_cerrado_o_firmado, resolver_pdf_os_digital_vigente
from pesa_api.core.database import get_db
from pesa_api.core.security import require_roles

_SERVICIOS_DIR = str(Path(__file__).resolve().parents[2] / "servicios_pesa")
if _SERVICIOS_DIR not in sys.path:
    sys.path.insert(0, _SERVICIOS_DIR)

from services.informe_ajuste_service import _hidrata_row_informe  # noqa: E402
from services.folio_2027_service import normalizar_folio_param, sanitizar_folio_archivo  # noqa: E402
from services.kpi_calidad_service import (  # noqa: E402
    ahora_mexico_naive,
    asegurar_tabla_auditoria_kpi_async,
    calcular_resumen_kpi,
    deduplicar_documentos_kpi,
    filtrar_documentos_kpi,
    normalizar_estatus_auditoria,
    normalizar_tipo_documento_kpi,
    sql_universo_documentos_kpi_pg,
    validar_evaluacion_kpi,
)
from informe_ajuste_pdf import generar_pdf_informe_ajuste  # noqa: E402

router = APIRouter()
logger = logging.getLogger("pesa_api.kpi_calidad")

_ADMIN_ONLY = Depends(require_roles("admin", "administrador"))


class EvaluarPdfKpiBody(BaseModel):
    origen: str = "ORDEN"
    folio: str
    tipo_documento: Optional[str] = ""
    tecnico_id: Optional[int] = None
    tecnico_nombre: Optional[str] = ""
    cliente_nombre: Optional[str] = ""
    fecha_documento: Optional[str] = ""
    estatus_auditoria: str
    observaciones_falla: Optional[str] = ""


async def _fetch_universo_kpi_async(db) -> list[dict[str, Any]]:
    await asegurar_tabla_auditoria_kpi_async(db)
    rows = await db.fetch(sql_universo_documentos_kpi_pg())
    out: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        if hasattr(item.get("auditado_at"), "isoformat"):
            item["auditado_at"] = item["auditado_at"].isoformat()
        if hasattr(item.get("leido_tecnico_at"), "isoformat"):
            item["leido_tecnico_at"] = item["leido_tecnico_at"].isoformat()
        item["leido_tecnico"] = bool(item.get("leido_tecnico", False))
        item["tipo_documento"] = normalizar_tipo_documento_kpi(item.get("folio"), item.get("tipo_documento"))
        item["estatus_auditoria"] = normalizar_estatus_auditoria(item.get("estatus_auditoria"))
        out.append(item)
    return deduplicar_documentos_kpi(out)


@router.get("/resumen", summary="KPIs globales y scorecard por técnico (Admin)")
async def get_resumen_kpi_calidad(
    desde: str = Query("", description="Fecha inicio YYYY-MM-DD"),
    hasta: str = Query("", description="Fecha fin YYYY-MM-DD"),
    tecnico: str = Query("", description="Filtrar por nombre técnico"),
    tipo: str = Query("", description="Filtrar por tipo de documento"),
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    universo = await _fetch_universo_kpi_async(db)
    filtrados = filtrar_documentos_kpi(universo, desde=desde, hasta=hasta, tecnico=tecnico, tipo=tipo)
    res = calcular_resumen_kpi(filtrados)
    res["tecnicos_disponibles"] = sorted(
        {str(r.get("tecnico_nombre") or "").strip() for r in universo if str(r.get("tecnico_nombre") or "").strip()},
        key=lambda x: x.lower(),
    )
    return res


@router.get("/documentos", summary="Listado paginado ligero de PDFs a auditar (Admin)")
async def get_documentos_kpi_calidad(
    desde: str = Query(""),
    hasta: str = Query(""),
    tecnico: str = Query(""),
    tipo: str = Query(""),
    estatus_auditoria: str = Query(""),
    q: str = Query(""),
    page: int = Query(1, ge=1),
    limit: int = Query(35, ge=1, le=35),
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    universo = await _fetch_universo_kpi_async(db)
    para_kpi = filtrar_documentos_kpi(universo, desde=desde, hasta=hasta, tecnico=tecnico, tipo=tipo)
    resumen = calcular_resumen_kpi(para_kpi)
    resumen["tecnicos_disponibles"] = sorted(
        {str(r.get("tecnico_nombre") or "").strip() for r in universo if str(r.get("tecnico_nombre") or "").strip()},
        key=lambda x: x.lower(),
    )
    filtrados = filtrar_documentos_kpi(para_kpi, estatus_auditoria=estatus_auditoria, q=q)
    total = len(filtrados)
    total_pages = max(1, (total + limit - 1) // limit)
    eff_page = max(1, min(page, total_pages))
    start = (eff_page - 1) * limit
    return {
        "items": filtrados[start : start + limit],
        "total": total,
        "page": eff_page,
        "limit": limit,
        "total_pages": total_pages,
        "resumen": resumen,
    }


@router.post("/evaluar", summary="Calificar PDF como BIEN o CON_FALLAS (Admin)")
async def post_evaluar_pdf_kpi(
    body: EvaluarPdfKpiBody,
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    await asegurar_tabla_auditoria_kpi_async(db)
    try:
        est_norm, obs_norm = validar_evaluacion_kpi(body.estatus_auditoria, body.observaciones_falla)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

    orig_norm = str(body.origen or "ORDEN").strip().upper()
    if orig_norm not in ("ORDEN", "INFORME"):
        orig_norm = "INFORME" if str(body.folio or "").strip().upper().startswith("INF-") else "ORDEN"
    fol_clean = str(body.folio or "").strip()
    if not fol_clean:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="El folio es obligatorio.")

    tipo_norm = normalizar_tipo_documento_kpi(fol_clean, body.tipo_documento or "")
    admin_nombre = str(current_user.get("nombre_completo") or current_user.get("username") or "Administrador").strip()
    now_dt = ahora_mexico_naive()

    await db.execute(
        """
        INSERT INTO auditoria_pdf_kpi (
            origen, folio, tipo_documento, tecnico_id, tecnico_nombre,
            cliente_nombre, fecha_documento, estatus_auditoria,
            observaciones_falla, auditado_por, auditado_at,
            leido_tecnico, leido_tecnico_at
        )
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, FALSE, NULL)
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
        orig_norm,
        fol_clean,
        tipo_norm,
        body.tecnico_id,
        str(body.tecnico_nombre or "").strip(),
        str(body.cliente_nombre or "").strip(),
        str(body.fecha_documento or "")[:10],
        est_norm,
        obs_norm if est_norm == "CON_FALLAS" else (obs_norm or ""),
        admin_nombre,
        now_dt,
    )

    universo = await _fetch_universo_kpi_async(db)
    resumen = calcular_resumen_kpi(universo)
    return {
        "ok": True,
        "origen": orig_norm,
        "folio": fol_clean,
        "estatus_auditoria": est_norm,
        "observaciones_falla": obs_norm,
        "auditado_por": admin_nombre,
        "auditado_at": now_dt.isoformat(),
        "leido_tecnico": False,
        "leido_tecnico_at": None,
        "resumen": resumen,
    }


async def resolver_pdf_auditoria_async(db, origen: str, folio: str) -> bytes:
    """Resuelve los bytes de un PDF de ORDEN o INFORME desde BD, disco o regeneración."""
    orig_norm = str(origen or "ORDEN").strip().upper()
    fol_clean = normalizar_folio_param(folio)

    if orig_norm == "INFORME" or fol_clean.upper().startswith("INF-") or (fol_clean.upper().startswith("P") and fol_clean[1:].isdigit()):
        row = await db.fetchrow(
            "SELECT * FROM informes_servicio WHERE UPPER(TRIM(numero_informe)) = UPPER(TRIM($1)) LIMIT 1",
            fol_clean,
        )
        if not row:
            raise HTTPException(status_code=404, detail=f"Informe '{fol_clean}' no encontrado.")
        b64 = str(row.get("pdf_base64") or "").strip()
        if b64:
            raw = base64.b64decode(b64.split(",", 1)[-1].strip())
            if raw.startswith(b"%PDF"):
                return raw
        inf = _hidrata_row_informe(dict(row))
        return generar_pdf_informe_ajuste(inf)

    row = await db.fetchrow(
        """
        SELECT id, folio_os, estado, estatus, modalidad, datos_tecnicos_json,
               id_tecnico, id_cliente, sucursal_id,
               COALESCE(pdf_b64, pdf_base64, '') AS b64, COALESCE(pdf_path, '') AS pdf_path
        FROM ordenes_servicio
        WHERE UPPER(TRIM(folio_os)) = UPPER(TRIM($1))
        LIMIT 1
        """,
        fol_clean,
    )
    if not row:
        raise HTTPException(status_code=404, detail=f"Orden '{fol_clean}' no encontrada.")
    row_d = dict(row)
    actual_fol = str(row_d.get("folio_os") or fol_clean)
    b64 = str(row_d.get("b64") or "").strip()
    if b64:
        raw = base64.b64decode(b64.split(",", 1)[-1].strip())
        if raw.startswith(b"%PDF"):
            raw_vig, _ = await resolver_pdf_os_digital_vigente(db, row_d, raw, actual_folio=actual_fol)
            return raw_vig or raw

    upload_dir = os.environ.get("UPLOAD_DIR", "uploads")
    for candidate in (
        Path(str(row_d.get("pdf_path") or "")),
        Path(upload_dir) / f"{sanitizar_folio_archivo(actual_fol)}.pdf",
        Path(upload_dir) / f"{actual_fol}.pdf",
    ):
        if str(candidate) and candidate.is_file():
            raw = candidate.read_bytes()
            if raw.startswith(b"%PDF"):
                raw_vig, _ = await resolver_pdf_os_digital_vigente(db, row_d, raw, actual_folio=actual_fol)
                return raw_vig or raw

    if es_estado_cerrado_o_firmado(row_d.get("estado"), row_d.get("estatus")):
        regen_ro, _ = await resolver_pdf_os_digital_vigente(db, row_d, None, actual_folio=actual_fol)
        if regen_ro and regen_ro.startswith(b"%PDF"):
            return regen_ro

    raise HTTPException(status_code=404, detail=f"PDF aún no disponible para '{fol_clean}'.")


@router.get("/pdf/{origen}/{folio:path}", summary="Obtener PDF directo para visor KPI (Admin)")
async def get_pdf_kpi_calidad(
    origen: str,
    folio: str,
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    no_cache = {"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0", "Pragma": "no-cache"}
    pdf_bytes = await resolver_pdf_auditoria_async(db, origen, normalizar_folio_param(folio))
    return Response(content=pdf_bytes, media_type="application/pdf", headers=no_cache)
