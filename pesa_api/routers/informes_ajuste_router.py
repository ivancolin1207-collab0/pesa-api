# -*- coding: utf-8 -*-
"""Router FastAPI para Informes de Servicio (Ajuste Metrológico NOM-010-SCFI-1994),
Catálogo Editable de Pesas Patrón (11 juegos precargados) y Firma propia (/usuarios/mi-firma).
"""
from __future__ import annotations

import base64
import logging
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel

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
    DEFAULT_TRAZABILIDAD,
    _hidrata_row_informe,
    _json_dumps_safe,
    _recalcular_y_normalizar_payload,
    asegurar_tablas_informes_async,
    construir_borrador_desde_os,
    construir_cuerpo_correo_informe_html,
    generar_siguiente_numero_informe_async,
)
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
    trazabilidad_nota: Optional[str] = DEFAULT_TRAZABILIDAD
    mediciones: Optional[List[Dict[str, Any]]] = None
    observaciones: Optional[str] = ""
    dictamen: Optional[str] = None
    tecnico_id: Optional[int] = None
    tecnico_nombre: Optional[str] = ""
    firma_tecnico_b64: Optional[str] = ""
    es_entrenamiento: bool = False
    correo_destino: Optional[str] = ""


class EnviarInformeBody(BaseModel):
    correo_destino: str
    cc_adicional: Optional[str] = ""


class MiFirmaBody(BaseModel):
    firma_base64: Optional[str] = None
    firma_digital: Optional[str] = None
    puesto_firma: Optional[str] = None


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
    uid = current_user.get("id")
    row = await db.fetchrow(
        """
        SELECT id, nombre_completo, COALESCE(usuario, ''), COALESCE(rol, 'Usuario'),
               COALESCE(NULLIF(TRIM(puesto_firma), ''), COALESCE(rol, '')),
               COALESCE(NULLIF(TRIM(firma_base64), ''), NULLIF(TRIM(firma_digital), ''), '') AS firma_b64,
               firma_actualizada_at, COALESCE(firma_recabada_por, '')
        FROM cat_tecnicos
        WHERE id = $1
        """,
        int(uid),
    )
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Perfil de usuario no encontrado.")
    firma_b64 = row["firma_b64"] or ""
    upd = row["firma_actualizada_at"]
    return {
        "ok": True,
        "usuario_id": row["id"],
        "nombre_completo": row["nombre_completo"],
        "usuario": row[2],
        "rol": row[3],
        "puesto_firma": row[4],
        "tiene_firma": bool(firma_b64.strip()),
        "firma_base64": firma_b64,
        "firma_actualizada_at": upd.isoformat() if hasattr(upd, "isoformat") else upd,
        "firma_recabada_por": row[7],
    }


@router.put("/usuarios/mi-firma", summary="Actualizar firma del usuario autenticado")
@router.post("/usuarios/mi-firma", include_in_schema=False)
async def put_mi_firma_perfil(
    body: MiFirmaBody,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    await asegurar_tablas_informes_async(db)
    firma_b64 = _clean_b64(body.firma_base64 or body.firma_digital)
    if not firma_b64:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Firma vacía.")
    uid = int(current_user["id"])
    row = await db.fetchrow(
        """
        UPDATE cat_tecnicos
        SET firma_digital = $1,
            firma_base64 = $1,
            firma_actualizada_at = NOW(),
            firma_recabada_por = $2,
            puesto_firma = COALESCE($3, puesto_firma)
        WHERE id = $4
        RETURNING id, nombre_completo, COALESCE(rol, ''), firma_actualizada_at
        """,
        firma_b64,
        str(current_user.get("username") or "Auto"),
        body.puesto_firma,
        uid,
    )
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Usuario no encontrado.")
    return {
        "ok": True,
        "usuario_id": row["id"],
        "nombre_completo": row["nombre_completo"],
        "rol": row[2],
        "tiene_firma": True,
        "firma_base64": firma_b64,
    }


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
@router.get("/informes-ajuste/desde-os/{folio_os}", summary="Precargar borrador de Informe de Ajuste desde una OS")
async def precargar_desde_os(
    folio_os: str,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    await asegurar_tablas_informes_async(db)
    os_row = await db.fetchrow(
        """
        SELECT os.id, os.folio_os, os.fecha, os.id_cliente, os.id_tecnico,
               COALESCE(c.razon_social, os.cliente, '') AS cliente_nombre,
               COALESCE(cs.nombre_sucursal, c.direccion, '') AS sucursal_nombre,
               COALESCE(cs.direccion, c.direccion, '') AS cliente_direccion,
               COALESCE(t.nombre_completo, os.tecnico, '') AS tecnico_nombre,
               COALESCE(os.firma_tecnico_b64, os.firma_tecnico_descargada, t.firma_base64, t.firma_digital, '') AS firma_tecnico_b64,
               os.marca, os.modelo,
               COALESCE(os.ns, os.indicador_sn, os.indicador_serie, '') AS serie,
               os.id_equipo, os.ubicacion, os.tipo_instrumento,
               COALESCE(NULLIF(TRIM(os.capacidad_maxima::text), ''), NULLIF(TRIM(os.alcance_max::text), ''), NULLIF(TRIM(os.cap_maxima::text), ''), NULLIF(TRIM(os.instrumento_capacidad::text), ''), '') AS capacidad_maxima,
               COALESCE(NULLIF(TRIM(os.division_minima::text), ''), NULLIF(TRIM(os.div_verificacion::text), ''), NULLIF(TRIM(os.div_minima::text), ''), NULLIF(TRIM(os.instrumento_division::text), ''), '') AS division_minima,
               COALESCE(os.unidad_medida, 'kg') AS unidad_medida,
               COALESCE(os.observaciones_tecnico, os.observaciones, '') AS observaciones,
               os.correo_destino, os.correo_cliente,
               COALESCE(os.usa_sustitucion, FALSE) AS usa_sustitucion,
               COALESCE(os.aplica_cargas_sustitucion, FALSE) AS aplica_cargas_sustitucion,
               COALESCE(os.es_entrenamiento, FALSE) AS es_entrenamiento,
               os.datos_tecnicos_json
        FROM ordenes_servicio os
        LEFT JOIN cat_clientes c ON c.id = os.id_cliente
        LEFT JOIN cliente_sucursales cs ON cs.id = os.sucursal_id
        LEFT JOIN cat_tecnicos t ON t.id = os.id_tecnico
        WHERE UPPER(os.folio_os) = UPPER($1)
        LIMIT 1
        """,
        folio_os.strip(),
    )
    if not os_row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"OS {folio_os} no encontrada.")

    det = await db.fetch(
        """
        SELECT punto_id, valor_nominal, lectura_inicial, lectura_final, error_fila
        FROM det_exactitud
        WHERE id_os = $1
        ORDER BY punto_id ASC
        """,
        os_row["id"],
    )
    return construir_borrador_desde_os(dict(os_row), [dict(r) for r in det])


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
            f"(numero_informe ILIKE ${idx} OR folio_os ILIKE ${idx} OR cliente_nombre ILIKE ${idx} OR COALESCE(numero_serie,'') ILIKE ${idx})"
        )
    if estado.strip():
        params.append(estado.strip())
        clauses.append(f"LOWER(estado) = LOWER(${len(params)})")
    if es_entrenamiento is True:
        clauses.append("(COALESCE(es_entrenamiento, FALSE) = TRUE OR numero_informe LIKE 'ENT-%')")
    elif es_entrenamiento is False:
        clauses.append("(COALESCE(es_entrenamiento, FALSE) = FALSE AND numero_informe NOT LIKE 'ENT-%')")

    params.append(limit)
    rows = await db.fetch(
        f"""
        SELECT id, numero_informe, os_id, folio_os, cliente_nombre, cliente_direccion,
               fecha_servicio, fecha_emision, marca, modelo, numero_serie, id_instrumento,
               ubicacion, tipo_instrumento, capacidad_maxima, division_e, unidad_medida,
               clase_exactitud, tramos_emt_json, patrones_json, trazabilidad_nota,
               mediciones_json, observaciones, dictamen, max_error_inicial, max_error_final,
               tecnico_id, tecnico_nombre,
               reviso_usuario_id, reviso_nombre, reviso_puesto, reviso_fecha,
               (reviso_firma_b64 IS NOT NULL AND TRIM(reviso_firma_b64) <> '') AS tiene_firma_revisor,
               estado, es_entrenamiento, correo_destino, correo_cc, correo_enviado, fecha_envio_correo
        FROM informes_servicio
        WHERE {' AND '.join(clauses)}
        ORDER BY id DESC
        LIMIT ${len(params)}
        """,
        *params,
    )
    return [_hidrata_row_informe(dict(r)) for r in rows]


@router.get("/informes-ajuste/{informe_id}", summary="Obtener detalle completo de un Informe de Ajuste")
async def obtener_informe_ajuste(
    informe_id: int,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    await asegurar_tablas_informes_async(db)
    row = await db.fetchrow("SELECT * FROM informes_servicio WHERE id = $1", int(informe_id))
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Informe no encontrado.")
    out = _hidrata_row_informe(dict(row))
    out.pop("pdf_base64", None)
    return out


async def _fetch_informe_full(db, informe_id: int) -> dict:
    row = await db.fetchrow("SELECT * FROM informes_servicio WHERE id = $1", int(informe_id))
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Informe no encontrado.")
    return _hidrata_row_informe(dict(row))


@router.post("/informes-ajuste", summary="Crear Informe de Ajuste y generar consecutivo (P2935+)")
async def crear_informe_ajuste(
    body: InformeAjusteBody,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    await asegurar_tablas_informes_async(db)
    payload = body.model_dump()
    es_ent = bool(payload.get("es_entrenamiento")) or str(payload.get("folio_os") or "").upper().startswith("ENT-")
    payload["es_entrenamiento"] = es_ent
    norm = _recalcular_y_normalizar_payload(payload)
    num = payload.get("numero_informe") or await generar_siguiente_numero_informe_async(db, es_entrenamiento=es_ent)
    norm["numero_informe"] = num

    pdf_bytes = generar_pdf_informe_ajuste(norm)
    pdf_b64 = base64.b64encode(pdf_bytes).decode("ascii")

    f_serv = date.fromisoformat(norm["fecha_servicio"][:10]) if norm.get("fecha_servicio") else date.today()
    f_emis = date.fromisoformat(norm["fecha_emision"][:10]) if norm.get("fecha_emision") else date.today()

    row = await db.fetchrow(
        """
        INSERT INTO informes_servicio (
            numero_informe, os_id, folio_os, equipo_id, cliente_id, cliente_nombre, cliente_direccion,
            fecha_servicio, fecha_emision, marca, modelo, numero_serie, id_instrumento, ubicacion,
            tipo_instrumento, capacidad_maxima, division_e, unidad_medida, clase_exactitud,
            tramos_emt_json, patrones_json, trazabilidad_nota, mediciones_json, observaciones,
            dictamen, max_error_inicial, max_error_final, tecnico_id, tecnico_nombre, firma_tecnico_b64,
            estado, es_entrenamiento, correo_destino, correo_cc, pdf_base64, created_by
        )
        VALUES (
            $1, $2, $3, $4, $5, $6, $7,
            $8, $9, $10, $11, $12, $13, $14,
            $15, $16, $17, $18, $19,
            $20, $21, $22, $23, $24,
            $25, $26, $27, $28, $29, $30,
            'Pendiente de Revisión', $31, $32, $33, $34, $35
        )
        RETURNING id
        """,
        num, norm.get("os_id"), norm.get("folio_os") or "", norm.get("equipo_id"), norm.get("cliente_id"),
        norm.get("cliente_nombre") or "", norm.get("cliente_direccion") or "",
        f_serv, f_emis,
        norm.get("marca") or "", norm.get("modelo") or "", norm.get("numero_serie") or "",
        norm.get("id_instrumento") or "", norm.get("ubicacion") or "", norm.get("tipo_instrumento") or "",
        float(norm["capacidad_maxima"]), float(norm["division_e"]), norm["unidad_medida"], norm["clase_exactitud"],
        _json_dumps_safe(norm["tramos_emt"]), _json_dumps_safe(norm["patrones_utilizados"]),
        norm.get("trazabilidad_nota") or DEFAULT_TRAZABILIDAD, _json_dumps_safe(norm["mediciones"]),
        norm.get("observaciones") or "", norm.get("dictamen") or "",
        float(norm["max_error_inicial"]), float(norm["max_error_final"]),
        norm.get("tecnico_id"), norm.get("tecnico_nombre") or "", norm.get("firma_tecnico_b64") or "",
        es_ent, norm.get("correo_destino") or "", "" if es_ent else RECEPCION_EMAIL,
        pdf_b64, str(current_user.get("username") or ""),
    )
    out = await _fetch_informe_full(db, row["id"])
    out.pop("pdf_base64", None)
    return out


@router.put("/informes-ajuste/{informe_id}", summary="Editar Informe de Ajuste y recalcular EMT/PDF")
async def actualizar_informe_ajuste(
    informe_id: int,
    body: InformeAjusteBody,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    await asegurar_tablas_informes_async(db)
    actual = await _fetch_informe_full(db, informe_id)
    merged = dict(actual, **body.model_dump(exclude_unset=True))
    norm = _recalcular_y_normalizar_payload(merged)
    pdf_bytes = generar_pdf_informe_ajuste(norm)
    pdf_b64 = base64.b64encode(pdf_bytes).decode("ascii")

    f_serv = date.fromisoformat(str(norm["fecha_servicio"])[:10]) if norm.get("fecha_servicio") else date.today()
    await db.execute(
        """
        UPDATE informes_servicio
        SET cliente_nombre = $1, cliente_direccion = $2, fecha_servicio = $3,
            marca = $4, modelo = $5, numero_serie = $6, id_instrumento = $7, ubicacion = $8,
            tipo_instrumento = $9, capacidad_maxima = $10, division_e = $11, unidad_medida = $12,
            clase_exactitud = $13, tramos_emt_json = $14, patrones_json = $15, trazabilidad_nota = $16,
            mediciones_json = $17, observaciones = $18, dictamen = $19,
            max_error_inicial = $20, max_error_final = $21,
            tecnico_nombre = $22, firma_tecnico_b64 = $23, correo_destino = $24,
            pdf_base64 = $25, updated_at = NOW()
        WHERE id = $26
        """,
        norm.get("cliente_nombre") or "", norm.get("cliente_direccion") or "", f_serv,
        norm.get("marca") or "", norm.get("modelo") or "", norm.get("numero_serie") or "",
        norm.get("id_instrumento") or "", norm.get("ubicacion") or "", norm.get("tipo_instrumento") or "",
        float(norm["capacidad_maxima"]), float(norm["division_e"]), norm["unidad_medida"],
        norm["clase_exactitud"], _json_dumps_safe(norm["tramos_emt"]),
        _json_dumps_safe(norm["patrones_utilizados"]), norm.get("trazabilidad_nota") or DEFAULT_TRAZABILIDAD,
        _json_dumps_safe(norm["mediciones"]), norm.get("observaciones") or "", norm.get("dictamen") or "",
        float(norm["max_error_inicial"]), float(norm["max_error_final"]),
        norm.get("tecnico_nombre") or "", norm.get("firma_tecnico_b64") or "", norm.get("correo_destino") or "",
        pdf_b64, int(informe_id),
    )
    out = await _fetch_informe_full(db, informe_id)
    out.pop("pdf_base64", None)
    return out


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
               COALESCE(NULLIF(TRIM(puesto_firma), ''), COALESCE(rol, 'Control de Calidad')) AS puesto,
               COALESCE(NULLIF(TRIM(firma_base64), ''), NULLIF(TRIM(firma_digital), ''), '') AS firma_b64
        FROM cat_tecnicos
        WHERE id = $1
        """,
        uid,
    )
    if not u_row or not (u_row["firma_b64"] or "").strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Tu perfil no tiene firma registrada. Regístrala en 'Mi Firma' o solicita al Administrador recabarla en su tablet.",
        )

    inf = await _fetch_informe_full(db, informe_id)
    now_dt = datetime.now()
    inf["reviso_usuario_id"] = u_row["id"]
    inf["reviso_nombre"] = u_row["nombre_completo"]
    inf["reviso_puesto"] = u_row["puesto"]
    inf["reviso_firma_b64"] = u_row["firma_b64"]
    inf["reviso_fecha"] = now_dt.isoformat()
    inf["estado"] = "Revisado y Firmado"

    pdf_bytes = generar_pdf_informe_ajuste(inf)
    pdf_b64 = base64.b64encode(pdf_bytes).decode("ascii")

    await db.execute(
        """
        UPDATE informes_servicio
        SET reviso_usuario_id = $1, reviso_nombre = $2, reviso_puesto = $3,
            reviso_firma_b64 = $4, reviso_fecha = $5, estado = 'Revisado y Firmado',
            pdf_base64 = $6, updated_at = NOW()
        WHERE id = $7
        """,
        u_row["id"], u_row["nombre_completo"], u_row["puesto"],
        u_row["firma_b64"], now_dt, pdf_b64, int(informe_id),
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
    fname = f"Informe_Ajuste_{inf['numero_informe']}_{inf['folio_os']}.pdf".replace(" ", "_")
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="{fname}"',
            "Cache-Control": "no-store",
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
    fname = f"Informe_Ajuste_{inf['numero_informe']}_{inf['folio_os']}.pdf".replace(" ", "_")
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
