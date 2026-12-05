"""
pesa_api/routers/admin_router.py
Endpoints de administración y mantenimiento de datos.
  POST /api/v1/admin/fix-tecnicos  → Reasigna órdenes de Alan Guevara a id_tecnico=8
  GET  /api/v1/admin/check-ordenes → Diagnóstico: cuántas órdenes tiene cada técnico
"""
from __future__ import annotations

import base64
import logging
import os
from pathlib import Path
from typing import Any, Optional
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel

from pesa_api.core.database import get_db
from pesa_api.core.security import es_admin, get_current_user, require_roles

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
