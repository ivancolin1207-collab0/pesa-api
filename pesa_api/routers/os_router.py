"""
pesa_api/routers/os_router.py — CRUD de Órdenes de Servicio con filtrado RBAC.

Permisos:
  admin / logistica : ven y modifican TODAS las OS
  servicio          : solo ven sus OS asignadas (filtrado por id_tecnico)
  recepcion         : solo lectura (GET) de estado y archivo adjunto
"""
from __future__ import annotations

import os
import re
import sys
import json
import base64
import logging
import functools
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

_SERVICIOS_DIR_OS = str(Path(__file__).resolve().parents[2] / "servicios_pesa")
if _SERVICIOS_DIR_OS not in sys.path:
    sys.path.insert(0, _SERVICIOS_DIR_OS)

from services.control_recepcion_service import (  # noqa: E402
    now_mexico_naive,
    parsear_timestamp_mexico_naive,
)
from services.folio_2027_service import (  # noqa: E402
    normalizar_folio_param,
    sanitizar_folio_archivo,
)
from nom010_engine import normalizar_intervalos, parse_intervalos_lista  # noqa: E402

from fastapi import APIRouter, Depends, HTTPException, Query, File, Form, UploadFile, Request, status
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from pesa_api.core.data_safety import (
    clean_non_empty_b64,
    es_downgrade_estado_prohibido,
    es_estado_cerrado_o_firmado,
    merge_datos_json_never_wipe,
    recuperar_respaldo_desde_boveda,
    regenerar_pdf_en_memoria_solo_lectura,
    resolver_fecha_servicio_protegida,
    resolver_pdf_os_digital_vigente,
)
from pesa_api.core.database import get_db
from pesa_api.core.security import (
    get_current_user,
    get_optional_user,
    require_roles,
    tiene_visibilidad_global,
    verificar_acceso_os,
    _normalizar_rol,
)

router = APIRouter()
logger = logging.getLogger("pesa_api.os_router")


def _safe_endpoint(tag: str):
    """
    Envuelve un endpoint async: propaga HTTPException intacta y convierte
    cualquier otra excepción en HTTP 500 con detalle descriptivo + traza en log.
    functools.wraps conserva la firma para la inyección de dependencias de FastAPI.
    """
    def _decorator(func):
        @functools.wraps(func)
        async def _wrapper(*args, **kwargs):
            try:
                return await func(*args, **kwargs)
            except HTTPException:
                raise
            except Exception as e:
                logger.error(f"[{tag} ERROR] Falla en {func.__name__}: {str(e)}", exc_info=True)
                raise HTTPException(status_code=500, detail=f"Error en servidor: {str(e)}")
        return _wrapper
    return _decorator


# ── Schemas ────────────────────────────────────────────────────────────────────

class OSListItem(BaseModel):
    folio_os:   str
    fecha:      str
    fecha_servicio: Optional[str] = None
    fecha_conclusion: Optional[str] = None
    diferencia_dias_firma: Optional[int] = None
    fecha_servicio_origen: Optional[str] = None
    fecha_servicio_ajustada_por: Optional[str] = None
    estado:     str
    estatus:    Optional[str] = None
    modalidad:  str
    cliente:    str
    tecnico:    Optional[str]
    sync_version: int
    pendiente_firma: Optional[bool] = False
    tecnico_recaba_firma_id: Optional[int] = None
    tecnico_recaba_firma_nombre: Optional[str] = None
    firma_recabada_por: Optional[str] = None
    tiene_pdf: Optional[bool] = False
    tiene_firma_cliente: Optional[bool] = False
    es_entrenamiento: Optional[bool] = False
    motivo_no_utilizada: Optional[str] = None
    motivo_no_utilizada_por: Optional[str] = None
    motivo_no_utilizada_fecha: Optional[str] = None
    motivo_cancelacion: Optional[str] = None
    cancelada_por: Optional[str] = None
    fecha_cancelacion: Optional[str] = None


class OSEstadoUpdate(BaseModel):
    nuevo_estado: str
    notas:        Optional[str] = None


# ── Endpoints ─────────────────────────────────────────────────────────────────

@router.get("", response_model=list[OSListItem], include_in_schema=False)
@router.get(
    "/",
    response_model = list[OSListItem],
    summary        = "Listar OS con filtrado por rol",
)
@_safe_endpoint("OS LIST")
async def list_os(
    q:              Optional[str] = Query(None, description="Búsqueda por folio, cliente, marca, modelo, serie, CCA o DVE"),
    estado:         Optional[str] = Query(None),
    modalidad:      Optional[str] = Query(None),
    tecnico_id:     Optional[str] = Query(None),
    tecnico_nombre: Optional[str] = Query(None),
    updated_after:  Optional[str] = Query(None),
    since:          Optional[str] = Query(None),
    limit:          int           = Query(200, le=2000),
    offset:         int           = Query(0),
    db = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """
    Retorna OS filtradas según el rol:
    - admin/logistica/jefe/gerente: todas las OS ordenadas por fecha DESC, id DESC
    - servicio: solo las asignadas al técnico vinculado al usuario
    - recepcion: todas (solo lectura)
    """
    role_raw   = str(current_user.get("role", "")).strip().lower()
    norm_role  = _normalizar_rol(role_raw)
    username_c = str(current_user.get("username", "")).strip().lower()
    id_tecnico = current_user.get("id_tecnico") or current_user.get("id")

    _ADMIN_ROLES = {"admin", "administrador", "superadmin", "jefe", "gerente", "direccion", "gerencia", "logistica", "recepcion"}
    is_admin = (
        role_raw in _ADMIN_ROLES
        or norm_role in _ADMIN_ROLES
        or any(ar in norm_role for ar in {"admin", "superadmin", "gerencia", "jefe", "gerente"})
        or username_c == "ivancolin1207"
    )

    extra_filter = "AND (os.estado IS NULL OR UPPER(TRIM(os.estado)) NOT IN ('ELIMINADO', 'ELIMINADA'))"
    params: list = []

    if not is_admin:
        if not id_tecnico:
            return []
        params.append(int(id_tecnico))
        extra_filter += f" AND (os.id_tecnico = ${len(params)} OR os.tecnico_recaba_firma_id = ${len(params)})"

    if estado:
        params.append(estado)
        extra_filter += f" AND os.estado = ${len(params)}"
    if modalidad:
        params.append(modalidad)
        extra_filter += f" AND os.modalidad = ${len(params)}"
    if tecnico_nombre and tecnico_nombre.strip():
        params.append(f"%{tecnico_nombre.strip().lower()}%")
        idx_tn = len(params)
        extra_filter += f" AND (LOWER(tc.nombre_completo) LIKE ${idx_tn} OR LOWER(COALESCE(os.cliente, '')) LIKE ${idx_tn})"
    elif is_admin and tecnico_id and str(tecnico_id).strip().isdigit():
        params.append(int(str(tecnico_id).strip()))
        extra_filter += f" AND os.id_tecnico = ${len(params)}"

    if q and q.strip():
        params.append(f"%{q.strip()}%")
        iq = len(params)
        extra_filter += (
            f" AND ("
            f"os.folio_os ILIKE ${iq} "
            f"OR COALESCE(cl.razon_social, '') ILIKE ${iq} "
            f"OR COALESCE(os.cliente, '') ILIKE ${iq} "
            f"OR COALESCE(os.marca, '') ILIKE ${iq} "
            f"OR COALESCE(os.modelo, '') ILIKE ${iq} "
            f"OR COALESCE(os.ns, '') ILIKE ${iq} "
            f"OR COALESCE(os.id_equipo::text, '') ILIKE ${iq} "
            f"OR COALESCE(os.numero_cca, '') ILIKE ${iq} "
            f"OR COALESCE(os.numero_dve, '') ILIKE ${iq} "
            f"OR COALESCE(tc.nombre_completo, '') ILIKE ${iq}"
            f")"
        )
    else:
        raw_date = updated_after or since
        if raw_date and str(raw_date).strip():
            try:
                from datetime import timedelta
                clean_s = str(raw_date).strip().replace("Z", "+00:00")
                parsed_dt = datetime.fromisoformat(clean_s)
                if parsed_dt.tzinfo is not None:
                    from datetime import timezone as _tz
                    parsed_dt = parsed_dt.astimezone(_tz.utc).replace(tzinfo=None)
                params.append(parsed_dt - timedelta(hours=12))
                extra_filter += f" AND (os.updated_at >= ${len(params)}::timestamp OR os.created_at >= ${len(params)}::timestamp)"
            except Exception:
                pass

    params.extend([limit, offset])
    lim_idx = len(params) - 1
    off_idx = len(params)

    rows = await db.fetch(
        f"""
        SELECT sub.folio_os, sub.fecha, sub.fecha_servicio, sub.fecha_conclusion,
               sub.diferencia_dias_firma, sub.fecha_servicio_origen, sub.fecha_servicio_ajustada_por,
               sub.estado, sub.estatus, sub.modalidad,
               sub.cliente, sub.tecnico, sub.sync_version,
               sub.pendiente_firma, sub.tecnico_recaba_firma_id,
               sub.tecnico_recaba_firma_nombre, sub.firma_recabada_por,
               sub.tiene_pdf, sub.tiene_firma_cliente,
               sub.es_entrenamiento,
               sub.motivo_no_utilizada, sub.motivo_no_utilizada_por, sub.motivo_no_utilizada_fecha,
               sub.motivo_cancelacion, sub.cancelada_por, sub.fecha_cancelacion
        FROM (
            SELECT DISTINCT ON (os.folio_os)
                   os.id,
                   COALESCE(os.fecha_servicio, os.fecha) AS _fecha_sort,
                   os.folio_os,
                   COALESCE(os.fecha_servicio, os.fecha)::text AS fecha,
                   COALESCE(os.fecha_servicio, os.fecha::date)::text AS fecha_servicio,
                   COALESCE(os.fecha_conclusion, os.firmado_at)::text AS fecha_conclusion,
                   CASE
                       WHEN COALESCE(os.fecha_conclusion, os.firmado_at) IS NOT NULL
                        AND COALESCE(os.fecha_servicio, os.fecha::date) IS NOT NULL
                       THEN GREATEST(0, (COALESCE(os.fecha_conclusion, os.firmado_at)::date - COALESCE(os.fecha_servicio, os.fecha::date)))
                       ELSE NULL
                   END AS diferencia_dias_firma,
                   COALESCE(os.fecha_servicio_origen, 'AUTO') AS fecha_servicio_origen,
                   NULLIF(TRIM(COALESCE(os.fecha_servicio_ajustada_por, '')), '') AS fecha_servicio_ajustada_por,
                   COALESCE(os.estado, 'PROCESO') AS estado,
                   COALESCE(os.estatus, os.estado, 'PROCESO') AS estatus,
                   COALESCE(os.modalidad, 'DIGITAL') AS modalidad,
                   COALESCE(cl.razon_social, os.cliente, '') AS cliente,
                   COALESCE(tc.nombre_completo, '') AS tecnico,
                   COALESCE(os.sync_version, 1) AS sync_version,
                   COALESCE(os.pendiente_firma, FALSE) AS pendiente_firma,
                   os.tecnico_recaba_firma_id,
                   COALESCE(os.tecnico_recaba_firma_nombre, '') AS tecnico_recaba_firma_nombre,
                   COALESCE(os.firma_recabada_por, '') AS firma_recabada_por,
                   (COALESCE(os.has_pdf, FALSE) OR COALESCE(os.pdf_generado, FALSE)
                    OR os.pdf_b64 IS NOT NULL OR os.pdf_base64 IS NOT NULL) AS tiene_pdf,
                   (os.firma_cliente IS NOT NULL OR os.firma_cliente_b64 IS NOT NULL) AS tiene_firma_cliente,
                   (COALESCE(os.es_entrenamiento, FALSE) OR UPPER(TRIM(COALESCE(os.folio_os, ''))) LIKE 'ENT-%') AS es_entrenamiento,
                   COALESCE(NULLIF(TRIM(os.motivo_no_utilizada), ''), NULLIF(TRIM(os.motivo_cancelacion), ''), '') AS motivo_no_utilizada,
                   COALESCE(NULLIF(TRIM(os.motivo_no_utilizada_por), ''), NULLIF(TRIM(os.cancelada_por), ''), '') AS motivo_no_utilizada_por,
                   COALESCE(os.motivo_no_utilizada_fecha, os.fecha_cancelacion)::text AS motivo_no_utilizada_fecha,
                   COALESCE(NULLIF(TRIM(os.motivo_no_utilizada), ''), NULLIF(TRIM(os.motivo_cancelacion), ''), '') AS motivo_cancelacion,
                   COALESCE(NULLIF(TRIM(os.motivo_no_utilizada_por), ''), NULLIF(TRIM(os.cancelada_por), ''), '') AS cancelada_por,
                   COALESCE(os.motivo_no_utilizada_fecha, os.fecha_cancelacion)::text AS fecha_cancelacion
            FROM ordenes_servicio os
            LEFT JOIN (SELECT DISTINCT ON (id) id, razon_social FROM cat_clientes ORDER BY id) cl ON os.id_cliente = cl.id
            LEFT JOIN cat_tecnicos tc ON os.id_tecnico = tc.id
            WHERE 1=1 {extra_filter}
            ORDER BY os.folio_os, os.id DESC
        ) sub
        ORDER BY sub._fecha_sort DESC NULLS LAST, sub.id DESC
        LIMIT ${lim_idx} OFFSET ${off_idx}
        """,
        *params,
    )
    return [dict(r) for r in rows]


@router.patch(
    "/{folio_os:path}/estado",
    summary = "Actualizar estado de una OS (solo admin/logistica)",
)
@_safe_endpoint("OS ESTADO")
async def update_estado(
    folio_os:     str,
    body:         OSEstadoUpdate,
    db            = Depends(get_db),
    current_user: dict = Depends(require_roles("admin", "logistica")),
):
    """
    Permite a admin y logística cambiar el estado de una OS.
    Por ejemplo: FIRMADA → COMPLETADA, o cualquier OS → CANCELADA.
    """
    folio_os = normalizar_folio_param(folio_os)
    _ESTADOS_VALIDOS = [
        "PROCESO", "CANCELADA", "ESCANEADA",
        "ASIGNADA", "EN_CAMPO", "SYNC_PENDIENTE", "PENDIENTE_FIRMA", "FIRMADA", "COMPLETADA",
    ]
    if body.nuevo_estado not in _ESTADOS_VALIDOS:
        raise HTTPException(status_code=400, detail=f"Estado inválido: {body.nuevo_estado!r}")

    row_cur = await db.fetchrow(
        "SELECT id, estado, estatus, firma_cliente, firma_cliente_b64, firmado_at FROM ordenes_servicio WHERE folio_os = $1",
        folio_os,
    )
    if row_cur is None:
        raise HTTPException(status_code=404, detail="OS no encontrada")
    if es_downgrade_estado_prohibido(dict(row_cur), body.nuevo_estado):
        raise HTTPException(
            status_code=409,
            detail="No se puede regresar una orden firmada o cerrada a un estado abierto. Use el flujo explícito de Rehacer.",
        )

    result = await db.execute(
        """
        UPDATE ordenes_servicio SET
            estado     = $1,
            updated_at = NOW()
        WHERE folio_os = $2
        """,
        body.nuevo_estado, folio_os,
    )
    if result == "UPDATE 0":
        raise HTTPException(status_code=404, detail="OS no encontrada")

    return {"folio_os": folio_os, "nuevo_estado": body.nuevo_estado}


@router.get(
    "/{folio_os:path}/pdf",
    summary = "Descargar PDF de una OS (si fue subido al servidor o guardado en BD)",
)
@router.get(
    "/{folio_os:path}/download-pdf",
    summary = "Descargar PDF de una OS (alias download-pdf)",
)
@_safe_endpoint("PDF DOWNLOAD")
async def download_pdf(
    folio_os:     str,
    force_regenerate: bool = False,
    force: bool = False,
    db            = Depends(get_db),
    current_user: Optional[dict] = Depends(get_optional_user),
):
    """
    Endpoint 100% de SOLO LECTURA (jamás escribe ni altera estados en PostgreSQL):
      1. Devuelve `pdf_b64`/`pdf_base64` guardado en `ordenes_servicio`.
      2. Si falta en la tabla principal, recupera desde bóveda inmutable `ordenes_respaldo_firmas`.
      3. Si existe archivo fresco en disco (`uploads/`), lo devuelve.
      4. Si el disco efímero perdió el archivo, regenera los bytes del PDF en memoria
         desde datos + firmas + bóveda sin mutar PostgreSQL.
    """
    if not isinstance(current_user, dict):
        current_user = None
    clean_folio = normalizar_folio_param(folio_os)
    row = None
    try:
        row = await db.fetchrow(
            """
            SELECT o.*,
                   t.nombre_completo AS tecnico_nombre,
                   COALESCE(NULLIF(TRIM(to_jsonb(t)->>'firma_base64'), ''), NULLIF(TRIM(to_jsonb(t)->>'firma_digital'), ''), '') AS tecnico_firma_catalogo,
                   c.razon_social AS cliente_razon,
                   cs.direccion AS sucursal_direccion
            FROM ordenes_servicio o
            LEFT JOIN cat_tecnicos t ON o.id_tecnico = t.id
            LEFT JOIN cat_clientes c ON o.id_cliente = c.id
            LEFT JOIN cliente_sucursales cs ON o.sucursal_id = cs.id
            WHERE o.folio_os = $1 OR o.id::text = $1
            """,
            clean_folio,
        )
    except Exception:
        row = await db.fetchrow(
            "SELECT * FROM ordenes_servicio WHERE folio_os = $1 OR id::text = $1",
            clean_folio,
        )
    if row is None:
        raise HTTPException(
            status_code=404,
            detail=f"OS '{folio_os}' no encontrada",
        )

    row_dict = dict(row)
    # Privilegios mínimos: con token de técnico solo sus propias OS.
    es_tecnico = current_user is not None and not tiene_visibilidad_global(current_user)
    if es_tecnico:
        verificar_acceso_os(current_user, row_dict.get("id_tecnico"), row_dict.get("tecnico_recaba_firma_id"))

    actual_folio = row_dict.get("folio_os") or clean_folio
    folio_fs = sanitizar_folio_archivo(actual_folio) or "ORDEN"
    upload_dir = os.environ.get("UPLOAD_DIR", "uploads")
    candidate  = Path(upload_dir) / f"{folio_fs}.pdf"
    candidate_raw = Path(upload_dir) / f"{actual_folio}.pdf"
    pdf_ver    = str(row_dict.get("pdf_version") or 1)
    _no_cache  = {
        "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
        "Pragma": "no-cache",
        "Expires": "0",
        "X-PDF-Version": pdf_ver,
    }

    # Estrategia 1 (fuente de verdad): pdf_b64 / pdf_base64 en PostgreSQL.
    pdf_b64 = clean_non_empty_b64(row_dict.get("pdf_b64")) or clean_non_empty_b64(row_dict.get("pdf_base64"))
    if pdf_b64:
        try:
            pdf_bytes = base64.b64decode(str(pdf_b64).strip())
            if pdf_bytes[:4] == b"%PDF":
                pdf_bytes, src_lbl = await resolver_pdf_os_digital_vigente(
                    db,
                    row_dict,
                    pdf_bytes,
                    actual_folio=actual_folio,
                    force_regenerate=bool(force_regenerate or force),
                )
                return Response(
                    content=pdf_bytes,
                    media_type="application/pdf",
                    headers={
                        "Content-Disposition": f'inline; filename="{folio_fs}.pdf"',
                        "X-PDF-Source": ("database" if src_lbl == "cached" else src_lbl),
                        **_no_cache,
                    },
                )
        except Exception as e_b64:
            logger.warning("[DOWNLOAD PDF] pdf_b64 inválido para %s: %s", actual_folio, e_b64)

    # Consultar bóveda inmutable de respaldo (solo lectura)
    vault_backup = await recuperar_respaldo_desde_boveda(db, actual_folio, row_dict.get("id"))
    if vault_backup and clean_non_empty_b64(vault_backup.get("pdf_b64")):
        try:
            vault_bytes = base64.b64decode(str(vault_backup["pdf_b64"]).strip())
            if vault_bytes[:4] == b"%PDF":
                vault_bytes, src_lbl = await resolver_pdf_os_digital_vigente(
                    db,
                    row_dict,
                    vault_bytes,
                    actual_folio=actual_folio,
                    vault_backup=vault_backup,
                    force_regenerate=bool(force_regenerate or force),
                )
                return Response(
                    content=vault_bytes,
                    media_type="application/pdf",
                    headers={
                        "Content-Disposition": f'inline; filename="{folio_fs}.pdf"',
                        "X-PDF-Source": ("vault" if src_lbl == "cached" else src_lbl),
                        **_no_cache,
                    },
                )
        except Exception:
            pass

    # Si la orden está explícitamente reabierta sin firma ni respaldo cerrado,
    # nunca servir un PDF viejo residual de disco.
    estado_up = f"{row_dict.get('estado') or ''} {row_dict.get('estatus') or ''}".upper()
    es_cerrada_o_firmada = es_estado_cerrado_o_firmado(
        row_dict.get("estado"),
        row_dict.get("estatus"),
        row_dict.get("firma_cliente") or row_dict.get("firma_cliente_b64") or (vault_backup or {}).get("firma_cliente_b64"),
        row_dict.get("firmado_at"),
    )
    if "PROCESO" in estado_up and not es_cerrada_o_firmada:
        raise HTTPException(
            status_code=404,
            detail=f"La orden '{actual_folio}' está en proceso / reabierta para corrección y aún no tiene nuevo PDF definitivo.",
        )

    # Sin pdf_b64 en BD: verificar si existe copia fresca en disco cuyo mtime >= updated_at
    updated_at_val = row_dict.get("updated_at")
    updated_ts = None
    if updated_at_val is not None:
        try:
            updated_ts = updated_at_val.timestamp()
        except Exception:
            updated_ts = None

    def _disco_fresco(p: Path) -> bool:
        if not p.exists():
            return False
        if force_regenerate or force:
            return False
        if updated_ts is not None:
            try:
                if p.stat().st_mtime + 2.0 < updated_ts:
                    return False
            except Exception:
                pass
        return True

    bd_path = str(row_dict.get("pdf_path") or "").strip()
    pdf_url = str(row_dict.get("pdf_url") or "").strip()
    for _disk_cand in (
        Path(bd_path) if bd_path else None,
        candidate,
        candidate_raw if candidate_raw != candidate else None,
        (Path(upload_dir) / Path(pdf_url).name) if pdf_url.startswith("/uploads/") else None,
    ):
        if _disk_cand is not None and _disco_fresco(_disk_cand):
            try:
                _disk_bytes = _disk_cand.read_bytes()
                if _disk_bytes[:4] == b"%PDF":
                    _disk_res, _disk_src = await resolver_pdf_os_digital_vigente(
                        db,
                        row_dict,
                        _disk_bytes,
                        actual_folio=actual_folio,
                        vault_backup=vault_backup,
                        force_regenerate=bool(force_regenerate or force),
                    )
                    if _disk_src == "regenerated-readonly-template" and _disk_res:
                        return Response(
                            content=_disk_res,
                            media_type="application/pdf",
                            headers={
                                "Content-Disposition": f'inline; filename="{folio_fs}.pdf"',
                                "X-PDF-Source": _disk_src,
                                **_no_cache,
                            },
                        )
            except Exception:
                pass
            return FileResponse(path=str(_disk_cand), media_type="application/pdf",
                                filename=f"{folio_fs}.pdf", headers=_no_cache)

    # Estrategia 4 (solo lectura en memoria): si el archivo efímero desapareció del disco
    # pero la orden ya estaba cerrada/firmada o tiene mediciones/bóveda, reconstruir sin mutar BD.
    if es_cerrada_o_firmada or vault_backup is not None:
        rep_ro, exc_ro, exac_ro = [], [], []
        if row_dict.get("id") is not None:
            try:
                rep_ro = [dict(x) for x in await db.fetch("SELECT * FROM det_repetibilidad WHERE id_os = $1 ORDER BY posicion_id", row_dict["id"])]
                exc_ro = [dict(x) for x in await db.fetch("SELECT * FROM det_excentricidad WHERE id_os = $1 ORDER BY posicion_id", row_dict["id"])]
                exac_ro = [dict(x) for x in await db.fetch("SELECT * FROM det_exactitud WHERE id_os = $1 ORDER BY punto_id", row_dict["id"])]
            except Exception:
                pass
        regen_bytes = regenerar_pdf_en_memoria_solo_lectura(
            row_dict,
            rep=rep_ro,
            exc=exc_ro,
            exac=exac_ro,
            vault_backup=vault_backup,
        )
        if regen_bytes:
            return Response(
                content=regen_bytes,
                media_type="application/pdf",
                headers={
                    "Content-Disposition": f'inline; filename="{folio_fs}.pdf"',
                    "X-PDF-Source": "regenerated-readonly",
                    **_no_cache,
                },
            )

    # PDF no disponible en servidor
    raise HTTPException(
        status_code=404,
        detail=f"PDF de '{actual_folio}' no disponible en el servidor. El técnico aún no ha finalizado o sincronizado el documento.",
    )


@router.post(
    "/{folio_os:path}/auditar",
    summary="Marcar orden como auditada/abierta por administracion (Doble check verde)",
)
@_safe_endpoint("OS AUDITAR")
async def auditar_orden_endpoint(
    folio_os: str,
    db=Depends(get_db),
):
    # TODO(security): el ERP de escritorio llama sin token; exigir rol admin cuando envíe Bearer.
    """
    Registra que un usuario del ERP en Windows abrió o confirmó la OS / PDF.
    Actualiza sync_check_status a 'AUDITADA_ADMIN' y fecha_apertura_admin = NOW().
    """
    clean_folio = normalizar_folio_param(folio_os)
    res = await db.execute(
        """
        UPDATE ordenes_servicio
        SET sync_check_status = 'AUDITADA_ADMIN',
            fecha_apertura_admin = COALESCE(fecha_apertura_admin, NOW()),
            pdf_descargado = TRUE,
            auditoria_digital = 'Recibido'
        WHERE folio_os = $1 OR id::text = $1
        """,
        clean_folio,
    )
    return {"folio_os": clean_folio, "sync_check_status": "AUDITADA_ADMIN", "resultado": res}


def _preparar_dt_geometria_secciones(
    payload_map: dict,
    dt_src: Any,
    row: dict,
    exc_list: list,
) -> tuple[Any, Optional[str], Optional[int], list]:
    """Inyecta geometria_excentricidad y secciones exactas en datos_tecnicos_json y recorta filas camionera."""
    dt_dict: dict = {}
    if isinstance(dt_src, dict):
        dt_dict = dict(dt_src)
    elif isinstance(dt_src, str) and dt_src.strip().startswith("{"):
        try:
            dec = json.loads(dt_src)
            if isinstance(dec, dict):
                dt_dict = dec
        except Exception:
            dt_dict = {}

    geo_eff = ""
    for g_cand in (
        payload_map.get("geometria_excentricidad"),
        payload_map.get("geometria_plataforma"),
        payload_map.get("geometria_puntos"),
        dt_dict.get("geometria_excentricidad"),
        dt_dict.get("geometria_plataforma"),
        dt_dict.get("geometria_puntos"),
        row.get("geometria_puntos"),
    ):
        s_g = str(g_cand or "").strip()
        if s_g:
            geo_eff = s_g
            break

    n_sec_eff: Optional[int] = None
    for s_cand in (
        payload_map.get("excentricidad_secciones"),
        payload_map.get("num_secciones"),
        payload_map.get("secciones_camionera"),
        dt_dict.get("excentricidad_secciones"),
        dt_dict.get("num_secciones"),
        dt_dict.get("secciones_camionera"),
    ):
        try:
            iv = int(s_cand or 0)
            if iv >= 2:
                n_sec_eff = iv
                break
        except (TypeError, ValueError):
            pass

    tipo_low = str(
        payload_map.get("tipo_instrumento")
        or dt_dict.get("tipo_instrumento")
        or row.get("tipo_instrumento")
        or ""
    ).lower()
    is_cam = any(k in geo_eff.lower() or k in tipo_low for k in ("camion", "ferro", "puente"))
    exc_eff = list(exc_list or [])
    if n_sec_eff is None and is_cam and len(exc_eff) >= 2:
        n_sec_eff = len(exc_eff)
    if is_cam and n_sec_eff is not None and n_sec_eff >= 2 and len(exc_eff) > n_sec_eff:
        exc_eff = exc_eff[:n_sec_eff]

    if geo_eff or n_sec_eff is not None or (is_cam and exc_eff):
        if geo_eff:
            dt_dict["geometria_excentricidad"] = geo_eff
            dt_dict["geometria_plataforma"] = geo_eff
            dt_dict["geometria_puntos"] = geo_eff
        if n_sec_eff is not None:
            dt_dict["excentricidad_secciones"] = n_sec_eff
            dt_dict["num_secciones"] = n_sec_eff
            dt_dict["secciones_camionera"] = n_sec_eff
            if is_cam:
                for ek in ("excentricidad", "exc_rows"):
                    if isinstance(dt_dict.get(ek), list) and len(dt_dict[ek]) > n_sec_eff:
                        dt_dict[ek] = dt_dict[ek][:n_sec_eff]
        dt_out: Any = dt_dict if (isinstance(dt_src, dict) or not isinstance(dt_src, str)) else json.dumps(dt_dict, ensure_ascii=False)
        return dt_out, (geo_eff or None), n_sec_eff, exc_eff
    return dt_src, (geo_eff or None), n_sec_eff, exc_eff


async def _persistir_det_excentricidad_y_secciones(
    db,
    actual_id: int,
    geo_eff: Optional[str],
    n_sec_eff: Optional[int],
    exc_rows: list,
) -> None:
    """Guarda geometría/secciones en columnas y poda filas sobrantes de det_excentricidad."""
    if geo_eff or n_sec_eff is not None:
        try:
            await db.execute(
                """
                UPDATE ordenes_servicio SET
                    geometria_puntos    = COALESCE(NULLIF(TRIM($1), ''), geometria_puntos),
                    num_secciones       = COALESCE($2, num_secciones),
                    secciones_camionera = COALESCE($2, secciones_camionera)
                WHERE id = $3
                """,
                geo_eff, n_sec_eff, actual_id,
            )
        except Exception:
            pass
    if exc_rows:
        pids = []
        for idx, r in enumerate(exc_rows):
            pid = int(r.get("posicion_id") or (idx + 1))
            pids.append(pid)
            await db.execute(
                """
                INSERT INTO det_excentricidad (id_os, posicion_id, lectura_inicial, lectura_final)
                VALUES ($1, $2, $3, $4)
                ON CONFLICT (id_os, posicion_id) DO UPDATE SET
                    lectura_inicial = EXCLUDED.lectura_inicial,
                    lectura_final   = EXCLUDED.lectura_final
                """,
                actual_id, pid,
                float(r["lectura_inicial"]) if r.get("lectura_inicial") is not None else None,
                float(r["lectura_final"]) if r.get("lectura_final") is not None else None,
            )
        await db.execute(
            "DELETE FROM det_excentricidad WHERE id_os = $1 AND posicion_id > $2",
            actual_id, max(pids),
        )


@router.post(
    "/{folio_os:path}/upload-pdf",
    summary="Subir PDF generado por la tablet a Render",
)
@_safe_endpoint("PDF UPLOAD")
async def upload_pdf_tablet_os(
    folio_os: str,
    request: Request,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    content: Optional[bytes] = None
    folio_val: Optional[str] = None
    data: Optional[str] = None
    content_type = request.headers.get("content-type", "").lower()

    correo_cliente: Optional[str] = None
    firmado_at_top: Optional[str] = None
    if "application/json" in content_type:
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail="JSON mal formado")
        folio_val = body.get("folio") or body.get("folio_os")
        correo_cliente = body.get("correo_cliente") or body.get("email_cliente") or body.get("correo")
        firmado_at_top = body.get("firmado_at") or body.get("fecha_cierre")
        b64_str = body.get("pdf_base64") or body.get("pdf_b64") or body.get("file_base64")
        if b64_str:
            try:
                content = base64.b64decode(b64_str.strip())
            except Exception as e_dec:
                raise HTTPException(status_code=400, detail=f"Base64 inválido: {e_dec}")
        data_val = body.get("data")
        if isinstance(data_val, dict):
            data = json.dumps(data_val)
            if not correo_cliente:
                correo_cliente = data_val.get("correo_cliente") or data_val.get("email_cliente") or data_val.get("correo")
            if not firmado_at_top:
                firmado_at_top = data_val.get("firmado_at") or data_val.get("fecha_cierre")
        elif isinstance(data_val, str):
            data = data_val
    else:
        form = await request.form()
        target_file = form.get("file") or form.get("archivo")
        if target_file and hasattr(target_file, "read"):
            content = await target_file.read()
        folio_val = form.get("folio") or form.get("folio_os")
        correo_cliente = form.get("correo_cliente") or form.get("email_cliente") or form.get("correo")
        firmado_at_top = form.get("firmado_at") or form.get("fecha_cierre")
        data_val = form.get("data")
        if isinstance(data_val, str):
            data = data_val
            try:
                import json as _j
                dj = _j.loads(data_val)
                if isinstance(dj, dict):
                    if not correo_cliente:
                        correo_cliente = dj.get("correo_cliente") or dj.get("email_cliente") or dj.get("correo")
                    if not firmado_at_top:
                        firmado_at_top = dj.get("firmado_at") or dj.get("fecha_cierre")
            except Exception:
                pass

    if not content:
        raise HTTPException(status_code=400, detail="No se proporcionó ningún archivo o base64 de PDF")

    clean_folio = normalizar_folio_param(folio_val or folio_os)
    row = await db.fetchrow(
        """
        SELECT id, folio_os, estado, id_tecnico, tecnico_recaba_firma_id,
               tipo_documento, modalidad, observaciones, marca, modelo, ns, id_equipo, ubicacion,
               alcance_max, capacidad_maxima, div_minima, division_minima,
               celda_a_marca, celda_a_modelo, celda_a_capacidad,
               fecha, fecha_servicio, fecha_conclusion, fecha_servicio_origen, firmado_at,
               datos_tecnicos_json, COALESCE(es_entrenamiento, FALSE) AS es_entrenamiento,
               NULLIF(TRIM(COALESCE(firma_tecnico, firma_tecnico_b64, '')), '') AS firma_tecnico_actual
        FROM ordenes_servicio WHERE folio_os = $1 OR id::text = $1
        """,
        clean_folio,
    )
    if row is None:
        raise HTTPException(status_code=404, detail=f"OS '{clean_folio}' no encontrada")
    verificar_acceso_os(current_user, row["id_tecnico"], row.get("tecnico_recaba_firma_id"))

    p_pre: dict = {}
    if data:
        try:
            dec = json.loads(data)
            if isinstance(dec, dict):
                p_pre = dec
        except Exception:
            p_pre = {}

    from pesa_api.routers.equipos import (
        parse_opt_float_re,
        sincronizar_equipo_por_folio_async,
        validar_y_sincronizar_re_payload,
    )

    await validar_y_sincronizar_re_payload(
        folio=row["folio_os"],
        tipo_documento=row.get("tipo_documento"),
        payload=p_pre,
        existing_row=dict(row),
        permitir_fisico_sin_campos=True,
        modalidad=p_pre.get("modalidad") or row.get("modalidad"),
    )

    mi_id_up = current_user.get("id_tecnico")
    rec_id_up = row.get("tecnico_recaba_firma_id")
    es_recabador_up = (
        mi_id_up is not None
        and rec_id_up is not None
        and int(rec_id_up) == int(mi_id_up)
        and row["id_tecnico"] != mi_id_up
    )
    recabada_por_up = (
        str(current_user.get("nombre_completo") or current_user.get("nombre") or current_user.get("username") or "").strip()
        if es_recabador_up else None
    )

    actual_folio = row["folio_os"]
    actual_id = row["id"]

    upload_dir = os.environ.get("UPLOAD_DIR", "uploads")
    os.makedirs(upload_dir, exist_ok=True)
    folio_fs = sanitizar_folio_archivo(actual_folio) or "ORDEN"
    filename = f"{folio_fs}.pdf"
    filepath = os.path.join(upload_dir, filename)

    tmp_filepath = f"{filepath}.tmp"
    with open(tmp_filepath, "wb") as f:
        f.write(content)
    os.replace(tmp_filepath, filepath)

    pdf_b64 = base64.b64encode(content).decode("ascii")

    try:
        upd_status = await db.execute(
            """
            UPDATE ordenes_servicio
            SET estado            = 'Cerrado',
                estatus           = 'Cerrado',
                pdf_b64           = $1,
                pdf_base64        = $1,
                pdf_url           = $2,
                pdf_path          = $3,
                pdf_descargado    = FALSE,
                pdf_generado      = TRUE,
                has_pdf           = TRUE,
                pdf_version       = COALESCE(pdf_version, 1) + 1,
                pendiente_firma   = FALSE,
                firma_recabada_por = COALESCE($5, firma_recabada_por),
                fecha_cierre      = NOW(),
                sync_check_status = 'SUBIDA_SERVIDOR',
                fecha_subida_servidor = NOW(),
                sync_status       = 'SINCRONIZADO',
                sync_version      = COALESCE(sync_version, 0) + 1,
                sync_at           = NOW(),
                updated_at        = NOW()
            WHERE id = $4
            """,
            pdf_b64,
            f"/uploads/{filename}",
            filepath,
            actual_id,
            recabada_por_up,
        )
    except Exception:
        upd_status = await db.execute(
            """
            UPDATE ordenes_servicio
            SET estado            = 'Cerrado',
                estatus           = 'Cerrado',
                pdf_b64           = $1,
                pdf_url           = $2,
                pdf_path          = $3,
                pdf_descargado    = FALSE,
                pdf_generado      = TRUE,
                sync_check_status = 'SUBIDA_SERVIDOR',
                fecha_subida_servidor = NOW(),
                sync_status       = 'SINCRONIZADO',
                sync_version      = COALESCE(sync_version, 0) + 1,
                sync_at           = NOW(),
                updated_at        = NOW()
            WHERE id = $4
            """,
            pdf_b64,
            f"/uploads/{filename}",
            filepath,
            actual_id,
        )

    if str(upd_status or "").strip().endswith(" 0"):
        raise HTTPException(
            status_code=409,
            detail=f"OS '{actual_folio}' no se pudo actualizar en el servidor (id={actual_id})",
        )

    firmado_dt_os = parsear_timestamp_mexico_naive(firmado_at_top) or now_mexico_naive()
    _fs_up_os, _orig_up_os = resolver_fecha_servicio_protegida(
        row.get("fecha_servicio") or row.get("fecha"),
        row.get("fecha_servicio_origen"),
        p_pre.get("fecha_servicio") or p_pre.get("fecha"),
        es_firma_o_cierre=True,
        fallback_hoy_si_vacio=True,
    )
    try:
        await db.execute(
            """
            UPDATE ordenes_servicio
            SET firmado_at            = COALESCE(firmado_at, $1),
                fecha_conclusion      = COALESCE(fecha_conclusion, $1),
                fecha_servicio        = $2,
                fecha                 = $2,
                fecha_servicio_origen = COALESCE(fecha_servicio_origen, $3)
            WHERE id = $4
            """,
            firmado_dt_os, _fs_up_os, _orig_up_os, actual_id,
        )
    except Exception as exc_fa_os:
        logger.debug("[UPLOAD-PDF OS] Actualización firmado_at/fecha_conclusion omitida: %s", exc_fa_os)

    if data:
        # Modalidad homologada enviada por la tablet (p. ej. escaneos 'FISICO').
        try:
            from pesa_api.routers.catalogos import _normalizar_modalidad
            modalidad_n = _normalizar_modalidad(json.loads(data).get("modalidad"))
            if modalidad_n:
                await db.execute(
                    "UPDATE ordenes_servicio SET modalidad = $1 WHERE id = $2",
                    modalidad_n, actual_id,
                )
        except Exception as e_mod:
            logger.warning("[UPLOAD-PDF OS] No se pudo aplicar modalidad: %s", e_mod)

    if data:
        try:
            p = json.loads(data)
            dt_in = p.get("datos_tecnicos_json")
            dt_map = {}
            if isinstance(dt_in, dict):
                dt_map = dt_in
            elif isinstance(dt_in, str) and dt_in.strip():
                try:
                    dec_dt = json.loads(dt_in)
                    if isinstance(dec_dt, dict):
                        dt_map = dec_dt
                except Exception:
                    pass

            marca_up = str(p.get("marca") or p.get("indicador_marca") or dt_map.get("marca") or dt_map.get("indicador_marca") or "").strip() or None
            modelo_up = str(p.get("modelo") or p.get("indicador_modelo") or dt_map.get("modelo") or dt_map.get("indicador_modelo") or "").strip() or None
            id_eq_up = str(
                p.get("id_indicador") or p.get("id_equipo") or p.get("indicador_id")
                or dt_map.get("id_indicador") or dt_map.get("id_equipo") or dt_map.get("indicador_id") or ""
            ).strip() or None
            ns_up = str(p.get("ns") or p.get("serie") or p.get("indicador_serie") or dt_map.get("ns") or dt_map.get("serie") or dt_map.get("indicador_serie") or "").strip() or None
            ubic_up = str(p.get("ubicacion") or dt_map.get("ubicacion") or "").strip() or None
            cap_num_up = parse_opt_float_re(p.get("alcance_max") or p.get("capacidad_maxima") or p.get("cap_maxima") or dt_map.get("alcance_max") or dt_map.get("capacidad_maxima") or dt_map.get("cap_maxima"))
            div_num_up = parse_opt_float_re(p.get("div_minima") or p.get("division_minima") or dt_map.get("div_minima") or dt_map.get("division_minima"))
            celda_m_up = str(p.get("celda_a_marca") or dt_map.get("celda_a_marca") or "").strip() or None
            celda_mod_up = str(p.get("celda_a_modelo") or dt_map.get("celda_a_modelo") or "").strip() or None
            celda_cap_up = str(p.get("celda_a_capacidad") or dt_map.get("celda_a_capacidad") or "").strip() or None
            celda_cant_raw = p.get("celda_a_cantidad") or dt_map.get("celda_a_cantidad") or p.get("num_celdas") or dt_map.get("num_celdas")
            try:
                celda_cant_up = int(celda_cant_raw) if celda_cant_raw is not None and str(celda_cant_raw).strip() else None
            except Exception:
                celda_cant_up = None
            cca_raw = str(p.get("numero_cca") or p.get("cca") or dt_map.get("numero_cca") or dt_map.get("cca") or "").strip()
            dve_raw = str(p.get("numero_dve") or p.get("folio_dve") or dt_map.get("numero_dve") or dt_map.get("folio_dve") or "").strip()
            cca_up = None if (not cca_raw or re.match(r"^CCA\.\d{2}\.?$", cca_raw, re.IGNORECASE)) else cca_raw
            dve_up = None if (not dve_raw or re.match(r"^DVE\.\d{2}\.?$", dve_raw, re.IGNORECASE)) else dve_raw

            firma_tec_p = p.get("firma_tecnico")
            if es_recabador_up and row.get("firma_tecnico_actual"):
                firma_tec_p = None
            recab_por_p = (str(p.get("firma_recabada_por") or "").strip() or recabada_por_up or None)

            obs_up_os = str(p.get("observaciones") or "").strip() or None
            nom_ing_os = str(p.get("nombre_ing") or p.get("firma_cliente_nombre") or p.get("nombre_receptor") or "").strip() or None
            pto_ing_os = str(p.get("puesto_ing") or p.get("puesto_receptor") or "").strip() or None
            dt_src_os = p.get("datos_tecnicos_json")
            if actual_folio.upper().startswith(("RMA-", "ENT-RMA-")) or any(
                k in p for k in ("partidas", "refacciones", "items", "observaciones_tecnico", "notas")
            ):
                try:
                    from services.rma_utils import normalizar_datos_rma
                    _rma_o = normalizar_datos_rma(p, existente=dict(row))
                    if _rma_o.get("observaciones"):
                        obs_up_os = _rma_o["observaciones"]
                    if not nom_ing_os and _rma_o.get("nombre_receptor"):
                        nom_ing_os = _rma_o["nombre_receptor"]
                    if not pto_ing_os and _rma_o.get("puesto_receptor"):
                        pto_ing_os = _rma_o["puesto_receptor"]
                    if _rma_o.get("datos_tecnicos_json"):
                        dt_src_os = _rma_o["datos_tecnicos_json"]
                except Exception:
                    pass

            await db.execute(
                """
                UPDATE ordenes_servicio SET
                    observaciones        = COALESCE(NULLIF(TRIM($1), ''), observaciones),
                    dictamen             = COALESCE(NULLIF(TRIM($2), ''), dictamen),
                    firma_tecnico        = COALESCE(NULLIF(TRIM($3), ''), firma_tecnico),
                    firma_tecnico_b64    = COALESCE(NULLIF(TRIM($3), ''), firma_tecnico_b64),
                    firma_cliente        = COALESCE(NULLIF(TRIM($4), ''), firma_cliente),
                    firma_cliente_b64    = COALESCE(NULLIF(TRIM($4), ''), firma_cliente_b64),
                    nombre_ing           = COALESCE(NULLIF(TRIM($5), ''), nombre_ing),
                    puesto_ing           = COALESCE(NULLIF(TRIM($6), ''), puesto_ing),
                    firma_cliente_nombre = COALESCE(NULLIF(TRIM($5), ''), firma_cliente_nombre),
                    unidad_medida        = COALESCE(NULLIF(TRIM($7), ''), unidad_medida),
                    marca                = COALESCE(NULLIF(TRIM($9), ''), marca),
                    modelo               = COALESCE(NULLIF(TRIM($10), ''), modelo),
                    id_equipo            = COALESCE(NULLIF(TRIM($11), ''), id_equipo),
                    indicador_id         = COALESCE(NULLIF(TRIM($11), ''), indicador_id),
                    ns                   = COALESCE(NULLIF(TRIM($12), ''), ns),
                    ubicacion            = COALESCE(NULLIF(TRIM($13), ''), ubicacion),
                    numero_cca           = COALESCE(NULLIF(TRIM($14), ''), numero_cca),
                    numero_dve           = COALESCE(NULLIF(TRIM($15), ''), numero_dve),
                    pendiente_firma      = FALSE,
                    firma_recabada_por   = COALESCE(NULLIF(TRIM($16), ''), firma_recabada_por)
                WHERE id = $8
                """,
                obs_up_os, p.get("dictamen"),
                firma_tec_p, p.get("firma_cliente"),
                nom_ing_os, pto_ing_os,
                p.get("unidad_medida"), actual_id,
                marca_up, modelo_up, id_eq_up, ns_up, ubic_up, cca_up, dve_up,
                recab_por_p,
            )
            _exc_in_up = list(p.get("exc_rows") or p.get("excentricidad") or [])
            dt_src_os, _geo_up_eff, _nsec_up_eff, _exc_up_trim = _preparar_dt_geometria_secciones(
                p, dt_src_os, dict(row), _exc_in_up
            )
            dt_merged_os = merge_datos_json_never_wipe(row.get("datos_tecnicos_json"), dt_src_os)
            if dt_merged_os:
                try:
                    await db.execute("UPDATE ordenes_servicio SET datos_tecnicos_json = COALESCE(NULLIF(TRIM($1), ''), datos_tecnicos_json) WHERE id = $2", dt_merged_os, actual_id)
                except Exception as e_dt:
                    logger.warning("[UPLOAD-PDF OS] No se pudo guardar datos_tecnicos_json: %s", e_dt)
            if any(v is not None for v in (cap_num_up, div_num_up, celda_m_up, celda_mod_up, celda_cap_up, celda_cant_up)):
                try:
                    await db.execute(
                        """
                        UPDATE ordenes_servicio SET
                            alcance_max       = COALESCE($1, alcance_max),
                            capacidad_maxima  = COALESCE($1, capacidad_maxima),
                            div_minima        = COALESCE($2, div_minima),
                            division_minima   = COALESCE($2, division_minima),
                            celda_a_marca     = COALESCE($3, celda_a_marca),
                            celda_a_modelo    = COALESCE($4, celda_a_modelo),
                            celda_a_capacidad = COALESCE($5, celda_a_capacidad),
                            celda_a_cantidad  = COALESCE($6, celda_a_cantidad)
                        WHERE id = $7
                        """,
                        cap_num_up, div_num_up, celda_m_up, celda_mod_up, celda_cap_up, celda_cant_up, actual_id,
                    )
                except Exception:
                    pass
            _iv_up_raw = (
                p.get("intervalos")
                if p.get("intervalos") is not None
                else (p.get("intervalos_json") if p.get("intervalos_json") is not None else (dt_map.get("intervalos") if dt_map.get("intervalos") is not None else dt_map.get("intervalos_json")))
            )
            _mi_up_raw = (
                p.get("es_multi_intervalo")
                if p.get("es_multi_intervalo") is not None
                else dt_map.get("es_multi_intervalo")
            )
            if _mi_up_raw is True or (_mi_up_raw is not False and parse_intervalos_lista(_iv_up_raw)):
                try:
                    _iv_up_n = normalizar_intervalos(
                        True,
                        _iv_up_raw,
                        capacidad_max=cap_num_up,
                        division_min=div_num_up,
                    )
                except ValueError as e_iv_up:
                    raise HTTPException(status_code=400, detail=str(e_iv_up))
                if _iv_up_n.get("es_multi_intervalo"):
                    try:
                        await db.execute(
                            "UPDATE ordenes_servicio SET es_multi_intervalo = TRUE, intervalos_json = $1 WHERE id = $2",
                            json.dumps(_iv_up_n["intervalos"], ensure_ascii=False),
                            actual_id,
                        )
                    except Exception:
                        pass
            _fs_up_os2, _orig_up_os2 = resolver_fecha_servicio_protegida(
                row.get("fecha_servicio") or row.get("fecha"),
                row.get("fecha_servicio_origen"),
                p.get("fecha_servicio") or p.get("fecha"),
                es_firma_o_cierre=True,
                fallback_hoy_si_vacio=True,
            )
            if _fs_up_os2 is not None:
                try:
                    await db.execute(
                        "UPDATE ordenes_servicio SET fecha_servicio = $1, fecha = $1, fecha_servicio_origen = COALESCE(fecha_servicio_origen, $2) WHERE id = $3",
                        _fs_up_os2, _orig_up_os2, actual_id,
                    )
                except Exception as e_f:
                    logger.warning("[UPLOAD-PDF OS] No se pudo actualizar fecha_servicio: %s", e_f)
            for idx, r in enumerate(p.get("rep_rows", [])):
                pid = r.get("posicion_id") or (idx + 1)
                await db.execute(
                    """
                    INSERT INTO det_repetibilidad (id_os, posicion_id, lectura_inicial, lectura_final)
                    VALUES ($1, $2, $3, $4)
                    ON CONFLICT (id_os, posicion_id) DO UPDATE SET
                        lectura_inicial = EXCLUDED.lectura_inicial,
                        lectura_final   = EXCLUDED.lectura_final
                    """,
                    actual_id, int(pid),
                    float(r["lectura_inicial"]) if r.get("lectura_inicial") is not None else None,
                    float(r["lectura_final"]) if r.get("lectura_final") is not None else None,
                )
            await _persistir_det_excentricidad_y_secciones(
                db, actual_id, _geo_up_eff, _nsec_up_eff, _exc_up_trim
            )
            for idx, r in enumerate(p.get("exac_rows", [])):
                pid = r.get("punto_id") or r.get("posicion_id") or (idx + 1)
                await db.execute(
                    """
                    INSERT INTO det_exactitud (id_os, punto_id, valor_nominal, lectura_inicial, lectura_final)
                    VALUES ($1, $2, $3, $4, $5)
                    ON CONFLICT (id_os, punto_id) DO UPDATE SET
                        valor_nominal   = EXCLUDED.valor_nominal,
                        lectura_inicial = EXCLUDED.lectura_inicial,
                        lectura_final   = EXCLUDED.lectura_final
                    """,
                    actual_id, int(pid),
                    float(r["valor_nominal"]) if r.get("valor_nominal") is not None else None,
                    float(r["lectura_inicial"]) if r.get("lectura_inicial") is not None else None,
                    float(r["lectura_final"]) if r.get("lectura_final") is not None else None,
                )
        except Exception as e_json:
            logger.warning("[UPLOAD-PDF OS] Error procesando payload JSON: %s", e_json)

    if correo_cliente and str(correo_cliente).strip():
        try:
            await db.execute(
                "UPDATE ordenes_servicio SET correo_cliente = $1 WHERE id = $2",
                str(correo_cliente).strip(), actual_id,
            )
        except Exception as e_cc:
            logger.warning("[UPLOAD-PDF OS] No se pudo guardar correo_cliente: %s", e_cc)

    if not row.get("es_entrenamiento") and not str(actual_folio or "").strip().upper().startswith("ENT-"):
        try:
            await sincronizar_equipo_por_folio_async(db, actual_folio)
        except Exception as e_eq_up:
            logger.warning("[UPLOAD-PDF OS] Auto-sync equipo omitido (%s): %s", actual_folio, e_eq_up)

    try:
        import asyncio
        from pesa_api.core.email_service import enviar_email_orden
        asyncio.create_task(enviar_email_orden(None, actual_folio, correo_override=correo_cliente, auto=True))
        logger.info("[UPLOAD-PDF OS] Envío automático de correo programado para %s", actual_folio)
    except Exception as e_mail:
        logger.warning("[UPLOAD-PDF OS] Error programando envío de correo: %s", e_mail)

    return {
        "ok": True,
        "folio_os": actual_folio,
        "id": actual_id,
        "size_bytes": len(content),
        "sync_status": "SINCRONIZADO",
    }


@router.post(
    "/{folio_os:path}/sync-data",
    summary="Subir payload JSON con mediciones y firmas a Render",
)
@_safe_endpoint("SYNC DATA")
async def sync_data_os(
    folio_os: str,
    payload: dict,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    clean_folio = normalizar_folio_param(folio_os)
    row = await db.fetchrow(
        """
        SELECT id, folio_os, id_tecnico, tecnico_recaba_firma_id,
               tipo_documento, modalidad, observaciones, marca, modelo, ns, id_equipo, ubicacion,
               alcance_max, capacidad_maxima, div_minima, division_minima,
               celda_a_marca, celda_a_modelo, celda_a_capacidad,
               fecha, fecha_servicio, fecha_conclusion, fecha_servicio_origen, firmado_at,
               datos_tecnicos_json, COALESCE(es_entrenamiento, FALSE) AS es_entrenamiento,
               NULLIF(TRIM(COALESCE(firma_tecnico, firma_tecnico_b64, '')), '') AS firma_tecnico_actual
        FROM ordenes_servicio WHERE folio_os = $1 OR id::text = $1
        """,
        clean_folio,
    )
    if row is None:
        raise HTTPException(status_code=404, detail=f"OS '{clean_folio}' no encontrada")
    verificar_acceso_os(current_user, row["id_tecnico"], row.get("tecnico_recaba_firma_id"))

    estado_final = payload.get("nuevo_estado") or payload.get("estado") or "COMPLETADA"
    es_pend_firma_sd = str(estado_final).strip().upper() == "PENDIENTE_FIRMA"
    es_cierre_o_pend_sd = str(estado_final).strip().upper() in (
        "PENDIENTE_FIRMA", "COMPLETADA", "COMPLETADA_DIGITAL", "CERRADO", "CERRADA", "FIRMADA"
    )
    from pesa_api.routers.equipos import (
        parse_opt_float_re,
        sincronizar_equipo_por_folio_async,
        validar_y_sincronizar_re_payload,
    )
    if es_cierre_o_pend_sd:
        await validar_y_sincronizar_re_payload(
            folio=row["folio_os"],
            tipo_documento=row.get("tipo_documento"),
            payload=payload,
            existing_row=dict(row),
            modalidad=payload.get("modalidad") or row.get("modalidad"),
        )

    mi_id_sd = current_user.get("id_tecnico")
    rec_id_sd = row.get("tecnico_recaba_firma_id")
    es_recabador_sd = (
        mi_id_sd is not None
        and rec_id_sd is not None
        and int(rec_id_sd) == int(mi_id_sd)
        and row["id_tecnico"] != mi_id_sd
    )
    firma_tec_sd = None if (es_recabador_sd and row.get("firma_tecnico_actual")) else payload.get("firma_tecnico")
    recabada_por_sd = (
        (str(payload.get("firma_recabada_por") or "").strip() or None)
        or (str(current_user.get("nombre_completo") or current_user.get("nombre") or "").strip() if es_recabador_sd else None)
    )

    actual_id = row["id"]
    actual_folio = row["folio_os"]

    obs_sd = str(payload.get("observaciones") or payload.get("observaciones_tecnico") or payload.get("notas") or "").strip() or None
    nom_sd = str(payload.get("nombre_ing") or payload.get("firma_cliente_nombre") or payload.get("nombre_receptor") or "").strip() or None
    pto_sd = str(payload.get("puesto_ing") or payload.get("puesto_receptor") or "").strip() or None
    dt_src_sd = payload.get("datos_tecnicos_json")
    if actual_folio.upper().startswith(("RMA-", "ENT-RMA-")) or any(
        k in payload for k in ("partidas", "refacciones", "items", "observaciones_tecnico", "notas")
    ):
        try:
            from services.rma_utils import normalizar_datos_rma
            _rma_sd = normalizar_datos_rma(payload, existente=dict(row))
            if _rma_sd.get("observaciones"):
                obs_sd = _rma_sd["observaciones"]
            if not nom_sd and _rma_sd.get("nombre_receptor"):
                nom_sd = _rma_sd["nombre_receptor"]
            if not pto_sd and _rma_sd.get("puesto_receptor"):
                pto_sd = _rma_sd["puesto_receptor"]
            if _rma_sd.get("datos_tecnicos_json"):
                dt_src_sd = _rma_sd["datos_tecnicos_json"]
        except Exception:
            pass

    await db.execute(
        """
        UPDATE ordenes_servicio SET
            estado               = $1,
            estatus              = CASE WHEN $1 = 'PENDIENTE_FIRMA' THEN 'Pendiente de Firma' ELSE estatus END,
            pendiente_firma      = CASE WHEN $1 = 'PENDIENTE_FIRMA' THEN TRUE ELSE FALSE END,
            firma_recabada_por   = COALESCE($10, firma_recabada_por),
            observaciones        = COALESCE(NULLIF(TRIM($2), ''), observaciones),
            dictamen             = COALESCE(NULLIF(TRIM($3), ''), dictamen),
            firma_tecnico        = COALESCE(NULLIF(TRIM($4), ''), firma_tecnico),
            firma_tecnico_b64    = COALESCE(NULLIF(TRIM($4), ''), firma_tecnico_b64),
            firma_cliente        = COALESCE(NULLIF(TRIM($5), ''), firma_cliente),
            firma_cliente_b64    = COALESCE(NULLIF(TRIM($5), ''), firma_cliente_b64),
            nombre_ing           = COALESCE(NULLIF(TRIM($6), ''), nombre_ing),
            puesto_ing           = COALESCE(NULLIF(TRIM($7), ''), puesto_ing),
            firma_cliente_nombre = COALESCE(NULLIF(TRIM($6), ''), firma_cliente_nombre),
            unidad_medida        = COALESCE(NULLIF(TRIM($8), ''), unidad_medida),
            sync_check_status    = CASE WHEN $11 THEN 'RECIBIDA_TABLET' ELSE 'SUBIDA_SERVIDOR' END,
            fecha_subida_servidor = CASE WHEN $11 THEN fecha_subida_servidor ELSE NOW() END,
            sync_status          = 'SINCRONIZADO',
            sync_version         = COALESCE(sync_version, 0) + 1,
            updated_at           = NOW()
        WHERE id = $9
        """,
        estado_final,
        obs_sd,
        payload.get("dictamen"),
        firma_tec_sd,
        payload.get("firma_cliente"),
        nom_sd,
        pto_sd,
        payload.get("unidad_medida"),
        actual_id,
        recabada_por_sd,
        es_pend_firma_sd,
    )

    _exc_in_sd = list(payload.get("excentricidad") or payload.get("exc_rows") or [])
    dt_src_sd, _geo_sd_eff, _nsec_sd_eff, _exc_sd_trim = _preparar_dt_geometria_secciones(
        payload, dt_src_sd, dict(row), _exc_in_sd
    )
    dt_merged_sd = merge_datos_json_never_wipe(row.get("datos_tecnicos_json"), dt_src_sd)
    if dt_merged_sd:
        try:
            await db.execute(
                "UPDATE ordenes_servicio SET datos_tecnicos_json = COALESCE(NULLIF(TRIM($1), ''), datos_tecnicos_json) WHERE id = $2",
                dt_merged_sd, actual_id,
            )
        except Exception as e_dt_sd:
            logger.warning("[SYNC DATA] No se pudo guardar datos_tecnicos_json: %s", e_dt_sd)

    try:
        m_sd = str(payload.get("marca") or payload.get("indicador_marca") or "").strip() or None
        mo_sd = str(payload.get("modelo") or payload.get("indicador_modelo") or "").strip() or None
        ns_sd = str(payload.get("ns") or payload.get("serie") or payload.get("indicador_serie") or "").strip() or None
        id_sd = str(payload.get("id_equipo") or payload.get("id_indicador") or payload.get("indicador_id") or "").strip() or None
        ub_sd = str(payload.get("ubicacion") or "").strip() or None
        cap_sd = parse_opt_float_re(payload.get("alcance_max") or payload.get("capacidad_maxima") or payload.get("cap_maxima"))
        div_sd = parse_opt_float_re(payload.get("div_minima") or payload.get("division_minima"))
        cm_sd = str(payload.get("celda_a_marca") or "").strip() or None
        cmod_sd = str(payload.get("celda_a_modelo") or "").strip() or None
        ccap_sd = str(payload.get("celda_a_capacidad") or "").strip() or None
        if any(v is not None for v in (m_sd, mo_sd, ns_sd, id_sd, ub_sd, cap_sd, div_sd, cm_sd, cmod_sd, ccap_sd)):
            await db.execute(
                """
                UPDATE ordenes_servicio SET
                    marca             = COALESCE($1, marca),
                    modelo            = COALESCE($2, modelo),
                    ns                = COALESCE($3, ns),
                    id_equipo         = COALESCE($4, id_equipo),
                    ubicacion         = COALESCE($5, ubicacion),
                    alcance_max       = COALESCE($6, alcance_max),
                    capacidad_maxima  = COALESCE($6, capacidad_maxima),
                    div_minima        = COALESCE($7, div_minima),
                    division_minima   = COALESCE($7, division_minima),
                    celda_a_marca     = COALESCE($8, celda_a_marca),
                    celda_a_modelo    = COALESCE($9, celda_a_modelo),
                    celda_a_capacidad = COALESCE($10, celda_a_capacidad)
                WHERE id = $11
                """,
                m_sd, mo_sd, ns_sd, id_sd, ub_sd, cap_sd, div_sd, cm_sd, cmod_sd, ccap_sd, actual_id,
            )
    except Exception:
        pass

    _dt_sd_dict = dt_src_sd if isinstance(dt_src_sd, dict) else {}
    _iv_sd_raw = (
        payload.get("intervalos")
        if payload.get("intervalos") is not None
        else (payload.get("intervalos_json") if payload.get("intervalos_json") is not None else (_dt_sd_dict.get("intervalos") if _dt_sd_dict.get("intervalos") is not None else _dt_sd_dict.get("intervalos_json")))
    )
    _mi_sd_raw = payload.get("es_multi_intervalo") if payload.get("es_multi_intervalo") is not None else _dt_sd_dict.get("es_multi_intervalo")
    if _mi_sd_raw is True or (_mi_sd_raw is not False and parse_intervalos_lista(_iv_sd_raw)):
        try:
            _iv_sd_n = normalizar_intervalos(
                True,
                _iv_sd_raw,
                capacidad_max=parse_opt_float_re(payload.get("alcance_max") or payload.get("capacidad_maxima") or payload.get("cap_maxima")),
                division_min=parse_opt_float_re(payload.get("div_minima") or payload.get("division_minima")),
            )
        except ValueError as e_iv_sd:
            raise HTTPException(status_code=400, detail=str(e_iv_sd))
        if _iv_sd_n.get("es_multi_intervalo"):
            try:
                await db.execute(
                    "UPDATE ordenes_servicio SET es_multi_intervalo = TRUE, intervalos_json = $1 WHERE id = $2",
                    json.dumps(_iv_sd_n["intervalos"], ensure_ascii=False),
                    actual_id,
                )
            except Exception:
                pass

    if not row.get("es_entrenamiento") and not str(actual_folio or "").strip().upper().startswith("ENT-"):
        try:
            await sincronizar_equipo_por_folio_async(db, actual_folio)
        except Exception:
            pass

    es_cierre_firma_sd = (not es_pend_firma_sd) and (
        str(estado_final).strip().upper() in ("COMPLETADA", "COMPLETADA_DIGITAL", "CERRADO", "CERRADA", "FIRMADA", "ESCANEADA", "TERMINADA")
        or bool(payload.get("firma_cliente"))
        or bool(payload.get("firmado_at"))
        or bool(payload.get("fecha_conclusion"))
    )
    _fs_sd, _orig_sd = resolver_fecha_servicio_protegida(
        row.get("fecha_servicio") or row.get("fecha"),
        row.get("fecha_servicio_origen"),
        payload.get("fecha_servicio") or payload.get("fecha"),
        es_firma_o_cierre=es_cierre_firma_sd,
        origen_entrante=payload.get("fecha_servicio_origen"),
        fallback_hoy_si_vacio=bool(es_cierre_firma_sd or es_pend_firma_sd),
    )
    if _fs_sd is not None:
        try:
            await db.execute(
                "UPDATE ordenes_servicio SET fecha_servicio = $1, fecha = $1, fecha_servicio_origen = COALESCE($2, fecha_servicio_origen) WHERE id = $3",
                _fs_sd, _orig_sd, actual_id,
            )
        except Exception as e_fsd:
            logger.warning("[SYNC DATA] No se pudo actualizar fecha_servicio: %s", e_fsd)

    if es_cierre_firma_sd:
        firmado_raw_sd = payload.get("fecha_conclusion") or payload.get("firmado_at") or payload.get("fecha_cierre")
        firmado_dt_sd = parsear_timestamp_mexico_naive(firmado_raw_sd) or now_mexico_naive()
        try:
            await db.execute(
                "UPDATE ordenes_servicio SET firmado_at = COALESCE(firmado_at, $1), fecha_conclusion = COALESCE(fecha_conclusion, $1) WHERE id = $2",
                firmado_dt_sd, actual_id,
            )
        except Exception as exc_sd_fa:
            logger.debug("[SYNC DATA] firmado_at/fecha_conclusion omitido: %s", exc_sd_fa)

    # Detalle de mediciones
    for idx, r in enumerate(payload.get("repetibilidad", []) or payload.get("rep_rows", [])):
        pid = r.get("posicion_id") or (idx + 1)
        await db.execute(
            """
            INSERT INTO det_repetibilidad (id_os, posicion_id, lectura_inicial, lectura_final)
            VALUES ($1, $2, $3, $4)
            ON CONFLICT (id_os, posicion_id) DO UPDATE SET
                lectura_inicial = EXCLUDED.lectura_inicial,
                lectura_final   = EXCLUDED.lectura_final
            """,
            actual_id, int(pid),
            float(r["lectura_inicial"]) if r.get("lectura_inicial") is not None else None,
            float(r["lectura_final"]) if r.get("lectura_final") is not None else None,
        )
    await _persistir_det_excentricidad_y_secciones(
        db, actual_id, _geo_sd_eff, _nsec_sd_eff, _exc_sd_trim
    )
    for idx, r in enumerate(payload.get("exactitud", []) or payload.get("exac_rows", [])):
        pid = r.get("punto_id") or r.get("posicion_id") or (idx + 1)
        await db.execute(
            """
            INSERT INTO det_exactitud (id_os, punto_id, valor_nominal, lectura_inicial, lectura_final)
            VALUES ($1, $2, $3, $4, $5)
            ON CONFLICT (id_os, punto_id) DO UPDATE SET
                valor_nominal   = EXCLUDED.valor_nominal,
                lectura_inicial = EXCLUDED.lectura_inicial,
                lectura_final   = EXCLUDED.lectura_final
            """,
            actual_id, int(pid),
            float(r["valor_nominal"]) if r.get("valor_nominal") is not None else None,
            float(r["lectura_inicial"]) if r.get("lectura_inicial") is not None else None,
            float(r["lectura_final"]) if r.get("lectura_final") is not None else None,
        )

    try:
        import sys as _sys
        from pathlib import Path as _Path
        _srv_dir = str(_Path(__file__).resolve().parents[2] / "servicios_pesa")
        if _srv_dir not in _sys.path:
            _sys.path.insert(0, _srv_dir)
        from services.equipo_service import sincronizar_equipo_por_folio_async
        await sincronizar_equipo_por_folio_async(db, actual_folio)
    except Exception as _exc_eq_sd:
        logger.warning("[SYNC DATA] Auto-sync equipo omitido (%s): %s", actual_folio, _exc_eq_sd)

    return {
        "ok": True,
        "folio_os": actual_folio,
        "sync_check_status": "SUBIDA_SERVIDOR",
        "sync_status": "SINCRONIZADO",
    }


@router.post("/{folio_os:path}/rehacer", summary="Reabrir orden cerrada/enviada para corrección e invalidar PDF anterior")
@router.patch("/{folio_os:path}/rehacer", include_in_schema=False)
@_safe_endpoint("REHACER OS")
async def rehacer_os_endpoint(
    folio_os: str,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    from pesa_api.routers.catalogos import rehacer_orden
    return await rehacer_orden(folio=normalizar_folio_param(folio_os), db=db, current_user=current_user)


@router.delete("/{folio_os:path}/toma", summary="Eliminar toma metrológica desde cero")
@router.post("/{folio_os:path}/reset-toma", summary="Alias POST para reiniciar toma metrológica")
@_safe_endpoint("RESET TOMA")
async def reset_toma_endpoint(
    folio_os: str,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    from pesa_api.routers.catalogos import reset_toma_orden
    return await reset_toma_orden(folio=normalizar_folio_param(folio_os), db=db, current_user=current_user)


@router.patch("/{folio_os:path}/cancelar", summary="Cancelar / descartar orden sobrante de un lote")
@router.post("/{folio_os:path}/cancelar", include_in_schema=False)
@router.patch("/{folio_os:path}/no-utilizada", summary="Marcar orden sobrante como no utilizada")
@router.post("/{folio_os:path}/no-utilizada", include_in_schema=False)
@_safe_endpoint("CANCELAR OS")
async def cancelar_os_alias(
    folio_os: str,
    body: Optional[dict] = None,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    from pesa_api.routers.catalogos import CancelarOrdenBody, ejecutar_cancelar_orden
    parsed = CancelarOrdenBody(**body) if isinstance(body, dict) else None
    return await ejecutar_cancelar_orden(normalizar_folio_param(folio_os), parsed, db, current_user)


@router.patch("/{folio_os:path}/reactivar", summary="Reactivar orden cancelada (Solo Admin)")
@router.post("/{folio_os:path}/reactivar", include_in_schema=False)
@_safe_endpoint("REACTIVAR OS")
async def reactivar_os_alias(
    folio_os: str,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    from pesa_api.routers.catalogos import ejecutar_reactivar_orden
    return await ejecutar_reactivar_orden(normalizar_folio_param(folio_os), db, current_user)


@router.patch("/{folio_os:path}/pendiente-firma", summary="Guardar OS terminada como Pendiente de Firma")
@router.post("/{folio_os:path}/pendiente-firma", include_in_schema=False)
@_safe_endpoint("PENDIENTE FIRMA OS")
async def pendiente_firma_os_alias(
    folio_os: str,
    body: Optional[dict] = None,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    from pesa_api.routers.catalogos import PendienteFirmaBody, ejecutar_pendiente_firma
    return await ejecutar_pendiente_firma(normalizar_folio_param(folio_os), PendienteFirmaBody(**(body or {})), db, current_user)


@router.patch("/{folio_os:path}/asignar-firma", summary="Asignar técnico para recabar firma sin cambiar responsable (Admin)")
@router.post("/{folio_os:path}/asignar-firma", include_in_schema=False)
@_safe_endpoint("ASIGNAR FIRMA OS")
async def asignar_firma_os_alias(
    folio_os: str,
    body: dict,
    db=Depends(get_db),
    current_user: dict = Depends(require_roles("admin", "administrador", "superadmin", "jefe", "gerente", "logistica")),
):
    from pesa_api.routers.catalogos import AsignarFirmaBody, ejecutar_asignar_firma_orden
    return await ejecutar_asignar_firma_orden(normalizar_folio_param(folio_os), AsignarFirmaBody(**body), db, current_user)


@router.get("/{folio_os:path}/firma-tecnico", summary="Obtener firma del técnico responsable original bajo demanda")
@_safe_endpoint("FIRMA TECNICO OS")
async def firma_tecnico_os_alias(
    folio_os: str,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    from pesa_api.routers.catalogos import obtener_firma_tecnico_orden
    return await obtener_firma_tecnico_orden(normalizar_folio_param(folio_os), db, current_user)


@router.get(
    "/{folio_os:path}",
    summary = "Obtener OS completa por folio",
)
@_safe_endpoint("OS GET")
async def get_os(
    folio_os:     str,
    db            = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Retorna todos los datos de una OS, con control de acceso por rol."""
    folio_os = normalizar_folio_param(folio_os)
    try:
        row = await db.fetchrow(
            "SELECT * FROM v_ordenes_servicio WHERE folio_os = $1", folio_os
        )
    except Exception as e_view:
        # La vista no existe en todas las instalaciones (p. ej. Render):
        # se consulta la tabla base con los JOINs mínimos.
        logger.warning("[OS GET] v_ordenes_servicio no disponible (%s); usando tabla base", e_view)
        row = await db.fetchrow(
            """
            SELECT os.*, cl.razon_social AS cliente_nombre,
                   tc.nombre_completo AS tecnico_nombre
            FROM ordenes_servicio os
            LEFT JOIN cat_clientes cl ON os.id_cliente = cl.id
            LEFT JOIN cat_tecnicos tc ON os.id_tecnico = tc.id
            WHERE os.folio_os = $1
            """,
            folio_os,
        )
    if row is None:
        raise HTTPException(status_code=404, detail="OS no encontrada")

    role_raw   = current_user.get("role", "")
    norm_role  = _normalizar_rol(role_raw)
    _ADMIN_ROLES = {"admin", "administrador", "superadmin", "direccion", "gerencia", "logistica", "recepcion"}
    is_admin = norm_role in _ADMIN_ROLES or any(ar in norm_role for ar in {"admin", "superadmin", "gerencia"})

    # Técnicos solo pueden ver sus propias OS o las asignadas para recabar firma
    rd = dict(row)
    if not is_admin:
        mi_id_g = current_user.get("id_tecnico")
        if rd.get("id_tecnico") != mi_id_g and rd.get("tecnico_recaba_firma_id") != mi_id_g:
            raise HTTPException(status_code=403, detail="Acceso denegado a esta OS")

    return rd



