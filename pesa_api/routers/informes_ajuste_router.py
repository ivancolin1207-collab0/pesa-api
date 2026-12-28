# -*- coding: utf-8 -*-
"""Router FastAPI para Informes de Servicio (Ajuste Metrológico NOM-010-SCFI-1994),
Catálogo Editable de Pesas Patrón (11 juegos precargados) y Firma propia (/usuarios/mi-firma).
"""
from __future__ import annotations

import asyncio
import base64
from contextlib import asynccontextmanager
import logging
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from pesa_api.core.database import get_db
from pesa_api.core.email_service import _enviar_smtp_sync, RECEPCION_EMAIL
from pesa_api.core.security import (
    es_admin,
    es_logistica,
    get_current_user,
    puede_revisar_informe,
)

_SERVICIOS_DIR = str(Path(__file__).resolve().parents[2] / "servicios_pesa")
if _SERVICIOS_DIR not in sys.path:
    sys.path.insert(0, _SERVICIOS_DIR)

from services.informe_ajuste_service import (  # noqa: E402
    DEFAULT_METODO_AJUSTE,
    DEFAULT_NORMA_APLICABLE,
    DEFAULT_TRAZABILIDAD,
    ERROR_PATRONES_OBLIGATORIOS,
    ESTADO_APROBADO,
    ESTADO_APROBADOS_Y_ENVIADOS,
    ESTADO_BORRADOR,
    ESTADO_PENDIENTE_REVISION,
    ESTADO_SIN_INFORME,
    _hidrata_row_informe,
    _json_dumps_safe,
    _json_loads_safe,
    _match_kpi_puesto_en_filas,
    _recalcular_y_normalizar_payload,
    _to_float_opt,
    actualizar_consecutivo_config_async,
    ahora_mexico_naive,
    asegurar_tablas_informes_async,
    backfill_lotes_enviados_async,
    construir_borrador_desde_os,
    construir_cuerpo_correo_informe_html,
    construir_cuerpo_correo_multi_informes_html,
    construir_destinatarios_con_cc_recepcion,
    enviar_correo_multi_informes_smtp_sync,
    es_puesto_generico_firma,
    filtrar_y_unificar_bandeja,
    normalizar_estado_informe,
    obtener_consecutivo_config_async,
    obtener_correo_recepcion,
    parsear_fecha_iso,
    preparar_adjuntos_multi_informes,
    registrar_lote_envio_async,
    reservar_consecutivo_informe_async,
    resolver_puesto_firmante_async,
    sanear_firma_png_b64,
    validar_patrones_para_estado,
)
from services.folio_2027_service import normalizar_folio_param, sanitizar_folio_archivo  # noqa: E402
from informe_ajuste_pdf import generar_pdf_informe_ajuste  # noqa: E402

router = APIRouter()
logger = logging.getLogger("pesa_api.informes_ajuste")


# ─── Schemas ──────────────────────────────────────────────────────────────────
class PatronBody(BaseModel):
    numero_certificado: str
    identificador: str
    descripcion: str
    clase_exactitud: str = "M1 (NOM-EM-020-SE-2020)"
    piezas: Optional[str] = ""
    material: Optional[str] = ""
    activo: bool = True
    vigencia: Optional[str] = None


class InformeAjusteBody(BaseModel):
    numero_informe: Optional[str] = None
    os_id: Optional[int] = None
    folio_os: str
    equipo_id: Optional[int] = None
    cliente_id: Optional[int] = None
    cliente_nombre: str
    cliente_direccion: Optional[str] = ""
    fecha_servicio: Optional[str] = None
    fecha_emision: Optional[str] = None
    fecha_proximo_servicio: Optional[str] = None
    marca: Optional[str] = ""
    modelo: Optional[str] = ""
    numero_serie: Optional[str] = ""
    id_instrumento: Optional[str] = ""
    ubicacion: Optional[str] = ""
    tipo_instrumento: Optional[str] = ""
    capacidad_maxima: Optional[float] = 0
    division_e: Optional[float] = 1
    unidad_medida: Optional[str] = "kg"
    clase_exactitud: Optional[str] = None
    patrones_utilizados: Optional[List[Dict[str, Any]]] = None
    patrones_snapshot: Optional[List[Dict[str, Any]]] = None
    patrones_ids: Optional[List[int]] = None
    metodo_ajuste: Optional[str] = DEFAULT_METODO_AJUSTE
    norma_aplicable: Optional[str] = DEFAULT_NORMA_APLICABLE
    trazabilidad_nota: Optional[str] = DEFAULT_TRAZABILIDAD
    mediciones: Optional[List[Dict[str, Any]]] = None
    repetibilidad: Optional[List[Dict[str, Any]]] = None
    excentricidad: Optional[List[Dict[str, Any]]] = None
    aplica_excentricidad: Optional[bool] = True
    motivo_no_excentricidad: Optional[str] = ""
    excentricidad_icono: Optional[str] = ""
    excentricidad_otro_especificacion: Optional[str] = ""
    forma_excentricidad: Optional[str] = "rectangular"
    aplica_cargas_sustitucion: Optional[bool] = False
    es_multi_intervalo: Optional[bool] = False
    intervalos: Optional[List[Dict[str, Any]]] = None
    intervalos_json: Optional[str] = None
    observaciones: Optional[str] = ""
    dictamen: Optional[str] = None
    tecnico_id: Optional[int] = None
    tecnico_nombre: Optional[str] = ""
    firma_tecnico_b64: Optional[str] = ""
    es_entrenamiento: bool = False
    correo_destino: Optional[str] = ""
    enviar_a_revision: bool = False
    estado: Optional[str] = None


class DevolverCorreccionBody(BaseModel):
    nota: str = Field(..., min_length=3, max_length=1000)


class EnviarInformeBody(BaseModel):
    correo_destino: str
    cc_adicional: Optional[str] = ""


class EnviarInformesAdminBody(BaseModel):
    informes_ids: List[int] = Field(..., min_length=1)
    para: str
    cc_adicional: Optional[str] = ""
    asunto: Optional[str] = ""
    mensaje: Optional[str] = ""
    lote_origen_id: Optional[int] = None


class MiFirmaBody(BaseModel):
    firma_base64: Optional[str] = None
    firma_digital: Optional[str] = None
    puesto_firma: Optional[str] = None


class ConsecutivoConfigBody(BaseModel):
    prefijo: str = Field("P", min_length=1, max_length=12)
    siguiente_numero: int = Field(..., ge=1, le=9_999_999)
    es_entrenamiento: bool = False


@asynccontextmanager
async def _tx_async(db):
    tx_fn = getattr(db, "transaction", None)
    if callable(tx_fn):
        async with tx_fn():
            yield
    else:
        yield


def _clean_b64(raw: Any) -> str:
    s = str(raw or "").strip()
    if "," in s and s.lower().startswith("data:"):
        s = s.split(",", 1)[1].strip()
    return s


# ─── Firma propia de cualquier usuario autenticado ────────────────────────────
@router.get("/usuarios/mi-firma", summary="Consultar firma guardada del usuario autenticado")
async def get_mi_firma_perfil(
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    await asegurar_tablas_informes_async(db)
    uid = int(current_user.get("id") or current_user.get("id_tecnico") or 0)
    uname = str(current_user.get("username") or "").strip()
    row = None
    if uid > 0:
        row = await db.fetchrow(
            """
            SELECT id, nombre_completo, COALESCE(usuario, ''), COALESCE(rol, 'Usuario'),
                   COALESCE(NULLIF(TRIM(puesto_firma), ''), ''),
                   COALESCE(NULLIF(TRIM(firma_base64), ''), '') AS fb64,
                   COALESCE(NULLIF(TRIM(firma_digital), ''), '') AS fdig,
                   firma_actualizada_at, COALESCE(firma_recabada_por, ''),
                   COALESCE(firma_solicitada_tablet, FALSE) AS firma_solicitada_tablet,
                   firma_solicitada_at
            FROM cat_tecnicos
            WHERE id = $1
            """,
            uid,
        )
    if not row and uname:
        row = await db.fetchrow(
            """
            SELECT id, nombre_completo, COALESCE(usuario, ''), COALESCE(rol, 'Usuario'),
                   COALESCE(NULLIF(TRIM(puesto_firma), ''), ''),
                   COALESCE(NULLIF(TRIM(firma_base64), ''), '') AS fb64,
                   COALESCE(NULLIF(TRIM(firma_digital), ''), '') AS fdig,
                   firma_actualizada_at, COALESCE(firma_recabada_por, ''),
                   COALESCE(firma_solicitada_tablet, FALSE) AS firma_solicitada_tablet,
                   firma_solicitada_at
            FROM cat_tecnicos
            WHERE LOWER(TRIM(usuario)) = LOWER(TRIM($1))
            LIMIT 1
            """,
            uname,
        )
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Perfil de usuario no encontrado.")

    fb64 = str(row["fb64"] or "").strip()
    fdig = str(row["fdig"] or "").strip()
    firma_b64 = fb64 or fdig
    if (not fb64) and fdig:
        try:
            await db.execute("UPDATE cat_tecnicos SET firma_base64 = $1 WHERE id = $2", fdig, int(row["id"]))
        except Exception:
            pass

    puesto_raw = str(row[4] or "").strip()
    puesto_resuelto = ""
    if puesto_raw and not es_puesto_generico_firma(puesto_raw):
        puesto_resuelto = puesto_raw
    else:
        try:
            k_rows = await db.fetch(
                "SELECT usuario_id, COALESCE(nombre_completo, '') AS nombre_completo, "
                "COALESCE(NULLIF(TRIM(puesto), ''), '') AS puesto "
                "FROM kpi_global_personal WHERE COALESCE(activo, TRUE) = TRUE"
            )
            kpi_p = _match_kpi_puesto_en_filas(k_rows, row["id"], row["nombre_completo"])
            if kpi_p and not es_puesto_generico_firma(kpi_p):
                puesto_resuelto = kpi_p
            elif not es_puesto_generico_firma(puesto_raw):
                puesto_resuelto = puesto_raw
        except Exception:
            puesto_resuelto = "" if es_puesto_generico_firma(puesto_raw) else puesto_raw

    upd = row["firma_actualizada_at"]
    sol_at = row["firma_solicitada_at"]
    return {
        "ok": True,
        "usuario_id": row["id"],
        "id": row["id"],
        "nombre": row["nombre_completo"],
        "nombre_completo": row["nombre_completo"],
        "usuario": row[2],
        "rol": row[3],
        "puesto_firma": puesto_resuelto,
        "tiene_firma": bool(firma_b64.strip()),
        "firma_base64": firma_b64,
        "firma_actualizada_at": upd.isoformat() if hasattr(upd, "isoformat") else upd,
        "firma_recabada_por": row[8],
        "firma_solicitada_tablet": bool(row["firma_solicitada_tablet"]),
        "firma_solicitada_at": sol_at.isoformat() if hasattr(sol_at, "isoformat") else sol_at,
    }


@router.put("/usuarios/mi-firma", summary="Actualizar firma y/o puesto de firma del usuario autenticado")
@router.post("/usuarios/mi-firma", include_in_schema=False)
async def put_mi_firma_perfil(
    body: MiFirmaBody,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    await asegurar_tablas_informes_async(db)
    raw_b64 = body.firma_base64 or body.firma_digital
    uid = int(current_user.get("id") or current_user.get("id_tecnico") or 0)
    puesto_clean = (body.puesto_firma or "").strip() or None

    if not str(raw_b64 or "").strip():
        if body.puesto_firma is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Debes enviar una firma o un puesto para firma.",
            )
        row = await db.fetchrow(
            """
            UPDATE cat_tecnicos
            SET puesto_firma = $1
            WHERE id = $2
            RETURNING id, nombre_completo, COALESCE(rol, ''),
                      COALESCE(NULLIF(TRIM(puesto_firma), ''), ''),
                      firma_actualizada_at,
                      COALESCE(NULLIF(TRIM(firma_base64), ''), NULLIF(TRIM(firma_digital), ''), '') AS fb64,
                      COALESCE(firma_solicitada_tablet, FALSE) AS firma_solicitada_tablet,
                      firma_solicitada_at
            """,
            puesto_clean,
            uid,
        )
        if not row:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Usuario no encontrado.")
        row_d = dict(row) if not isinstance(row, (list, tuple)) else {}
        upd = row["firma_actualizada_at"] if row_d else row[4]
        sol_at = row_d.get("firma_solicitada_at") if row_d else (row[7] if len(row) > 7 else None)
        fb64_cur = str((row_d.get("fb64") if row_d else (row[5] if len(row) > 5 else "")) or "").strip()
        sol_tab = bool(row_d.get("firma_solicitada_tablet") if row_d else (row[6] if len(row) > 6 else False))
        return {
            "ok": True,
            "usuario_id": row["id"] if row_d else row[0],
            "id": row["id"] if row_d else row[0],
            "nombre": row["nombre_completo"] if row_d else row[1],
            "nombre_completo": row["nombre_completo"] if row_d else row[1],
            "rol": row[2],
            "puesto_firma": row[3],
            "tiene_firma": bool(fb64_cur),
            "firma_base64": fb64_cur,
            "firma_actualizada_at": upd.isoformat() if hasattr(upd, "isoformat") else upd,
            "firma_solicitada_tablet": sol_tab,
            "firma_solicitada_at": sol_at.isoformat() if hasattr(sol_at, "isoformat") else sol_at,
        }

    try:
        firma_b64 = sanear_firma_png_b64(raw_b64)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

    row = await db.fetchrow(
        """
        UPDATE cat_tecnicos
        SET firma_digital = $1,
            firma_base64 = $1,
            firma_actualizada_at = NOW(),
            firma_recabada_por = $2,
            puesto_firma = COALESCE($3, puesto_firma),
            firma_solicitada_tablet = FALSE,
            firma_solicitada_at = NULL
        WHERE id = $4
        RETURNING id, nombre_completo, COALESCE(rol, ''),
                  COALESCE(NULLIF(TRIM(puesto_firma), ''), ''),
                  firma_actualizada_at
        """,
        firma_b64,
        str(current_user.get("username") or "Auto"),
        puesto_clean,
        uid,
    )
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Usuario no encontrado.")
    upd = row["firma_actualizada_at"]
    return {
        "ok": True,
        "usuario_id": row["id"],
        "id": row["id"],
        "nombre": row["nombre_completo"],
        "nombre_completo": row["nombre_completo"],
        "rol": row[2],
        "puesto_firma": row[3],
        "tiene_firma": True,
        "firma_base64": firma_b64,
        "firma_actualizada_at": upd.isoformat() if hasattr(upd, "isoformat") else upd,
        "firma_solicitada_tablet": False,
        "firma_solicitada_at": None,
    }


@router.post("/usuarios/mi-firma/solicitar-tablet", summary="Solicitar captura de firma en Tablet desde Windows")
async def solicitar_firma_en_tablet(
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    await asegurar_tablas_informes_async(db)
    uid = int(current_user.get("id") or current_user.get("id_tecnico") or 0)
    now_mx = ahora_mexico_naive()
    row = await db.fetchrow(
        """
        UPDATE cat_tecnicos
        SET firma_solicitada_tablet = TRUE,
            firma_solicitada_at = $1
        WHERE id = $2
        RETURNING id, nombre_completo, COALESCE(usuario, ''), COALESCE(rol, 'Usuario'),
                  COALESCE(NULLIF(TRIM(puesto_firma), ''), COALESCE(rol, '')),
                  firma_solicitada_at
        """,
        now_mx,
        uid,
    )
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Usuario no encontrado.")
    sol_at = row["firma_solicitada_at"]
    return {
        "ok": True,
        "usuario_id": row["id"],
        "nombre": row["nombre_completo"],
        "nombre_completo": row["nombre_completo"],
        "usuario": row[2],
        "rol": row[3],
        "puesto_firma": row[4],
        "firma_solicitada_tablet": True,
        "firma_solicitada_at": sol_at.isoformat() if hasattr(sol_at, "isoformat") else sol_at,
    }


@router.delete("/usuarios/mi-firma/solicitar-tablet", summary="Cancelar solicitud pendiente de firma en Tablet")
async def cancelar_solicitud_firma_tablet(
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    await asegurar_tablas_informes_async(db)
    uid = int(current_user.get("id") or current_user.get("id_tecnico") or 0)
    await db.execute(
        "UPDATE cat_tecnicos SET firma_solicitada_tablet = FALSE, firma_solicitada_at = NULL WHERE id = $1",
        uid,
    )
    return {"ok": True, "usuario_id": uid, "firma_solicitada_tablet": False}


@router.get("/tablet/solicitudes-firma", summary="Listar solicitudes pendientes de firma enviadas desde Windows")
async def listar_solicitudes_firma_tablet(
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    await asegurar_tablas_informes_async(db)
    uid = int(current_user.get("id") or current_user.get("id_tecnico") or 0)
    if es_admin(current_user):
        rows = await db.fetch(
            """
            SELECT id, nombre_completo, COALESCE(usuario, ''), COALESCE(rol, 'Usuario'),
                   COALESCE(NULLIF(TRIM(puesto_firma), ''), COALESCE(rol, '')),
                   COALESCE(NULLIF(TRIM(firma_base64), ''), NULLIF(TRIM(firma_digital), ''), '') AS firma_b64,
                   COALESCE(firma_solicitada_tablet, FALSE) AS firma_solicitada_tablet,
                   firma_solicitada_at
            FROM cat_tecnicos
            WHERE COALESCE(activo, TRUE) = TRUE
              AND COALESCE(firma_solicitada_tablet, FALSE) = TRUE
            ORDER BY firma_solicitada_at DESC NULLS LAST, nombre_completo ASC
            """
        )
    else:
        rows = await db.fetch(
            """
            SELECT id, nombre_completo, COALESCE(usuario, ''), COALESCE(rol, 'Usuario'),
                   COALESCE(NULLIF(TRIM(puesto_firma), ''), COALESCE(rol, '')),
                   COALESCE(NULLIF(TRIM(firma_base64), ''), NULLIF(TRIM(firma_digital), ''), '') AS firma_b64,
                   COALESCE(firma_solicitada_tablet, FALSE) AS firma_solicitada_tablet,
                   firma_solicitada_at
            FROM cat_tecnicos
            WHERE id = $1
              AND COALESCE(activo, TRUE) = TRUE
              AND COALESCE(firma_solicitada_tablet, FALSE) = TRUE
            """,
            uid,
        )
    solicitudes = []
    for r in rows:
        sol_at = r["firma_solicitada_at"]
        solicitudes.append({
            "id": r["id"],
            "usuario_id": r["id"],
            "nombre": r["nombre_completo"],
            "nombre_completo": r["nombre_completo"],
            "usuario": r[2],
            "rol": r[3],
            "puesto_firma": r[4],
            "tiene_firma": bool(str(r["firma_b64"] or "").strip()),
            "firma_solicitada_tablet": bool(r["firma_solicitada_tablet"]),
            "firma_solicitada_at": sol_at.isoformat() if hasattr(sol_at, "isoformat") else sol_at,
        })
    return {"ok": True, "solicitudes": solicitudes, "total": len(solicitudes)}


# ─── Catálogo de Patrones de Pesas ────────────────────────────────────────────
@router.get("/patrones", summary="Listar catálogo de patrones de referencia (11 juegos precargados)")
async def listar_patrones(
    solo_activos: bool = Query(False),
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    await asegurar_tablas_informes_async(db)
    where = "WHERE COALESCE(activo, TRUE) = TRUE" if solo_activos else ""
    rows = await db.fetch(
        f"""
        SELECT id, numero_certificado, identificador, descripcion, clase_exactitud,
               piezas, material, COALESCE(activo, TRUE) AS activo, vigencia
        FROM patrones_pesas
        {where}
        ORDER BY id ASC
        """
    )
    return [
        {
            "id": r["id"],
            "numero_certificado": r["numero_certificado"],
            "identificador": r["identificador"],
            "descripcion": r["descripcion"],
            "clase_exactitud": r["clase_exactitud"],
            "piezas": r["piezas"] or "",
            "material": r["material"] or "",
            "activo": bool(r["activo"]),
            "vigencia": r["vigencia"].isoformat() if hasattr(r["vigencia"], "isoformat") else r["vigencia"],
        }
        for r in rows
    ]


@router.post("/patrones", summary="Crear juego de pesas patrón (Admin / Logística)")
async def crear_patron(
    body: PatronBody,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    if not (es_admin(current_user) or es_logistica(current_user)):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Solo Admin o Logística pueden editar patrones.")
    await asegurar_tablas_informes_async(db)
    vig = None
    if body.vigencia:
        try:
            vig = date.fromisoformat(body.vigencia[:10])
        except Exception:
            vig = None
    row = await db.fetchrow(
        """
        INSERT INTO patrones_pesas (numero_certificado, identificador, descripcion, clase_exactitud, piezas, material, activo, vigencia)
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
        RETURNING id, numero_certificado, identificador, descripcion, clase_exactitud, piezas, material, activo, vigencia
        """,
        body.numero_certificado.strip(),
        body.identificador.strip(),
        body.descripcion.strip(),
        body.clase_exactitud.strip(),
        (body.piezas or "").strip(),
        (body.material or "").strip(),
        body.activo,
        vig,
    )
    return dict(row)


@router.put("/patrones/{patron_id}", summary="Actualizar juego de pesas patrón (Admin / Logística)")
async def actualizar_patron(
    patron_id: int,
    body: PatronBody,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    if not (es_admin(current_user) or es_logistica(current_user)):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Solo Admin o Logística pueden editar patrones.")
    await asegurar_tablas_informes_async(db)
    vig = None
    if body.vigencia:
        try:
            vig = date.fromisoformat(body.vigencia[:10])
        except Exception:
            vig = None
    row = await db.fetchrow(
        """
        UPDATE patrones_pesas
        SET numero_certificado = $1, identificador = $2, descripcion = $3,
            clase_exactitud = $4, piezas = $5, material = $6, activo = $7,
            vigencia = $8, updated_at = NOW()
        WHERE id = $9
        RETURNING id, numero_certificado, identificador, descripcion, clase_exactitud, piezas, material, activo, vigencia
        """,
        body.numero_certificado.strip(),
        body.identificador.strip(),
        body.descripcion.strip(),
        body.clase_exactitud.strip(),
        (body.piezas or "").strip(),
        (body.material or "").strip(),
        body.activo,
        vig,
        int(patron_id),
    )
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Patrón no encontrado.")
    return dict(row)


@router.delete("/patrones/{patron_id}", summary="Desactivar patrón de referencia (Admin / Logística)")
async def desactivar_patron(
    patron_id: int,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    if not (es_admin(current_user) or es_logistica(current_user)):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Solo Admin o Logística pueden desactivar patrones.")
    await asegurar_tablas_informes_async(db)
    res = await db.fetchrow("UPDATE patrones_pesas SET activo = FALSE, updated_at = NOW() WHERE id = $1 RETURNING id", int(patron_id))
    if not res:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Patrón no encontrado.")
    return {"ok": True, "id": res["id"], "activo": False}


# ─── Informes de Servicio (Ajuste) ────────────────────────────────────────────
@router.get("/informes-ajuste/desde-os/{folio_os:path}", summary="Precargar borrador de Informe de Ajuste desde una OS")
async def precargar_desde_os(
    folio_os: str,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    await asegurar_tablas_informes_async(db)
    folio_os = normalizar_folio_param(folio_os)
    os_row = await db.fetchrow(
        """
        SELECT os.id, os.folio_os, COALESCE(os.fecha_servicio, os.fecha) AS fecha_servicio, os.fecha, os.id_cliente, os.id_tecnico,
               COALESCE(c.razon_social, os.cliente, '') AS cliente_nombre,
               COALESCE(cs.nombre_sucursal, c.direccion, '') AS sucursal_nombre,
               COALESCE(cs.direccion, c.direccion, '') AS cliente_direccion,
               COALESCE(t.nombre_completo, os.tecnico, '') AS tecnico_nombre,
               COALESCE(os.firma_tecnico_b64, os.firma_tecnico_descargada, t.firma_base64, t.firma_digital, '') AS firma_tecnico_b64,
               os.marca, os.modelo,
               COALESCE(os.ns, os.indicador_sn, os.indicador_serie, '') AS serie,
               os.id_equipo, os.ubicacion,
               COALESCE(NULLIF(TRIM(os.tipo_instrumento), ''), ti.nombre, '') AS tipo_instrumento,
               COALESCE(NULLIF(TRIM(os.capacidad_maxima::text), ''), NULLIF(TRIM(os.alcance_max::text), ''), NULLIF(TRIM(os.cap_maxima::text), ''), NULLIF(TRIM(os.instrumento_capacidad::text), ''), '') AS capacidad_maxima,
               COALESCE(NULLIF(TRIM(os.division_minima::text), ''), NULLIF(TRIM(os.div_verificacion::text), ''), NULLIF(TRIM(os.div_minima::text), ''), NULLIF(TRIM(os.instrumento_division::text), ''), '') AS division_minima,
               COALESCE(os.unidad_medida, 'kg') AS unidad_medida,
               COALESCE(os.observaciones_tecnico, os.observaciones, '') AS observaciones,
               os.correo_destino, os.correo_cliente,
               COALESCE(NULLIF(TRIM(os.correo_destino), ''), NULLIF(TRIM(os.correo_cliente), ''), NULLIF(TRIM(cs.email), ''), NULLIF(TRIM(c.email), ''), '') AS correo_cliente_sugerido,
               COALESCE(os.usa_sustitucion, FALSE) AS usa_sustitucion,
               COALESCE(os.aplica_cargas_sustitucion, FALSE) AS aplica_cargas_sustitucion,
               COALESCE(os.aplica_enlaces_sustitucion, FALSE) AS aplica_enlaces_sustitucion,
               COALESCE(os.es_multi_intervalo, FALSE) AS es_multi_intervalo,
               COALESCE(os.intervalos_json, '') AS intervalos_json,
               COALESCE(os.es_entrenamiento, FALSE) AS es_entrenamiento,
               os.aplica_excentricidad,
               COALESCE(os.motivo_no_excentricidad, '') AS motivo_no_excentricidad,
               COALESCE(os.geometria_puntos, '') AS geometria_puntos,
               os.valor_repetibilidad,
               os.valor_excentricidad,
               os.datos_tecnicos_json
        FROM ordenes_servicio os
        LEFT JOIN cat_clientes c ON c.id = os.id_cliente
        LEFT JOIN cliente_sucursales cs ON cs.id = os.sucursal_id
        LEFT JOIN cat_tecnicos t ON t.id = os.id_tecnico
        LEFT JOIN cat_tipo_instrumento ti ON ti.id = os.id_tipo_instrumento
        WHERE UPPER(os.folio_os) = UPPER($1)
        LIMIT 1
        """,
        folio_os.strip(),
    )
    if not os_row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"OS {folio_os} no encontrada.")

    det = []
    try:
        det = await db.fetch(
            """
            SELECT punto_id, valor_nominal, lectura_inicial, lectura_final
            FROM det_exactitud
            WHERE id_os = $1
            ORDER BY punto_id ASC
            """,
            os_row["id"],
        )
    except Exception:
        det = []

    det_rep = []
    try:
        raw_rep_rows = await db.fetch(
            "SELECT posicion_id, lectura_inicial, lectura_final "
            "FROM det_repetibilidad WHERE id_os = $1 ORDER BY posicion_id ASC",
            os_row["id"],
        )
        val_rep_def = _to_float_opt(os_row.get("valor_repetibilidad"))
        det_rep = [
            {
                "punto": r["posicion_id"],
                "carga_conocida": val_rep_def,
                "lectura_inicial": r["lectura_inicial"],
                "lectura_final": r["lectura_final"],
            }
            for r in raw_rep_rows
        ]
    except Exception:
        det_rep = []

    det_exc = []
    try:
        try:
            raw_exc_rows = await db.fetch(
                "SELECT posicion_id, lectura_inicial, lectura_final, error_fila "
                "FROM det_excentricidad WHERE id_os = $1 ORDER BY posicion_id ASC",
                os_row["id"],
            )
        except Exception:
            raw_exc_rows = await db.fetch(
                "SELECT posicion_id, lectura_inicial, lectura_final, NULL::double precision AS error_fila "
                "FROM det_excentricidad WHERE id_os = $1 ORDER BY posicion_id ASC",
                os_row["id"],
            )
        val_exc_def = _to_float_opt(os_row.get("valor_excentricidad"))
        es_cam_os = any(
            k in f"{os_row.get('geometria_puntos') or ''} {os_row.get('tipo_instrumento') or ''}".lower()
            for k in ("camion", "ferro", "puente", "secci")
        )
        det_exc = [
            {
                "posicion": (f"Sección {r['posicion_id']}" if es_cam_os else ("Centro" if r["posicion_id"] == 1 else f"Esquina {r['posicion_id']}")),
                "carga_conocida": val_exc_def,
                "lectura_inicial": r["lectura_inicial"],
                "lectura_final": r["lectura_final"],
                "error_final": r.get("error_fila"),
            }
            for r in raw_exc_rows
        ]
    except Exception:
        det_exc = []

    pdf_bytes = None
    if not det or not det_rep or not det_exc or not os_row.get("capacidad_maxima") or not os_row.get("division_minima"):
        try:
            pr = await db.fetchrow(
                "SELECT COALESCE(pdf_base64, pdf_b64, '') AS pdf_b64 FROM ordenes_servicio WHERE id = $1",
                os_row["id"],
            )
            raw_b64 = str((pr or {}).get("pdf_b64") or "").strip()
            if raw_b64:
                pdf_bytes = base64.b64decode(raw_b64.split(",", 1)[-1].strip())
        except Exception:
            pdf_bytes = None

    eq_fb = None
    if (not os_row.get("capacidad_maxima") or not os_row.get("division_minima")) and os_row.get("id_cliente"):
        try:
            er = await db.fetchrow(
                """
                SELECT id, marca, modelo, numero_serie, id_equipo, ubicacion, capacidad_max, division_min,
                       COALESCE(es_multi_intervalo, FALSE) AS es_multi_intervalo,
                       COALESCE(intervalos_json, '') AS intervalos_json
                FROM equipos_cliente
                WHERE id_cliente = $1
                  AND (
                      (COALESCE($2, '') <> '' AND LOWER(numero_serie) = LOWER($2))
                      OR (COALESCE($3, '') <> '' AND LOWER(id_equipo) = LOWER($3))
                  )
                ORDER BY id DESC
                LIMIT 1
                """,
                os_row["id_cliente"],
                os_row.get("serie") or "",
                os_row.get("id_equipo") or "",
            )
            if er:
                eq_fb = dict(er)
        except Exception:
            eq_fb = None

    borrador = construir_borrador_desde_os(
        dict(os_row),
        det_exactitud=[dict(r) for r in det],
        det_repetibilidad=[dict(r) for r in det_rep],
        det_excentricidad=[dict(r) for r in det_exc],
        pdf_bytes=pdf_bytes,
        equipo_fallback=eq_fb,
    )
    ft = str(borrador.get("firma_tecnico_b64") or "").strip()
    if ft:
        try:
            ft = sanear_firma_png_b64(ft)
        except Exception:
            pass
    borrador["firma_tecnico_b64"] = ft
    borrador["firma_tecnico_base64"] = ft
    borrador["tecnico_puesto"] = await resolver_puesto_firmante_async(
        db,
        usuario_id=borrador.get("tecnico_id"),
        nombre=borrador.get("tecnico_nombre") or "",
        puesto_guardado=borrador.get("tecnico_puesto") or "",
        es_revisor=False,
    )
    borrador["correo_cliente_sugerido"] = str(
        os_row.get("correo_cliente_sugerido") or borrador.get("correo_destino") or ""
    ).strip()
    borrador["correo_recepcion"] = obtener_correo_recepcion()
    return borrador


@router.get("/informes-ajuste", summary="Listar Informes de Servicio (Ajuste)")
async def listar_informes_ajuste(
    filtro: str = Query("", description="Buscar por número informe, OS, cliente o serie"),
    estado: str = Query(""),
    es_entrenamiento: Optional[bool] = Query(None),
    limit: int = Query(100, ge=1, le=500),
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    await asegurar_tablas_informes_async(db)
    clauses = ["1=1"]
    params: list[Any] = []
    if filtro.strip():
        params.append(f"%{filtro.strip()}%")
        idx = len(params)
        clauses.append(
            f"(COALESCE(numero_informe, '') ILIKE ${idx} OR folio_os ILIKE ${idx} OR cliente_nombre ILIKE ${idx} OR COALESCE(numero_serie,'') ILIKE ${idx})"
        )
    if estado.strip():
        est_norm = normalizar_estado_informe(estado.strip())
        if est_norm == ESTADO_APROBADO:
            clauses.append("UPPER(COALESCE(estado, '')) IN ('APROBADO', 'REVISADO Y FIRMADO', 'REVISADO_Y_FIRMADO', 'ENVIADO')")
        elif est_norm == ESTADO_PENDIENTE_REVISION:
            clauses.append("UPPER(COALESCE(estado, '')) IN ('PENDIENTE_REVISION', 'PENDIENTE DE REVISIÓN', 'PENDIENTE DE REVISION', 'EN REVISIÓN', 'EN REVISION')")
        else:
            clauses.append("UPPER(COALESCE(estado, '')) IN ('BORRADOR', '')")
    if es_entrenamiento is True:
        clauses.append("(COALESCE(es_entrenamiento, FALSE) = TRUE OR COALESCE(numero_informe, '') LIKE 'ENT-%')")
    elif es_entrenamiento is False:
        clauses.append("(COALESCE(es_entrenamiento, FALSE) = FALSE AND COALESCE(numero_informe, '') NOT LIKE 'ENT-%')")

    params.append(limit)
    rows = await db.fetch(
        f"""
        SELECT id, numero_informe, COALESCE(folio_bloqueado, FALSE) AS folio_bloqueado,
               os_id, folio_os, cliente_nombre, cliente_direccion,
               fecha_servicio, fecha_emision, fecha_proximo_servicio, marca, modelo, numero_serie, id_instrumento,
               ubicacion, tipo_instrumento, capacidad_maxima, division_e, unidad_medida,
               clase_exactitud, tramos_emt_json, patrones_json, metodo_ajuste, norma_aplicable, trazabilidad_nota,
               mediciones_json, repetibilidad_json, excentricidad_json,
               COALESCE(aplica_excentricidad, TRUE) AS aplica_excentricidad,
               COALESCE(motivo_no_excentricidad, '') AS motivo_no_excentricidad,
               COALESCE(excentricidad_icono, '') AS excentricidad_icono,
               COALESCE(excentricidad_otro_especificacion, '') AS excentricidad_otro_especificacion,
               COALESCE(forma_excentricidad, '') AS forma_excentricidad,
               COALESCE(aplica_cargas_sustitucion, FALSE) AS aplica_cargas_sustitucion,
               COALESCE(es_multi_intervalo, FALSE) AS es_multi_intervalo,
               COALESCE(intervalos_json, '') AS intervalos_json,
               observaciones, dictamen, max_error_inicial, max_error_final,
               tecnico_id, tecnico_nombre,
               reviso_usuario_id, reviso_nombre, reviso_puesto, reviso_fecha,
               (reviso_firma_b64 IS NOT NULL AND TRIM(reviso_firma_b64) <> '') AS tiene_firma_revisor,
               estado, COALESCE(nota_correccion, '') AS nota_correccion, es_entrenamiento,
               correo_destino, correo_cc, correo_enviado, fecha_envio_correo,
               enviado_correo_at, enviado_a_correo, enviado_por, ultimo_lote_envio_id, updated_at
        FROM informes_servicio
        WHERE {' AND '.join(clauses)}
        ORDER BY id DESC
        LIMIT ${len(params)}
        """,
        *params,
    )
    return [_hidrata_row_informe(dict(r)) for r in rows]


@router.get("/informes-ajuste/bandeja", summary="Bandeja unificada de Informes y OS de Ajuste pendientes por técnico")
async def listar_bandeja_informes_ajuste(
    filtro: str = Query("", description="Buscar por informe, OS, cliente, técnico o serie"),
    estado: str = Query("", description="SIN_INFORME | BORRADOR | PENDIENTE_REVISION | APROBADO | TODOS"),
    tecnico: str = Query("", description="Filtro por nombre de técnico (Admin/Recepción/Logística)"),
    incluir_entrenamiento: bool = Query(False),
    limit: int = Query(300, ge=1, le=500),
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    await asegurar_tablas_informes_async(db)
    rol_u = str(current_user.get("rol") or current_user.get("role") or "")
    uid_tec = current_user.get("id_tecnico")
    u_nombre = str(current_user.get("nombre_completo") or current_user.get("nombre") or current_user.get("username") or "")
    if not uid_tec and current_user.get("id"):
        try:
            u_row = await db.fetchrow(
                "SELECT id_tecnico, COALESCE(nombre_completo, '') AS nom FROM cat_tecnicos WHERE id = $1 OR usuario_id = $1 LIMIT 1",
                int(current_user["id"]),
            )
        except Exception:
            u_row = None
        if u_row:
            uid_tec = u_row.get("id_tecnico") or uid_tec
            if not u_nombre:
                u_nombre = str(u_row.get("nom") or "")

    ent_inf = "" if incluir_entrenamiento else "WHERE COALESCE(es_entrenamiento, FALSE) = FALSE AND COALESCE(numero_informe, '') NOT LIKE 'ENT-%'"
    rows_inf = await db.fetch(
        f"""
        SELECT id, numero_informe, COALESCE(folio_bloqueado, FALSE) AS folio_bloqueado,
               os_id, folio_os, cliente_nombre, cliente_direccion,
               fecha_servicio, fecha_emision, fecha_proximo_servicio, marca, modelo, numero_serie, id_instrumento,
               ubicacion, tipo_instrumento, capacidad_maxima, division_e, unidad_medida,
               clase_exactitud, tramos_emt_json, patrones_json, metodo_ajuste, norma_aplicable, trazabilidad_nota,
               mediciones_json, repetibilidad_json, excentricidad_json,
               COALESCE(aplica_excentricidad, TRUE) AS aplica_excentricidad,
               COALESCE(motivo_no_excentricidad, '') AS motivo_no_excentricidad,
               COALESCE(excentricidad_icono, '') AS excentricidad_icono,
               COALESCE(excentricidad_otro_especificacion, '') AS excentricidad_otro_especificacion,
               COALESCE(forma_excentricidad, '') AS forma_excentricidad,
               COALESCE(aplica_cargas_sustitucion, FALSE) AS aplica_cargas_sustitucion,
               COALESCE(es_multi_intervalo, FALSE) AS es_multi_intervalo,
               COALESCE(intervalos_json, '') AS intervalos_json,
               observaciones, dictamen, max_error_inicial, max_error_final,
               tecnico_id, tecnico_nombre,
               reviso_usuario_id, reviso_nombre, reviso_puesto, reviso_fecha,
               (reviso_firma_b64 IS NOT NULL AND TRIM(reviso_firma_b64) <> '') AS tiene_firma_revisor,
               estado, COALESCE(nota_correccion, '') AS nota_correccion, es_entrenamiento,
               correo_destino, correo_cc, correo_enviado, fecha_envio_correo,
               enviado_correo_at, enviado_a_correo, enviado_por, ultimo_lote_envio_id, updated_at
        FROM informes_servicio
        {ent_inf}
        ORDER BY id DESC
        LIMIT $1
        """,
        limit,
    )
    informes_list = [_hidrata_row_informe(dict(r)) for r in rows_inf]
    # Enriquecer correo_cliente_sugerido desde OS / sucursal / cliente cuando el informe aún no tenga correo guardado
    folios_sin_correo = list({
        str(inf.get("folio_os") or "").strip().upper()
        for inf in informes_list
        if not str(inf.get("correo_cliente_sugerido") or "").strip() and str(inf.get("folio_os") or "").strip()
    })
    if folios_sin_correo:
        try:
            mail_rows = await db.fetch(
                """
                SELECT UPPER(TRIM(os.folio_os)) AS fol_u,
                       COALESCE(
                           NULLIF(TRIM(os.correo_destino), ''),
                           NULLIF(TRIM(os.correo_cliente), ''),
                           NULLIF(TRIM(cs.email), ''),
                           NULLIF(TRIM(c.email), ''),
                           ''
                       ) AS correo_sug
                FROM ordenes_servicio os
                LEFT JOIN cat_clientes c ON c.id = os.id_cliente
                LEFT JOIN cliente_sucursales cs ON cs.id = os.sucursal_id
                WHERE UPPER(TRIM(os.folio_os)) = ANY($1::text[])
                """,
                folios_sin_correo,
            )
            correo_by_fol = {str(r["fol_u"]): str(r["correo_sug"] or "").strip() for r in (mail_rows or []) if str(r.get("correo_sug") or "").strip()}
            for inf in informes_list:
                if not inf.get("correo_cliente_sugerido"):
                    fu = str(inf.get("folio_os") or "").strip().upper()
                    if fu in correo_by_fol:
                        inf["correo_cliente_sugerido"] = correo_by_fol[fu]
        except Exception:
            pass

    ent_os = "" if incluir_entrenamiento else "AND COALESCE(os.es_entrenamiento, FALSE) = FALSE AND os.folio_os NOT LIKE 'ENT-%'"
    rows_os = await db.fetch(
        f"""
        SELECT os.id AS os_id, os.folio_os, COALESCE(os.fecha_servicio, os.fecha) AS fecha_servicio,
               os.id_cliente AS cliente_id,
               COALESCE(c.razon_social, os.cliente, '') AS cliente_nombre,
               os.id_tecnico AS tecnico_id,
               COALESCE(t.nombre_completo, os.tecnico, '') AS tecnico_nombre,
               COALESCE(ts.nombre, os.tipo_servicio, 'Ajuste') AS tipo_servicio,
               COALESCE(os.marca, '') AS marca,
               COALESCE(os.modelo, '') AS modelo,
               COALESCE(os.ns, os.indicador_sn, os.indicador_serie, '') AS numero_serie,
               COALESCE(os.es_entrenamiento, FALSE) AS es_entrenamiento
        FROM ordenes_servicio os
        LEFT JOIN cat_clientes c ON c.id = os.id_cliente
        LEFT JOIN cat_tecnicos t ON t.id = os.id_tecnico
        LEFT JOIN cat_tipo_servicio ts ON ts.id = os.id_tipo_servicio
        LEFT JOIN informes_servicio inf ON UPPER(TRIM(inf.folio_os)) = UPPER(TRIM(os.folio_os))
        WHERE inf.id IS NULL
          AND os.folio_os IS NOT NULL
          AND LOWER(COALESCE(os.estado, '')) NOT IN ('cancelada', 'cancelado', 'anulada')
          {ent_os}
          AND (
              UPPER(TRIM(os.folio_os)) LIKE 'OS-%'
              OR UPPER(TRIM(os.folio_os)) LIKE 'ENT-OS-%'
          )
          AND UPPER(TRIM(os.folio_os)) NOT LIKE 'OSOCC-%'
          AND UPPER(TRIM(os.folio_os)) NOT LIKE 'OSOB-%'
          AND UPPER(TRIM(os.folio_os)) NOT LIKE 'OSOI-%'
          AND UPPER(TRIM(os.folio_os)) NOT LIKE 'OSOCS-%'
          AND UPPER(TRIM(os.folio_os)) NOT LIKE 'ENT-OSOCC-%'
          AND UPPER(TRIM(os.folio_os)) NOT LIKE 'ENT-OSOB-%'
          AND UPPER(TRIM(os.folio_os)) NOT LIKE 'ENT-OSOI-%'
          AND UPPER(TRIM(os.folio_os)) NOT LIKE 'ENT-OSOCS-%'
          AND LOWER(COALESCE(ts.nombre, os.tipo_servicio, '')) LIKE '%ajuste%'
          AND (
              UPPER(COALESCE(os.estado, '')) IN ('FIRMADA', 'CERRADA', 'CERRADO', 'COMPLETADA', 'COMPLETADA_DIGITAL', 'FINALIZADA', 'ESCANEADA')
              OR COALESCE(os.pdf_generado, FALSE) = TRUE
              OR COALESCE(os.has_pdf, FALSE) = TRUE
          )
        ORDER BY os.id DESC
        LIMIT $1
        """,
        limit,
    )
    os_pendientes = [dict(r) for r in rows_os]
    lotes_cnt = 0
    try:
        r_lc = await db.fetchrow("SELECT COUNT(*) AS cnt FROM informes_envios_lotes WHERE lote_origen_id IS NULL")
        if r_lc:
            lotes_cnt = int((r_lc["cnt"] if isinstance(r_lc, dict) else r_lc[0]) or 0)
    except Exception:
        lotes_cnt = 0
    return filtrar_y_unificar_bandeja(
        informes_list,
        os_pendientes,
        rol=rol_u,
        user_tecnico_id=uid_tec,
        user_nombre=u_nombre,
        filtro_texto=filtro,
        tecnico_filtro=tecnico,
        estado_filtro=estado,
        incluir_entrenamiento=incluir_entrenamiento,
        lotes_enviados_count=lotes_cnt,
    )


async def ejecutar_obtener_consecutivo_informes(
    db,
    current_user: dict,
    *,
    es_entrenamiento: bool = False,
) -> dict:
    await asegurar_tablas_informes_async(db)
    return await obtener_consecutivo_config_async(db, es_entrenamiento=es_entrenamiento)


async def ejecutar_actualizar_consecutivo_admin(
    body: ConsecutivoConfigBody,
    db,
    current_user: dict,
) -> dict:
    if not es_admin(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Acceso denegado: solo el rol ADMIN puede consultar/modificar el consecutivo de Informes de Ajuste.",
        )
    await asegurar_tablas_informes_async(db)
    actor = str(
        current_user.get("nombre_completo")
        or current_user.get("nombre")
        or current_user.get("username")
        or "Admin"
    )
    try:
        return await actualizar_consecutivo_config_async(
            db,
            prefijo=body.prefijo,
            siguiente_numero=body.siguiente_numero,
            actualizado_por=actor,
            es_entrenamiento=body.es_entrenamiento,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.get("/informes-ajuste/consecutivo", summary="Consultar consecutivo siguiente de Informes de Ajuste")
async def obtener_consecutivo_informes(
    es_entrenamiento: bool = Query(False),
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    return await ejecutar_obtener_consecutivo_informes(db=db, current_user=current_user, es_entrenamiento=es_entrenamiento)


@router.put("/admin/informes-ajuste/consecutivo", summary="Configurar prefijo y siguiente número consecutivo (Solo ADMIN)")
async def actualizar_consecutivo_informes_admin(
    body: ConsecutivoConfigBody,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    return await ejecutar_actualizar_consecutivo_admin(body=body, db=db, current_user=current_user)


@router.get("/informes-ajuste/{informe_id}", summary="Obtener detalle completo de un Informe de Ajuste")
async def obtener_informe_ajuste(
    informe_id: int,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    await asegurar_tablas_informes_async(db)
    out = await _fetch_informe_full(db, informe_id)
    out.pop("pdf_base64", None)
    return out


async def _fetch_informe_full(db, informe_id: int) -> dict:
    row = await db.fetchrow("SELECT * FROM informes_servicio WHERE id = $1", int(informe_id))
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Informe no encontrado.")
    out = _hidrata_row_informe(dict(row))

    # Backfill defensivo de firma técnica desde OS o catálogo si está vacía en informes_servicio
    ft = str(out.get("firma_tecnico_b64") or "").strip()
    if not ft:
        try:
            r_tec = await db.fetchrow(
                """
                SELECT COALESCE(
                    NULLIF(TRIM(os.firma_tecnico_b64), ''),
                    NULLIF(TRIM(os.firma_tecnico_descargada), ''),
                    NULLIF(TRIM(t.firma_base64), ''),
                    NULLIF(TRIM(t.firma_digital), ''),
                    ''
                ) AS fb64
                FROM informes_servicio inf
                LEFT JOIN ordenes_servicio os ON os.id = inf.os_id OR UPPER(TRIM(os.folio_os)) = UPPER(TRIM(inf.folio_os))
                LEFT JOIN cat_tecnicos t ON t.id = COALESCE(inf.tecnico_id, os.id_tecnico)
                WHERE inf.id = $1
                LIMIT 1
                """,
                int(informe_id),
            )
            if r_tec and str(r_tec.get("fb64") or "").strip():
                ft = str(r_tec["fb64"]).strip()
        except Exception:
            pass
    if ft:
        try:
            ft = sanear_firma_png_b64(ft)
        except Exception:
            pass
    out["firma_tecnico_b64"] = ft
    out["firma_tecnico_base64"] = ft

    fr = str(out.get("reviso_firma_b64") or "").strip()
    if fr:
        try:
            fr = sanear_firma_png_b64(fr)
        except Exception:
            pass
    out["reviso_firma_b64"] = fr
    out["firma_revisor_base64"] = fr

    out["tecnico_puesto"] = await resolver_puesto_firmante_async(
        db,
        usuario_id=out.get("tecnico_id"),
        nombre=out.get("tecnico_nombre") or "",
        puesto_guardado=out.get("tecnico_puesto") or "",
        es_revisor=False,
    )
    if normalizar_estado_informe(out.get("estado")) == ESTADO_APROBADO or str(out.get("reviso_nombre") or "").strip():
        out["reviso_puesto"] = await resolver_puesto_firmante_async(
            db,
            usuario_id=out.get("reviso_usuario_id"),
            nombre=out.get("reviso_nombre") or "",
            puesto_guardado=out.get("reviso_puesto") or "",
            es_revisor=True,
        )

    if not str(out.get("correo_cliente_sugerido") or "").strip():
        try:
            r_mail = await db.fetchrow(
                """
                SELECT COALESCE(
                    NULLIF(TRIM(os.correo_destino), ''),
                    NULLIF(TRIM(os.correo_cliente), ''),
                    NULLIF(TRIM(cs.email), ''),
                    NULLIF(TRIM(c.email), ''),
                    ''
                ) AS correo_sug
                FROM ordenes_servicio os
                LEFT JOIN cat_clientes c ON c.id = os.id_cliente
                LEFT JOIN cliente_sucursales cs ON cs.id = os.sucursal_id
                WHERE (os.id = $1) OR ($2 <> '' AND UPPER(TRIM(os.folio_os)) = UPPER(TRIM($2)))
                LIMIT 1
                """,
                out.get("os_id") or 0,
                str(out.get("folio_os") or "").strip(),
            )
            if r_mail and str(r_mail.get("correo_sug") or "").strip():
                out["correo_cliente_sugerido"] = str(r_mail["correo_sug"]).strip()
        except Exception:
            pass

    out["correo_recepcion"] = obtener_correo_recepcion()
    return out


@router.post("/informes-ajuste", summary="Crear Informe de Ajuste (borrador sin folio o envío con reserva atómica)")
async def crear_informe_ajuste(
    body: InformeAjusteBody,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    await asegurar_tablas_informes_async(db)
    payload = body.model_dump()
    payload.pop("numero_informe", None)  # Ignorar cualquier folio que intente enviar el cliente
    es_ent = bool(payload.get("es_entrenamiento")) or str(payload.get("folio_os") or "").upper().startswith("ENT-")
    payload["es_entrenamiento"] = es_ent
    enviar_rev = bool(payload.pop("enviar_a_revision", False))
    estado_req = payload.pop("estado", None)
    estado_inicial = ESTADO_PENDIENTE_REVISION if enviar_rev else normalizar_estado_informe(estado_req or ESTADO_BORRADOR)
    try:
        validar_patrones_para_estado(payload, estado_inicial)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    payload["estado"] = estado_inicial
    try:
        norm = _recalcular_y_normalizar_payload(payload)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    norm["estado"] = estado_inicial

    f_serv_iso = parsear_fecha_iso(norm.get("fecha_servicio"))
    f_emis_iso = parsear_fecha_iso(norm.get("fecha_emision"))
    f_prox_iso = parsear_fecha_iso(norm.get("fecha_proximo_servicio"))
    f_serv = date.fromisoformat(f_serv_iso) if f_serv_iso else date.today()
    f_emis = date.fromisoformat(f_emis_iso) if f_emis_iso else date.today()
    f_prox = date.fromisoformat(f_prox_iso) if f_prox_iso else None

    async with _tx_async(db):
        if estado_inicial == ESTADO_PENDIENTE_REVISION:
            num = await reservar_consecutivo_informe_async(db, es_entrenamiento=es_ent)
            folio_bloq = True
        else:
            num = None
            folio_bloq = False
        norm["numero_informe"] = num
        norm["folio_bloqueado"] = folio_bloq
        pdf_bytes = generar_pdf_informe_ajuste(norm)
        pdf_b64 = base64.b64encode(pdf_bytes).decode("ascii")

        row = await db.fetchrow(
            """
            INSERT INTO informes_servicio (
                numero_informe, os_id, folio_os, equipo_id, cliente_id, cliente_nombre, cliente_direccion,
                fecha_servicio, fecha_emision, fecha_proximo_servicio,
                marca, modelo, numero_serie, id_instrumento, ubicacion,
                tipo_instrumento, capacidad_maxima, division_e, unidad_medida, clase_exactitud,
                tramos_emt_json, patrones_json, metodo_ajuste, norma_aplicable, trazabilidad_nota,
                mediciones_json, repetibilidad_json, excentricidad_json, aplica_excentricidad,
                observaciones, dictamen, max_error_inicial, max_error_final,
                tecnico_id, tecnico_nombre, firma_tecnico_b64,
                estado, nota_correccion, es_entrenamiento, correo_destino, correo_cc, pdf_base64, created_by,
                motivo_no_excentricidad, excentricidad_icono, excentricidad_otro_especificacion,
                forma_excentricidad, aplica_cargas_sustitucion,
                es_multi_intervalo, intervalos_json, folio_bloqueado
            )
            VALUES (
                $1, $2, $3, $4, $5, $6, $7,
                $8, $9, $10,
                $11, $12, $13, $14, $15,
                $16, $17, $18, $19, $20,
                $21, $22, $23, $24, $25,
                $26, $27, $28, $29,
                $30, $31, $32, $33,
                $34, $35, $36,
                $37, '', $38, $39, $40, $41, $42,
                $43, $44, $45, $46, $47,
                $49, $50, $48
            )
            RETURNING id
            """,
            num, norm.get("os_id"), norm.get("folio_os") or "", norm.get("equipo_id"), norm.get("cliente_id"),
            norm.get("cliente_nombre") or "", norm.get("cliente_direccion") or "",
            f_serv, f_emis, f_prox,
            norm.get("marca") or "", norm.get("modelo") or "", norm.get("numero_serie") or "",
            norm.get("id_instrumento") or "", norm.get("ubicacion") or "", norm.get("tipo_instrumento") or "",
            float(norm["capacidad_maxima"]), float(norm["division_e"]), norm["unidad_medida"], norm["clase_exactitud"],
            _json_dumps_safe(norm["tramos_emt"]), _json_dumps_safe(norm["patrones_utilizados"]),
            norm.get("metodo_ajuste") or DEFAULT_METODO_AJUSTE, norm.get("norma_aplicable") or DEFAULT_NORMA_APLICABLE,
            norm.get("trazabilidad_nota") or DEFAULT_TRAZABILIDAD, _json_dumps_safe(norm["mediciones"]),
            _json_dumps_safe(norm.get("repetibilidad") or []), _json_dumps_safe(norm.get("excentricidad") or []),
            bool(norm.get("aplica_excentricidad", True)),
            norm.get("observaciones") or "", norm.get("dictamen") or "",
            float(norm["max_error_inicial"]), float(norm["max_error_final"]),
            norm.get("tecnico_id"), norm.get("tecnico_nombre") or "", norm.get("firma_tecnico_b64") or "",
            estado_inicial, es_ent, norm.get("correo_destino") or "", "" if es_ent else RECEPCION_EMAIL,
            pdf_b64, str(current_user.get("username") or ""),
            norm.get("motivo_no_excentricidad") or "",
            norm.get("excentricidad_icono") or "",
            norm.get("excentricidad_otro_especificacion") or "",
            norm.get("forma_excentricidad") or "rectangular",
            bool(norm.get("aplica_cargas_sustitucion", False)),
            folio_bloq,
            bool(norm.get("es_multi_intervalo", False)),
            norm.get("intervalos_json") or "[]",
        )
    out = await _fetch_informe_full(db, row["id"])
    out.pop("pdf_base64", None)
    return out


@router.patch("/informes-ajuste/{informe_id}", summary="Actualizar parcialmente Informe de Ajuste y recalcular EMT/PDF")
@router.put("/informes-ajuste/{informe_id}", summary="Editar Informe de Ajuste y recalcular EMT/PDF")
async def actualizar_informe_ajuste(
    informe_id: int,
    body: InformeAjusteBody,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    await asegurar_tablas_informes_async(db)
    actual = await _fetch_informe_full(db, informe_id)
    if normalizar_estado_informe(actual.get("estado")) == ESTADO_APROBADO:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="El informe ya está APROBADO. Devuélvelo a corrección antes de editarlo.",
        )
    upd_dict = body.model_dump(exclude_unset=True)
    upd_dict.pop("numero_informe", None)
    upd_dict.pop("folio_bloqueado", None)
    enviar_rev = bool(upd_dict.pop("enviar_a_revision", False))
    estado_req = upd_dict.pop("estado", None)
    estado_dest = (
        ESTADO_PENDIENTE_REVISION
        if enviar_rev
        else normalizar_estado_informe(estado_req or actual.get("estado"))
    )
    merged = dict(actual, **upd_dict)
    if (
        "patrones_ids" in upd_dict
        and not upd_dict.get("patrones_ids")
        and not upd_dict.get("patrones_utilizados")
        and not upd_dict.get("patrones_snapshot")
    ):
        merged["patrones_utilizados"] = []
        merged["patrones_snapshot"] = []
    merged["estado"] = estado_dest
    try:
        validar_patrones_para_estado(merged, estado_dest)
        norm = _recalcular_y_normalizar_payload(merged)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    norm["estado"] = estado_dest

    f_serv_iso = parsear_fecha_iso(norm.get("fecha_servicio"))
    f_prox_iso = parsear_fecha_iso(norm.get("fecha_proximo_servicio"))
    f_serv = date.fromisoformat(f_serv_iso) if f_serv_iso else date.today()
    f_prox = date.fromisoformat(f_prox_iso) if f_prox_iso else None
    es_ent = bool(actual.get("es_entrenamiento") or norm.get("es_entrenamiento")) or str(norm.get("folio_os") or "").upper().startswith("ENT-")

    async with _tx_async(db):
        num_actual = str(actual.get("numero_informe") or "").strip() or None
        folio_bloq = bool(actual.get("folio_bloqueado")) or bool(num_actual)
        if estado_dest == ESTADO_PENDIENTE_REVISION and not num_actual:
            num_actual = await reservar_consecutivo_informe_async(db, es_entrenamiento=es_ent)
            folio_bloq = True
        norm["numero_informe"] = num_actual
        norm["folio_bloqueado"] = folio_bloq
        pdf_bytes = generar_pdf_informe_ajuste(norm)
        pdf_b64 = base64.b64encode(pdf_bytes).decode("ascii")
        await db.execute(
            """
            UPDATE informes_servicio
            SET cliente_nombre = $1, cliente_direccion = $2, fecha_servicio = $3, fecha_proximo_servicio = $4,
                marca = $5, modelo = $6, numero_serie = $7, id_instrumento = $8, ubicacion = $9,
                tipo_instrumento = $10, capacidad_maxima = $11, division_e = $12, unidad_medida = $13,
                clase_exactitud = $14, tramos_emt_json = $15, patrones_json = $16,
                metodo_ajuste = $17, norma_aplicable = $18, trazabilidad_nota = $19,
                mediciones_json = $20, repetibilidad_json = $21, excentricidad_json = $22, aplica_excentricidad = $23,
                observaciones = $24, dictamen = $25,
                max_error_inicial = $26, max_error_final = $27,
                tecnico_nombre = $28, firma_tecnico_b64 = $29, correo_destino = $30,
                estado = $31, pdf_base64 = $32,
                motivo_no_excentricidad = $34, forma_excentricidad = $35, aplica_cargas_sustitucion = $36,
                numero_informe = $37, folio_bloqueado = $38,
                excentricidad_icono = $39, excentricidad_otro_especificacion = $40,
                es_multi_intervalo = $41, intervalos_json = $42,
                updated_at = NOW()
            WHERE id = $33
            """,
            norm.get("cliente_nombre") or "", norm.get("cliente_direccion") or "", f_serv, f_prox,
            norm.get("marca") or "", norm.get("modelo") or "", norm.get("numero_serie") or "",
            norm.get("id_instrumento") or "", norm.get("ubicacion") or "", norm.get("tipo_instrumento") or "",
            float(norm["capacidad_maxima"]), float(norm["division_e"]), norm["unidad_medida"],
            norm["clase_exactitud"], _json_dumps_safe(norm["tramos_emt"]),
            _json_dumps_safe(norm["patrones_utilizados"]),
            norm.get("metodo_ajuste") or DEFAULT_METODO_AJUSTE, norm.get("norma_aplicable") or DEFAULT_NORMA_APLICABLE,
            norm.get("trazabilidad_nota") or DEFAULT_TRAZABILIDAD,
            _json_dumps_safe(norm["mediciones"]),
            _json_dumps_safe(norm.get("repetibilidad") or []),
            _json_dumps_safe(norm.get("excentricidad") or []),
            bool(norm.get("aplica_excentricidad", True)),
            norm.get("observaciones") or "", norm.get("dictamen") or "",
            float(norm["max_error_inicial"]), float(norm["max_error_final"]),
            norm.get("tecnico_nombre") or "", norm.get("firma_tecnico_b64") or "", norm.get("correo_destino") or "",
            estado_dest, pdf_b64, int(informe_id),
            norm.get("motivo_no_excentricidad") or "",
            norm.get("forma_excentricidad") or "rectangular",
            bool(norm.get("aplica_cargas_sustitucion", False)),
            num_actual,
            folio_bloq,
            norm.get("excentricidad_icono") or "",
            norm.get("excentricidad_otro_especificacion") or "",
            bool(norm.get("es_multi_intervalo", False)),
            norm.get("intervalos_json") or "[]",
        )
    out = await _fetch_informe_full(db, informe_id)
    out.pop("pdf_base64", None)
    return out


async def ejecutar_enviar_a_revision_informe(informe_id: int, db, current_user: dict) -> dict:
    """Transiciona un informe BORRADOR -> PENDIENTE_REVISION, reserva/bloquea folio atómico y regenera PDF."""
    await asegurar_tablas_informes_async(db)
    async with _tx_async(db):
        inf = await _fetch_informe_full(db, informe_id)
        if normalizar_estado_informe(inf.get("estado")) == ESTADO_APROBADO:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="El informe ya está APROBADO.")
        try:
            validar_patrones_para_estado(inf, ESTADO_PENDIENTE_REVISION)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

        es_ent = bool(inf.get("es_entrenamiento")) or str(inf.get("folio_os") or "").upper().startswith("ENT-")
        num = str(inf.get("numero_informe") or "").strip() or None
        if not num:
            num = await reservar_consecutivo_informe_async(db, es_entrenamiento=es_ent)
        inf["numero_informe"] = num
        inf["folio_bloqueado"] = True
        inf["estado"] = ESTADO_PENDIENTE_REVISION
        pdf_bytes = generar_pdf_informe_ajuste(inf)
        pdf_b64 = base64.b64encode(pdf_bytes).decode("ascii")
        await db.execute(
            "UPDATE informes_servicio SET estado = $1, pdf_base64 = $2, numero_informe = $3, folio_bloqueado = TRUE, updated_at = NOW() WHERE id = $4",
            ESTADO_PENDIENTE_REVISION, pdf_b64, num, int(informe_id),
        )
    out = await _fetch_informe_full(db, informe_id)
    out.pop("pdf_base64", None)
    return out


@router.post("/informes-ajuste/{informe_id}/enviar-revision", summary="Enviar Informe de Ajuste a Revisión (PENDIENTE_REVISION)")
async def enviar_a_revision_informe(
    informe_id: int,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    return await ejecutar_enviar_a_revision_informe(informe_id=informe_id, db=db, current_user=current_user)


async def ejecutar_devolver_correccion_informe(informe_id: int, nota: str, db, current_user: dict) -> dict:
    """Devuelve un informe a BORRADOR con nota de corrección. Solo Admin, Recepción o Logística."""
    if not puede_revisar_informe(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Acceso denegado: Solo Admin, Logística o Recepción pueden devolver un informe a corrección.",
        )
    nota_clean = str(nota or "").strip()
    if len(nota_clean) < 3:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="La nota de corrección es obligatoria.")
    await asegurar_tablas_informes_async(db)
    inf = await _fetch_informe_full(db, informe_id)
    inf["estado"] = ESTADO_BORRADOR
    inf["nota_correccion"] = nota_clean
    inf["reviso_usuario_id"] = None
    inf["reviso_nombre"] = ""
    inf["reviso_puesto"] = ""
    inf["reviso_firma_b64"] = ""
    inf["reviso_fecha"] = None
    if inf.get("numero_informe"):
        inf["folio_bloqueado"] = True
    pdf_bytes = generar_pdf_informe_ajuste(inf)
    pdf_b64 = base64.b64encode(pdf_bytes).decode("ascii")
    await db.execute(
        """
        UPDATE informes_servicio
        SET estado = $1, nota_correccion = $2,
            reviso_usuario_id = NULL, reviso_nombre = NULL, reviso_puesto = NULL,
            reviso_firma_b64 = NULL, reviso_fecha = NULL,
            folio_bloqueado = CASE WHEN numero_informe IS NOT NULL AND TRIM(numero_informe) <> '' THEN TRUE ELSE COALESCE(folio_bloqueado, FALSE) END,
            pdf_base64 = $3, updated_at = NOW()
        WHERE id = $4
        """,
        ESTADO_BORRADOR, nota_clean, pdf_b64, int(informe_id),
    )
    out = await _fetch_informe_full(db, informe_id)
    out.pop("pdf_base64", None)
    return out


@router.post("/informes-ajuste/{informe_id}/devolver-correccion", summary="Devolver Informe de Ajuste a corrección (BORRADOR)")
async def devolver_correccion_informe(
    informe_id: int,
    body: DevolverCorreccionBody,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    return await ejecutar_devolver_correccion_informe(
        informe_id=informe_id, nota=body.nota, db=db, current_user=current_user
    )


async def ejecutar_revisar_y_firmar_informe(informe_id: int, db, current_user: dict) -> dict:
    """Lógica de revisión y estampado automático de la firma guardada del usuario revisor."""
    if not puede_revisar_informe(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Acceso denegado: Solo Admin, Logística o Recepción pueden revisar y firmar informes.",
        )
    await asegurar_tablas_informes_async(db)
    uid = int(current_user["id"])
    u_row = await db.fetchrow(
        """
        SELECT id, nombre_completo, COALESCE(rol, 'Usuario') AS rol,
               COALESCE(NULLIF(TRIM(puesto_firma), ''), '') AS puesto,
               COALESCE(NULLIF(TRIM(firma_base64), ''), NULLIF(TRIM(firma_digital), ''), '') AS firma_b64
        FROM cat_tecnicos
        WHERE id = $1
        """,
        uid,
    )
    if not u_row or not (u_row["firma_b64"] or "").strip():
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "error_code": "SIN_FIRMA_REVISOR",
                "detail": "Tu usuario aún no tiene firma registrada. Solicítala en la tablet para firmar y sincronizar antes de autorizar el informe.",
            },
        )

    firma_revisor_saneada = str(u_row["firma_b64"] or "").strip()
    try:
        firma_revisor_saneada = sanear_firma_png_b64(firma_revisor_saneada)
    except Exception:
        pass

    puesto_raw = str((dict(u_row).get("puesto") if not isinstance(u_row, (list, tuple)) else u_row[3]) or "").strip()
    reviso_puesto_real = await resolver_puesto_firmante_async(
        db,
        usuario_id=u_row["id"],
        nombre=u_row["nombre_completo"],
        puesto_guardado=puesto_raw,
        es_revisor=True,
    )

    async with _tx_async(db):
        inf = await _fetch_informe_full(db, informe_id)
        try:
            validar_patrones_para_estado(inf, ESTADO_APROBADO)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
        es_ent = bool(inf.get("es_entrenamiento")) or str(inf.get("folio_os") or "").upper().startswith("ENT-")
        num = str(inf.get("numero_informe") or "").strip() or None
        if not num:
            num = await reservar_consecutivo_informe_async(db, es_entrenamiento=es_ent)
        now_dt = datetime.now()
        inf["numero_informe"] = num
        inf["folio_bloqueado"] = True
        inf["reviso_usuario_id"] = u_row["id"]
        inf["reviso_nombre"] = u_row["nombre_completo"]
        inf["reviso_puesto"] = reviso_puesto_real
        inf["reviso_firma_b64"] = firma_revisor_saneada
        inf["reviso_fecha"] = now_dt.isoformat()
        inf["nota_correccion"] = ""
        inf["estado"] = ESTADO_APROBADO

        pdf_bytes = generar_pdf_informe_ajuste(inf)
        pdf_b64 = base64.b64encode(pdf_bytes).decode("ascii")

        await db.execute(
            """
            UPDATE informes_servicio
            SET reviso_usuario_id = $1, reviso_nombre = $2, reviso_puesto = $3,
                reviso_firma_b64 = $4, reviso_fecha = $5, estado = $6,
                nota_correccion = '', pdf_base64 = $7,
                numero_informe = COALESCE(numero_informe, $9), folio_bloqueado = TRUE,
                updated_at = NOW()
            WHERE id = $8
            """,
            u_row["id"], u_row["nombre_completo"], reviso_puesto_real,
            firma_revisor_saneada, now_dt, ESTADO_APROBADO, pdf_b64, int(informe_id), num,
        )
    out = await _fetch_informe_full(db, informe_id)
    out.pop("pdf_base64", None)
    return out


@router.post("/informes-ajuste/{informe_id}/revisar-firmar", summary="Revisar informe y estampar automáticamente la firma del revisor")
async def revisar_firmar_informe(
    informe_id: int,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    return await ejecutar_revisar_y_firmar_informe(informe_id=informe_id, db=db, current_user=current_user)


@router.get("/informes-ajuste/{informe_id}/pdf", summary="Descargar PDF corporativo de 2 páginas")
async def descargar_pdf_informe_ajuste(
    informe_id: int,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    await asegurar_tablas_informes_async(db)
    inf = await _fetch_informe_full(db, informe_id)
    pdf_bytes = generar_pdf_informe_ajuste(inf)
    num_lbl = inf.get("numero_informe") or "BORRADOR"
    fol_safe = sanitizar_folio_archivo(inf.get("folio_os") or "OS") or "OS"
    fname = f"Informe_Ajuste_{sanitizar_folio_archivo(num_lbl)}_{fol_safe}.pdf".replace(" ", "_")
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="{fname}"',
            "Cache-Control": "no-store, no-cache, must-revalidate",
        },
    )


async def ejecutar_enviar_informe_ajuste(informe_id: int, correo_destino: str, cc_adicional: str, db) -> dict:
    await asegurar_tablas_informes_async(db)
    dest = str(correo_destino or "").strip()
    if "@" not in dest:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="El correo de destino es obligatorio y debe ser válido.")

    inf = await _fetch_informe_full(db, informe_id)
    es_ent = bool(inf.get("es_entrenamiento")) or str(inf.get("numero_informe") or "").startswith("ENT-")
    pdf_bytes = generar_pdf_informe_ajuste(inf)
    num_lbl = inf.get("numero_informe") or "BORRADOR"
    fol_safe = sanitizar_folio_archivo(inf.get("folio_os") or "OS") or "OS"
    fname = f"Informe_Ajuste_{sanitizar_folio_archivo(num_lbl)}_{fol_safe}.pdf".replace(" ", "_")
    asunto = f"Informe de Servicio {inf['numero_informe']} — OS {inf['folio_os']} — {inf['cliente_nombre']}"
    if es_ent:
        asunto = f"[ENTRENAMIENTO] {asunto}"

    import asyncio
    ok = await asyncio.to_thread(
        _enviar_smtp_sync,
        dest,
        "" if es_ent else (cc_adicional or ""),
        asunto,
        construir_cuerpo_correo_informe_html(inf),
        f"Adjuntamos Informe de Servicio {inf['numero_informe']} (OS {inf['folio_os']}).",
        [(fname, pdf_bytes)],
        es_ent,
        not es_ent,
    )
    if not ok:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="No se pudo enviar el correo SMTP.")

    cc_guardado = "" if es_ent else RECEPCION_EMAIL
    if not es_ent and (cc_adicional or "").strip():
        cc_guardado = f"{RECEPCION_EMAIL}, {cc_adicional.strip()}"

    await db.execute(
        """
        UPDATE informes_servicio
        SET correo_destino = $1, correo_cc = $2, correo_enviado = TRUE,
            fecha_envio_correo = NOW(),
            estado = CASE WHEN reviso_firma_b64 IS NOT NULL AND TRIM(reviso_firma_b64) <> '' THEN 'Enviado' ELSE estado END,
            updated_at = NOW()
        WHERE id = $3
        """,
        dest, cc_guardado, int(informe_id),
    )
    return {
        "ok": True,
        "correo_destino": dest,
        "correo_cc": cc_guardado,
        "es_entrenamiento": es_ent,
    }


@router.post("/informes-ajuste/{informe_id}/enviar", summary="Enviar Informe de Ajuste en PDF con CC automático a Recepción")
async def enviar_informe_ajuste(
    informe_id: int,
    body: EnviarInformeBody,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    return await ejecutar_enviar_informe_ajuste(
        informe_id=informe_id,
        correo_destino=body.correo_destino,
        cc_adicional=body.cc_adicional or "",
        db=db,
    )


async def ejecutar_enviar_informes_correo_admin(
    body: EnviarInformesAdminBody,
    db,
    current_user: dict,
) -> dict:
    """Envía 1 o más Informes de Ajuste en estado APROBADO con CC automático a Recepción (solo ADMIN)."""
    if not es_admin(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Acceso denegado: solo el rol ADMIN puede enviar Informes de Ajuste por correo.",
        )

    await asegurar_tablas_informes_async(db)

    ids_clean: List[int] = []
    seen_ids: set[int] = set()
    for raw_id in body.informes_ids or []:
        iid = int(raw_id)
        if iid not in seen_ids:
            seen_ids.add(iid)
            ids_clean.append(iid)
    if not ids_clean:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Debes seleccionar al menos un informe aprobado para enviar.",
        )

    try:
        para_list, cc_list, smtp_recipients = construir_destinatarios_con_cc_recepcion(
            body.para,
            body.cc_adicional or "",
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

    informes: List[dict] = []
    faltantes: List[str] = []
    no_aprobados: List[str] = []
    for iid in ids_clean:
        try:
            inf = await _fetch_informe_full(db, iid)
        except HTTPException as exc:
            if exc.status_code == status.HTTP_404_NOT_FOUND:
                faltantes.append(f"#{iid}")
                continue
            raise
        if normalizar_estado_informe(inf.get("estado")) != ESTADO_APROBADO:
            lbl = inf.get("numero_informe") or inf.get("folio_os") or f"#{iid}"
            no_aprobados.append(str(lbl))
        informes.append(inf)

    if faltantes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Informe(s) no encontrado(s): {', '.join(faltantes)}",
        )
    if no_aprobados:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Solo se pueden enviar informes en estado APROBADO. No aprobados: {', '.join(no_aprobados)}",
        )

    adjuntos, comprimido_zip = preparar_adjuntos_multi_informes(informes)
    folios = [str(inf.get("numero_informe") or inf.get("folio_os") or f"#{inf.get('id')}") for inf in informes]
    asunto_final = str(body.asunto or "").strip()
    if not asunto_final:
        if len(informes) == 1:
            asunto_final = f"Informe de Ajuste {folios[0]} — OS {informes[0].get('folio_os') or ''} — Básculas PESA"
        else:
            asunto_final = f"Informes de Ajuste ({', '.join(folios)}) — Básculas PESA"
    html_body = construir_cuerpo_correo_multi_informes_html(informes, mensaje_personalizado=body.mensaje or "")

    try:
        await asyncio.to_thread(
            enviar_correo_multi_informes_smtp_sync,
            para=para_list,
            cc=cc_list,
            smtp_recipients=smtp_recipients,
            asunto=asunto_final,
            html_body=html_body,
            adjuntos=adjuntos,
        )
    except Exception as exc:
        logger.error("Error enviando correo multi-informe Admin: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Error enviando correo SMTP: {exc}",
        )

    actor = str(
        current_user.get("nombre_completo")
        or current_user.get("nombre")
        or current_user.get("username")
        or "Administrador"
    ).strip()
    para_txt = ", ".join(para_list)
    cc_txt = ", ".join(cc_list)
    now_mx = ahora_mexico_naive()

    lote_info: Dict[str, Any] = {}
    if callable(getattr(db, "fetch", None)) and callable(getattr(db, "fetchrow", None)):
        try:
            lote_info = await registrar_lote_envio_async(
                db,
                informes=informes,
                para_list=para_list,
                cc_list=cc_list,
                asunto=asunto_final,
                mensaje=str(body.mensaje or "").strip(),
                enviado_por=actor,
                enviado_at=now_mx,
                lote_origen_id=body.lote_origen_id,
            )
        except Exception as exc_lote:
            logger.warning("No se pudo registrar lote de envío en informes_envios_lotes: %s", exc_lote)
            lote_info = {}
    lote_id = lote_info.get("lote_id")

    for iid in ids_clean:
        await db.execute(
            """
            UPDATE informes_servicio
            SET enviado_correo_at = $1,
                enviado_a_correo = $2,
                enviado_por = $3,
                correo_destino = $2,
                correo_cc = $4,
                correo_enviado = TRUE,
                fecha_envio_correo = $1,
                ultimo_lote_envio_id = COALESCE($6, ultimo_lote_envio_id),
                updated_at = NOW()
            WHERE id = $5
            """,
            now_mx,
            para_txt,
            actor,
            cc_txt,
            int(iid),
            lote_id,
        )

    return {
        "ok": True,
        "enviados": len(informes),
        "folios": folios,
        "para": para_list,
        "cc": cc_list,
        "comprimido_zip": comprimido_zip,
        "lote_id": lote_id,
        "codigo_lote": lote_info.get("codigo_lote"),
        "total_reenvios": lote_info.get("total_reenvios", 0),
        "ultimo_reenvio_at": lote_info.get("ultimo_reenvio_at"),
        "enviado_at": now_mx.isoformat(),
    }


@router.post(
    "/admin/informes-ajuste/enviar-correo",
    summary="Enviar 1 o más Informes de Ajuste APROBADOS por correo con CC automático a Recepción (Solo ADMIN)",
)
async def enviar_informes_correo_admin(
    body: EnviarInformesAdminBody,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    return await ejecutar_enviar_informes_correo_admin(body=body, db=db, current_user=current_user)


async def ejecutar_listar_lotes_enviados(
    *,
    q: str = "",
    desde: str = "",
    hasta: str = "",
    page: int = 1,
    limit: int = 35,
    db=None,
    current_user: dict,
) -> dict:
    """Lista los lotes enviados (agrupación exacta de Aprobados y Enviados)."""
    if not (es_admin(current_user) or puede_revisar_informe(current_user)):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Acceso denegado: no cuentas con permisos para consultar el historial de lotes enviados.",
        )

    await asegurar_tablas_informes_async(db)
    await backfill_lotes_enviados_async(db)

    rows_lotes = await db.fetch(
        """
        SELECT id, codigo_lote, cliente_resumen, total_informes, folios_resumen,
               informes_ids_json, para_correos, cc_correos, COALESCE(asunto, '') AS asunto,
               COALESCE(mensaje, '') AS mensaje, enviado_por, enviado_at,
               lote_origen_id, COALESCE(total_reenvios, 0) AS total_reenvios, ultimo_reenvio_at
        FROM informes_envios_lotes
        WHERE lote_origen_id IS NULL
        ORDER BY COALESCE(ultimo_reenvio_at, enviado_at) DESC, id DESC
        """
    )

    lotes_raw: List[dict] = []
    all_ids: List[int] = []
    for r in (rows_lotes or []):
        d = dict(r)
        raw_ids = _json_loads_safe(d.get("informes_ids_json"), [])
        ids_lt = [int(x) for x in raw_ids if str(x).isdigit()]
        d["_ids"] = ids_lt
        all_ids.extend(ids_lt)
        lotes_raw.append(d)

    infs_by_id: Dict[int, Dict[str, Any]] = {}
    if all_ids:
        rows_infs = await db.fetch(
            """
            SELECT id, numero_informe, folio_os, cliente_nombre, marca, modelo,
                   numero_serie, tecnico_nombre, fecha_servicio, fecha_emision, estado
            FROM informes_servicio
            WHERE id = ANY($1::int[])
            """,
            list(set(all_ids)),
        )
        for ri in (rows_infs or []):
            di = dict(ri)
            marca_mod = f"{di.get('marca') or ''} {di.get('modelo') or ''}".strip()
            serie = str(di.get("numero_serie") or "").strip()
            eq = f"{marca_mod} · S/N {serie}".strip(" ·") if (marca_mod or serie) else "—"
            f_srv = di.get("fecha_servicio") or di.get("fecha_emision") or ""
            if hasattr(f_srv, "isoformat"):
                f_srv = f_srv.isoformat()[:10]
            infs_by_id[int(di["id"])] = {
                "id": int(di["id"]),
                "numero_informe": str(di.get("numero_informe") or f"INF-{di['id']}"),
                "folio_os": str(di.get("folio_os") or ""),
                "cliente": str(di.get("cliente_nombre") or ""),
                "cliente_nombre": str(di.get("cliente_nombre") or ""),
                "equipo_serie": eq,
                "tecnico": str(di.get("tecnico_nombre") or ""),
                "tecnico_nombre": str(di.get("tecnico_nombre") or ""),
                "fecha_servicio": str(f_srv)[:10],
                "estado": normalizar_estado_informe(di.get("estado")),
            }

    q_low = str(q or "").strip().lower()
    desde_s = str(desde or "").strip()[:10]
    hasta_s = str(hasta or "").strip()[:10]
    filtrados: List[dict] = []
    for lt in lotes_raw:
        infs = [infs_by_id[iid] for iid in lt["_ids"] if iid in infs_by_id]
        env_at = lt.get("enviado_at")
        ult_r = lt.get("ultimo_reenvio_at")
        if hasattr(env_at, "isoformat"):
            env_at = env_at.isoformat()
        if hasattr(ult_r, "isoformat"):
            ult_r = ult_r.isoformat()
        fecha_cmp = str(env_at or "")[:10]
        if desde_s and fecha_cmp and fecha_cmp < desde_s:
            continue
        if hasta_s and fecha_cmp and fecha_cmp > hasta_s:
            continue

        item = {
            "id": int(lt["id"]),
            "codigo_lote": str(lt.get("codigo_lote") or ""),
            "cliente_resumen": str(lt.get("cliente_resumen") or ""),
            "total_informes": int(lt.get("total_informes") or len(infs)),
            "folios_resumen": str(lt.get("folios_resumen") or ""),
            "informes_ids": lt["_ids"],
            "para_correos": str(lt.get("para_correos") or ""),
            "cc_correos": str(lt.get("cc_correos") or ""),
            "asunto": str(lt.get("asunto") or ""),
            "mensaje": str(lt.get("mensaje") or ""),
            "enviado_por": str(lt.get("enviado_por") or ""),
            "enviado_at": env_at,
            "total_reenvios": int(lt.get("total_reenvios") or 0),
            "ultimo_reenvio_at": ult_r,
            "informes": infs,
        }
        if q_low:
            hay = " ".join([
                item["codigo_lote"],
                item["cliente_resumen"],
                item["folios_resumen"],
                item["para_correos"],
                item["cc_correos"],
                item["asunto"],
                item["enviado_por"],
                " ".join(f"{x['numero_informe']} {x['folio_os']} {x['cliente']} {x['equipo_serie']}" for x in infs),
            ]).lower()
            if q_low not in hay:
                continue
        filtrados.append(item)

    total = len(filtrados)
    lim = max(1, min(200, int(limit or 35)))
    pages = max(1, (total + lim - 1) // lim)
    p_cur = max(1, min(int(page or 1), pages))
    start = (p_cur - 1) * lim
    return {
        "items": filtrados[start:start + lim],
        "total": total,
        "total_informes_enviados": sum(int(x["total_informes"]) for x in filtrados),
        "page": p_cur,
        "limit": lim,
        "pages": pages,
        "correo_recepcion": obtener_correo_recepcion(),
    }


@router.get(
    "/admin/informes-ajuste/lotes-enviados",
    summary="Listar historial de Informes de Ajuste Aprobados y Enviados agrupados por lote",
)
async def listar_lotes_enviados_endpoint(
    q: str = Query("", description="Buscar por folio (ej. P2960), correo destino, cliente o código de lote"),
    desde: str = Query("", description="Fecha inicial YYYY-MM-DD"),
    hasta: str = Query("", description="Fecha final YYYY-MM-DD"),
    page: int = Query(1, ge=1),
    limit: int = Query(35, ge=1, le=200),
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    return await ejecutar_listar_lotes_enviados(
        q=q,
        desde=desde,
        hasta=hasta,
        page=page,
        limit=limit,
        db=db,
        current_user=current_user,
    )
