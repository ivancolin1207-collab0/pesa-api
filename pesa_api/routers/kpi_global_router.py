# -*- coding: utf-8 -*-
"""
pesa_api/routers/kpi_global_router.py — Endpoints FastAPI para `KPI Global`.

RBAC estricto:
  - Lectura, evaluación y exportaciones: ADMIN, LOGISTICA y RECEPCION (`HTTP 403` para TECNICO y otros roles).
  - Configuración (pesos/metas/criterios/áreas), gestión de personal y eliminación permanente:
    EXCLUSIVO ADMIN (`HTTP 403` para LOGISTICA, RECEPCION y TECNICO).
"""
from __future__ import annotations

import logging
import sys
from datetime import date
from pathlib import Path
from typing import Any, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field

from pesa_api.core.database import get_db
from pesa_api.core.security import es_admin, require_kpi_global, require_roles

_SERVICIOS_DIR = str(Path(__file__).resolve().parents[2] / "servicios_pesa")
if _SERVICIOS_DIR not in sys.path:
    sys.path.insert(0, _SERVICIOS_DIR)

from kpi_global_pdf import generar_excel_kpi_global, generar_pdf_kpi_global  # noqa: E402
from services.kpi_global_service import (  # noqa: E402
    SEED_CRITERIOS,
    SEED_KPIS,
    _es_rol_tecnico,
    ahora_mexico_naive,
    asegurar_tablas_kpi_global_async,
    calcular_puntaje_desde_criterios,
    calcular_resumen_kpi_global,
    normalizar_nombre_clave,
    sincronizar_tecnicos_default_kpi_global_async,
    validar_ponderaciones_area,
)

router = APIRouter()
logger = logging.getLogger("pesa_api.kpi_global")

_KPI_GLOBAL_ACCESS = Depends(require_kpi_global)
_ADMIN_ONLY = Depends(require_roles("admin", "administrador"))


class EvaluacionCreateBody(BaseModel):
    area_id: Optional[int] = None
    empleado_id: int
    kpi_id: int
    fecha_evento: str = ""
    referencia_externa: Optional[str] = None
    criterios_ids: List[int] = Field(default_factory=list)
    puntaje_manual: Optional[float] = None
    comentario: Optional[str] = None


class PersonalUpsertBody(BaseModel):
    area_id: int = 1
    codigo_empleado: Optional[str] = None
    nombre_completo: str
    puesto: str = ""
    usuario_id: Optional[int] = None
    activo: bool = True


class KpiUpdateItem(BaseModel):
    id: int
    nombre: Optional[str] = None
    peso_porcentaje: float
    meta_objetivo: float = 90.0
    umbral_amarillo: float = 75.0
    activo: bool = True


class CriterioUpsertItem(BaseModel):
    id: Optional[int] = None
    kpi_id: int
    nombre_criterio: str
    puntos_maximos: float = 10.0
    activo: bool = True


class AreaUpsertBody(BaseModel):
    nombre: str
    descripcion: Optional[str] = None
    copiar_kpis_base: bool = False


class NuevaAreaBody(BaseModel):
    nombre: str
    descripcion: Optional[str] = None


class NuevoKpiBody(BaseModel):
    area_id: int
    codigo: Optional[str] = None
    nombre: str
    descripcion: Optional[str] = None
    tipo_medicion: str = "PORCENTAJE"
    unidad: str = "%"
    peso_porcentaje: float = 20.0
    meta_objetivo: float = 90.0
    umbral_amarillo: float = 75.0


class ConfigUpdateBody(BaseModel):
    kpis: List[KpiUpdateItem] = Field(default_factory=list)
    criterios: List[CriterioUpsertItem] = Field(default_factory=list)
    nueva_area: Optional[NuevaAreaBody] = None
    nuevo_kpi: Optional[NuevoKpiBody] = None
    eliminar_kpi_id: Optional[int] = None
    eliminar_criterio_id: Optional[int] = None


async def _cargar_catalogos_async(db) -> dict[str, Any]:
    await asegurar_tablas_kpi_global_async(db)
    await sincronizar_tecnicos_default_kpi_global_async(db)
    areas = [dict(r) for r in await db.fetch("SELECT id, nombre, descripcion, activa FROM kpi_global_areas ORDER BY id")]
    personal = [
        dict(r)
        for r in await db.fetch(
            "SELECT id, area_id, codigo_empleado, nombre_completo, puesto, usuario_id, activo FROM kpi_global_personal ORDER BY nombre_completo"
        )
    ]
    kpis = [
        dict(r)
        for r in await db.fetch(
            """
            SELECT id, area_id, codigo, nombre, descripcion, tipo_medicion, unidad,
                   direccion, peso_porcentaje, meta_objetivo, umbral_amarillo, activo
            FROM kpi_global_kpis
            ORDER BY id
            """
        )
    ]
    criterios = [
        dict(r)
        for r in await db.fetch(
            "SELECT id, kpi_id, nombre_criterio, puntos_maximos, es_penalizacion, activo FROM kpi_global_criterios ORDER BY id"
        )
    ]
    crit_by_kpi: dict[int, list[dict[str, Any]]] = {}
    for c in criterios:
        crit_by_kpi.setdefault(int(c["kpi_id"]), []).append(c)
    for k in kpis:
        k["criterios"] = crit_by_kpi.get(int(k["id"]), [])

    for a in areas:
        aid = int(a["id"])
        a["total_personal"] = sum(1 for p in personal if int(p.get("area_id") or 0) == aid and p.get("activo", True))
        a["total_kpis"] = sum(1 for k in kpis if int(k.get("area_id") or 0) == aid and k.get("activo", True))

    usuarios_pesa: list[dict[str, Any]] = []
    try:
        u_rows = await db.fetch(
            """
            SELECT id, COALESCE(usuario, '') AS usuario,
                   COALESCE(nombre_completo, '') AS nombre_completo,
                   COALESCE(rol, '') AS rol,
                   COALESCE(to_jsonb(cat_tecnicos)->>'roles', '') AS roles
            FROM cat_tecnicos
            WHERE COALESCE(activo, TRUE) = TRUE
            ORDER BY nombre_completo
            """
        )
        for ur in u_rows:
            ud = dict(ur)
            if ud.get("id") is None:
                continue
            usuarios_pesa.append(
                {
                    "id": int(ud["id"]),
                    "usuario": str(ud.get("usuario") or ""),
                    "nombre_completo": str(ud.get("nombre_completo") or ""),
                    "rol": str(ud.get("rol") or ""),
                    "roles": str(ud.get("roles") or ""),
                    "es_tecnico": _es_rol_tecnico(ud.get("rol"), ud.get("roles")),
                }
            )
    except Exception:
        usuarios_pesa = []

    per_rows = await db.fetch("SELECT DISTINCT anio, mes FROM kpi_global_evaluaciones ORDER BY anio DESC, mes DESC")
    periodos = [f"{int(r['anio']):04d}-{int(r['mes']):02d}" for r in per_rows]
    now = ahora_mexico_naive()
    cur_p = f"{now.year:04d}-{now.month:02d}"
    if cur_p not in periodos:
        periodos.insert(0, cur_p)

    return {
        "areas": areas,
        "personal": personal,
        "kpis": kpis,
        "usuarios_pesa": usuarios_pesa,
        "periodos_disponibles": periodos,
    }


async def _cargar_calidad_pdf_ref_async(db) -> dict[str, dict[str, Any]]:
    try:
        rows = await db.fetch(
            """
            SELECT tecnico_id, COALESCE(NULLIF(TRIM(tecnico_nombre), ''), '') AS tec, estatus_auditoria
            FROM auditoria_pdf_kpi
            WHERE COALESCE(es_entrenamiento, FALSE) = FALSE
              AND estatus_auditoria IN ('BIEN', 'CON_FALLAS')
            """
        )
    except Exception:
        try:
            rows = await db.fetch(
                """
                SELECT COALESCE(NULLIF(TRIM(tecnico_nombre), ''), '') AS tec, estatus_auditoria
                FROM auditoria_pdf_kpi
                WHERE COALESCE(es_entrenamiento, FALSE) = FALSE
                  AND estatus_auditoria IN ('BIEN', 'CON_FALLAS')
                """
            )
        except Exception:
            return {}

    cat_names_by_id: dict[int, str] = {}
    try:
        t_rows = await db.fetch("SELECT id, COALESCE(nombre_completo, '') AS nombre_completo FROM cat_tecnicos")
        for tr in t_rows:
            td = dict(tr)
            if td.get("id") is not None and td.get("nombre_completo"):
                cat_names_by_id[int(td["id"])] = str(td["nombre_completo"])
    except Exception:
        pass

    buckets: dict[str, dict[str, int]] = {}
    for r in rows:
        rd = dict(r)
        is_bien = str(rd.get("estatus_auditoria") or "").upper() == "BIEN"
        keys: set[str] = set()
        tid = rd.get("tecnico_id")
        if tid is not None:
            keys.add(f"uid:{int(tid)}")
            if int(tid) in cat_names_by_id:
                nk_cat = normalizar_nombre_clave(cat_names_by_id[int(tid)])
                if nk_cat:
                    keys.add(nk_cat)
        nk_raw = normalizar_nombre_clave(rd.get("tec") or "")
        if nk_raw:
            keys.add(nk_raw)
        for key in keys:
            b = buckets.setdefault(key, {"bien": 0, "total": 0})
            b["total"] += 1
            if is_bien:
                b["bien"] += 1
    return {
        k: {
            "auditados": v["total"],
            "porcentaje_calidad": round((v["bien"] / v["total"]) * 100.0, 1) if v["total"] > 0 else 0.0,
        }
        for k, v in buckets.items()
    }


async def _cargar_evaluaciones_filtradas_async(
    db,
    *,
    anio: Optional[int] = None,
    mes: Optional[int] = None,
    area_id: Optional[int] = None,
    empleado_id: Optional[int] = None,
    kpi_id: Optional[int] = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    sql = """
        SELECT e.id, e.area_id, a.nombre AS area_nombre, e.empleado_id,
               p.nombre_completo AS empleado_nombre, e.kpi_id, k.codigo AS kpi_codigo,
               k.nombre AS kpi_nombre, e.anio, e.mes, e.fecha_evento,
               e.referencia_externa, e.valor_objetivo, e.valor_real,
               e.puntaje_normalizado, e.comentario, e.evaluado_por_id,
               e.evaluado_por_nombre, e.evaluado_por_rol,
               COALESCE(NULLIF(TRIM(e.origen), ''), 'MANUAL') AS origen,
               e.seed_ref
        FROM kpi_global_evaluaciones e
        JOIN kpi_global_areas a ON a.id = e.area_id
        JOIN kpi_global_personal p ON p.id = e.empleado_id
        JOIN kpi_global_kpis k ON k.id = e.kpi_id
        WHERE 1=1
    """
    params: list[Any] = []
    idx = 1
    if anio is not None and mes is not None:
        sql += f" AND e.anio = ${idx} AND e.mes = ${idx + 1}"
        params.extend([int(anio), int(mes)])
        idx += 2
    if area_id is not None:
        sql += f" AND e.area_id = ${idx}"
        params.append(int(area_id))
        idx += 1
    if empleado_id is not None:
        sql += f" AND e.empleado_id = ${idx}"
        params.append(int(empleado_id))
        idx += 1
    if kpi_id is not None:
        sql += f" AND e.kpi_id = ${idx}"
        params.append(int(kpi_id))
        idx += 1
    sql += " ORDER BY e.fecha_evento DESC, e.id DESC"

    evals = [dict(r) for r in await db.fetch(sql, *params)]
    detalles = [
        dict(r)
        for r in await db.fetch(
            "SELECT id, evaluacion_id, criterio_id, criterio_nombre, puntaje_obtenido FROM kpi_global_evaluacion_detalle"
        )
    ]
    det_by_ev: dict[int, list[int]] = {}
    for d in detalles:
        det_by_ev.setdefault(int(d["evaluacion_id"]), []).append(int(d["criterio_id"]))
    for ev in evals:
        ev["criterios_ids"] = det_by_ev.get(int(ev["id"]), [])
    return evals, detalles


@router.get("/config", summary="Catálogos, ponderaciones, criterios y permisos de KPI Global")
async def get_config_kpi_global(
    db=Depends(get_db),
    current_user: dict = _KPI_GLOBAL_ACCESS,
):
    data = await _cargar_catalogos_async(db)
    is_admin_user = es_admin(current_user)
    data["permisos"] = {
        "puede_configurar": is_admin_user,
        "puede_eliminar": is_admin_user,
        "puede_evaluar": True,
        "rol": str(current_user.get("role") or ""),
    }
    return data


@router.get("/resumen", summary="Tablero ejecutivo, ranking y semáforo KPI Global")
async def get_resumen_kpi_global(
    anio: Optional[int] = Query(None),
    mes: Optional[int] = Query(None, ge=1, le=12),
    area_id: Optional[int] = Query(None),
    q: str = Query(""),
    db=Depends(get_db),
    current_user: dict = _KPI_GLOBAL_ACCESS,
):
    cat = await _cargar_catalogos_async(db)
    evals, detalles = await _cargar_evaluaciones_filtradas_async(
        db, anio=anio, mes=mes, area_id=area_id
    )
    calidad_pdf_map = await _cargar_calidad_pdf_ref_async(db)
    resumen = calcular_resumen_kpi_global(
        evaluaciones=evals,
        personal=cat["personal"],
        kpis=cat["kpis"],
        areas=cat["areas"],
        detalles_faltas=detalles,
        calidad_pdf_map=calidad_pdf_map,
    )
    if q.strip():
        qn = normalizar_nombre_clave(q)
        resumen["ranking"] = [
            r for r in resumen["ranking"]
            if qn in normalizar_nombre_clave(r["nombre_completo"])
            or qn in normalizar_nombre_clave(r["puesto"])
            or qn in normalizar_nombre_clave(r["area"])
        ]
    return resumen


@router.get("/evaluaciones", summary="Historial paginado de evaluaciones KPI Global")
async def get_evaluaciones_kpi_global(
    anio: Optional[int] = Query(None),
    mes: Optional[int] = Query(None, ge=1, le=12),
    area_id: Optional[int] = Query(None),
    empleado_id: Optional[int] = Query(None),
    kpi_id: Optional[int] = Query(None),
    q: str = Query(""),
    page: int = Query(1, ge=1),
    limit: int = Query(35, ge=1, le=35),
    db=Depends(get_db),
    current_user: dict = _KPI_GLOBAL_ACCESS,
):
    await asegurar_tablas_kpi_global_async(db)
    evals, _ = await _cargar_evaluaciones_filtradas_async(
        db,
        anio=anio,
        mes=mes,
        area_id=area_id,
        empleado_id=empleado_id,
        kpi_id=kpi_id,
    )
    if q.strip():
        qn = normalizar_nombre_clave(q)
        evals = [
            e for e in evals
            if qn in normalizar_nombre_clave(e.get("empleado_nombre") or "")
            or qn in normalizar_nombre_clave(e.get("referencia_externa") or "")
            or qn in normalizar_nombre_clave(e.get("comentario") or "")
            or qn in normalizar_nombre_clave(e.get("kpi_nombre") or "")
        ]
    total = len(evals)
    total_pages = max(1, (total + limit - 1) // limit)
    eff_page = max(1, min(page, total_pages))
    start = (eff_page - 1) * limit
    return {
        "items": evals[start : start + limit],
        "total": total,
        "page": eff_page,
        "limit": limit,
        "total_pages": total_pages,
    }


async def _resolver_datos_evaluacion(db, body: EvaluacionCreateBody) -> dict[str, Any]:
    await asegurar_tablas_kpi_global_async(db)
    emp = await db.fetchrow(
        "SELECT id, area_id, nombre_completo, activo FROM kpi_global_personal WHERE id = $1",
        int(body.empleado_id),
    )
    if not emp:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Colaborador no encontrado.")
    kpi = await db.fetchrow(
        "SELECT id, area_id, codigo, nombre FROM kpi_global_kpis WHERE id = $1",
        int(body.kpi_id),
    )
    if not kpi:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="KPI no encontrado.")

    fecha_raw = str(body.fecha_evento or "").strip() or ahora_mexico_naive().date().isoformat()
    try:
        fecha_obj = date.fromisoformat(fecha_raw[:10])
    except ValueError:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Fecha inválida (usa YYYY-MM-DD).")

    criterios_kpi = [
        dict(r)
        for r in await db.fetch(
            "SELECT id, nombre_criterio, puntos_maximos FROM kpi_global_criterios WHERE kpi_id = $1 AND activo = TRUE",
            int(kpi["id"]),
        )
    ]
    criterios_by_id = {int(c["id"]): c for c in criterios_kpi}

    selected_rows: list[dict[str, Any]] = []
    if criterios_kpi and body.puntaje_manual is None:
        for cid in body.criterios_ids or []:
            if int(cid) in criterios_by_id:
                selected_rows.append(criterios_by_id[int(cid)])
        puntaje, _, resumen_faltas = calcular_puntaje_desde_criterios(selected_rows)
        extra = str(body.comentario or "").strip()
        comentario_final = f"{resumen_faltas} | {extra}" if extra else resumen_faltas
    else:
        if body.puntaje_manual is not None:
            puntaje = float(body.puntaje_manual)
        elif not criterios_kpi:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Este KPI requiere capturar puntaje manual (0–100).",
            )
        else:
            puntaje = 100.0
        if not (0.0 <= puntaje <= 100.0):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="El puntaje debe estar entre 0 y 100.")
        puntaje = round(puntaje, 2)
        comentario_final = str(body.comentario or "").strip() or "Evaluación directa"

    return {
        "area_id": int(body.area_id or kpi["area_id"] or emp["area_id"]),
        "empleado_id": int(emp["id"]),
        "kpi_id": int(kpi["id"]),
        "anio": fecha_obj.year,
        "mes": fecha_obj.month,
        "fecha_evento": fecha_obj.isoformat(),
        "referencia_externa": str(body.referencia_externa or "").strip() or None,
        "puntaje": puntaje,
        "comentario": comentario_final,
        "selected_rows": selected_rows,
    }


@router.post("/evaluaciones", status_code=status.HTTP_201_CREATED, summary="Registrar evaluación KPI Global")
async def post_evaluacion_kpi_global(
    body: EvaluacionCreateBody,
    db=Depends(get_db),
    current_user: dict = _KPI_GLOBAL_ACCESS,
):
    datos = await _resolver_datos_evaluacion(db, body)
    actor_id = current_user.get("id")
    actor_nombre = str(current_user.get("nombre_completo") or current_user.get("username") or "Usuario").strip()
    actor_rol = str(current_user.get("role") or "").strip().upper()
    now_dt = ahora_mexico_naive()

    row = await db.fetchrow(
        """
        INSERT INTO kpi_global_evaluaciones (
            area_id, empleado_id, kpi_id, anio, mes, fecha_evento,
            referencia_externa, valor_objetivo, valor_real, puntaje_normalizado,
            comentario, evaluado_por_id, evaluado_por_nombre, evaluado_por_rol,
            created_at, updated_at
        )
        VALUES ($1, $2, $3, $4, $5, $6, $7, 100.0, $8, $8, $9, $10, $11, $12, $13, $13)
        RETURNING id
        """,
        datos["area_id"],
        datos["empleado_id"],
        datos["kpi_id"],
        datos["anio"],
        datos["mes"],
        datos["fecha_evento"],
        datos["referencia_externa"],
        datos["puntaje"],
        datos["comentario"],
        actor_id,
        actor_nombre,
        actor_rol,
        now_dt,
    )
    eval_id = int(row["id"])
    for c in datos["selected_rows"]:
        await db.execute(
            """
            INSERT INTO kpi_global_evaluacion_detalle (
                evaluacion_id, criterio_id, criterio_nombre, puntaje_obtenido
            )
            VALUES ($1, $2, $3, $4)
            """,
            eval_id,
            int(c["id"]),
            str(c["nombre_criterio"]),
            -abs(float(c["puntos_maximos"])),
        )
    return {"ok": True, "id": eval_id, "puntaje_normalizado": datos["puntaje"]}


@router.put("/evaluaciones/{eval_id}", summary="Editar evaluación KPI Global")
async def put_evaluacion_kpi_global(
    eval_id: int,
    body: EvaluacionCreateBody,
    db=Depends(get_db),
    current_user: dict = _KPI_GLOBAL_ACCESS,
):
    await asegurar_tablas_kpi_global_async(db)
    existing = await db.fetchrow("SELECT id FROM kpi_global_evaluaciones WHERE id = $1", int(eval_id))
    if not existing:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Evaluación no encontrada.")

    datos = await _resolver_datos_evaluacion(db, body)
    actor_id = current_user.get("id")
    actor_nombre = str(current_user.get("nombre_completo") or current_user.get("username") or "Usuario").strip()
    actor_rol = str(current_user.get("role") or "").strip().upper()
    now_dt = ahora_mexico_naive()

    await db.execute(
        """
        UPDATE kpi_global_evaluaciones
        SET area_id = $1, empleado_id = $2, kpi_id = $3, anio = $4, mes = $5,
            fecha_evento = $6, referencia_externa = $7, valor_real = $8,
            puntaje_normalizado = $8, comentario = $9, evaluado_por_id = $10,
            evaluado_por_nombre = $11, evaluado_por_rol = $12, updated_at = $13
        WHERE id = $14
        """,
        datos["area_id"],
        datos["empleado_id"],
        datos["kpi_id"],
        datos["anio"],
        datos["mes"],
        datos["fecha_evento"],
        datos["referencia_externa"],
        datos["puntaje"],
        datos["comentario"],
        actor_id,
        actor_nombre,
        actor_rol,
        now_dt,
        int(eval_id),
    )
    await db.execute("DELETE FROM kpi_global_evaluacion_detalle WHERE evaluacion_id = $1", int(eval_id))
    for c in datos["selected_rows"]:
        await db.execute(
            """
            INSERT INTO kpi_global_evaluacion_detalle (
                evaluacion_id, criterio_id, criterio_nombre, puntaje_obtenido
            )
            VALUES ($1, $2, $3, $4)
            """,
            int(eval_id),
            int(c["id"]),
            str(c["nombre_criterio"]),
            -abs(float(c["puntos_maximos"])),
        )
    return {"ok": True, "id": int(eval_id), "puntaje_normalizado": datos["puntaje"]}


@router.delete("/evaluaciones/{eval_id}", summary="Eliminar evaluación KPI Global (Solo Admin)")
async def delete_evaluacion_kpi_global(
    eval_id: str,
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    await asegurar_tablas_kpi_global_async(db)
    raw = str(eval_id or "").strip()
    upper = raw.upper()
    if upper.startswith("AUD-") or upper.startswith("AUDITORIA_PDF:"):
        ref_part = raw.split("-", 1)[1] if "-" in raw else raw.split(":", 1)[1]
        existing_aud = await db.fetchrow(
            """
            SELECT id FROM kpi_global_evaluaciones
            WHERE UPPER(COALESCE(origen, '')) = 'AUDITORIA_PDF'
              AND (referencia_externa = $1 OR seed_ref = $2 OR seed_ref = $1)
            LIMIT 1
            """,
            ref_part,
            raw,
        )
        if existing_aud:
            await db.execute("DELETE FROM kpi_global_evaluaciones WHERE id = $1", int(existing_aud["id"]))
        return {
            "ok": True,
            "deleted_id": raw,
            "origen": "AUDITORIA_PDF",
            "already_deleted": not bool(existing_aud),
        }

    try:
        num_id = int(raw)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Identificador de evaluación inválido.",
        ) from exc

    existing = await db.fetchrow(
        "SELECT id, COALESCE(NULLIF(TRIM(origen), ''), 'MANUAL') AS origen FROM kpi_global_evaluaciones WHERE id = $1",
        num_id,
    )
    if not existing:
        ex_m = None
        try:
            ex_m = await db.fetchrow("SELECT id FROM kpi_matriz_evaluaciones WHERE id = $1", num_id)
        except Exception:
            ex_m = None
        if ex_m:
            await db.execute("DELETE FROM kpi_matriz_evaluaciones WHERE id = $1", num_id)
            return {
                "ok": True,
                "deleted_id": num_id,
                "origen": "MATRIZ",
                "already_deleted": False,
            }
        # Eliminación idempotente: evita falso HTTP 404 ante doble clic o caché previa
        return {
            "ok": True,
            "deleted_id": num_id,
            "origen": "MANUAL",
            "already_deleted": True,
            "detail": "La evaluación ya había sido eliminada.",
        }
    await db.execute("DELETE FROM kpi_global_evaluaciones WHERE id = $1", num_id)
    return {
        "ok": True,
        "deleted_id": num_id,
        "origen": str(dict(existing).get("origen") or "MANUAL"),
        "already_deleted": False,
    }


@router.get("/areas", summary="Listar áreas de KPI Global con conteos")
async def get_areas_kpi_global(
    db=Depends(get_db),
    current_user: dict = _KPI_GLOBAL_ACCESS,
):
    cat = await _cargar_catalogos_async(db)
    return {"areas": [a for a in (cat.get("areas") or []) if a.get("activa", True)]}


@router.post("/areas", status_code=status.HTTP_201_CREATED, summary="Crear área en KPI Global (Solo Admin)")
async def post_area_kpi_global(
    body: AreaUpsertBody,
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    await asegurar_tablas_kpi_global_async(db)
    nom = str(body.nombre or "").strip()
    if not nom:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="El nombre del área es obligatorio.")

    norm_nom = normalizar_nombre_clave(nom)
    areas_exist = [dict(r) for r in await db.fetch("SELECT id, nombre, activa FROM kpi_global_areas")]
    dup = next((a for a in areas_exist if normalizar_nombre_clave(a.get("nombre") or "") == norm_nom and a.get("activa", True)), None)
    if dup:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Ya existe un área llamada '{dup['nombre']}'.")

    desc = str(body.descripcion or "").strip() or None
    row = await db.fetchrow(
        """
        INSERT INTO kpi_global_areas (nombre, descripcion, activa)
        VALUES ($1, $2, TRUE)
        ON CONFLICT (nombre) DO UPDATE SET descripcion = EXCLUDED.descripcion, activa = TRUE
        RETURNING id
        """,
        nom,
        desc,
    )
    new_area_id = int(row["id"])
    if body.copiar_kpis_base:
        kpi_by_code: dict[str, int] = {}
        for k in SEED_KPIS:
            krow = await db.fetchrow(
                """
                INSERT INTO kpi_global_kpis (
                    area_id, codigo, nombre, descripcion, tipo_medicion, unidad,
                    direccion, peso_porcentaje, meta_objetivo, umbral_amarillo, activo
                )
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, TRUE)
                ON CONFLICT (area_id, codigo) DO UPDATE SET activo = TRUE
                RETURNING id
                """,
                new_area_id,
                k["codigo"],
                k["nombre"],
                k["descripcion"],
                k["tipo_medicion"],
                k["unidad"],
                k["direccion"],
                float(k["peso_porcentaje"]),
                float(k["meta_objetivo"]),
                float(k["umbral_amarillo"]),
            )
            if krow:
                kpi_by_code[k["codigo"]] = int(krow["id"])
        for c in SEED_CRITERIOS:
            kid = kpi_by_code.get(c["kpi_codigo"])
            if kid:
                await db.execute(
                    """
                    INSERT INTO kpi_global_criterios (kpi_id, nombre_criterio, puntos_maximos, es_penalizacion, activo)
                    VALUES ($1, $2, $3, $4, TRUE)
                    """,
                    kid,
                    c["nombre_criterio"],
                    float(c["puntos_maximos"]),
                    bool(c["es_penalizacion"]),
                )

    return {"ok": True, "id": new_area_id, "config": await _cargar_catalogos_async(db)}


@router.put("/areas/{area_id}", summary="Renombrar/actualizar área en KPI Global (Solo Admin)")
async def put_area_kpi_global(
    area_id: int,
    body: AreaUpsertBody,
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    await asegurar_tablas_kpi_global_async(db)
    existing = await db.fetchrow("SELECT id, nombre FROM kpi_global_areas WHERE id = $1", int(area_id))
    if not existing:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Área no encontrada.")
    nom = str(body.nombre or "").strip()
    if not nom:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="El nombre del área es obligatorio.")

    norm_nom = normalizar_nombre_clave(nom)
    areas_exist = [dict(r) for r in await db.fetch("SELECT id, nombre FROM kpi_global_areas")]
    dup = next(
        (a for a in areas_exist if int(a["id"]) != int(area_id) and normalizar_nombre_clave(a.get("nombre") or "") == norm_nom),
        None,
    )
    if dup:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Ya existe otra área llamada '{dup['nombre']}'.")

    await db.execute(
        "UPDATE kpi_global_areas SET nombre = $1, descripcion = $2 WHERE id = $3",
        nom,
        str(body.descripcion or "").strip() or None,
        int(area_id),
    )
    return {"ok": True, "id": int(area_id), "config": await _cargar_catalogos_async(db)}


@router.delete("/areas/{area_id}", summary="Eliminar o desactivar área KPI Global (Solo Admin)")
async def delete_area_kpi_global(
    area_id: int,
    reasignar_a_area_id: Optional[int] = Query(None),
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    await asegurar_tablas_kpi_global_async(db)
    aid = int(area_id)
    areas_rows = [dict(r) for r in await db.fetch("SELECT id, nombre, activa FROM kpi_global_areas ORDER BY id")]
    target = next((a for a in areas_rows if int(a["id"]) == aid), None)
    if not target:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Área no encontrada.")

    activas = [a for a in areas_rows if a.get("activa", True)]
    if len(activas) <= 1 and any(int(a["id"]) == aid for a in activas):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Debe permanecer al menos un área activa en KPI Global.",
        )

    if reasignar_a_area_id is not None and int(reasignar_a_area_id) != aid:
        dest = next((a for a in areas_rows if int(a["id"]) == int(reasignar_a_area_id) and a.get("activa", True)), None)
        if not dest:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Área destino para reasignación inválida.")
        await db.execute("UPDATE kpi_global_personal SET area_id = $1 WHERE area_id = $2", int(dest["id"]), aid)
        await db.execute("UPDATE kpi_global_evaluaciones SET area_id = $1 WHERE area_id = $2", int(dest["id"]), aid)

    n_per = int(await db.fetchval("SELECT COUNT(*) FROM kpi_global_personal WHERE area_id = $1", aid) or 0)
    n_eval = int(await db.fetchval("SELECT COUNT(*) FROM kpi_global_evaluaciones WHERE area_id = $1", aid) or 0)
    if n_per > 0 or n_eval > 0:
        await db.execute("UPDATE kpi_global_areas SET activa = FALSE WHERE id = $1", aid)
        modo = "desactivada"
    else:
        await db.execute(
            "DELETE FROM kpi_global_criterios WHERE kpi_id IN (SELECT id FROM kpi_global_kpis WHERE area_id = $1)",
            aid,
        )
        await db.execute("DELETE FROM kpi_global_kpis WHERE area_id = $1", aid)
        await db.execute("DELETE FROM kpi_global_areas WHERE id = $1", aid)
        modo = "eliminada"

    return {"ok": True, "deleted_id": aid, "modo": modo, "config": await _cargar_catalogos_async(db)}


@router.put("/config", summary="Actualizar pesos, metas, criterios o agregar áreas/KPIs (Solo Admin)")
async def put_config_kpi_global(
    body: ConfigUpdateBody,
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    await asegurar_tablas_kpi_global_async(db)

    if body.nueva_area is not None:
        nom = str(body.nueva_area.nombre or "").strip()
        if not nom:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="El nombre del área es obligatorio.")
        await db.execute(
            """
            INSERT INTO kpi_global_areas (nombre, descripcion, activa)
            VALUES ($1, $2, TRUE)
            ON CONFLICT (nombre) DO UPDATE SET descripcion = EXCLUDED.descripcion, activa = TRUE
            """,
            nom,
            str(body.nueva_area.descripcion or "").strip() or None,
        )

    if body.nuevo_kpi is not None:
        import uuid
        nk = body.nuevo_kpi
        nom = str(nk.nombre or "").strip()
        cod = str(nk.codigo or "").strip().upper() or f"KPI_{int(nk.area_id)}_{uuid.uuid4().hex[:6].upper()}"
        if not nom:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="El nombre del KPI es obligatorio.")
        if nk.peso_porcentaje <= 0 or nk.peso_porcentaje > 100 or not (0 <= nk.umbral_amarillo <= nk.meta_objetivo <= 100):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Verifica Peso (1–100) y 0 ≤ Amarillo ≤ Verde ≤ 100.",
            )
        await db.execute(
            """
            INSERT INTO kpi_global_kpis (
                area_id, codigo, nombre, descripcion, tipo_medicion, unidad,
                direccion, peso_porcentaje, meta_objetivo, umbral_amarillo, activo
            )
            VALUES ($1, $2, $3, $4, $5, $6, 'MAYOR_MEJOR', $7, $8, $9, TRUE)
            ON CONFLICT (area_id, codigo) DO UPDATE SET
                nombre = EXCLUDED.nombre,
                peso_porcentaje = EXCLUDED.peso_porcentaje,
                meta_objetivo = EXCLUDED.meta_objetivo,
                umbral_amarillo = EXCLUDED.umbral_amarillo,
                activo = TRUE
            """,
            int(nk.area_id),
            cod,
            nom,
            str(nk.descripcion or "").strip() or None,
            str(nk.tipo_medicion or "PORCENTAJE"),
            str(nk.unidad or "%"),
            float(nk.peso_porcentaje),
            float(nk.meta_objetivo),
            float(nk.umbral_amarillo),
        )

    if body.eliminar_kpi_id is not None:
        await db.execute("UPDATE kpi_global_kpis SET activo = FALSE WHERE id = $1", int(body.eliminar_kpi_id))

    if body.eliminar_criterio_id is not None:
        await db.execute("UPDATE kpi_global_criterios SET activo = FALSE WHERE id = $1", int(body.eliminar_criterio_id))

    if body.kpis:
        # Validar por área combinando los cambios enviados con los KPIs existentes del área
        existing_kpis = [
            dict(r)
            for r in await db.fetch(
                "SELECT id, area_id, nombre, peso_porcentaje, meta_objetivo, umbral_amarillo, activo FROM kpi_global_kpis"
            )
        ]
        by_id = {int(ek["id"]): dict(ek) for ek in existing_kpis}
        touched_areas: set[int] = set()
        for k in body.kpis:
            kid = int(k.id)
            cur_k = by_id.get(kid, {"id": kid, "area_id": 1, "nombre": k.nombre or f"KPI {kid}"})
            touched_areas.add(int(cur_k.get("area_id") or 1))
            cur_k["nombre"] = str(k.nombre).strip() if k.nombre is not None else str(cur_k.get("nombre") or f"KPI {kid}")
            cur_k["peso_porcentaje"] = float(k.peso_porcentaje)
            cur_k["meta_objetivo"] = float(k.meta_objetivo)
            cur_k["umbral_amarillo"] = float(k.umbral_amarillo)
            cur_k["activo"] = bool(k.activo)
            by_id[kid] = cur_k

        for aid in touched_areas:
            kpis_area = [item for item in by_id.values() if int(item.get("area_id") or 1) == aid]
            ok_val, _tot, err_msg = validar_ponderaciones_area(kpis_area)
            if not ok_val:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=err_msg)

        for k in body.kpis:
            if k.nombre is not None:
                await db.execute(
                    """
                    UPDATE kpi_global_kpis
                    SET nombre = $1, peso_porcentaje = $2, meta_objetivo = $3, umbral_amarillo = $4, activo = $5
                    WHERE id = $6
                    """,
                    str(k.nombre).strip(),
                    float(k.peso_porcentaje),
                    float(k.meta_objetivo),
                    float(k.umbral_amarillo),
                    bool(k.activo),
                    int(k.id),
                )
            else:
                await db.execute(
                    """
                    UPDATE kpi_global_kpis
                    SET peso_porcentaje = $1, meta_objetivo = $2, umbral_amarillo = $3, activo = $4
                    WHERE id = $5
                    """,
                    float(k.peso_porcentaje),
                    float(k.meta_objetivo),
                    float(k.umbral_amarillo),
                    bool(k.activo),
                    int(k.id),
                )

    for c in body.criterios or []:
        nom_c = str(c.nombre_criterio or "").strip()
        if not nom_c:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="El nombre de la falta no puede quedar vacío.")
        pts_c = abs(float(c.puntos_maximos))
        if pts_c <= 0.0 or pts_c > 100.0:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="El descuento de cada falta debe estar entre 1 y 100%.")
        if c.id is not None:
            await db.execute(
                """
                UPDATE kpi_global_criterios
                SET nombre_criterio = $1, puntos_maximos = $2, activo = $3
                WHERE id = $4
                """,
                nom_c,
                pts_c,
                bool(c.activo),
                int(c.id),
            )
        else:
            await db.execute(
                """
                INSERT INTO kpi_global_criterios (kpi_id, nombre_criterio, puntos_maximos, es_penalizacion, activo)
                VALUES ($1, $2, $3, TRUE, $4)
                """,
                int(c.kpi_id),
                nom_c,
                pts_c,
                bool(c.activo),
            )

    return {"ok": True, "config": await _cargar_catalogos_async(db)}


@router.post("/personal", status_code=status.HTTP_201_CREATED, summary="Alta de colaborador en KPI Global (Solo Admin)")
async def post_personal_kpi_global(
    body: PersonalUpsertBody,
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    await asegurar_tablas_kpi_global_async(db)
    nom = str(body.nombre_completo or "").strip()
    if not nom:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Nombre completo obligatorio.")
    if body.usuario_id is not None:
        dup_u = await db.fetchrow(
            "SELECT id, nombre_completo FROM kpi_global_personal WHERE usuario_id = $1 LIMIT 1",
            int(body.usuario_id),
        )
        if dup_u:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Ese usuario de PESA ya está vinculado a '{dict(dup_u).get('nombre_completo')}'.",
            )
    import uuid
    cod = str(body.codigo_empleado or "").strip().upper() or f"EMP-{uuid.uuid4().hex[:8].upper()}"
    row = await db.fetchrow(
        """
        INSERT INTO kpi_global_personal (area_id, codigo_empleado, nombre_completo, puesto, usuario_id, activo)
        VALUES ($1, $2, $3, $4, $5, $6)
        ON CONFLICT (codigo_empleado) DO UPDATE SET
            area_id = EXCLUDED.area_id,
            nombre_completo = EXCLUDED.nombre_completo,
            puesto = EXCLUDED.puesto,
            usuario_id = EXCLUDED.usuario_id,
            activo = EXCLUDED.activo
        RETURNING id
        """,
        int(body.area_id),
        cod,
        nom,
        str(body.puesto or "").strip(),
        body.usuario_id,
        bool(body.activo),
    )
    return {"ok": True, "id": int(row["id"]), "codigo_empleado": cod, "config": await _cargar_catalogos_async(db)}


@router.put("/personal/{empleado_id}", summary="Editar colaborador en KPI Global (Solo Admin)")
async def put_personal_kpi_global(
    empleado_id: int,
    body: PersonalUpsertBody,
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    await asegurar_tablas_kpi_global_async(db)
    existing = await db.fetchrow("SELECT id FROM kpi_global_personal WHERE id = $1", int(empleado_id))
    if not existing:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Colaborador no encontrado.")
    nom = str(body.nombre_completo or "").strip()
    if not nom:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Nombre completo obligatorio.")
    if body.usuario_id is not None:
        dup_u = await db.fetchrow(
            "SELECT id, nombre_completo FROM kpi_global_personal WHERE usuario_id = $1 AND id <> $2 LIMIT 1",
            int(body.usuario_id),
            int(empleado_id),
        )
        if dup_u:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Ese usuario de PESA ya está vinculado a '{dict(dup_u).get('nombre_completo')}'.",
            )
    await db.execute(
        """
        UPDATE kpi_global_personal
        SET area_id = $1, nombre_completo = $2, puesto = $3, usuario_id = $4, activo = $5
        WHERE id = $6
        """,
        int(body.area_id),
        nom,
        str(body.puesto or "").strip(),
        body.usuario_id,
        bool(body.activo),
        int(empleado_id),
    )
    return {"ok": True, "id": int(empleado_id), "config": await _cargar_catalogos_async(db)}


@router.delete("/personal/{empleado_id}", summary="Eliminar o desactivar colaborador en KPI Global (Solo Admin)")
async def delete_personal_kpi_global(
    empleado_id: int,
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    await asegurar_tablas_kpi_global_async(db)
    eid = int(empleado_id)
    existing = await db.fetchrow("SELECT id, nombre_completo FROM kpi_global_personal WHERE id = $1", eid)
    if not existing:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Colaborador no encontrado.")

    n_eval = int(await db.fetchval("SELECT COUNT(*) FROM kpi_global_evaluaciones WHERE empleado_id = $1", eid) or 0)
    if n_eval > 0:
        await db.execute("UPDATE kpi_global_personal SET activo = FALSE WHERE id = $1", eid)
        modo = "desactivado"
    else:
        await db.execute("DELETE FROM kpi_global_personal WHERE id = $1", eid)
        modo = "eliminado"

    return {"ok": True, "deleted_id": eid, "modo": modo, "config": await _cargar_catalogos_async(db)}


@router.post("/personal/sincronizar-tecnicos", summary="Sincronizar técnicos activos de PESA hacia KPI Global (Solo Admin)")
async def post_sync_tecnicos_kpi_global(
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    await asegurar_tablas_kpi_global_async(db)
    sync_stats = await sincronizar_tecnicos_default_kpi_global_async(db)
    return {"ok": True, "sync": sync_stats, "config": await _cargar_catalogos_async(db)}


@router.get("/exportar/pdf", summary="Exportar reporte ejecutivo PDF KPI Global")
async def export_pdf_kpi_global(
    anio: Optional[int] = Query(None),
    mes: Optional[int] = Query(None, ge=1, le=12),
    area_id: Optional[int] = Query(None),
    db=Depends(get_db),
    current_user: dict = _KPI_GLOBAL_ACCESS,
):
    cat = await _cargar_catalogos_async(db)
    evals, detalles = await _cargar_evaluaciones_filtradas_async(db, anio=anio, mes=mes, area_id=area_id)
    calidad_pdf_map = await _cargar_calidad_pdf_ref_async(db)
    resumen = calcular_resumen_kpi_global(
        evaluaciones=evals,
        personal=cat["personal"],
        kpis=cat["kpis"],
        areas=cat["areas"],
        detalles_faltas=detalles,
        calidad_pdf_map=calidad_pdf_map,
    )
    periodo_lbl = f"{int(anio):04d}-{int(mes):02d}" if (anio and mes) else "Todos los periodos"
    area_lbl = next((a["nombre"] for a in cat["areas"] if int(a["id"]) == int(area_id or 0)), "Todas las áreas")
    pdf_bytes = generar_pdf_kpi_global(resumen, evals, periodo_lbl, area_lbl)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="KPI_Global_{periodo_lbl}.pdf"'},
    )


@router.get("/exportar/excel", summary="Exportar reporte Excel KPI Global")
async def export_excel_kpi_global(
    anio: Optional[int] = Query(None),
    mes: Optional[int] = Query(None, ge=1, le=12),
    area_id: Optional[int] = Query(None),
    db=Depends(get_db),
    current_user: dict = _KPI_GLOBAL_ACCESS,
):
    cat = await _cargar_catalogos_async(db)
    evals, detalles = await _cargar_evaluaciones_filtradas_async(db, anio=anio, mes=mes, area_id=area_id)
    calidad_pdf_map = await _cargar_calidad_pdf_ref_async(db)
    resumen = calcular_resumen_kpi_global(
        evaluaciones=evals,
        personal=cat["personal"],
        kpis=cat["kpis"],
        areas=cat["areas"],
        detalles_faltas=detalles,
        calidad_pdf_map=calidad_pdf_map,
    )
    periodo_lbl = f"{int(anio):04d}-{int(mes):02d}" if (anio and mes) else "Todos los periodos"
    area_lbl = next((a["nombre"] for a in cat["areas"] if int(a["id"]) == int(area_id or 0)), "Todas las áreas")
    xlsx_bytes = generar_excel_kpi_global(resumen, evals, periodo_lbl, area_lbl)
    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="KPI_Global_{periodo_lbl}.xlsx"'},
    )
