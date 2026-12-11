# -*- coding: utf-8 -*-
"""
pesa_api/routers/admin_alertas_router.py — Endpoints exclusivos ADMIN para
Notificaciones y Centro de Pendientes de Envío ("OS Concluidas sin Enviar").

Autorización estricta:
  - ÚNICAMENTE rol `ADMIN` (`HTTP 403` para TECNICO, RECEPCION, LOGISTICA y otros).
"""
from __future__ import annotations

import asyncio
import html as _html
import logging
import re
import sys
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from pesa_api.core.database import get_db
from pesa_api.core.email_service import (
    _consolidar_orden_correo,
    _ensure_email_columns,
    _enviar_smtp_sync,
    construir_asunto_y_cuerpo_correo,
    normalizar_cc_correo,
    sanear_nombre_cliente,
)
from pesa_api.core.security import require_roles
from pesa_api.routers.control_recepcion import _resolver_pdf_y_meta_folio

_SERVICIOS_DIR = str(Path(__file__).resolve().parents[2] / "servicios_pesa")
if _SERVICIOS_DIR not in sys.path:
    sys.path.insert(0, _SERVICIOS_DIR)

from services.admin_alertas_service import (  # noqa: E402
    DDL_ALERTAS_ENVIO_PG,
    RECEPCION_EMAIL,
    SQL_BACKFILL_ENVIADO_CLIENTE_PG,
    construir_alertas_os_sin_enviar,
    preparar_adjuntos_os_con_auto_zip,
)
from services.control_recepcion_service import now_mexico_naive  # noqa: E402
from services.file_naming import (  # noqa: E402
    construir_nombre_archivo_pdf,
    extraer_cca_anotado,
)

logger = logging.getLogger("pesa_api.admin_alertas")
router = APIRouter()

_ADMIN_ONLY = Depends(require_roles("admin", "administrador"))
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_ddl_alertas_ready = False


async def _asegurar_esquema_alertas(db: Any) -> None:
    global _ddl_alertas_ready
    if _ddl_alertas_ready or db is None:
        return
    try:
        await _ensure_email_columns(db)
    except Exception:
        pass
    for stmt in DDL_ALERTAS_ENVIO_PG:
        try:
            await db.execute(stmt)
        except Exception:
            pass
    try:
        await db.execute(SQL_BACKFILL_ENVIADO_CLIENTE_PG)
    except Exception:
        pass
    _ddl_alertas_ready = True


def _parse_emails(raw: str) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for part in re.split(r"[,;\n]+", str(raw or "")):
        em = part.strip()
        if em and _EMAIL_RE.match(em):
            low = em.lower()
            if low not in seen:
                seen.add(low)
                out.append(em)
    return out


class EnviarAlertasOsBody(BaseModel):
    folios: list[str] = Field(..., min_length=1)
    para: str = Field(..., min_length=3)
    cc_adicional: str = ""
    asunto: str = ""
    mensaje: str = ""


class MarcarExternoAlertasBody(BaseModel):
    folios: list[str] = Field(..., min_length=1)
    nota: str = ""


@router.get(
    "/os-sin-enviar",
    summary="Listar OS y lotes concluidos pendientes de envío por correo (Exclusivo ADMIN)",
)
async def listar_os_concluidas_sin_enviar(
    dias_ventana: int = Query(30, ge=0, le=3650),
    minutos_gracia: int = Query(30, ge=0, le=10080),
    tecnico: str = Query(""),
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    await _asegurar_esquema_alertas(db)

    try:
        raw_rows = await db.fetch(
            """
            SELECT sub.id,
                   sub.folio_os,
                   sub.id_lote,
                   sub.estado,
                   sub.estatus,
                   sub.pendiente_firma,
                   sub.es_entrenamiento,
                   sub.firmado_at,
                   sub.fecha_cierre,
                   sub.updated_at,
                   sub.created_at,
                   sub.fecha,
                   sub.correo_enviado,
                   sub.email_enviado,
                   sub.enviado_cliente_canal,
                   sub.correo_cliente,
                   sub.correo_destino,
                   sub.id_equipo,
                   sub.modelo,
                   sub.numero_cca,
                   sub.numero_dve,
                   sub.datos_tecnicos_json,
                   sub.tiene_pdf,
                   sub.tiene_adjunto,
                   sub.pdf_path,
                   sub.pdf_url,
                   sub.empresa,
                   sub.cliente_email,
                   sub.planta,
                   sub.sucursal_email,
                   sub.tecnico_nombre,
                   sub.tipo_servicio,
                   sub.certificado_bs
            FROM (
                SELECT DISTINCT ON (os.folio_os)
                    os.id,
                    os.folio_os,
                    os.id_lote,
                    os.estado,
                    COALESCE(os.estatus, os.estado) AS estatus,
                    COALESCE(os.pendiente_firma, FALSE) AS pendiente_firma,
                    COALESCE(os.es_entrenamiento, FALSE) AS es_entrenamiento,
                    os.firmado_at,
                    to_jsonb(os)->>'fecha_cierre' AS fecha_cierre,
                    os.updated_at,
                    to_jsonb(os)->>'created_at' AS created_at,
                    os.fecha,
                    COALESCE(os.correo_enviado, FALSE) AS correo_enviado,
                    COALESCE(os.email_enviado, FALSE) AS email_enviado,
                    to_jsonb(os)->>'enviado_cliente_canal' AS enviado_cliente_canal,
                    os.correo_cliente,
                    os.correo_destino,
                    os.id_equipo,
                    os.modelo,
                    os.numero_cca,
                    os.numero_dve,
                    os.datos_tecnicos_json,
                    (COALESCE(os.has_pdf, FALSE) OR COALESCE(os.pdf_generado, FALSE)
                     OR os.pdf_b64 IS NOT NULL OR os.pdf_base64 IS NOT NULL) AS tiene_pdf,
                    EXISTS(SELECT 1 FROM adjuntos_os adj WHERE adj.id_os = os.id) AS tiene_adjunto,
                    os.pdf_path,
                    os.pdf_url,
                    COALESCE(cl.razon_social, os.cliente, 'Sin cliente') AS empresa,
                    cl.email AS cliente_email,
                    COALESCE(cs.nombre_sucursal, cs.direccion, '') AS planta,
                    cs.email AS sucursal_email,
                    COALESCE(tc.nombre_completo, 'Sin asignar') AS tecnico_nombre,
                    COALESCE(ts.nombre, os.tipo_servicio, '') AS tipo_servicio,
                    NULL::text AS certificado_bs
                FROM ordenes_servicio os
                LEFT JOIN (SELECT DISTINCT ON (id) id, razon_social, email FROM cat_clientes ORDER BY id) cl ON os.id_cliente = cl.id
                LEFT JOIN (SELECT DISTINCT ON (id) id, nombre_sucursal, direccion, email FROM cliente_sucursales ORDER BY id) cs ON os.sucursal_id = cs.id
                LEFT JOIN (SELECT DISTINCT ON (id) id, nombre_completo FROM cat_tecnicos ORDER BY id) tc ON os.id_tecnico = tc.id
                LEFT JOIN (SELECT DISTINCT ON (id) id, nombre FROM cat_tipo_servicio ORDER BY id) ts ON os.id_tipo_servicio = ts.id
                WHERE COALESCE(os.es_entrenamiento, FALSE) = FALSE
                  AND UPPER(TRIM(COALESCE(os.folio_os, ''))) NOT LIKE 'ENT-%'
                  AND COALESCE(os.correo_enviado, FALSE) = FALSE
                  AND COALESCE(os.email_enviado, FALSE) = FALSE
                  AND COALESCE(to_jsonb(os)->>'enviado_cliente_canal', '') <> 'EXTERNO'
                ORDER BY os.folio_os, os.id DESC
            ) sub
            ORDER BY COALESCE(sub.firmado_at, sub.updated_at) ASC NULLS LAST
            LIMIT 1000
            """
        )
    except Exception as exc_q:
        # Fallback ultra-seguro si alguna columna opcional difiere en entornos mock/legacy
        logger.warning("[ALERTAS] Query principal falló (%s); usando fallback", exc_q)
        raw_rows = await db.fetch("SELECT * FROM ordenes_servicio LIMIT 1000")

    rows = [dict(r) for r in (raw_rows or [])]
    cr_cert_map: dict[str, str] = {}
    if rows:
        try:
            cr_rows = await db.fetch(
                "SELECT grupo_key, certificado_bs FROM control_recepcion WHERE certificado_bs IS NOT NULL"
            )
            for cr_r in cr_rows or []:
                crd = dict(cr_r)
                gk = str(crd.get("grupo_key") or "").strip()
                cert = str(crd.get("certificado_bs") or "").strip()
                if gk and cert:
                    cr_cert_map[gk] = cert
        except Exception:
            pass
        if cr_cert_map:
            for row_i in rows:
                if not str(row_i.get("certificado_bs") or "").strip():
                    lote_k = str(row_i.get("id_lote") or "").strip()
                    fol_k = str(row_i.get("folio_os") or row_i.get("folio") or "").strip()
                    cert_val = cr_cert_map.get(lote_k) or cr_cert_map.get(fol_k)
                    if cert_val:
                        row_i["certificado_bs"] = cert_val
    lote_ids = sorted({str(r.get("id_lote") or "").strip() for r in rows if str(r.get("id_lote") or "").strip()})
    lote_totales: dict[str, dict[str, int]] = {}
    if lote_ids:
        try:
            lt_rows = await db.fetch(
                """
                SELECT id_lote,
                       COUNT(*)::int AS total,
                       COUNT(*) FILTER (
                           WHERE UPPER(TRIM(COALESCE(estado, ''))) IN ('PROCESO', 'EN_PROCESO', 'ASIGNADA', 'BORRADOR', 'PENDIENTE_FIRMA')
                              OR UPPER(TRIM(COALESCE(estatus, ''))) IN ('PROCESO', 'EN_PROCESO', 'ASIGNADA', 'BORRADOR', 'PENDIENTE_FIRMA')
                              OR COALESCE(pendiente_firma, FALSE) = TRUE
                       )::int AS en_proceso
                FROM ordenes_servicio
                WHERE id_lote = ANY($1::text[])
                  AND COALESCE(es_entrenamiento, FALSE) = FALSE
                  AND UPPER(TRIM(COALESCE(estado, ''))) NOT IN ('CANCELADA', 'CANCELADO', 'NO_UTILIZADA', 'ELIMINADO', 'ELIMINADA')
                GROUP BY id_lote
                """,
                lote_ids,
            )
            for ltr in lt_rows or []:
                ld = dict(ltr)
                lote_totales[str(ld["id_lote"])] = {
                    "total": int(ld.get("total") or 0),
                    "en_proceso": int(ld.get("en_proceso") or 0),
                }
        except Exception:
            pass

    res = construir_alertas_os_sin_enviar(
        rows,
        dias_ventana=dias_ventana,
        minutos_gracia=minutos_gracia,
        tecnico_filtro=tecnico,
        lote_totales=lote_totales,
    )
    res["filtros"] = {
        "dias_ventana": int(dias_ventana),
        "minutos_gracia": int(minutos_gracia),
        "tecnico": str(tecnico or "").strip(),
    }
    return res


@router.post(
    "/os-sin-enviar/enviar",
    summary="Enviar OS o lote pendiente al cliente con CC automático a Recepción (Exclusivo ADMIN)",
)
async def enviar_os_concluida_sin_enviar(
    body: EnviarAlertasOsBody,
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    await _asegurar_esquema_alertas(db)

    folios_clean = list(dict.fromkeys([str(f).strip() for f in (body.folios or []) if str(f or "").strip()]))
    if not folios_clean:
        raise HTTPException(status_code=400, detail="Debes indicar al menos un folio para enviar.")

    para_list = _parse_emails(body.para)
    if not para_list:
        raise HTTPException(status_code=422, detail="Captura al menos un correo válido en 'Para'.")

    cc_extra = _parse_emails(body.cc_adicional)
    cc_str = normalizar_cc_correo(", ".join(cc_extra), es_entrenamiento=False)
    cc_list = _parse_emails(cc_str)
    if RECEPCION_EMAIL not in [c.lower() for c in cc_list]:
        cc_list.append(RECEPCION_EMAIL)
        cc_str = ", ".join(cc_list)

    items_pdf: list[tuple[str, bytes, str]] = []
    ordenes_correo: list[dict[str, Any]] = []
    ccas: list[str] = []
    empresa_main = ""
    servicio_main = ""
    folios_resueltos: list[str] = []

    for f in folios_clean:
        actual_folio, pdf_bytes, ord_meta, recep_meta = await _resolver_pdf_y_meta_folio(db, f)
        if actual_folio is None:
            raise HTTPException(status_code=404, detail=f"Orden '{f}' no encontrada.")
        es_ent = bool(ord_meta.get("es_entrenamiento")) or actual_folio.upper().startswith("ENT-")
        if not es_ent and "es_entrenamiento" not in ord_meta:
            try:
                ent_row = await db.fetchrow(
                    "SELECT COALESCE(es_entrenamiento, FALSE) AS ent FROM ordenes_servicio WHERE UPPER(TRIM(folio_os)) = UPPER(TRIM($1)) LIMIT 1",
                    actual_folio,
                )
                if ent_row and bool(dict(ent_row).get("ent")):
                    es_ent = True
            except Exception:
                pass
        if es_ent:
            raise HTTPException(status_code=400, detail=f"La orden '{actual_folio}' es de Modo Entrenamiento.")
        if not pdf_bytes:
            raise HTTPException(status_code=404, detail=f"El PDF de '{actual_folio}' aún no está disponible.")

        emp_i = sanear_nombre_cliente(ord_meta.get("empresa") or ord_meta.get("cliente") or "")
        if not empresa_main and emp_i:
            empresa_main = emp_i
        srv_i = str(ord_meta.get("tipo_servicio") or "Servicio").strip()
        if not servicio_main and srv_i:
            servicio_main = srv_i

        consolidada = _consolidar_orden_correo(ord_meta, pdf_bytes, folio_fallback=actual_folio)
        ordenes_correo.append(consolidada)

        nombre_pdf = construir_nombre_archivo_pdf(
            ord_meta,
            recep_meta,
            es_lote=len(folios_clean) > 1,
        )
        cca_i = extraer_cca_anotado(ord_meta, recep_meta, es_lote=len(folios_clean) > 1) or ""
        ccas.append(cca_i)
        items_pdf.append((actual_folio, pdf_bytes, nombre_pdf))
        folios_resueltos.append(actual_folio)

    adjuntos, comprimido_zip = preparar_adjuntos_os_con_auto_zip(
        items_pdf,
        empresa=empresa_main or "Cliente",
        servicio=servicio_main or "Servicio",
        ccas=ccas,
    )

    asunto_auto, cuerpo_html, cuerpo_texto, _ = construir_asunto_y_cuerpo_correo(
        ordenes_correo,
        empresa_main or "Cliente",
        es_lote=len(folios_resueltos) > 1,
        solo_recepcion=False,
        es_entrenamiento=False,
    )
    asunto_final = str(body.asunto or "").strip() or asunto_auto
    msg_extra = str(body.mensaje or "").strip()
    if msg_extra:
        msg_html = "<br>".join(_html.escape(line) for line in msg_extra.splitlines())
        cuerpo_html = cuerpo_html.replace(
            "<div style=\"overflow-x: auto;",
            f"<p style=\"font-size: 13.5px; color: #1D1D1F; margin: 0 0 12px 0;\">{msg_html}</p><div style=\"overflow-x: auto;",
            1,
        )
        cuerpo_texto = f"{msg_extra}\n\n{cuerpo_texto}"

    para_txt = ", ".join(para_list)
    try:
        ok_smtp = await asyncio.to_thread(
            _enviar_smtp_sync,
            para_txt,
            cc_str,
            asunto_final,
            cuerpo_html,
            cuerpo_texto,
            adjuntos,
            False,
            True,
        )
    except Exception as exc_smtp:
        logger.error("Error enviando alertas OS por correo Admin (%s): %s", folios_resueltos, exc_smtp, exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Error SMTP al enviar correo: {exc_smtp}",
        )
    if not ok_smtp:
        raise HTTPException(status_code=502, detail="No se pudo completar el envío por SMTP.")

    now_mx = now_mexico_naive()
    actor = str(
        current_user.get("nombre_completo")
        or current_user.get("nombre")
        or current_user.get("username")
        or "Administrador"
    ).strip()

    await db.execute(
        """
        UPDATE ordenes_servicio
        SET correo_enviado        = TRUE,
            email_enviado         = TRUE,
            correo_cliente        = $2,
            correo_destino        = $2,
            correo_cc             = $3,
            fecha_envio_correo    = $4,
            fecha_envio_email     = $4,
            enviado_cliente_at    = $4,
            enviado_cliente_a     = $2,
            enviado_cliente_canal = 'PC_ADMIN',
            enviado_cliente_nota  = COALESCE(NULLIF($5, ''), enviado_cliente_nota),
            sin_correo_cliente    = FALSE,
            updated_at            = NOW()
        WHERE UPPER(TRIM(folio_os)) = ANY($1::text[])
        """,
        [f.upper() for f in folios_resueltos],
        para_txt,
        cc_str,
        now_mx,
        f"Enviado desde Centro de Alertas por {actor}",
    )

    return {
        "ok": True,
        "folios": folios_resueltos,
        "total_adjuntos": len(adjuntos),
        "comprimido_zip": comprimido_zip,
        "archivos": [name for name, _ in adjuntos],
        "para": para_txt,
        "cc": cc_str,
        "asunto": asunto_final,
        "enviado_at": now_mx.strftime("%Y-%m-%d %H:%M"),
        "canal": "PC_ADMIN",
        "enviado_por": actor,
    }


@router.post(
    "/os-sin-enviar/marcar-externo",
    summary="Marcar OS o lote como enviado por canal externo (WhatsApp/Outlook) — Exclusivo ADMIN",
)
async def marcar_os_enviada_externo(
    body: MarcarExternoAlertasBody,
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    await _asegurar_esquema_alertas(db)

    folios_clean = list(dict.fromkeys([str(f).strip() for f in (body.folios or []) if str(f or "").strip()]))
    if not folios_clean:
        raise HTTPException(status_code=400, detail="Debes indicar al menos un folio.")

    now_mx = now_mexico_naive()
    actor = str(
        current_user.get("nombre_completo")
        or current_user.get("nombre")
        or current_user.get("username")
        or "Administrador"
    ).strip()
    nota = str(body.nota or "").strip() or f"Marcado enviado externo por {actor}"

    await db.execute(
        """
        UPDATE ordenes_servicio
        SET correo_enviado        = TRUE,
            email_enviado         = TRUE,
            fecha_envio_correo    = COALESCE(fecha_envio_correo, $2),
            fecha_envio_email     = COALESCE(fecha_envio_email, $2),
            enviado_cliente_at    = $2,
            enviado_cliente_a     = COALESCE(NULLIF(TRIM(correo_destino), ''), NULLIF(TRIM(correo_cliente), ''), 'Enviado externo'),
            enviado_cliente_canal = 'EXTERNO',
            enviado_cliente_nota  = $3,
            updated_at            = NOW()
        WHERE UPPER(TRIM(folio_os)) = ANY($1::text[])
        """,
        [f.upper() for f in folios_clean],
        now_mx,
        nota,
    )

    return {
        "ok": True,
        "folios": folios_clean,
        "canal": "EXTERNO",
        "nota": nota,
        "marcado_at": now_mx.strftime("%Y-%m-%d %H:%M"),
        "marcado_por": actor,
    }
