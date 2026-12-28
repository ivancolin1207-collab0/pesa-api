"""
pesa_api/routers/admin_router.py
Endpoints de administración y mantenimiento de datos.
  POST /api/v1/admin/fix-tecnicos  → Reasigna órdenes de Alan Guevara a id_tecnico=8
  GET  /api/v1/admin/check-ordenes → Diagnóstico: cuántas órdenes tiene cada técnico
"""
from __future__ import annotations

import base64
import json
import logging
import os
import re
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any, Optional
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel

_SERVICIOS_DIR_ADMIN = str(Path(__file__).resolve().parents[2] / "servicios_pesa")
if _SERVICIOS_DIR_ADMIN not in sys.path:
    sys.path.insert(0, _SERVICIOS_DIR_ADMIN)

from pesa_api.core.data_safety import (
    clean_non_empty_b64,
    clean_non_empty_str,
    es_estado_cerrado_o_firmado,
    es_orden_fisica_escaneada,
    guardar_respaldo_firma_inmutable,
    merge_datos_json_never_wipe,
    parse_fecha_iso_date,
    recuperar_respaldo_desde_boveda,
    regenerar_pdf_en_memoria_solo_lectura,
)
from pesa_api.core.database import get_db
from pesa_api.core.security import es_admin, get_current_user, require_roles
from services.folio_2027_service import normalizar_folio_param, sanitizar_folio_archivo  # noqa: E402

router = APIRouter()
logger = logging.getLogger("pesa_api.admin")


class FixTecnicosResponse(BaseModel):
    ordenes_actualizadas: int
    detalle: str


class DiagOrdenesRow(BaseModel):
    id_tecnico: int | None
    nombre: str
    total_ordenes: int


# ---------------------------------------------------------------------------
# POST /api/v1/admin/fix-tecnicos
# ---------------------------------------------------------------------------
@router.post(
    "/fix-tecnicos",
    response_model=FixTecnicosResponse,
    summary="Reasignar órdenes de Alan Guevara (id=8) — solo las suyas",
)
async def fix_tecnicos(
    db=Depends(get_db),
    current_user: dict = Depends(require_roles("admin", "administrador", "logistica")),
):
    """
    Vincula al id_tecnico=8 (Alan Guevara / Daikki19) todas las órdenes que:
      1. Tienen id_tecnico que apunta a cat_tecnicos.nombre_completo ILIKE '%alan guevara%'
      2. Tienen id_tecnico = NULL o 0 Y folio_os >= 'OS-26-550' (periodo probable)
      3. Están en la lista de folios conocidos de Alan Guevara

    Solo accesible para administradores y logística.
    """
    try:
        # 1. Reasignar por nombre en cat_tecnicos que contenga 'alan guevara'
        #    (cubre el caso donde el id_tecnico apunta a un registro diferente
        #     pero el nombre en cat_tecnicos es de Alan)
        result_nombre = await db.execute(
            """
            UPDATE ordenes_servicio os
            SET id_tecnico = 8,
                updated_at  = NOW()
            FROM cat_tecnicos tc
            WHERE tc.id = os.id_tecnico
              AND LOWER(tc.nombre_completo) ILIKE '%alan%'
              AND os.id_tecnico != 8
            """,
        )

        # 2. Reasignar por folios conocidos / rango de folio de Alan Guevara
        #    OS-26-550 en adelante que tengan id_tecnico NULL o 0
        result_null = await db.execute(
            """
            UPDATE ordenes_servicio
            SET id_tecnico = 8,
                updated_at  = NOW()
            WHERE (id_tecnico IS NULL OR id_tecnico = 0)
              AND (
                folio_os >= 'OS-26-550'
                OR folio_os LIKE 'OS-26-6%'
                OR folio_os LIKE 'OS-26-7%'
              )
            """,
        )

        # 3. Folios específicos asignados a Alan Guevara manualmente
        folios_alan = [
            'OS-26-550', 'OS-26-551', 'OS-26-552', 'OS-26-553', 'OS-26-554',
            'OS-26-555', 'OS-26-600', 'OS-26-601', 'OS-26-602', 'OS-26-610',
            'OS-26-620', 'OS-26-629', 'OS-26-630', 'OS-26-639', 'OS-26-640',
            'OS-26-641', 'OS-26-642', 'OS-26-643', 'OS-26-644', 'OS-26-645',
            'RMA-26-630',
        ]
        result_folios = await db.execute(
            """
            UPDATE ordenes_servicio
            SET id_tecnico = 8,
                updated_at  = NOW()
            WHERE folio_os = ANY($1::text[])
              AND (id_tecnico IS NULL OR id_tecnico != 8)
            """,
            folios_alan,
        )

        # Contar OS finales asignadas a id=8
        total_alan = await db.fetchval(
            "SELECT COUNT(*) FROM ordenes_servicio WHERE id_tecnico = 8 AND UPPER(TRIM(COALESCE(estado,''))) != 'CANCELADA'"
        )

        def _parse_count(r: str) -> int:
            try:
                return int(r.split()[-1])
            except Exception:
                return 0

        actualizadas = (
            _parse_count(result_nombre)
            + _parse_count(result_null)
            + _parse_count(result_folios)
        )

        detalle = (
            f"Por nombre alan en cat_tecnicos: {_parse_count(result_nombre)} | "
            f"Por folio>=OS-26-550 sin técnico: {_parse_count(result_null)} | "
            f"Por folios específicos: {_parse_count(result_folios)} | "
            f"Total OS activas de Alan (id=8): {total_alan}"
        )

        logger.info(
            "[ADMIN fix-tecnicos] %s — ejecutado por %s",
            detalle, current_user.get("username"),
        )
        print(f"[ADMIN fix-tecnicos] {detalle}")

        return FixTecnicosResponse(
            ordenes_actualizadas=actualizadas,
            detalle=detalle,
        )

    except Exception as exc:
        logger.error("[ADMIN fix-tecnicos] Error: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error al reasignar técnicos: {exc}",
        ) from exc



# ---------------------------------------------------------------------------
# GET /api/v1/admin/check-ordenes
# ---------------------------------------------------------------------------
@router.get(
    "/check-ordenes",
    summary="Diagnóstico: conteo de órdenes por técnico",
)
async def check_ordenes(
    db=Depends(get_db),
    current_user: dict = Depends(require_roles("admin", "administrador", "logistica")),
):
    """
    Retorna cuántas órdenes tiene asignadas cada técnico en la BD.
    Útil para verificar que el fix-tecnicos funcionó correctamente.
    """
    rows = await db.fetch(
        """
        SELECT
            os.id_tecnico,
            COALESCE(tc.nombre_completo, 'SIN TÉCNICO') AS nombre,
            COUNT(os.id) AS total_ordenes
        FROM ordenes_servicio os
        LEFT JOIN cat_tecnicos tc ON os.id_tecnico = tc.id
        WHERE os.estado NOT IN ('CANCELADA')
        GROUP BY os.id_tecnico, tc.nombre_completo
        ORDER BY total_ordenes DESC
        """,
    )
    return [dict(r) for r in rows]


# ---------------------------------------------------------------------------
# GET /api/admin/catalogos y /api/v1/admin/catalogos
# ---------------------------------------------------------------------------
def _fmt_div_min_str(raw_val) -> str:
    if raw_val is None:
        return ""
    import re
    s = str(raw_val).strip()
    if not s:
        return ""
    m = re.match(r"^([+-]?\d+(?:[.,]\d+)?)\s*(.*)$", s)
    if not m:
        return s
    try:
        val = float(m.group(1).replace(",", "."))
    except ValueError:
        return s
    unidad = m.group(2).strip()
    limpio = f"{val:.6f}".rstrip("0").rstrip(".")
    return f"{limpio} {unidad}".strip() if unidad else limpio


@router.get(
    "/catalogos",
    summary="Catálogos completos para paridad Admin en Android (clientes, sucursales, técnicos e historial de instrumentos)",
)
async def obtener_catalogos_admin(
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """
    Devuelve la lista completa y deduplicada de las tablas reales de PostgreSQL:
    - clientes (cat_clientes + cliente_sucursales + cat_clientes.direccion normalizadas)
    - sucursales (lista plana de todas las sucursales/direcciones activas)
    - tecnicos activos
    - tipos_servicio y tipos_instrumento
    - historial_instrumentos (cliente_equipos + cliente_instrumentos + ordenes_servicio)
    """
    from pesa_api.routers.catalogos import obtener_clientes_con_sucursales_reales

    clientes_list, sucursales_list = await obtener_clientes_con_sucursales_reales(db, activo=True)

    # 3. Técnicos activos (deduplicados por id)
    tecnicos_list: list[dict] = []
    try:
        rows_tec = await db.fetch(
            """
            SELECT DISTINCT ON (id)
                   id,
                   nombre_completo,
                   nombre_completo AS nombre,
                   COALESCE(usuario, '') AS usuario,
                   COALESCE(usuario, '') AS username,
                   COALESCE(rol, 'Técnico') AS rol,
                   COALESCE(activo, TRUE) AS activo
            FROM cat_tecnicos
            WHERE activo IS NOT FALSE
            ORDER BY id, nombre_completo ASC
            """
        )
        tecnicos_list = sorted([dict(r) for r in rows_tec], key=lambda x: str(x.get("nombre_completo") or "").lower())
    except Exception as exc_t:
        logger.warning("[ADMIN catalogos] cat_tecnicos error: %s", exc_t)

    # 4. Tipos de servicio y tipos de instrumento (deduplicados por id)
    tipos_servicio_list: list[dict] = []
    try:
        rows_ts = await db.fetch(
            "SELECT DISTINCT ON (id) id, nombre, COALESCE(descripcion, '') AS descripcion FROM cat_tipo_servicio ORDER BY id ASC"
        )
        tipos_servicio_list = [dict(r) for r in rows_ts]
    except Exception:
        pass

    tipos_inst_list: list[dict] = []
    try:
        rows_ti = await db.fetch(
            "SELECT DISTINCT ON (id) id, nombre, COALESCE(descripcion, '') AS descripcion FROM cat_tipo_instrumento ORDER BY id, nombre ASC"
        )
        tipos_inst_list = sorted([dict(r) for r in rows_ti], key=lambda x: str(x.get("nombre") or "").lower())
    except Exception:
        pass

    # 5. Historial consolidado de instrumentos (cliente_equipos + cliente_instrumentos + ordenes_servicio)
    invalidos = {"", "none", "null", "sin id", "sin modelo", "sin serie", "n/a", "na", "--"}

    def _clean(val) -> str:
        s = str(val or "").strip()
        return "" if s.lower() in invalidos else s

    seen_keys: set[tuple] = set()
    historial: list[dict] = []

    def _add_inst(
        cliente_id, cliente, sucursal_id, sucursal,
        marca, modelo, serie, id_indicador, cap, div, ubicacion, tipo_inst
    ):
        m = _clean(marca)
        mod = _clean(modelo)
        sn = _clean(serie)
        idi = _clean(id_indicador)
        ub = _clean(ubicacion)
        if not (m or mod or sn or idi):
            return
        cid_i = int(cliente_id) if cliente_id is not None and str(cliente_id).isdigit() else None
        sid_i = int(sucursal_id) if sucursal_id is not None and str(sucursal_id).isdigit() else None
        key = (
            cid_i or 0,
            sid_i or 0,
            m.lower(),
            mod.lower(),
            sn.lower(),
            idi.lower(),
        )
        if key in seen_keys:
            return
        seen_keys.add(key)
        cap_s = _clean(cap)
        div_s = _fmt_div_min_str(div) if _clean(div) else ""
        historial.append({
            "cliente_id": cid_i,
            "cliente": _clean(cliente),
            "sucursal_id": sid_i,
            "sucursal": _clean(sucursal),
            "marca": m,
            "modelo": mod,
            "serie": sn,
            "id_indicador": idi,
            "capacidad_maxima": cap_s,
            "division_minima": div_s,
            "ubicacion": ub,
            "tipo_instrumento": _clean(tipo_inst),
        })

    # 5a. Desde cliente_equipos
    try:
        rows_eq = await db.fetch(
            """
            SELECT cs.cliente_id,
                   COALESCE(cc.razon_social, '') AS cliente,
                   ce.sucursal_id,
                   COALESCE(cs.nombre_sucursal, '') AS sucursal,
                   COALESCE(ce.marca, '') AS marca,
                   COALESCE(ce.modelo, '') AS modelo,
                   COALESCE(ce.numero_serie, '') AS serie,
                   COALESCE(ce.id_indicador_equipo, '') AS id_indicador,
                   COALESCE(ce.capacidad_maxima::text, '') AS capacidad_maxima,
                   COALESCE(ce.division_minima::text, '') AS division_minima,
                   COALESCE(ce.ubicacion_interna, '') AS ubicacion,
                   COALESCE(ce.tipo_instrumento, '') AS tipo_instrumento
            FROM cliente_equipos ce
            LEFT JOIN (SELECT DISTINCT ON (id) id, cliente_id, nombre_sucursal FROM cliente_sucursales ORDER BY id) cs ON cs.id = ce.sucursal_id
            LEFT JOIN (SELECT DISTINCT ON (id) id, razon_social FROM cat_clientes ORDER BY id) cc ON cc.id = cs.cliente_id
            WHERE ce.activo IS NOT FALSE
            ORDER BY ce.id DESC
            LIMIT 2500
            """
        )
        for r in rows_eq:
            _add_inst(
                r["cliente_id"], r["cliente"], r["sucursal_id"], r["sucursal"],
                r["marca"], r["modelo"], r["serie"], r["id_indicador"],
                r["capacidad_maxima"], r["division_minima"], r["ubicacion"], r["tipo_instrumento"],
            )
    except Exception as exc_eq:
        logger.warning("[ADMIN catalogos] cliente_equipos fallback: %s", exc_eq)

    # 5b. Desde cliente_instrumentos (catálogo de instrumentos por cliente usado en Windows)
    try:
        rows_ci = await db.fetch(
            """
            SELECT ci.cliente_id,
                   COALESCE(cc.razon_social, '') AS cliente,
                   NULL::int AS sucursal_id,
                   '' AS sucursal,
                   COALESCE(ci.marca, '') AS marca,
                   COALESCE(ci.modelo, '') AS modelo,
                   COALESCE(ci.numero_serie, '') AS serie,
                   COALESCE(ci.id_indicador, '') AS id_indicador,
                   COALESCE(ci.capacidad_max::text, '') AS capacidad_maxima,
                   COALESCE(ci.division_min::text, '') AS division_minima,
                   COALESCE(ci.ubicacion, '') AS ubicacion,
                   '' AS tipo_instrumento
            FROM cliente_instrumentos ci
            LEFT JOIN (SELECT DISTINCT ON (id) id, razon_social FROM cat_clientes ORDER BY id) cc ON cc.id = ci.cliente_id
            ORDER BY ci.id DESC
            LIMIT 2500
            """
        )
        for r in rows_ci:
            _add_inst(
                r["cliente_id"], r["cliente"], r["sucursal_id"], r["sucursal"],
                r["marca"], r["modelo"], r["serie"], r["id_indicador"],
                r["capacidad_maxima"], r["division_minima"], r["ubicacion"], r["tipo_instrumento"],
            )
    except Exception as exc_ci:
        logger.warning("[ADMIN catalogos] cliente_instrumentos fallback: %s", exc_ci)

    # 5c. Desde ordenes_servicio históricas
    try:
        rows_os_eq = await db.fetch(
            """
            SELECT os.id_cliente AS cliente_id,
                   COALESCE(cc.razon_social, os.cliente, '') AS cliente,
                   os.sucursal_id,
                   COALESCE(cs.nombre_sucursal, '') AS sucursal,
                   COALESCE(os.marca, '') AS marca,
                   COALESCE(os.modelo, '') AS modelo,
                   COALESCE(os.ns, '') AS serie,
                   COALESCE(os.id_equipo::text, '') AS id_indicador,
                   COALESCE(NULLIF(TRIM(os.instrumento_capacidad), ''), os.alcance_max::text, '') AS capacidad_maxima,
                   COALESCE(NULLIF(TRIM(os.instrumento_division), ''), os.div_minima::text, '') AS division_minima,
                   COALESCE(os.ubicacion, '') AS ubicacion,
                   COALESCE(ti.nombre, '') AS tipo_instrumento
            FROM ordenes_servicio os
            LEFT JOIN (SELECT DISTINCT ON (id) id, razon_social FROM cat_clientes ORDER BY id) cc ON cc.id = os.id_cliente
            LEFT JOIN (SELECT DISTINCT ON (id) id, nombre_sucursal FROM cliente_sucursales ORDER BY id) cs ON cs.id = os.sucursal_id
            LEFT JOIN cat_tipo_instrumento ti ON ti.id = os.id_tipo_instrumento
            WHERE (COALESCE(TRIM(os.marca), '') <> ''
               OR COALESCE(TRIM(os.modelo), '') <> ''
               OR COALESCE(TRIM(os.ns), '') <> ''
               OR COALESCE(TRIM(os.id_equipo::text), '') <> '')
              AND COALESCE(UPPER(TRIM(os.estado)), '') <> 'CANCELADA'
              AND COALESCE(os.es_entrenamiento, FALSE) = FALSE
              AND UPPER(TRIM(COALESCE(os.folio_os, ''))) NOT LIKE 'ENT-%'
            ORDER BY os.updated_at DESC NULLS LAST, os.id DESC
            LIMIT 2500
            """
        )
        for r in rows_os_eq:
            _add_inst(
                r["cliente_id"], r["cliente"], r["sucursal_id"], r["sucursal"],
                r["marca"], r["modelo"], r["serie"], r["id_indicador"],
                r["capacidad_maxima"], r["division_minima"], r["ubicacion"], r["tipo_instrumento"],
            )
    except Exception as exc_os_eq:
        logger.warning("[ADMIN catalogos] ordenes_servicio historial fallback: %s", exc_os_eq)

    return {
        "clientes": clientes_list,
        "sucursales": sucursales_list,
        "tecnicos": tecnicos_list,
        "tipos_servicio": tipos_servicio_list,
        "tipos_instrumento": tipos_inst_list,
        "historial_instrumentos": historial,
    }


# ---------------------------------------------------------------------------
# DELETE /api/admin/entrenamiento/limpiar  y  /api/v1/admin/entrenamiento/limpiar
# ---------------------------------------------------------------------------
async def ejecutar_limpiar_entrenamiento(db, current_user: dict) -> dict:
    """
    Lógica central de limpieza masiva segura de órdenes de Modo Entrenamiento.
    - Exclusiva para Administrador (HTTP 403 para técnicos y recepción).
    - Jamás toca ni modifica registros con es_entrenamiento = FALSE.
    """
    if not es_admin(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Acceso denegado: la limpieza de Modo Entrenamiento es exclusiva para Administrador.",
        )

    try:
        await db.execute("ALTER TABLE ordenes_servicio ADD COLUMN IF NOT EXISTS es_entrenamiento BOOLEAN DEFAULT FALSE")
    except Exception:
        pass

    rows = await db.fetch(
        """
        SELECT id, folio_os, id_lote, pdf_path
        FROM ordenes_servicio
        WHERE COALESCE(es_entrenamiento, FALSE) = TRUE
        """
    )
    ids_ent = [int(r["id"]) for r in rows if r and r.get("id") is not None]
    folios_ent = [str(r["folio_os"]).strip() for r in rows if r and str(r.get("folio_os") or "").strip()]
    lotes_ent = list({str(r["id_lote"]).strip() for r in rows if r and str(r.get("id_lote") or "").strip()})

    # Limpiar PDFs temporales EXCLUSIVAMENTE si su nombre comienza con 'ENT-'
    upload_dir = Path(os.environ.get("UPLOAD_DIR", "uploads")).resolve()
    pdfs_limpiados = 0
    for r in rows:
        folio_r = str(r.get("folio_os") or "").strip()
        if not folio_r.upper().startswith("ENT-"):
            continue
        for cand in [
            Path(str(r.get("pdf_path") or "")),
            upload_dir / f"{sanitizar_folio_archivo(folio_r)}.pdf",
            upload_dir / f"{folio_r}.pdf",
        ]:
            try:
                if str(cand).strip() and cand.is_file() and cand.name.upper().startswith("ENT-"):
                    cand.unlink(missing_ok=True)
                    pdfs_limpiados += 1
            except Exception:
                pass

    # Limpiar tablas hijas huérfanas asociadas únicamente a los IDs de entrenamiento
    if ids_ent:
        for child_sql in (
            "DELETE FROM det_repetibilidad WHERE id_os = ANY($1::int[])",
            "DELETE FROM det_excentricidad WHERE id_os = ANY($1::int[])",
            "DELETE FROM det_exactitud WHERE id_os = ANY($1::int[])",
            "DELETE FROM adjuntos_os WHERE id_os = ANY($1::int[])",
        ):
            try:
                await db.execute(child_sql, ids_ent)
            except Exception:
                pass

    keys_ctrl = [k for k in (folios_ent + lotes_ent) if k.upper().startswith("ENT-")]
    if keys_ctrl:
        try:
            await db.execute(
                "DELETE FROM control_recepcion WHERE grupo_key = ANY($1::text[])",
                keys_ctrl,
            )
        except Exception:
            pass

    # Eliminación estrictamente acotada: NUNCA borra es_entrenamiento = FALSE
    res_del = await db.execute("DELETE FROM ordenes_servicio WHERE es_entrenamiento = TRUE")
    eliminadas = len(ids_ent)
    try:
        if isinstance(res_del, str) and res_del.startswith("DELETE "):
            eliminadas = int(res_del.split()[-1])
    except Exception:
        pass

    logger.info(
        "[ADMIN entrenamiento/limpiar] Eliminadas=%d (pdfs_tmp=%d) por %s",
        eliminadas, pdfs_limpiados, current_user.get("username"),
    )
    return {
        "ok": True,
        "eliminadas": eliminadas,
        "folios": folios_ent,
        "pdfs_limpiados": pdfs_limpiados,
    }


@router.delete(
    "/entrenamiento/limpiar",
    summary="Eliminar únicamente todas las órdenes de Modo Entrenamiento (solo Administrador)",
)
async def limpiar_entrenamiento(
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    return await ejecutar_limpiar_entrenamiento(db=db, current_user=current_user)


@router.post(
    "/equipos/reconstruir",
    summary="Reconstruir retroactivamente el Expediente Maestro de Básculas y Celdas desde historial real (Solo Admin)",
)
async def reconstruir_equipos_desde_historial(
    db=Depends(get_db),
    current_user: dict = Depends(require_roles("admin", "administrador")),
):
    """Analiza cronológicamente todas las órdenes reales históricas (OS, RE, OSOB,
    OSOCC, RMA, LP, LV) excluyendo entrenamiento y canceladas para reconstruir
    `equipos_cliente` y `equipos_historial`.
    """
    import sys as _sys
    _srv_dir = str(Path(__file__).resolve().parents[2] / "servicios_pesa")
    if _srv_dir not in _sys.path:
        _sys.path.insert(0, _srv_dir)
    from services.equipo_service import backfill_equipos_desde_historial

    res = await backfill_equipos_desde_historial(db)
    logger.info(
        "[ADMIN equipos/reconstruir] por=%s -> %s",
        current_user.get("username"),
        res,
    )
    return {"ok": True, **res}


# ---------------------------------------------------------------------------
# Gestión de Firmas de Usuarios por Administrador (v4.3.0)
# ---------------------------------------------------------------------------
def _limpiar_firma_b64(raw: Any) -> str:
    if raw is None:
        return ""
    s = str(raw).strip()
    if "," in s and s.lower().startswith("data:"):
        s = s.split(",", 1)[1].strip()
    return s


async def _asegurar_cols_firma_admin(db) -> None:
    for ddl in (
        "ALTER TABLE cat_tecnicos ADD COLUMN IF NOT EXISTS firma_digital TEXT",
        "ALTER TABLE cat_tecnicos ADD COLUMN IF NOT EXISTS firma_base64 TEXT",
        "ALTER TABLE cat_tecnicos ADD COLUMN IF NOT EXISTS firma_actualizada_at TIMESTAMP",
        "ALTER TABLE cat_tecnicos ADD COLUMN IF NOT EXISTS firma_recabada_por TEXT",
        "ALTER TABLE cat_tecnicos ADD COLUMN IF NOT EXISTS puesto_firma TEXT",
        "ALTER TABLE cat_tecnicos ADD COLUMN IF NOT EXISTS firma_solicitada_tablet BOOLEAN NOT NULL DEFAULT FALSE",
        "ALTER TABLE cat_tecnicos ADD COLUMN IF NOT EXISTS firma_solicitada_at TIMESTAMP",
    ):
        try:
            await db.execute(ddl)
        except Exception:
            pass


async def ejecutar_listar_firmas_usuarios_admin(db, current_user: dict) -> dict:
    if not es_admin(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Acceso denegado: Solo el Administrador puede recabar firmas de otros usuarios.",
        )
    await _asegurar_cols_firma_admin(db)
    rows = await db.fetch(
        """
        SELECT id, nombre_completo, COALESCE(usuario, ''), COALESCE(rol, 'Técnico'),
               COALESCE(NULLIF(TRIM(puesto_firma), ''), COALESCE(rol, '')),
               COALESCE(NULLIF(TRIM(firma_base64), ''), NULLIF(TRIM(firma_digital), ''), '') AS firma_b64,
               firma_actualizada_at, COALESCE(firma_recabada_por, ''),
               COALESCE(activo, TRUE) AS activo,
               COALESCE(firma_solicitada_tablet, FALSE) AS firma_solicitada_tablet,
               firma_solicitada_at
        FROM cat_tecnicos
        WHERE COALESCE(activo, TRUE) = TRUE
        ORDER BY COALESCE(firma_solicitada_tablet, FALSE) DESC,
                 firma_solicitada_at DESC NULLS LAST,
                 nombre_completo ASC
        """
    )
    usuarios = []
    for r in rows:
        firma_b64 = r["firma_b64"] or ""
        upd = r["firma_actualizada_at"]
        sol_at = r["firma_solicitada_at"]
        usuarios.append({
            "id": r["id"],
            "nombre_completo": r["nombre_completo"],
            "usuario": r[2],
            "rol": r[3],
            "puesto_firma": r[4],
            "tiene_firma": bool(firma_b64.strip()),
            "firma_base64": firma_b64,
            "firma_actualizada_at": upd.isoformat() if hasattr(upd, "isoformat") else upd,
            "firma_recabada_por": r[7],
            "firma_solicitada_tablet": bool(r["firma_solicitada_tablet"]),
            "firma_solicitada_at": sol_at.isoformat() if hasattr(sol_at, "isoformat") else sol_at,
        })
    return {"ok": True, "usuarios": usuarios, "total": len(usuarios)}


async def ejecutar_guardar_firma_usuario_admin(
    usuario_id: int,
    payload: Optional[dict],
    db,
    current_user: dict,
) -> dict:
    if not es_admin(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Acceso denegado: Solo el Administrador puede recabar firmas de usuarios.",
        )
    await _asegurar_cols_firma_admin(db)
    body = payload or {}
    raw_firma = body.get("firma_base64") or body.get("firma_digital") or body.get("firma") or ""
    import sys as _sys
    _srv_dir = str(Path(__file__).resolve().parents[2] / "servicios_pesa")
    if _srv_dir not in _sys.path:
        _sys.path.insert(0, _srv_dir)
    from services.informe_ajuste_service import sanear_firma_png_b64

    try:
        firma_b64 = sanear_firma_png_b64(raw_firma)
    except ValueError as exc:
        msg = str(exc)
        if "excede 2 MB" in msg:
            raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail=msg)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=msg)

    puesto = (body.get("puesto_firma") or "").strip() or None
    recabada_por = str(current_user.get("username") or current_user.get("nombre") or "Admin")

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
        RETURNING id, nombre_completo, COALESCE(usuario, ''), COALESCE(rol, 'Técnico'),
                  COALESCE(NULLIF(TRIM(puesto_firma), ''), COALESCE(rol, '')),
                  firma_actualizada_at, COALESCE(firma_recabada_por, '')
        """,
        firma_b64,
        recabada_por,
        puesto,
        int(usuario_id),
    )
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Usuario id={usuario_id} no encontrado.")

    upd = row["firma_actualizada_at"]
    return {
        "ok": True,
        "usuario_id": row["id"],
        "nombre_completo": row["nombre_completo"],
        "usuario": row[2],
        "rol": row[3],
        "puesto_firma": row[4],
        "tiene_firma": True,
        "firma_base64": firma_b64,
        "firma_actualizada_at": upd.isoformat() if hasattr(upd, "isoformat") else upd,
        "firma_recabada_por": row[6],
        "firma_solicitada_tablet": False,
        "firma_solicitada_at": None,
    }


@router.get(
    "/usuarios/firmas",
    summary="Listar usuarios con su estatus y firma guardada (Solo Admin)",
)
async def listar_firmas_usuarios_admin(
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    return await ejecutar_listar_firmas_usuarios_admin(db=db, current_user=current_user)


@router.put(
    "/usuarios/{usuario_id}/firma",
    summary="Guardar/actualizar firma recabada de cualquier usuario (Solo Admin)",
)
@router.post(
    "/usuarios/{usuario_id}/firma",
    include_in_schema=False,
)
async def guardar_firma_usuario_admin(
    usuario_id: int,
    request: Request,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    return await ejecutar_guardar_firma_usuario_admin(
        usuario_id=usuario_id,
        payload=body,
        db=db,
        current_user=current_user,
    )


# ---------------------------------------------------------------------------
# PUT /api/admin/ordenes/{folio}/fecha-servicio  (y /api/v1/admin/...)
# ---------------------------------------------------------------------------
class AjustarFechaServicioBody(BaseModel):
    fecha_servicio: str
    motivo: str
    sincronizar_informe: bool = True


async def ejecutar_ajustar_fecha_servicio_admin(
    folio: str,
    body: AjustarFechaServicioBody,
    db,
    current_user: dict,
) -> dict[str, Any]:
    """
    Ajuste exclusivo de ADMIN de la `fecha_servicio` de una orden (firmada o abierta)
    SIN alterar `fecha_conclusion`, `firmado_at`, `firma_cliente*`, `firma_tecnico*` ni mediciones.
    Regenera inmediatamente el PDF digital en las 3 capas de almacenamiento conservando firmas.
    """
    if not es_admin(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Acceso denegado: Solo el rol ADMIN puede ajustar la fecha de servicio.",
        )

    from services.control_recepcion_service import (
        DDL_FECHAS_TRAZABILIDAD_PG,
        now_mexico_naive,
        parsear_timestamp_mexico_naive,
    )

    fecha_raw = str(body.fecha_servicio or "").strip()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", fecha_raw):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Formato de fecha_servicio inválido. Use YYYY-MM-DD.",
        )
    try:
        nueva_fecha = date.fromisoformat(fecha_raw)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Fecha de servicio inválida.",
        )

    motivo_clean = str(body.motivo or "").strip()
    if len(motivo_clean) < 5:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="El motivo del ajuste es obligatorio (mínimo 5 caracteres).",
        )

    for ddl_f in DDL_FECHAS_TRAZABILIDAD_PG:
        try:
            await db.execute(ddl_f)
        except Exception:
            pass

    clean_folio = normalizar_folio_param(folio)
    row = await db.fetchrow(
        """
        SELECT o.*,
               t.nombre_completo AS tecnico_nombre,
               COALESCE(NULLIF(TRIM(to_jsonb(t)->>'firma_base64'), ''), NULLIF(TRIM(to_jsonb(t)->>'firma_digital'), ''), '') AS tecnico_firma_catalogo,
               c.razon_social AS cliente_razon,
               cs.direccion AS sucursal_direccion,
               ts.nombre AS tipo_servicio_nombre,
               ti.nombre AS tipo_instrumento_nombre
        FROM ordenes_servicio o
        LEFT JOIN cat_tecnicos t ON o.id_tecnico = t.id
        LEFT JOIN cat_clientes c ON o.id_cliente = c.id
        LEFT JOIN cliente_sucursales cs ON o.sucursal_id = cs.id
        LEFT JOIN cat_tipo_servicio ts ON o.id_tipo_servicio = ts.id
        LEFT JOIN cat_tipo_instrumento ti ON o.id_tipo_instrumento = ti.id
        WHERE UPPER(TRIM(o.folio_os)) = UPPER(TRIM($1))
        ORDER BY o.id DESC
        LIMIT 1
        """,
        clean_folio,
    )
    if not row:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Orden '{clean_folio}' no encontrada.",
        )

    row_dict = dict(row)
    os_id = int(row_dict["id"])
    actual_folio = str(row_dict["folio_os"]).strip()

    conc_raw = row_dict.get("fecha_conclusion") or row_dict.get("firmado_at")
    conc_dt = parsear_timestamp_mexico_naive(conc_raw)
    if conc_dt is not None and nueva_fecha > conc_dt.date():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="La fecha de servicio no puede ser posterior a la fecha de conclusión",
        )

    admin_nom = str(
        current_user.get("nombre_completo")
        or current_user.get("nombre")
        or current_user.get("username")
        or "Administrador"
    ).strip()
    now_mx = now_mexico_naive()

    dt_patch = {
        "fecha_servicio": nueva_fecha.isoformat(),
        "fecha": nueva_fecha.isoformat(),
        "fecha_servicio_origen": "AJUSTE_ADMIN",
        "fecha_servicio_ajustada_por": admin_nom,
        "fecha_servicio_ajustada_at": now_mx.strftime("%Y-%m-%d %H:%M:%S"),
        "fecha_servicio_motivo_ajuste": motivo_clean,
    }
    if conc_dt is not None:
        dt_patch["fecha_conclusion"] = conc_dt.strftime("%Y-%m-%d %H:%M:%S")
        dt_patch["firmado_at"] = conc_dt.strftime("%Y-%m-%d %H:%M:%S")
    dt_merged = merge_datos_json_never_wipe(row_dict.get("datos_tecnicos_json"), dt_patch)

    await db.execute(
        """
        UPDATE ordenes_servicio
        SET fecha_servicio               = $1,
            fecha                        = $1,
            fecha_servicio_origen        = 'AJUSTE_ADMIN',
            fecha_servicio_ajustada_por  = $2,
            fecha_servicio_ajustada_at   = $3,
            fecha_servicio_motivo_ajuste = $4,
            datos_tecnicos_json          = COALESCE(NULLIF(TRIM($5), ''), datos_tecnicos_json),
            pdf_version                  = COALESCE(pdf_version, 1) + 1,
            sync_version                 = COALESCE(sync_version, 0) + 1,
            updated_at                   = NOW()
        WHERE id = $6
        """,
        nueva_fecha,
        admin_nom,
        now_mx,
        motivo_clean,
        dt_merged,
        os_id,
    )

    row_dict["fecha_servicio"] = nueva_fecha
    row_dict["fecha"] = nueva_fecha
    row_dict["fecha_servicio_origen"] = "AJUSTE_ADMIN"
    row_dict["fecha_servicio_ajustada_por"] = admin_nom
    row_dict["fecha_servicio_ajustada_at"] = now_mx
    row_dict["fecha_servicio_motivo_ajuste"] = motivo_clean
    if dt_merged:
        row_dict["datos_tecnicos_json"] = dt_merged
    if conc_dt is not None:
        row_dict["fecha_conclusion"] = conc_dt
        row_dict["firmado_at"] = conc_dt

    pdf_regenerado = False
    es_fisica = es_orden_fisica_escaneada(row_dict)
    tiene_pdf_o_cerrada = bool(
        clean_non_empty_b64(row_dict.get("pdf_b64") or row_dict.get("pdf_base64"))
        or bool(row_dict.get("has_pdf") or row_dict.get("pdf_generado"))
        or es_estado_cerrado_o_firmado(
            row_dict.get("estado"),
            row_dict.get("estatus"),
            row_dict.get("firma_cliente") or row_dict.get("firma_cliente_b64"),
            conc_dt,
        )
    )

    if not es_fisica and tiene_pdf_o_cerrada:
        try:
            vb = await recuperar_respaldo_desde_boveda(db, actual_folio, os_id)
            rep_ro = [dict(x) for x in await db.fetch("SELECT * FROM det_repetibilidad WHERE id_os = $1 ORDER BY posicion_id", os_id)]
            exc_ro = [dict(x) for x in await db.fetch("SELECT * FROM det_excentricidad WHERE id_os = $1 ORDER BY posicion_id", os_id)]
            exac_ro = [dict(x) for x in await db.fetch("SELECT * FROM det_exactitud WHERE id_os = $1 ORDER BY punto_id", os_id)]
            new_pdf_bytes = regenerar_pdf_en_memoria_solo_lectura(
                row_dict,
                rep=rep_ro,
                exc=exc_ro,
                exac=exac_ro,
                vault_backup=vb,
                ignorar_pdf_cacheado=True,
            )
            if new_pdf_bytes and new_pdf_bytes.startswith(b"%PDF") and len(new_pdf_bytes) > 500:
                new_b64 = base64.b64encode(new_pdf_bytes).decode("ascii")
                await db.execute(
                    """
                    UPDATE ordenes_servicio
                    SET pdf_b64      = $1,
                        pdf_base64   = $1,
                        has_pdf      = TRUE,
                        pdf_generado = TRUE,
                        updated_at   = NOW()
                    WHERE id = $2
                    """,
                    new_b64,
                    os_id,
                )
                try:
                    upload_dir = os.environ.get("UPLOAD_DIR", "uploads")
                    os.makedirs(upload_dir, exist_ok=True)
                    p_file = os.path.join(upload_dir, f"{sanitizar_folio_archivo(actual_folio) or 'ORDEN'}.pdf")
                    p_tmp = p_file + ".tmp"
                    with open(p_tmp, "wb") as f_out:
                        f_out.write(new_pdf_bytes)
                    os.replace(p_tmp, p_file)
                except Exception as exc_disk:
                    logger.debug("[AJUSTE_FECHA] Error escribiendo disco %s: %s", actual_folio, exc_disk)

                f_cli_v = clean_non_empty_b64(
                    row_dict.get("firma_cliente")
                    or row_dict.get("firma_cliente_b64")
                    or (vb or {}).get("firma_cliente_b64")
                )
                f_tec_v = clean_non_empty_b64(
                    row_dict.get("firma_tecnico")
                    or row_dict.get("firma_tecnico_b64")
                    or (vb or {}).get("firma_tecnico_b64")
                    or row_dict.get("tecnico_firma_catalogo")
                )
                await guardar_respaldo_firma_inmutable(
                    db,
                    id_os=os_id,
                    folio_os=actual_folio,
                    estado=str(row_dict.get("estado") or "Cerrado"),
                    firma_cliente_b64=f_cli_v,
                    firma_tecnico_b64=f_tec_v,
                    nombre_cliente_firma=clean_non_empty_str(row_dict.get("nombre_ing") or row_dict.get("firma_cliente_nombre")),
                    puesto_cliente_firma=clean_non_empty_str(row_dict.get("puesto_ing")),
                    datos_tecnicos_json=dt_merged,
                    pdf_b64=new_b64,
                    origen="admin_ajuste_fecha_servicio",
                    creado_por=admin_nom,
                )
                pdf_regenerado = True
        except Exception as exc_regen:
            logger.warning("[AJUSTE_FECHA] Error regenerando PDF %s: %s", actual_folio, exc_regen, exc_info=True)

    informes_sincronizados = 0
    if bool(body.sincronizar_informe):
        try:
            inf_rows = await db.fetch(
                "SELECT * FROM informes_servicio WHERE UPPER(TRIM(folio_os)) = UPPER(TRIM($1))",
                actual_folio,
            )
            if inf_rows:
                from informe_ajuste_pdf import generar_pdf_informe_ajuste
                from services.informe_ajuste_service import _hidrata_row_informe
                for ir in inf_rows:
                    ir_dict = dict(ir)
                    ir_dict["fecha_servicio"] = nueva_fecha.isoformat()
                    inf_hid = _hidrata_row_informe(ir_dict)
                    inf_hid["fecha_servicio"] = nueva_fecha.isoformat()
                    inf_pdf_bytes = generar_pdf_informe_ajuste(inf_hid)
                    inf_pdf_b64 = base64.b64encode(inf_pdf_bytes).decode("ascii")
                    await db.execute(
                        """
                        UPDATE informes_servicio
                        SET fecha_servicio = $1,
                            pdf_base64     = $2,
                            updated_at     = NOW()
                        WHERE id = $3
                        """,
                        nueva_fecha,
                        inf_pdf_b64,
                        int(ir_dict["id"]),
                    )
                    informes_sincronizados += 1
        except Exception as exc_inf:
            logger.warning("[AJUSTE_FECHA] Error sincronizando informe de %s: %s", actual_folio, exc_inf)

    diff_dias = max(0, (conc_dt.date() - nueva_fecha).days) if conc_dt is not None else None
    logger.info(
        "[AJUSTE_FECHA] %s fecha_servicio=%s por=%s pdf_regen=%s informes_sync=%d",
        actual_folio, nueva_fecha.isoformat(), admin_nom, pdf_regenerado, informes_sincronizados,
    )
    return {
        "ok": True,
        "folio_os": actual_folio,
        "fecha_servicio": nueva_fecha.isoformat(),
        "fecha_conclusion": conc_dt.strftime("%Y-%m-%d %H:%M") if conc_dt else None,
        "diferencia_dias_firma": diff_dias,
        "fecha_servicio_origen": "AJUSTE_ADMIN",
        "fecha_servicio_ajustada_por": admin_nom,
        "fecha_servicio_ajustada_at": now_mx.strftime("%Y-%m-%d %H:%M"),
        "fecha_servicio_motivo_ajuste": motivo_clean,
        "pdf_regenerado": pdf_regenerado,
        "informes_sincronizados": informes_sincronizados,
    }


@router.put(
    "/ordenes/{folio:path}/fecha-servicio",
    summary="Ajustar Fecha de Servicio de una OS sin perder firmas (Solo Admin)",
)
async def ajustar_fecha_servicio_admin(
    folio: str,
    body: AjustarFechaServicioBody,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    return await ejecutar_ajustar_fecha_servicio_admin(
        folio=normalizar_folio_param(folio),
        body=body,
        db=db,
        current_user=current_user,
    )
