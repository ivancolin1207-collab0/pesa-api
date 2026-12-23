"""
pesa_api/routers/equipos.py — Expediente Maestro Autónomo de Básculas y Celdas (v4.2.0).

Endpoints (montados en /api/equipos y /api/v1/equipos):
  GET    /                -> Listar / buscar equipos por cliente, sucursal, ID, SN, marca, modelo o celda
  GET    /{equipo_ref}    -> Detalle completo del equipo + historial técnico cronológico
  POST   /                -> Crear ficha curada manualmente (Solo Admin)
  PATCH  /{equipo_id}     -> Editar ficha técnica (Solo Admin, curado_manual=TRUE)
  POST   /{equipo_id}/fusionar -> Fusionar ficha duplicada en otra (Solo Admin)
"""
from __future__ import annotations

import datetime as _dt
import logging
import re as _re
import sys
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from pesa_api.core.database import get_db
from pesa_api.core.security import get_current_user, require_roles

_SERVICIOS_DIR = str(Path(__file__).resolve().parents[2] / "servicios_pesa")
if _SERVICIOS_DIR not in sys.path:
    sys.path.insert(0, _SERVICIOS_DIR)

from services.equipo_service import (  # noqa: E402
    asegurar_tablas_equipos_async,
    es_documento_re,
    formatear_resumen_celdas,
    limpiar_valor_real,
    merge_campos_no_destructivo,
    normalizar_identificador,
    sincronizar_equipo_por_folio_async,
    validar_campos_obligatorios_re,
)
from nom010_engine import normalizar_intervalos, parse_intervalos_lista  # noqa: E402


def parse_opt_float_re(val: Any) -> Optional[float]:
    """Extrae un float positivo/numérico de campos como '2500 kg' o '0.5' para columnas FLOAT."""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip()
    if not s:
        return None
    s_norm = _re.sub(r"(?<=\d)[,\s](?=\d{3}(?:\D|$))", "", s)
    if "," in s_norm and "." not in s_norm:
        s_norm = s_norm.replace(",", ".")
    m = _re.search(r"(-?\d+(?:\.\d+)?)", s_norm)
    if not m:
        return None
    try:
        return float(m.group(1))
    except Exception:
        return None


async def validar_y_sincronizar_re_payload(
    *,
    folio: str,
    tipo_documento: Any,
    payload: Optional[dict[str, Any]],
    existing_row: Optional[dict[str, Any]] = None,
    permitir_fisico_sin_campos: bool = False,
    modalidad: Any = None,
) -> None:
    """Valida los 10 campos obligatorios de RE (HTTP 400 si falta alguno)."""
    if not es_documento_re(folio, tipo_documento, payload):
        return
    eff_mod = str(modalidad or (payload.get("modalidad") if isinstance(payload, dict) else "") or (existing_row.get("modalidad") if isinstance(existing_row, dict) else "") or "").strip().upper()
    has_dt = bool(isinstance(payload, dict) and payload.get("datos_tecnicos_json"))
    if permitir_fisico_sin_campos and eff_mod == "FISICO" and not has_dt:
        return
    faltantes = validar_campos_obligatorios_re(payload, existing_row=existing_row)
    if faltantes:
        raise HTTPException(
            status_code=400,
            detail=f"Faltan campos obligatorios en Revisión de Báscula (RE): {', '.join(faltantes)}",
        )

router = APIRouter()
logger = logging.getLogger("pesa_api.equipos")


class EquipoCuradoBody(BaseModel):
    cliente_id: Optional[int] = None
    cliente_nombre: Optional[str] = None
    sucursal_id: Optional[int] = None
    sucursal_nombre: Optional[str] = None
    id_equipo: Optional[str] = None
    numero_serie: Optional[str] = None
    marca: Optional[str] = None
    modelo: Optional[str] = None
    ubicacion: Optional[str] = None
    tipo_instrumento: Optional[str] = None
    capacidad_max: Optional[str] = None
    division_min: Optional[str] = None
    unidad: Optional[str] = "kg"
    funcionamiento: Optional[str] = None
    puntos_apoyo: Optional[int] = None
    aplica_excentricidad: Optional[bool] = None
    motivo_no_excentricidad: Optional[str] = None
    aplica_cargas_sustitucion: Optional[bool] = None
    es_multi_intervalo: Optional[bool] = None
    intervalos: Optional[list[dict[str, Any]]] = None
    intervalos_json: Optional[str] = None
    indicador_marca: Optional[str] = None
    indicador_modelo: Optional[str] = None
    indicador_sn: Optional[str] = None
    celda_marca: Optional[str] = None
    celda_modelo: Optional[str] = None
    celda_capacidad: Optional[str] = None
    celda_cantidad: Optional[int] = None
    celda_tipo: Optional[str] = None
    caja_sumas_marca: Optional[str] = None
    caja_sumas_modelo: Optional[str] = None
    caja_sumas_canales: Optional[int] = None
    observaciones_tecnicas: Optional[str] = None


class FusionarEquipoBody(BaseModel):
    source_equipo_id: int


def _serializar_equipo_row(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    cl_res = out.pop("cliente_nombre_resuelto", None)
    suc_res = out.pop("sucursal_nombre_resuelto", None)
    if cl_res:
        out["cliente_nombre"] = cl_res
    if suc_res:
        out["sucursal_nombre"] = suc_res
    out["id_indicador"] = out.get("id_equipo") or ""
    out["resumen_celdas"] = formatear_resumen_celdas(out)
    _iv_ser = parse_intervalos_lista(out.get("intervalos_json") or out.get("intervalos"))
    _mi_ser = bool(out.get("es_multi_intervalo")) and len(_iv_ser) >= 2
    out["es_multi_intervalo"] = _mi_ser
    out["intervalos"] = _iv_ser if _mi_ser else []
    import json as _json_eq_ser
    out["intervalos_json"] = _json_eq_ser.dumps(_iv_ser, ensure_ascii=False) if _mi_ser else "[]"
    out["ultima_fecha_revision"] = out.get("ultima_revision_fecha")
    out["ultimo_tecnico_revision"] = out.get("ultima_revision_tecnico")
    out["ultimo_folio_revision"] = out.get("ultima_revision_folio")
    out["ultima_fecha_os"] = out.get("ultima_fecha_servicio")
    raw_det = out.get("detalle_celdas_json") or out.get("celdas_snapshot")
    if raw_det:
        try:
            import json as _json
            out["detalle_celdas"] = _json.loads(raw_det) if isinstance(raw_det, str) else raw_det
        except Exception:
            out["detalle_celdas"] = {}
    for k in (
        "ultima_fecha_servicio", "ultima_revision_fecha",
        "ultima_fecha_revision", "ultima_fecha_os",
        "created_at", "updated_at", "fecha",
    ):
        v = out.get(k)
        if isinstance(v, _dt.datetime):
            out[k] = v.isoformat()
        elif isinstance(v, _dt.date):
            out[k] = v.isoformat()[:10]
    return out


@router.get("", summary="Listar / buscar básculas registradas por cliente y sucursal")
@router.get("/", include_in_schema=False)
async def listar_equipos(
    cliente_id: Optional[int] = Query(None),
    sucursal_id: Optional[int] = Query(None),
    q: Optional[str] = Query(None),
    solo_con_revision: bool = Query(False),
    solo_con_celdas: bool = Query(False),
    limit: int = Query(150, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    await asegurar_tablas_equipos_async(db)

    where = ["ec.activo IS NOT FALSE"]
    params: list[Any] = []
    idx = 1

    if cliente_id is not None:
        where.append(f"ec.cliente_id = ${idx}")
        params.append(int(cliente_id))
        idx += 1
    if sucursal_id is not None:
        where.append(f"ec.sucursal_id = ${idx}")
        params.append(int(sucursal_id))
        idx += 1
    if solo_con_revision or solo_con_celdas:
        where.append(
            "(ec.ultima_revision_folio IS NOT NULL OR COALESCE(TRIM(ec.celda_modelo),'') <> '' "
            "OR COALESCE(TRIM(ec.celda_marca),'') <> '' OR ec.celda_cantidad IS NOT NULL)"
        )
    q_clean = (q or "").strip()
    if q_clean:
        like = f"%{q_clean}%"
        where.append(
            f"(COALESCE(ec.id_equipo,'') ILIKE ${idx} OR COALESCE(ec.numero_serie,'') ILIKE ${idx} "
            f"OR COALESCE(ec.marca,'') ILIKE ${idx} OR COALESCE(ec.modelo,'') ILIKE ${idx} "
            f"OR COALESCE(ec.ubicacion,'') ILIKE ${idx} OR COALESCE(ec.celda_modelo,'') ILIKE ${idx} "
            f"OR COALESCE(ec.celda_marca,'') ILIKE ${idx} OR COALESCE(ec.cliente_nombre,'') ILIKE ${idx} "
            f"OR COALESCE(ec.ultima_revision_folio,'') ILIKE ${idx} "
            f"OR EXISTS (SELECT 1 FROM equipos_historial ehq WHERE ehq.equipo_id = ec.id AND ehq.folio ILIKE ${idx}))"
        )
        params.append(like)
        idx += 1

    where_sql = " AND ".join(where)
    total = int(
        await db.fetchval(f"SELECT COUNT(*) FROM equipos_cliente ec WHERE {where_sql}", *params) or 0
    )
    rows = await db.fetch(
        f"""
        SELECT
            ec.*,
            COALESCE(NULLIF(TRIM(ec.cliente_nombre), ''), cl.razon_social, '') AS cliente_nombre_resuelto,
            COALESCE(NULLIF(TRIM(ec.sucursal_nombre), ''), cs.nombre_sucursal, '') AS sucursal_nombre_resuelto,
            COALESCE(rev_cnt.total_rev, 0) AS total_revisiones
        FROM equipos_cliente ec
        LEFT JOIN (SELECT DISTINCT ON (id) id, razon_social FROM cat_clientes ORDER BY id) cl
               ON cl.id = ec.cliente_id
        LEFT JOIN (SELECT DISTINCT ON (id) id, nombre_sucursal FROM cliente_sucursales ORDER BY id) cs
               ON cs.id = ec.sucursal_id
        LEFT JOIN (
            SELECT equipo_id, COUNT(*) AS total_rev
            FROM equipos_historial
            WHERE UPPER(tipo_doc) IN ('RE', 'OSOCC', 'OSOB')
            GROUP BY equipo_id
        ) rev_cnt ON rev_cnt.equipo_id = ec.id
        WHERE {where_sql}
        ORDER BY ec.ultima_fecha_servicio DESC NULLS LAST, ec.updated_at DESC, ec.id DESC
        LIMIT ${idx} OFFSET ${idx + 1}
        """,
        *params,
        limit,
        offset,
    )
    equipos_list = [_serializar_equipo_row(dict(r)) for r in rows]
    return {"total": total, "equipos": equipos_list}


@router.get("/{equipo_ref}", summary="Expediente completo de báscula + historial cronológico")
async def get_equipo_detalle(
    equipo_ref: str,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    await asegurar_tablas_equipos_async(db)

    row = None
    if equipo_ref.isdigit():
        row = await db.fetchrow(
            """
            SELECT
                ec.*,
                COALESCE(NULLIF(TRIM(ec.cliente_nombre), ''), cl.razon_social, '') AS cliente_nombre_resuelto,
                COALESCE(NULLIF(TRIM(ec.sucursal_nombre), ''), cs.nombre_sucursal, '') AS sucursal_nombre_resuelto
            FROM equipos_cliente ec
            LEFT JOIN (SELECT DISTINCT ON (id) id, razon_social FROM cat_clientes ORDER BY id) cl ON cl.id = ec.cliente_id
            LEFT JOIN (SELECT DISTINCT ON (id) id, nombre_sucursal FROM cliente_sucursales ORDER BY id) cs ON cs.id = ec.sucursal_id
            WHERE ec.id = $1
            """,
            int(equipo_ref),
        )
    if row is None:
        norm_ref = normalizar_identificador(equipo_ref)
        if norm_ref:
            row = await db.fetchrow(
                """
                SELECT
                    ec.*,
                    COALESCE(NULLIF(TRIM(ec.cliente_nombre), ''), cl.razon_social, '') AS cliente_nombre_resuelto,
                    COALESCE(NULLIF(TRIM(ec.sucursal_nombre), ''), cs.nombre_sucursal, '') AS sucursal_nombre_resuelto
                FROM equipos_cliente ec
                LEFT JOIN (SELECT DISTINCT ON (id) id, razon_social FROM cat_clientes ORDER BY id) cl ON cl.id = ec.cliente_id
                LEFT JOIN (SELECT DISTINCT ON (id) id, nombre_sucursal FROM cliente_sucursales ORDER BY id) cs ON cs.id = ec.sucursal_id
                WHERE ec.activo IS NOT FALSE AND (ec.id_equipo_norm = $1 OR ec.numero_serie_norm = $1)
                ORDER BY ec.updated_at DESC
                LIMIT 1
                """,
                norm_ref,
            )
    if row is None:
        raise HTTPException(status_code=404, detail=f"Equipo {equipo_ref!r} no encontrado")

    equipo = _serializar_equipo_row(dict(row))
    hist_rows = await db.fetch(
        """
        SELECT eh.*, os.id AS os_id, os.pdf_url AS os_pdf_url, os.pdf_path AS os_pdf_path,
               (COALESCE(LENGTH(os.pdf_base64), 0) > 100 OR COALESCE(LENGTH(os.pdf_b64), 0) > 100) AS has_pdf
        FROM equipos_historial eh
        LEFT JOIN ordenes_servicio os ON os.folio_os = eh.folio
        WHERE eh.equipo_id = $1
        ORDER BY eh.fecha DESC NULLS LAST, eh.id DESC
        """,
        equipo["id"],
    )
    historial: list[dict[str, Any]] = []
    rev_celdas: list[dict[str, Any]] = []
    ord_serv: list[dict[str, Any]] = []
    for h in hist_rows:
        hd = dict(h)
        hd["pdf_url"] = hd.get("pdf_url") or hd.pop("os_pdf_url", None) or (f"/api/v1/os/{hd.get('folio')}/pdf" if hd.get("folio") and hd.get("has_pdf") else None)
        hd["pdf_path"] = hd.get("pdf_path") or hd.pop("os_pdf_path", None)
        ser = _serializar_equipo_row(hd)
        historial.append(ser)
        if str(ser.get("tipo_doc") or "").upper() in ("RE", "OSOCC", "OSOB"):
            rev_celdas.append(ser)
        else:
            ord_serv.append(ser)
    equipo["historial"] = historial
    equipo["revisiones_celdas"] = rev_celdas
    equipo["ordenes_servicio"] = ord_serv
    equipo["total_revisiones"] = len(rev_celdas)
    return equipo


@router.post("", summary="Crear ficha curada de báscula (Solo Admin)")
@router.post("/", include_in_schema=False)
async def crear_equipo_manual(
    body: EquipoCuradoBody,
    db=Depends(get_db),
    current_user: dict = Depends(require_roles("admin", "administrador", "logistica")),
):
    await asegurar_tablas_equipos_async(db)
    id_eq = limpiar_valor_real(body.id_equipo)
    ns = limpiar_valor_real(body.numero_serie)
    iv_raw_in = body.intervalos if body.intervalos is not None else body.intervalos_json
    try:
        iv_norm = normalizar_intervalos(
            bool(body.es_multi_intervalo),
            iv_raw_in,
            capacidad_max=body.capacidad_max,
            division_min=body.division_min,
        )
    except ValueError as e_iv:
        raise HTTPException(status_code=400, detail=str(e_iv))
    es_mi_val = bool(iv_norm.get("es_multi_intervalo"))
    import json as _json_eq_cr
    iv_json_val = _json_eq_cr.dumps(iv_norm["intervalos"], ensure_ascii=False) if es_mi_val else "[]"
    cap_val_cr = str(iv_norm["capacidad_max"]) if es_mi_val else limpiar_valor_real(body.capacidad_max)
    div_val_cr = str(iv_norm["division_min"]) if es_mi_val else limpiar_valor_real(body.division_min)
    new_id = await db.fetchval(
        """
        INSERT INTO equipos_cliente (
            cliente_id, cliente_nombre, sucursal_id, sucursal_nombre,
            id_equipo, id_equipo_norm, numero_serie, numero_serie_norm,
            marca, modelo, ubicacion, tipo_instrumento,
            capacidad_max, division_min, unidad, funcionamiento, puntos_apoyo,
            aplica_excentricidad, motivo_no_excentricidad, aplica_cargas_sustitucion,
            es_multi_intervalo, intervalos_json,
            indicador_marca, indicador_modelo, indicador_sn,
            celda_marca, celda_modelo, celda_capacidad, celda_cantidad, celda_tipo,
            caja_sumas_marca, caja_sumas_modelo, caja_sumas_canales,
            observaciones_tecnicas, curado_manual, activo, created_at, updated_at
        ) VALUES (
            $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12,
            $13, $14, $15, $16, $17, $18, $19, $20, $33, $34, $21, $22, $23,
            $24, $25, $26, $27, $28, $29, $30, $31, $32, TRUE, TRUE, NOW(), NOW()
        ) RETURNING id
        """,
        body.cliente_id, body.cliente_nombre, body.sucursal_id, body.sucursal_nombre,
        id_eq, normalizar_identificador(id_eq), ns, normalizar_identificador(ns),
        limpiar_valor_real(body.marca), limpiar_valor_real(body.modelo),
        limpiar_valor_real(body.ubicacion), limpiar_valor_real(body.tipo_instrumento),
        cap_val_cr, div_val_cr,
        limpiar_valor_real(body.unidad) or "kg", limpiar_valor_real(body.funcionamiento),
        body.puntos_apoyo, body.aplica_excentricidad, limpiar_valor_real(body.motivo_no_excentricidad),
        body.aplica_cargas_sustitucion,
        limpiar_valor_real(body.indicador_marca), limpiar_valor_real(body.indicador_modelo), limpiar_valor_real(body.indicador_sn),
        limpiar_valor_real(body.celda_marca), limpiar_valor_real(body.celda_modelo),
        limpiar_valor_real(body.celda_capacidad), body.celda_cantidad, limpiar_valor_real(body.celda_tipo),
        limpiar_valor_real(body.caja_sumas_marca), limpiar_valor_real(body.caja_sumas_modelo), body.caja_sumas_canales,
        limpiar_valor_real(body.observaciones_tecnicas),
        es_mi_val, iv_json_val,
    )
    return await get_equipo_detalle(str(new_id), db=db, current_user=current_user)


@router.patch("/{equipo_id}", summary="Editar y curar ficha técnica de báscula (Solo Admin)")
async def actualizar_equipo_manual(
    equipo_id: int,
    body: EquipoCuradoBody,
    db=Depends(get_db),
    current_user: dict = Depends(require_roles("admin", "administrador", "logistica")),
):
    await asegurar_tablas_equipos_async(db)
    existing = await db.fetchrow("SELECT * FROM equipos_cliente WHERE id = $1", equipo_id)
    if existing is None:
        raise HTTPException(status_code=404, detail="Equipo no encontrado")

    id_eq = limpiar_valor_real(body.id_equipo)
    ns = limpiar_valor_real(body.numero_serie)
    iv_raw_in = body.intervalos if body.intervalos is not None else body.intervalos_json
    if body.es_multi_intervalo is None and iv_raw_in is None:
        es_mi_val = bool(existing.get("es_multi_intervalo"))
        iv_json_val = existing.get("intervalos_json") or "[]"
        cap_val_upd = limpiar_valor_real(body.capacidad_max)
        div_val_upd = limpiar_valor_real(body.division_min)
    else:
        es_mi_req = bool(body.es_multi_intervalo) if body.es_multi_intervalo is not None else bool(existing.get("es_multi_intervalo"))
        try:
            iv_norm = normalizar_intervalos(
                es_mi_req,
                iv_raw_in if iv_raw_in is not None else existing.get("intervalos_json"),
                capacidad_max=body.capacidad_max or existing.get("capacidad_max"),
                division_min=body.division_min or existing.get("division_min"),
            )
        except ValueError as e_iv:
            raise HTTPException(status_code=400, detail=str(e_iv))
        es_mi_val = bool(iv_norm.get("es_multi_intervalo"))
        import json as _json_eq_upd
        iv_json_val = _json_eq_upd.dumps(iv_norm["intervalos"], ensure_ascii=False) if es_mi_val else "[]"
        cap_val_upd = str(iv_norm["capacidad_max"]) if es_mi_val else limpiar_valor_real(body.capacidad_max)
        div_val_upd = str(iv_norm["division_min"]) if es_mi_val else limpiar_valor_real(body.division_min)

    await db.execute(
        """
        UPDATE equipos_cliente SET
            id_equipo = COALESCE($1, id_equipo),
            id_equipo_norm = $2,
            numero_serie = COALESCE($3, numero_serie),
            numero_serie_norm = $4,
            marca = $5, modelo = $6, ubicacion = $7, tipo_instrumento = $8,
            capacidad_max = $9, division_min = $10, unidad = $11, funcionamiento = $12,
            puntos_apoyo = $13, aplica_excentricidad = $14, motivo_no_excentricidad = $15,
            aplica_cargas_sustitucion = $16,
            es_multi_intervalo = $30, intervalos_json = $31,
            indicador_marca = $17, indicador_modelo = $18, indicador_sn = $19,
            celda_marca = $20, celda_modelo = $21, celda_capacidad = $22, celda_cantidad = $23, celda_tipo = $24,
            caja_sumas_marca = $25, caja_sumas_modelo = $26, caja_sumas_canales = $27,
            observaciones_tecnicas = $28,
            curado_manual = TRUE, updated_at = NOW()
        WHERE id = $29
        """,
        id_eq, normalizar_identificador(id_eq if id_eq is not None else existing["id_equipo"]),
        ns, normalizar_identificador(ns if ns is not None else existing["numero_serie"]),
        limpiar_valor_real(body.marca), limpiar_valor_real(body.modelo),
        limpiar_valor_real(body.ubicacion), limpiar_valor_real(body.tipo_instrumento),
        cap_val_upd, div_val_upd,
        limpiar_valor_real(body.unidad) or existing["unidad"] or "kg",
        limpiar_valor_real(body.funcionamiento),
        body.puntos_apoyo, body.aplica_excentricidad, limpiar_valor_real(body.motivo_no_excentricidad),
        body.aplica_cargas_sustitucion,
        limpiar_valor_real(body.indicador_marca), limpiar_valor_real(body.indicador_modelo), limpiar_valor_real(body.indicador_sn),
        limpiar_valor_real(body.celda_marca), limpiar_valor_real(body.celda_modelo),
        limpiar_valor_real(body.celda_capacidad), body.celda_cantidad, limpiar_valor_real(body.celda_tipo),
        limpiar_valor_real(body.caja_sumas_marca), limpiar_valor_real(body.caja_sumas_modelo), body.caja_sumas_canales,
        limpiar_valor_real(body.observaciones_tecnicas),
        equipo_id,
        es_mi_val, iv_json_val,
    )
    return await get_equipo_detalle(str(equipo_id), db=db, current_user=current_user)


@router.post("/{equipo_id}/fusionar", summary="Fusionar ficha duplicada en otra ficha principal (Solo Admin)")
async def fusionar_equipos(
    equipo_id: int,
    body: FusionarEquipoBody,
    db=Depends(get_db),
    current_user: dict = Depends(require_roles("admin", "administrador", "logistica")),
):
    if body.source_equipo_id == equipo_id:
        raise HTTPException(status_code=400, detail="No puedes fusionar un equipo consigo mismo.")
    target = await db.fetchrow("SELECT * FROM equipos_cliente WHERE id = $1", equipo_id)
    source = await db.fetchrow("SELECT * FROM equipos_cliente WHERE id = $1", body.source_equipo_id)
    if not target or not source:
        raise HTTPException(status_code=404, detail="Equipo destino u origen no encontrado.")

    merged = merge_campos_no_destructivo(dict(target), dict(source))
    await db.execute(
        """
        INSERT INTO equipos_historial (
            equipo_id, folio, tipo_doc, fecha, tecnico_id, tecnico_nombre,
            tipo_servicio, estado, resumen_tecnico, celdas_snapshot, pdf_url, pdf_path
        )
        SELECT $1, folio, tipo_doc, fecha, tecnico_id, tecnico_nombre,
               tipo_servicio, estado, resumen_tecnico, celdas_snapshot, pdf_url, pdf_path
        FROM equipos_historial WHERE equipo_id = $2
        ON CONFLICT (equipo_id, folio) DO NOTHING
        """,
        equipo_id, body.source_equipo_id,
    )
    await db.execute("DELETE FROM equipos_historial WHERE equipo_id = $1", body.source_equipo_id)
    await db.execute("UPDATE equipos_cliente SET activo = FALSE, updated_at = NOW() WHERE id = $1", body.source_equipo_id)
    await db.execute(
        """
        UPDATE equipos_cliente SET
            celda_marca = $1, celda_modelo = $2, celda_capacidad = $3, celda_cantidad = $4,
            indicador_marca = $5, indicador_modelo = $6, indicador_sn = $7,
            caja_sumas_marca = $8, caja_sumas_modelo = $9,
            total_servicios = (SELECT COUNT(*) FROM equipos_historial WHERE equipo_id = $10),
            updated_at = NOW()
        WHERE id = $10
        """,
        merged.get("celda_marca"), merged.get("celda_modelo"), merged.get("celda_capacidad"), merged.get("celda_cantidad"),
        merged.get("indicador_marca"), merged.get("indicador_modelo"), merged.get("indicador_sn"),
        merged.get("caja_sumas_marca"), merged.get("caja_sumas_modelo"),
        equipo_id,
    )
    return await get_equipo_detalle(str(equipo_id), db=db, current_user=current_user)
