# -*- coding: utf-8 -*-
"""Router FastAPI para Técnicos (y Admin en prueba de su propio usuario):
Notificaciones y Medidor de Calidad personal (`Mi Calidad y Observaciones`).

Aislamiento estricto:
  - Cada técnico SOLO ve y confirma (`Enterado`) sus propias auditorías.
  - Nunca permite editar órdenes ya firmadas (PDFs en modo solo lectura).
"""
from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status

from pesa_api.core.database import get_db
from pesa_api.core.security import get_current_user, id_tecnico_de
from pesa_api.routers.kpi_calidad_router import resolver_pdf_auditoria_async
from services.folio_2027_service import normalizar_folio_param  # noqa: E402

_SERVICIOS_DIR = str(Path(__file__).resolve().parents[2] / "servicios_pesa")
if _SERVICIOS_DIR not in sys.path:
    sys.path.insert(0, _SERVICIOS_DIR)

from services.kpi_calidad_service import (  # noqa: E402
    ahora_mexico_naive,
    asegurar_tabla_auditoria_kpi_async,
    calcular_resumen_tecnico,
    es_registro_entrenamiento,
    filtrar_observaciones_tecnico,
    normalizar_estatus_auditoria,
    normalizar_tipo_documento_kpi,
    pertenece_auditoria_a_tecnico,
)

router = APIRouter()
logger = logging.getLogger("pesa_api.tecnico_calidad")

_SQL_LISTAR_AUDITORIAS = """
    SELECT
        id,
        origen,
        folio,
        tipo_documento,
        tecnico_id,
        COALESCE(tecnico_nombre, '') AS tecnico_nombre,
        COALESCE(cliente_nombre, '') AS cliente_nombre,
        COALESCE(fecha_documento, '') AS fecha_documento,
        estatus_auditoria,
        COALESCE(observaciones_falla, '') AS observaciones_falla,
        COALESCE(auditado_por, '') AS auditado_por,
        auditado_at,
        COALESCE(leido_tecnico, FALSE) AS leido_tecnico,
        leido_tecnico_at
    FROM auditoria_pdf_kpi
    WHERE UPPER(COALESCE(estatus_auditoria, '')) IN ('BIEN', 'CON_FALLAS')
      AND UPPER(COALESCE(folio, '')) NOT LIKE 'ENT-%'
    ORDER BY auditado_at DESC NULLS LAST, id DESC
"""


def _serializar_obs(row: dict[str, Any]) -> dict[str, Any]:
    item = dict(row)
    if hasattr(item.get("auditado_at"), "isoformat"):
        item["auditado_at"] = item["auditado_at"].isoformat()
    if hasattr(item.get("leido_tecnico_at"), "isoformat"):
        item["leido_tecnico_at"] = item["leido_tecnico_at"].isoformat()
    item["leido_tecnico"] = bool(item.get("leido_tecnico", False))
    item["tipo_documento"] = normalizar_tipo_documento_kpi(item.get("folio"), item.get("tipo_documento"))
    item["estatus_auditoria"] = normalizar_estatus_auditoria(item.get("estatus_auditoria"))
    return {
        "id": item.get("id"),
        "origen": str(item.get("origen") or "ORDEN").upper(),
        "folio": str(item.get("folio") or ""),
        "tipo_documento": item["tipo_documento"],
        "tecnico_id": item.get("tecnico_id"),
        "tecnico_nombre": str(item.get("tecnico_nombre") or ""),
        "cliente_nombre": str(item.get("cliente_nombre") or ""),
        "fecha_documento": str(item.get("fecha_documento") or "")[:10],
        "estatus_auditoria": item["estatus_auditoria"],
        "observaciones_falla": str(item.get("observaciones_falla") or ""),
        "auditado_por": str(item.get("auditado_por") or ""),
        "auditado_at": item.get("auditado_at"),
        "leido_tecnico": item["leido_tecnico"],
        "leido_tecnico_at": item.get("leido_tecnico_at"),
    }


async def _listar_auditorias_propias_async(db, current_user: dict) -> list[dict[str, Any]]:
    await asegurar_tabla_auditoria_kpi_async(db)
    rows = await db.fetch(_SQL_LISTAR_AUDITORIAS)
    uid = id_tecnico_de(current_user)
    unombre = str(current_user.get("nombre_completo") or current_user.get("nombre") or "").strip()

    out: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        if es_registro_entrenamiento(item.get("folio"), item.get("es_entrenamiento")):
            continue
        if not pertenece_auditoria_a_tecnico(item, uid, unombre):
            continue
        out.append(_serializar_obs(item))
    return out


@router.get("/resumen", summary="Resumen de calidad y notificaciones no leídas del técnico actual")
async def get_mi_calidad_resumen(
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    propias = await _listar_auditorias_propias_async(db, current_user)
    return calcular_resumen_tecnico(propias)


@router.get("/observaciones", summary="Listado paginado de observaciones KPI del técnico actual")
async def get_mi_calidad_observaciones(
    filtro: str = Query("TODAS", description="CON_FALLAS | BIEN | TODAS"),
    solo_no_leidas: bool = Query(False),
    page: int = Query(1, ge=1),
    limit: int = Query(30, ge=1, le=100),
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    propias = await _listar_auditorias_propias_async(db, current_user)
    resumen = calcular_resumen_tecnico(propias)
    filtradas = filtrar_observaciones_tecnico(
        propias,
        filtro=filtro,
        solo_no_leidas=solo_no_leidas,
    )
    total = len(filtradas)
    total_pages = max(1, (total + limit - 1) // limit)
    eff_page = max(1, min(page, total_pages))
    start = (eff_page - 1) * limit
    return {
        "items": filtradas[start : start + limit],
        "total": total,
        "page": eff_page,
        "limit": limit,
        "total_pages": total_pages,
        "resumen": resumen,
    }


@router.post(
    "/observaciones/{auditoria_id}/enterado",
    summary="Confirmar lectura ('Enterado') de una observación KPI propia",
)
async def post_marcar_enterado(
    auditoria_id: int,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    await asegurar_tabla_auditoria_kpi_async(db)
    row = await db.fetchrow(
        """
        SELECT id, origen, folio, tecnico_id, COALESCE(tecnico_nombre, '') AS tecnico_nombre,
               estatus_auditoria, COALESCE(leido_tecnico, FALSE) AS leido_tecnico, leido_tecnico_at
        FROM auditoria_pdf_kpi
        WHERE id = $1
        """,
        int(auditoria_id),
    )
    if not row:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Observación de auditoría no encontrada.",
        )

    uid = id_tecnico_de(current_user)
    unombre = str(current_user.get("nombre_completo") or current_user.get("nombre") or "").strip()
    if not pertenece_auditoria_a_tecnico(dict(row), uid, unombre):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Acceso denegado: esta observación pertenece a otro técnico.",
        )

    now_dt = ahora_mexico_naive()
    await db.execute(
        """
        UPDATE auditoria_pdf_kpi
        SET leido_tecnico = TRUE,
            leido_tecnico_at = COALESCE(leido_tecnico_at, $2)
        WHERE id = $1
        """,
        int(auditoria_id),
        now_dt,
    )

    propias = await _listar_auditorias_propias_async(db, current_user)
    resumen = calcular_resumen_tecnico(propias)
    eff_ts = row.get("leido_tecnico_at") or now_dt
    eff_iso = eff_ts.isoformat() if hasattr(eff_ts, "isoformat") else str(eff_ts)
    return {
        "ok": True,
        "id": int(auditoria_id),
        "leido_tecnico": True,
        "leido_tecnico_at": eff_iso,
        "no_leidas_fallas": resumen["no_leidas_fallas"],
        "no_leidas_total": resumen["no_leidas_total"],
        "resumen": resumen,
    }


@router.post(
    "/marcar-todas-leidas",
    summary="Marcar todas las observaciones propias del técnico como leídas",
)
async def post_marcar_todas_leidas(
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    propias = await _listar_auditorias_propias_async(db, current_user)
    pend_ids = [
        int(item["id"])
        for item in propias
        if item.get("id") is not None and not bool(item.get("leido_tecnico"))
    ]
    now_dt = ahora_mexico_naive()
    for aid in pend_ids:
        await db.execute(
            """
            UPDATE auditoria_pdf_kpi
            SET leido_tecnico = TRUE,
                leido_tecnico_at = COALESCE(leido_tecnico_at, $2)
            WHERE id = $1
            """,
            aid,
            now_dt,
        )
    return {
        "ok": True,
        "actualizadas": len(pend_ids),
        "no_leidas_fallas": 0,
        "no_leidas_total": 0,
        "leido_tecnico_at": now_dt.isoformat(),
    }


@router.get(
    "/pdf/{origen}/{folio:path}",
    summary="Descargar PDF en solo lectura de un documento auditado del técnico actual",
)
async def get_pdf_solo_lectura_tecnico(
    origen: str,
    folio: str,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    await asegurar_tabla_auditoria_kpi_async(db)
    orig_norm = str(origen or "ORDEN").strip().upper()
    fol_clean = normalizar_folio_param(folio)
    if not fol_clean:
        raise HTTPException(status_code=400, detail="Folio obligatorio.")

    uid = id_tecnico_de(current_user)
    unombre = str(current_user.get("nombre_completo") or current_user.get("nombre") or "").strip()

    aud_row = await db.fetchrow(
        """
        SELECT tecnico_id, COALESCE(tecnico_nombre, '') AS tecnico_nombre
        FROM auditoria_pdf_kpi
        WHERE UPPER(TRIM(origen)) = $1 AND UPPER(TRIM(folio)) = UPPER(TRIM($2))
        LIMIT 1
        """,
        orig_norm,
        fol_clean,
    )
    allowed = bool(aud_row and pertenece_auditoria_a_tecnico(dict(aud_row), uid, unombre))

    if not allowed:
        if orig_norm == "INFORME" or fol_clean.upper().startswith("INF-") or (fol_clean.upper().startswith("P") and fol_clean[1:].isdigit()):
            doc_row = await db.fetchrow(
                """
                SELECT tecnico_id, COALESCE(tecnico_nombre, '') AS tecnico_nombre
                FROM informes_servicio
                WHERE UPPER(TRIM(numero_informe)) = UPPER(TRIM($1))
                LIMIT 1
                """,
                fol_clean,
            )
        else:
            doc_row = await db.fetchrow(
                """
                SELECT id_tecnico AS tecnico_id, COALESCE(tecnico, '') AS tecnico_nombre
                FROM ordenes_servicio
                WHERE UPPER(TRIM(folio_os)) = UPPER(TRIM($1))
                LIMIT 1
                """,
                fol_clean,
            )
        allowed = bool(doc_row and pertenece_auditoria_a_tecnico(dict(doc_row), uid, unombre))

    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="No tienes permiso para visualizar el PDF de otro técnico.",
        )

    no_cache = {"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0", "Pragma": "no-cache"}
    pdf_bytes = await resolver_pdf_auditoria_async(db, orig_norm, fol_clean)
    return Response(content=pdf_bytes, media_type="application/pdf", headers=no_cache)
