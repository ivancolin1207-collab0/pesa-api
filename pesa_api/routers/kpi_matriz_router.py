# -*- coding: utf-8 -*-
"""
pesa_api/routers/kpi_matriz_router.py — Endpoints FastAPI para el módulo
`KPI Global` Multi-Puesto y Multi-Rama basado en la Matriz oficial de Básculas PESA.

RBAC estricto:
  - Lectura, tablero, evaluación y exportaciones: ADMIN, LOGISTICA y RECEPCION (`HTTP 403` para TECNICO).
  - CRUD Matriz (puestos/ramas/criterios/importar Excel), CRUD Personal multi-puesto y borrado:
    EXCLUSIVO ADMIN (`HTTP 403` para LOGISTICA, RECEPCION y TECNICO).
"""
from __future__ import annotations

import json
import logging
import re
import sys
import uuid
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile, status
from pydantic import BaseModel, Field

from pesa_api.core.database import get_db
from pesa_api.core.security import es_admin, require_kpi_global, require_roles
from pesa_api.routers.kpi_global_router import _cargar_calidad_pdf_ref_async

_SERVICIOS_DIR = str(Path(__file__).resolve().parents[2] / "servicios_pesa")
if _SERVICIOS_DIR not in sys.path:
    sys.path.insert(0, _SERVICIOS_DIR)

from kpi_matriz_export import generar_excel_kpi_matriz, generar_pdf_kpi_matriz  # noqa: E402
from services.kpi_global_service import (  # noqa: E402
    _es_rol_tecnico,
    ahora_mexico_naive,
    normalizar_nombre_clave,
    sincronizar_tecnicos_default_kpi_global_async,
)
from services.kpi_matriz_engine import (  # noqa: E402
    _slug_codigo,
    asegurar_y_sembrar_kpi_matriz_async,
    calcular_evaluacion_puesto,
    calcular_tablero_multi_puesto,
    cargar_seed_matriz,
    construir_estado_colaborador,
    importar_matriz_desde_parsed_async,
    parsear_matriz_excel,
)

logger = logging.getLogger("pesa_api.kpi_matriz")

router = APIRouter()
admin_router = APIRouter()

_KPI_GLOBAL_ACCESS = Depends(require_kpi_global)
_ADMIN_ONLY = Depends(require_roles("admin", "administrador"))


# ---------------------------------------------------------------------------
# Modelos Pydantic
# ---------------------------------------------------------------------------

class DetalleEvaluacionInput(BaseModel):
    criterio_id: int
    valor_numerico: Optional[float] = None
    comentario: str = ""


class EvaluacionMatrizBody(BaseModel):
    personal_id: int
    puesto_id: int
    periodo: Optional[str] = None
    fecha: Optional[str] = None
    folio_referencia: str = ""
    observaciones: str = ""
    detalles: List[DetalleEvaluacionInput] = Field(default_factory=list)


class PuestoUpsertBody(BaseModel):
    codigo: Optional[str] = None
    nombre: str
    area: str = "General"
    reporta_a: str = ""
    nivel_riesgo: str = ""
    descripcion: str = ""
    escala_max: float = 5.0
    meta_verde: float = 100.0
    meta_amarillo: float = 85.0
    orden: int = 0
    activo: bool = True


class RamaUpsertBody(BaseModel):
    puesto_id: int
    codigo: Optional[str] = None
    nombre: str
    tipo_captura: str = "ESCALA_1_5"
    peso_rama: float = 0.0
    orden: int = 0
    activo: bool = True


class CriterioUpsertBody(BaseModel):
    rama_id: int
    codigo: Optional[str] = None
    nombre: str
    nivel_requerido: float = 4.0
    peso_criterio: float = 0.0
    rubrica_json: Any = Field(default_factory=dict)
    orden: int = 0
    activo: bool = True


class PuestoAsignacionItem(BaseModel):
    puesto_id: int
    es_principal: bool = False
    peso_en_perfil: float = 0.0


class PersonalMatrizUpsertBody(BaseModel):
    nombre_completo: str
    puesto: Optional[str] = None
    area_id: Optional[int] = None
    codigo_empleado: Optional[str] = None
    usuario_id: Optional[int] = None
    activo: bool = True
    puestos_ids: Optional[List[int]] = None
    puesto_principal_id: Optional[int] = None
    pesos_por_puesto: Dict[str, float] = Field(default_factory=dict)
    asignaciones: Optional[List[PuestoAsignacionItem]] = None


class PersonalPuestosBody(BaseModel):
    puestos_ids: List[int] = Field(default_factory=list)
    puesto_principal_id: Optional[int] = None
    pesos_por_puesto: Dict[str, float] = Field(default_factory=dict)
    asignaciones: Optional[List[PuestoAsignacionItem]] = None


# ---------------------------------------------------------------------------
# Carga consolidada desde PostgreSQL
# ---------------------------------------------------------------------------

def _parse_rubrica_obj(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip().startswith("{"):
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    return {}


async def _cargar_estructura_matriz_async(db, current_user: Optional[dict] = None) -> Dict[str, Any]:
    await asegurar_y_sembrar_kpi_matriz_async(db)

    puestos = [
        dict(r)
        for r in await db.fetch(
            """
            SELECT id, codigo, nombre, area, reporta_a, nivel_riesgo, descripcion,
                   escala_max, meta_verde, meta_amarillo, orden, activo
            FROM kpi_matriz_puestos
            ORDER BY orden ASC, id ASC
            """
        )
    ]
    ramas = [
        dict(r)
        for r in await db.fetch(
            """
            SELECT id, puesto_id, codigo, nombre, tipo_captura, peso_rama, orden, activo
            FROM kpi_matriz_ramas
            ORDER BY puesto_id ASC, orden ASC, id ASC
            """
        )
    ]
    criterios = [
        dict(r)
        for r in await db.fetch(
            """
            SELECT id, rama_id, codigo, nombre, nivel_requerido, peso_criterio, rubrica_json, orden, activo
            FROM kpi_matriz_criterios
            ORDER BY rama_id ASC, orden ASC, id ASC
            """
        )
    ]

    crits_by_rama: Dict[int, List[Dict[str, Any]]] = {}
    for c in criterios:
        cd = dict(c)
        cd["rubrica"] = _parse_rubrica_obj(cd.get("rubrica_json"))
        crits_by_rama.setdefault(int(cd["rama_id"]), []).append(cd)

    ramas_by_puesto: Dict[int, List[Dict[str, Any]]] = {}
    for rm in ramas:
        rmd = dict(rm)
        rmd["criterios"] = crits_by_rama.get(int(rmd["id"]), [])
        ramas_by_puesto.setdefault(int(rmd["puesto_id"]), []).append(rmd)

    for p in puestos:
        p["ramas"] = ramas_by_puesto.get(int(p["id"]), [])

    personal = []
    for r in await db.fetch(
        """
        SELECT id, area_id, codigo_empleado, nombre_completo, puesto, usuario_id,
               COALESCE(puestos_confirmados_admin, FALSE) AS puestos_confirmados_admin,
               activo
        FROM kpi_global_personal
        ORDER BY nombre_completo ASC
        """
    ):
        ed = dict(r)
        ed["puestos_confirmados_admin"] = bool(ed.get("puestos_confirmados_admin", False))
        personal.append(ed)
    asignaciones = [
        dict(r)
        for r in await db.fetch(
            """
            SELECT pp.id, pp.personal_id, pp.puesto_id, pp.es_principal, pp.peso_en_perfil, pp.activo,
                   p.nombre AS puesto_nombre, p.area AS area
            FROM kpi_personal_puestos pp
            JOIN kpi_matriz_puestos p ON p.id = pp.puesto_id
            WHERE pp.activo = TRUE
            ORDER BY pp.es_principal DESC, p.orden ASC, p.id ASC
            """
        )
    ]

    asig_by_emp: Dict[int, List[Dict[str, Any]]] = {}
    for a in asignaciones:
        asig_by_emp.setdefault(int(a["personal_id"]), []).append(a)
    for emp in personal:
        emp["puestos_asignados"] = asig_by_emp.get(int(emp["id"]), [])

    usuarios_pesa: List[Dict[str, Any]] = []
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
            if ud.get("id") is not None:
                usuarios_pesa.append({
                    "id": int(ud["id"]),
                    "usuario": str(ud.get("usuario") or ""),
                    "nombre_completo": str(ud.get("nombre_completo") or ""),
                    "rol": str(ud.get("rol") or ""),
                    "roles": str(ud.get("roles") or ""),
                    "es_tecnico": _es_rol_tecnico(ud.get("rol"), ud.get("roles")),
                })
    except Exception:
        usuarios_pesa = []

    per_rows = await db.fetch("SELECT DISTINCT periodo FROM kpi_matriz_evaluaciones ORDER BY periodo DESC")
    periodos = [str(r["periodo"]) for r in per_rows if r.get("periodo")]
    now_mx = ahora_mexico_naive()
    cur_p = f"{now_mx.year:04d}-{now_mx.month:02d}"
    if cur_p not in periodos:
        periodos.insert(0, cur_p)

    areas_unicas = sorted({str(p.get("area") or "").strip() for p in puestos if p.get("activo", True) and str(p.get("area") or "").strip()})

    seed_meta: Dict[str, Any] = {}
    try:
        seed_meta = cargar_seed_matriz()
    except Exception:
        seed_meta = {}

    is_adm = es_admin(current_user) if current_user else False
    return {
        "ok": True,
        "escala_niveles": seed_meta.get("escala_niveles") or [],
        "reglas_calculo": seed_meta.get("reglas_calculo") or [],
        "puestos": puestos,
        "areas": areas_unicas,
        "personal": personal,
        "asignaciones": asignaciones,
        "usuarios_pesa": usuarios_pesa,
        "periodos_disponibles": periodos,
        "permisos": {
            "puede_configurar": is_adm,
            "puede_eliminar": is_adm,
            "puede_evaluar": True,
            "rol": str((current_user or {}).get("role") or ""),
        },
    }


async def _cargar_evaluaciones_matriz_async(
    db,
    *,
    periodo: str = "",
    personal_id: Optional[int] = None,
    puesto_id: Optional[int] = None,
) -> tuple[List[Dict[str, Any]], Dict[int, List[Dict[str, Any]]]]:
    sql = """
        SELECT e.id, e.personal_id, per.nombre_completo AS colaborador_nombre,
               e.puesto_id, p.nombre AS puesto_nombre, p.area AS puesto_area,
               e.periodo, e.fecha::text AS fecha,
               e.evaluador_id, e.evaluador_nombre,
               e.folio_referencia, e.observaciones,
               e.promedios_ramas_json, e.promedio_nr_global,
               e.promedio_global, e.porcentaje_cumplimiento, e.semaforo,
               e.created_at::text AS created_at, e.updated_at::text AS updated_at
        FROM kpi_matriz_evaluaciones e
        JOIN kpi_global_personal per ON per.id = e.personal_id
        JOIN kpi_matriz_puestos p ON p.id = e.puesto_id
        WHERE 1=1
    """
    params: List[Any] = []
    idx = 1
    per_clean = str(periodo or "").strip()
    if per_clean and per_clean.lower() not in ("todos", "all"):
        sql += f" AND e.periodo = ${idx}"
        params.append(per_clean)
        idx += 1
    if personal_id is not None:
        sql += f" AND e.personal_id = ${idx}"
        params.append(int(personal_id))
        idx += 1
    if puesto_id is not None:
        sql += f" AND e.puesto_id = ${idx}"
        params.append(int(puesto_id))
        idx += 1
    sql += " ORDER BY e.fecha DESC, e.id DESC"

    evals = [dict(r) for r in await db.fetch(sql, *params)]
    ev_ids = [int(e["id"]) for e in evals]
    det_by_eval: Dict[int, List[Dict[str, Any]]] = {}
    if ev_ids:
        det_rows = await db.fetch(
            """
            SELECT d.id, d.evaluacion_id, d.rama_id, d.criterio_id,
                   c.nombre AS criterio_nombre, rm.nombre AS rama_nombre,
                   d.valor_numerico, d.nivel_requerido_snap,
                   d.porcentaje_equivalente, d.comentario
            FROM kpi_matriz_evaluacion_detalles d
            LEFT JOIN kpi_matriz_criterios c ON c.id = d.criterio_id
            LEFT JOIN kpi_matriz_ramas rm ON rm.id = d.rama_id
            WHERE d.evaluacion_id = ANY($1::int[])
            ORDER BY rm.orden ASC, c.orden ASC, d.id ASC
            """,
            ev_ids,
        )
        for dr in det_rows:
            dd = dict(dr)
            det_by_eval.setdefault(int(dd["evaluacion_id"]), []).append(dd)

    for ev in evals:
        try:
            ev["promedios_ramas"] = json.loads(str(ev.get("promedios_ramas_json") or "[]"))
        except Exception:
            ev["promedios_ramas"] = []
        ev["detalles"] = det_by_eval.get(int(ev["id"]), [])

    return evals, det_by_eval


async def _sincronizar_asignaciones_puestos_async(
    db,
    personal_id: int,
    *,
    puestos_ids: Optional[List[int]] = None,
    puesto_principal_id: Optional[int] = None,
    pesos_por_puesto: Optional[Dict[str, float]] = None,
    asignaciones: Optional[List[PuestoAsignacionItem]] = None,
    confirmar_admin: bool = True,
) -> Optional[str]:
    """Reemplaza asignaciones activas N:M para `personal_id` sin tocar historial evaluado."""
    items: List[Dict[str, Any]] = []
    if asignaciones is not None:
        seen: set[int] = set()
        for a in asignaciones:
            pid = int(a.puesto_id)
            if pid not in seen:
                seen.add(pid)
                items.append({
                    "puesto_id": pid,
                    "es_principal": bool(a.es_principal),
                    "peso_en_perfil": max(0.0, float(a.peso_en_perfil or 0.0)),
                })
    elif puestos_ids is not None:
        seen = set()
        for raw_pid in puestos_ids:
            pid = int(raw_pid)
            if pid in seen:
                continue
            seen.add(pid)
            w_val = float((pesos_por_puesto or {}).get(str(pid), 0.0) or 0.0)
            items.append({
                "puesto_id": pid,
                "es_principal": (puesto_principal_id is not None and int(puesto_principal_id) == pid),
                "peso_en_perfil": max(0.0, w_val),
            })

    if items and not any(x["es_principal"] for x in items):
        items[0]["es_principal"] = True

    await db.execute("DELETE FROM kpi_personal_puestos WHERE personal_id = $1", int(personal_id))
    now_dt = ahora_mexico_naive()
    for it in items:
        await db.execute(
            """
            INSERT INTO kpi_personal_puestos (personal_id, puesto_id, es_principal, peso_en_perfil, activo, asignado_at)
            VALUES ($1, $2, $3, $4, TRUE, $5)
            ON CONFLICT (personal_id, puesto_id) DO UPDATE SET
                es_principal = EXCLUDED.es_principal,
                peso_en_perfil = EXCLUDED.peso_en_perfil,
                activo = TRUE,
                asignado_at = EXCLUDED.asignado_at
            """,
            int(personal_id),
            int(it["puesto_id"]),
            bool(it["es_principal"]),
            float(it["peso_en_perfil"]),
            now_dt,
        )

    if confirmar_admin:
        await db.execute("UPDATE kpi_global_personal SET puestos_confirmados_admin = TRUE WHERE id = $1", int(personal_id))

    if items:
        prin_id = next((x["puesto_id"] for x in items if x["es_principal"]), items[0]["puesto_id"])
        prow = await db.fetchrow("SELECT nombre FROM kpi_matriz_puestos WHERE id = $1", int(prin_id))
        if prow and prow.get("nombre"):
            p_nom = str(prow["nombre"])
            await db.execute("UPDATE kpi_global_personal SET puesto = $1 WHERE id = $2", p_nom, int(personal_id))
            return p_nom
    else:
        await db.execute("UPDATE kpi_global_personal SET puesto = '' WHERE id = $1", int(personal_id))
    return None


async def _actualizar_puestos_personal_impl(
    personal_id: int,
    body: PersonalPuestosBody,
    periodo: str,
    db,
    current_user: dict,
) -> Dict[str, Any]:
    await asegurar_y_sembrar_kpi_matriz_async(db)
    eid = int(personal_id)
    ex = await db.fetchrow("SELECT id FROM kpi_global_personal WHERE id = $1", eid)
    if not ex:
        raise HTTPException(status_code=404, detail="Colaborador no encontrado.")
    await _sincronizar_asignaciones_puestos_async(
        db,
        eid,
        puestos_ids=body.puestos_ids,
        puesto_principal_id=body.puesto_principal_id,
        pesos_por_puesto=body.pesos_por_puesto,
        asignaciones=body.asignaciones,
        confirmar_admin=True,
    )
    est = await _cargar_estructura_matriz_async(db, current_user)
    colab_actualizado = next((p for p in est["personal"] if int(p["id"]) == eid), None) or {}
    per_eff = str(periodo or "").strip() or (
        est["periodos_disponibles"][0] if est["periodos_disponibles"] else ahora_mexico_naive().strftime("%Y-%m")
    )
    evals, det_by_eval = await _cargar_evaluaciones_matriz_async(db, periodo=per_eff, personal_id=eid)
    estado_colab = construir_estado_colaborador(
        colaborador=colab_actualizado,
        asignaciones=est["asignaciones"],
        puestos_completos=est["puestos"],
        evaluaciones_periodo=evals,
        detalles_by_eval=det_by_eval,
        periodo=per_eff,
    )
    return {
        "ok": True,
        "id": eid,
        "puestos_confirmados_admin": True,
        "colaborador": colab_actualizado,
        "puestos_asignados": list(colab_actualizado.get("puestos_asignados") or []),
        "estado_colaborador": estado_colab,
        "matriz": est,
    }


# ---------------------------------------------------------------------------
# Endpoints de Consulta, Evaluación y Exportación (ADMIN, LOGISTICA, RECEPCION)
# ---------------------------------------------------------------------------

@router.get("/matriz", summary="Matriz completa de puestos, ramas, criterios, rúbricas y personal multi-puesto")
async def get_kpi_matriz(
    db=Depends(get_db),
    current_user: dict = _KPI_GLOBAL_ACCESS,
):
    return await _cargar_estructura_matriz_async(db, current_user)


@router.get("/personal", summary="Listado de personal con múltiples puestos asignados")
async def get_kpi_matriz_personal(
    db=Depends(get_db),
    current_user: dict = _KPI_GLOBAL_ACCESS,
):
    data = await _cargar_estructura_matriz_async(db, current_user)
    return {
        "ok": True,
        "personal": data["personal"],
        "puestos": data["puestos"],
        "usuarios_pesa": data["usuarios_pesa"],
    }


@router.put("/personal/{personal_id}/puestos", summary="Confirmar y guardar puestos multi-rama de un colaborador (Solo ADMIN)")
async def router_actualizar_puestos_personal(
    personal_id: int,
    body: PersonalPuestosBody,
    periodo: str = Query(""),
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    return await _actualizar_puestos_personal_impl(personal_id, body, periodo, db, current_user)


@router.get("/tablero", summary="Tablero y ranking consolidado multi-puesto")
async def get_kpi_matriz_tablero(
    periodo: str = Query(""),
    puesto_id: Optional[int] = Query(None),
    area: str = Query(""),
    q: str = Query(""),
    db=Depends(get_db),
    current_user: dict = _KPI_GLOBAL_ACCESS,
):
    est = await _cargar_estructura_matriz_async(db, current_user)
    evals, det_by_eval = await _cargar_evaluaciones_matriz_async(db, periodo=periodo)
    calidad_pdf = await _cargar_calidad_pdf_ref_async(db)
    res = calcular_tablero_multi_puesto(
        personal=est["personal"],
        asignaciones=est["asignaciones"],
        puestos=est["puestos"],
        evaluaciones=evals,
        detalles_by_eval=det_by_eval,
        calidad_pdf_map=calidad_pdf,
        periodo=periodo,
        puesto_id=puesto_id,
        area=area,
        q=q,
    )
    res["periodos_disponibles"] = est["periodos_disponibles"]
    res["areas"] = est["areas"]
    return res


@router.get("/evaluaciones/estado-colaborador/{personal_id}", summary="Estado multi-puesto de un colaborador en el periodo")
async def get_estado_colaborador_matriz(
    personal_id: int,
    periodo: str = Query(""),
    db=Depends(get_db),
    current_user: dict = _KPI_GLOBAL_ACCESS,
):
    est = await _cargar_estructura_matriz_async(db, current_user)
    colab = next((p for p in est["personal"] if int(p["id"]) == int(personal_id)), None)
    if not colab:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Colaborador no encontrado.")
    per_eff = str(periodo or "").strip() or (est["periodos_disponibles"][0] if est["periodos_disponibles"] else ahora_mexico_naive().strftime("%Y-%m"))
    evals, det_by_eval = await _cargar_evaluaciones_matriz_async(
        db,
        periodo=per_eff,
        personal_id=int(personal_id),
    )
    return construir_estado_colaborador(
        colaborador=colab,
        asignaciones=est["asignaciones"],
        puestos_completos=est["puestos"],
        evaluaciones_periodo=evals,
        detalles_by_eval=det_by_eval,
        periodo=per_eff,
    )


@router.get("/evaluaciones-matriz", summary="Historial paginado de evaluaciones multi-puesto")
async def get_evaluaciones_matriz(
    periodo: str = Query(""),
    personal_id: Optional[int] = Query(None),
    puesto_id: Optional[int] = Query(None),
    q: str = Query(""),
    page: int = Query(1, ge=1),
    limit: int = Query(35, ge=1, le=35),
    db=Depends(get_db),
    current_user: dict = _KPI_GLOBAL_ACCESS,
):
    await asegurar_y_sembrar_kpi_matriz_async(db)
    evals, _ = await _cargar_evaluaciones_matriz_async(
        db,
        periodo=periodo,
        personal_id=personal_id,
        puesto_id=puesto_id,
    )
    if q.strip():
        qn = normalizar_nombre_clave(q)
        evals = [
            e for e in evals
            if qn in normalizar_nombre_clave(e.get("colaborador_nombre") or "")
            or qn in normalizar_nombre_clave(e.get("puesto_nombre") or "")
            or qn in normalizar_nombre_clave(e.get("observaciones") or "")
            or qn in normalizar_nombre_clave(e.get("folio_referencia") or "")
        ]
    total = len(evals)
    total_pages = max(1, (total + limit - 1) // limit)
    eff_page = max(1, min(page, total_pages))
    start = (eff_page - 1) * limit
    return {
        "ok": True,
        "items": evals[start : start + limit],
        "total": total,
        "page": eff_page,
        "limit": limit,
        "total_pages": total_pages,
    }


async def _resolver_y_calcular_eval_matriz(db, body: EvaluacionMatrizBody) -> Dict[str, Any]:
    est = await _cargar_estructura_matriz_async(db)
    colab = next((p for p in est["personal"] if int(p["id"]) == int(body.personal_id)), None)
    if not colab:
        raise HTTPException(status_code=404, detail="Colaborador no encontrado.")
    puesto = next((p for p in est["puestos"] if int(p["id"]) == int(body.puesto_id)), None)
    if not puesto:
        raise HTTPException(status_code=404, detail="Puesto de matriz no encontrado.")

    fecha_raw = str(body.fecha or "").strip() or ahora_mexico_naive().date().isoformat()
    try:
        fecha_obj = date.fromisoformat(fecha_raw[:10])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Fecha inválida (usa YYYY-MM-DD).") from exc

    periodo_eff = str(body.periodo or "").strip()
    if not re.match(r"^\d{4}-\d{2}$", periodo_eff):
        periodo_eff = f"{fecha_obj.year:04d}-{fecha_obj.month:02d}"

    calc = calcular_evaluacion_puesto(
        puesto,
        puesto.get("ramas") or [],
        [d.model_dump() for d in (body.detalles or [])],
    )
    if int(calc.get("criterios_evaluados") or 0) <= 0:
        raise HTTPException(status_code=400, detail="Debes calificar al menos un criterio para guardar la evaluación.")

    return {
        "personal_id": int(colab["id"]),
        "puesto_id": int(puesto["id"]),
        "periodo": periodo_eff,
        "fecha": fecha_obj,
        "folio_referencia": str(body.folio_referencia or "").strip(),
        "observaciones": str(body.observaciones or "").strip(),
        "calc": calc,
    }


@router.post("/evaluaciones-matriz", status_code=status.HTTP_201_CREATED, summary="Registrar evaluación multi-puesto por ramas")
async def post_evaluacion_matriz(
    body: EvaluacionMatrizBody,
    db=Depends(get_db),
    current_user: dict = _KPI_GLOBAL_ACCESS,
):
    datos = await _resolver_y_calcular_eval_matriz(db, body)
    calc = datos["calc"]
    actor_id = current_user.get("id")
    actor_nom = str(current_user.get("nombre_completo") or current_user.get("username") or "Usuario").strip()
    now_dt = ahora_mexico_naive()

    # Si ya existe evaluación del mismo colaborador+puesto en el mismo periodo y fecha o upsert explícito:
    row = await db.fetchrow(
        """
        INSERT INTO kpi_matriz_evaluaciones (
            personal_id, puesto_id, periodo, fecha, evaluador_id, evaluador_nombre,
            folio_referencia, observaciones, promedios_ramas_json,
            promedio_nr_global, promedio_global, porcentaje_cumplimiento, semaforo,
            created_at, updated_at
        )
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $14)
        RETURNING id
        """,
        datos["personal_id"],
        datos["puesto_id"],
        datos["periodo"],
        datos["fecha"],
        actor_id,
        actor_nom,
        datos["folio_referencia"],
        datos["observaciones"],
        json.dumps(calc["promedios_ramas"], ensure_ascii=False),
        float(calc["promedio_nr_global"]),
        float(calc["promedio_global"]),
        float(calc["porcentaje_cumplimiento"]),
        str(calc["semaforo"]),
        now_dt,
    )
    eval_id = int(row["id"])
    for det in calc["detalles"]:
        await db.execute(
            """
            INSERT INTO kpi_matriz_evaluacion_detalles (
                evaluacion_id, rama_id, criterio_id, valor_numerico,
                nivel_requerido_snap, porcentaje_equivalente, comentario
            )
            VALUES ($1, $2, $3, $4, $5, $6, $7)
            """,
            eval_id,
            int(det["rama_id"]),
            int(det["criterio_id"]),
            det["valor_numerico"],
            float(det["nivel_requerido_snap"]),
            det["porcentaje_equivalente"],
            str(det.get("comentario") or ""),
        )
    return {
        "ok": True,
        "id": eval_id,
        "evaluacion": {**calc, "id": eval_id, "periodo": datos["periodo"], "fecha": datos["fecha"].isoformat()},
    }


@router.put("/evaluaciones-matriz/{eval_id}", summary="Actualizar evaluación multi-puesto existente")
async def put_evaluacion_matriz(
    eval_id: int,
    body: EvaluacionMatrizBody,
    db=Depends(get_db),
    current_user: dict = _KPI_GLOBAL_ACCESS,
):
    await asegurar_y_sembrar_kpi_matriz_async(db)
    ex = await db.fetchrow("SELECT id FROM kpi_matriz_evaluaciones WHERE id = $1", int(eval_id))
    if not ex:
        raise HTTPException(status_code=404, detail="Evaluación no encontrada.")

    datos = await _resolver_y_calcular_eval_matriz(db, body)
    calc = datos["calc"]
    actor_id = current_user.get("id")
    actor_nom = str(current_user.get("nombre_completo") or current_user.get("username") or "Usuario").strip()
    now_dt = ahora_mexico_naive()

    await db.execute(
        """
        UPDATE kpi_matriz_evaluaciones
        SET personal_id = $1, puesto_id = $2, periodo = $3, fecha = $4,
            evaluador_id = $5, evaluador_nombre = $6, folio_referencia = $7,
            observaciones = $8, promedios_ramas_json = $9,
            promedio_nr_global = $10, promedio_global = $11,
            porcentaje_cumplimiento = $12, semaforo = $13, updated_at = $14
        WHERE id = $15
        """,
        datos["personal_id"],
        datos["puesto_id"],
        datos["periodo"],
        datos["fecha"],
        actor_id,
        actor_nom,
        datos["folio_referencia"],
        datos["observaciones"],
        json.dumps(calc["promedios_ramas"], ensure_ascii=False),
        float(calc["promedio_nr_global"]),
        float(calc["promedio_global"]),
        float(calc["porcentaje_cumplimiento"]),
        str(calc["semaforo"]),
        now_dt,
        int(eval_id),
    )
    await db.execute("DELETE FROM kpi_matriz_evaluacion_detalles WHERE evaluacion_id = $1", int(eval_id))
    for det in calc["detalles"]:
        await db.execute(
            """
            INSERT INTO kpi_matriz_evaluacion_detalles (
                evaluacion_id, rama_id, criterio_id, valor_numerico,
                nivel_requerido_snap, porcentaje_equivalente, comentario
            )
            VALUES ($1, $2, $3, $4, $5, $6, $7)
            """,
            int(eval_id),
            int(det["rama_id"]),
            int(det["criterio_id"]),
            det["valor_numerico"],
            float(det["nivel_requerido_snap"]),
            det["porcentaje_equivalente"],
            str(det.get("comentario") or ""),
        )
    return {
        "ok": True,
        "id": int(eval_id),
        "evaluacion": {**calc, "id": int(eval_id), "periodo": datos["periodo"], "fecha": datos["fecha"].isoformat()},
    }


@router.delete("/evaluaciones-matriz/{eval_id}", summary="Eliminar evaluación multi-puesto (Exclusivo ADMIN)")
async def delete_evaluacion_matriz(
    eval_id: int,
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    await asegurar_y_sembrar_kpi_matriz_async(db)
    ex = await db.fetchrow("SELECT id FROM kpi_matriz_evaluaciones WHERE id = $1", int(eval_id))
    if not ex:
        return {"ok": True, "deleted_id": int(eval_id), "already_deleted": True}
    await db.execute("DELETE FROM kpi_matriz_evaluaciones WHERE id = $1", int(eval_id))
    return {"ok": True, "deleted_id": int(eval_id), "already_deleted": False}


@router.get("/exportar-excel", summary="Exportar Excel (.xlsx) corporativo de Matriz y Evaluaciones (0 #DIV/0!)")
async def export_excel_kpi_matriz(
    periodo: str = Query(""),
    puesto_id: Optional[int] = Query(None),
    db=Depends(get_db),
    current_user: dict = _KPI_GLOBAL_ACCESS,
):
    est = await _cargar_estructura_matriz_async(db, current_user)
    evals, det_by_eval = await _cargar_evaluaciones_matriz_async(db, periodo=periodo, puesto_id=puesto_id)
    calidad_pdf = await _cargar_calidad_pdf_ref_async(db)
    tablero = calcular_tablero_multi_puesto(
        personal=est["personal"],
        asignaciones=est["asignaciones"],
        puestos=est["puestos"],
        evaluaciones=evals,
        detalles_by_eval=det_by_eval,
        calidad_pdf_map=calidad_pdf,
        periodo=periodo,
        puesto_id=puesto_id,
    )
    per_lbl = str(periodo or "").strip() or "Todos los periodos"
    xlsx_bytes = generar_excel_kpi_matriz(est, tablero, evals, periodo_label=per_lbl, puesto_id=puesto_id)
    fname = f"KPI_Global_Matriz_{per_lbl.replace(' ', '_')}.xlsx"
    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@router.get("/exportar-pdf", summary="Exportar PDF ejecutivo KPI Global Multi-Puesto")
async def export_pdf_kpi_matriz(
    periodo: str = Query(""),
    personal_id: Optional[int] = Query(None),
    puesto_id: Optional[int] = Query(None),
    db=Depends(get_db),
    current_user: dict = _KPI_GLOBAL_ACCESS,
):
    est = await _cargar_estructura_matriz_async(db, current_user)
    evals, det_by_eval = await _cargar_evaluaciones_matriz_async(
        db, periodo=periodo, personal_id=personal_id, puesto_id=puesto_id,
    )
    calidad_pdf = await _cargar_calidad_pdf_ref_async(db)
    personal_sub = (
        [p for p in est["personal"] if int(p["id"]) == int(personal_id)]
        if personal_id is not None
        else est["personal"]
    )
    tablero = calcular_tablero_multi_puesto(
        personal=personal_sub,
        asignaciones=est["asignaciones"],
        puestos=est["puestos"],
        evaluaciones=evals,
        detalles_by_eval=det_by_eval,
        calidad_pdf_map=calidad_pdf,
        periodo=periodo,
        puesto_id=puesto_id,
    )
    per_lbl = str(periodo or "").strip() or "Todos los periodos"
    filtro_lbl = next((p["nombre"] for p in est["puestos"] if int(p["id"]) == int(puesto_id or 0)), "Todos los puestos")
    pdf_bytes = generar_pdf_kpi_matriz(tablero, evals, periodo_label=per_lbl, filtro_label=filtro_lbl)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="KPI_Global_Matriz_{per_lbl}.pdf"'},
    )


# ---------------------------------------------------------------------------
# Endpoints Administrativos Exclusivos ADMIN (/api/admin/kpi-global/*)
# ---------------------------------------------------------------------------

@admin_router.post("/matriz/puestos", status_code=status.HTTP_201_CREATED, summary="Crear puesto en Matriz (Solo ADMIN)")
async def admin_crear_puesto(
    body: PuestoUpsertBody,
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    await asegurar_y_sembrar_kpi_matriz_async(db)
    nom = str(body.nombre or "").strip()
    if not nom:
        raise HTTPException(status_code=400, detail="Nombre de puesto obligatorio.")
    cod = str(body.codigo or "").strip().upper() or _slug_codigo(nom, max_len=40)
    dup = await db.fetchrow(
        "SELECT id FROM kpi_matriz_puestos WHERE codigo = $1 OR LOWER(TRIM(nombre)) = LOWER(TRIM($2)) LIMIT 1",
        cod, nom,
    )
    if dup:
        raise HTTPException(status_code=400, detail="Ya existe un puesto con ese nombre o código.")
    row = await db.fetchrow(
        """
        INSERT INTO kpi_matriz_puestos (
            codigo, nombre, area, reporta_a, nivel_riesgo, descripcion,
            escala_max, meta_verde, meta_amarillo, orden, activo, updated_at
        )
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)
        RETURNING id
        """,
        cod, nom, str(body.area or "General").strip(), str(body.reporta_a or "").strip(),
        str(body.nivel_riesgo or "").strip(), str(body.descripcion or "").strip(),
        float(body.escala_max or 5.0), float(body.meta_verde), float(body.meta_amarillo),
        int(body.orden or 0), bool(body.activo), ahora_mexico_naive(),
    )
    pid = int(row["id"])
    # Crear 3 ramas base listas para editar si el puesto es nuevo
    for idx_r, (rcod, rnom) in enumerate((
        ("DESEMPENO", "Desempeño / KPIs (NR)"),
        ("HABILIDADES", "Habilidades (NR)"),
        ("CONOCIMIENTOS", "Conocimientos (NR)"),
    ), 1):
        w = 33.33 if idx_r < 3 else 33.34
        await db.execute(
            """
            INSERT INTO kpi_matriz_ramas (puesto_id, codigo, nombre, tipo_captura, peso_rama, orden, activo)
            VALUES ($1, $2, $3, 'ESCALA_1_5', $4, $5, TRUE)
            ON CONFLICT (puesto_id, codigo) DO NOTHING
            """,
            pid, rcod, rnom, w, idx_r,
        )
    return {"ok": True, "id": pid, "matriz": await _cargar_estructura_matriz_async(db, current_user)}


@admin_router.put("/matriz/puestos/{puesto_id}", summary="Editar puesto en Matriz (Solo ADMIN)")
async def admin_editar_puesto(
    puesto_id: int,
    body: PuestoUpsertBody,
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    await asegurar_y_sembrar_kpi_matriz_async(db)
    ex = await db.fetchrow("SELECT id FROM kpi_matriz_puestos WHERE id = $1", int(puesto_id))
    if not ex:
        raise HTTPException(status_code=404, detail="Puesto no encontrado.")
    nom = str(body.nombre or "").strip()
    if not nom:
        raise HTTPException(status_code=400, detail="Nombre de puesto obligatorio.")
    await db.execute(
        """
        UPDATE kpi_matriz_puestos
        SET nombre = $1, area = $2, reporta_a = $3, nivel_riesgo = $4,
            descripcion = $5, escala_max = $6, meta_verde = $7,
            meta_amarillo = $8, orden = $9, activo = $10, updated_at = $11
        WHERE id = $12
        """,
        nom, str(body.area or "General").strip(), str(body.reporta_a or "").strip(),
        str(body.nivel_riesgo or "").strip(), str(body.descripcion or "").strip(),
        float(body.escala_max or 5.0), float(body.meta_verde), float(body.meta_amarillo),
        int(body.orden or 0), bool(body.activo), ahora_mexico_naive(), int(puesto_id),
    )
    return {"ok": True, "id": int(puesto_id), "matriz": await _cargar_estructura_matriz_async(db, current_user)}


@admin_router.delete("/matriz/puestos/{puesto_id}", summary="Eliminar o desactivar puesto (Solo ADMIN)")
async def admin_eliminar_puesto(
    puesto_id: int,
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    await asegurar_y_sembrar_kpi_matriz_async(db)
    pid = int(puesto_id)
    ex = await db.fetchrow("SELECT id FROM kpi_matriz_puestos WHERE id = $1", pid)
    if not ex:
        raise HTTPException(status_code=404, detail="Puesto no encontrado.")
    n_ev = int(await db.fetchval("SELECT COUNT(*) FROM kpi_matriz_evaluaciones WHERE puesto_id = $1", pid) or 0)
    if n_ev > 0:
        await db.execute("UPDATE kpi_matriz_puestos SET activo = FALSE, updated_at = $1 WHERE id = $2", ahora_mexico_naive(), pid)
        modo = "desactivado"
    else:
        await db.execute("DELETE FROM kpi_matriz_puestos WHERE id = $1", pid)
        modo = "eliminado"
    return {"ok": True, "deleted_id": pid, "modo": modo, "matriz": await _cargar_estructura_matriz_async(db, current_user)}


@admin_router.post("/matriz/ramas", status_code=status.HTTP_201_CREATED, summary="Crear rama en un puesto (Solo ADMIN)")
async def admin_crear_rama(
    body: RamaUpsertBody,
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    await asegurar_y_sembrar_kpi_matriz_async(db)
    nom = str(body.nombre or "").strip()
    if not nom:
        raise HTTPException(status_code=400, detail="Nombre de rama obligatorio.")
    cod = str(body.codigo or "").strip().upper() or f"{_slug_codigo(nom, max_len=24)}_{uuid.uuid4().hex[:4].upper()}"
    row = await db.fetchrow(
        """
        INSERT INTO kpi_matriz_ramas (puesto_id, codigo, nombre, tipo_captura, peso_rama, orden, activo)
        VALUES ($1, $2, $3, $4, $5, $6, $7)
        RETURNING id
        """,
        int(body.puesto_id), cod, nom, str(body.tipo_captura or "ESCALA_1_5").upper(),
        float(body.peso_rama or 0.0), int(body.orden or 0), bool(body.activo),
    )
    return {"ok": True, "id": int(row["id"]), "matriz": await _cargar_estructura_matriz_async(db, current_user)}


@admin_router.put("/matriz/ramas/{rama_id}", summary="Editar rama de puesto (Solo ADMIN)")
async def admin_editar_rama(
    rama_id: int,
    body: RamaUpsertBody,
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    await asegurar_y_sembrar_kpi_matriz_async(db)
    ex = await db.fetchrow("SELECT id FROM kpi_matriz_ramas WHERE id = $1", int(rama_id))
    if not ex:
        raise HTTPException(status_code=404, detail="Rama no encontrada.")
    nom = str(body.nombre or "").strip()
    if not nom:
        raise HTTPException(status_code=400, detail="Nombre de rama obligatorio.")
    await db.execute(
        """
        UPDATE kpi_matriz_ramas
        SET nombre = $1, tipo_captura = $2, peso_rama = $3, orden = $4, activo = $5
        WHERE id = $6
        """,
        nom, str(body.tipo_captura or "ESCALA_1_5").upper(),
        float(body.peso_rama or 0.0), int(body.orden or 0), bool(body.activo), int(rama_id),
    )
    return {"ok": True, "id": int(rama_id), "matriz": await _cargar_estructura_matriz_async(db, current_user)}


@admin_router.delete("/matriz/ramas/{rama_id}", summary="Eliminar o desactivar rama (Solo ADMIN)")
async def admin_eliminar_rama(
    rama_id: int,
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    await asegurar_y_sembrar_kpi_matriz_async(db)
    rid = int(rama_id)
    ex = await db.fetchrow("SELECT id FROM kpi_matriz_ramas WHERE id = $1", rid)
    if not ex:
        raise HTTPException(status_code=404, detail="Rama no encontrada.")
    n_det = int(await db.fetchval("SELECT COUNT(*) FROM kpi_matriz_evaluacion_detalles WHERE rama_id = $1", rid) or 0)
    if n_det > 0:
        await db.execute("UPDATE kpi_matriz_ramas SET activo = FALSE WHERE id = $1", rid)
        modo = "desactivada"
    else:
        await db.execute("DELETE FROM kpi_matriz_ramas WHERE id = $1", rid)
        modo = "eliminada"
    return {"ok": True, "deleted_id": rid, "modo": modo, "matriz": await _cargar_estructura_matriz_async(db, current_user)}


@admin_router.post("/matriz/criterios", status_code=status.HTTP_201_CREATED, summary="Crear criterio/indicador con rúbricas (Solo ADMIN)")
async def admin_crear_criterio(
    body: CriterioUpsertBody,
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    await asegurar_y_sembrar_kpi_matriz_async(db)
    nom = str(body.nombre or "").strip()
    if not nom:
        raise HTTPException(status_code=400, detail="El nombre del criterio es obligatorio.")
    cod = str(body.codigo or "").strip().upper() or f"{_slug_codigo(nom, max_len=24)}_{uuid.uuid4().hex[:4].upper()}"
    rub_str = body.rubrica_json if isinstance(body.rubrica_json, str) else json.dumps(body.rubrica_json or {}, ensure_ascii=False)
    row = await db.fetchrow(
        """
        INSERT INTO kpi_matriz_criterios (
            rama_id, codigo, nombre, nivel_requerido, peso_criterio, rubrica_json, orden, activo
        )
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
        RETURNING id
        """,
        int(body.rama_id), cod, nom, float(body.nivel_requerido or 4.0),
        float(body.peso_criterio or 0.0), rub_str, int(body.orden or 0), bool(body.activo),
    )
    return {"ok": True, "id": int(row["id"]), "matriz": await _cargar_estructura_matriz_async(db, current_user)}


@admin_router.put("/matriz/criterios/{criterio_id}", summary="Editar criterio/indicador y rúbricas 1..5 (Solo ADMIN)")
async def admin_editar_criterio(
    criterio_id: int,
    body: CriterioUpsertBody,
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    await asegurar_y_sembrar_kpi_matriz_async(db)
    ex = await db.fetchrow("SELECT id FROM kpi_matriz_criterios WHERE id = $1", int(criterio_id))
    if not ex:
        raise HTTPException(status_code=404, detail="Criterio no encontrado.")
    nom = str(body.nombre or "").strip()
    if not nom:
        raise HTTPException(status_code=400, detail="El nombre del criterio es obligatorio.")
    rub_str = body.rubrica_json if isinstance(body.rubrica_json, str) else json.dumps(body.rubrica_json or {}, ensure_ascii=False)
    await db.execute(
        """
        UPDATE kpi_matriz_criterios
        SET nombre = $1, nivel_requerido = $2, peso_criterio = $3,
            rubrica_json = $4, orden = $5, activo = $6
        WHERE id = $7
        """,
        nom, float(body.nivel_requerido or 4.0), float(body.peso_criterio or 0.0),
        rub_str, int(body.orden or 0), bool(body.activo), int(criterio_id),
    )
    return {"ok": True, "id": int(criterio_id), "matriz": await _cargar_estructura_matriz_async(db, current_user)}


@admin_router.delete("/matriz/criterios/{criterio_id}", summary="Eliminar o desactivar criterio (Solo ADMIN)")
async def admin_eliminar_criterio(
    criterio_id: int,
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    await asegurar_y_sembrar_kpi_matriz_async(db)
    cid = int(criterio_id)
    ex = await db.fetchrow("SELECT id FROM kpi_matriz_criterios WHERE id = $1", cid)
    if not ex:
        raise HTTPException(status_code=404, detail="Criterio no encontrado.")
    n_det = int(await db.fetchval("SELECT COUNT(*) FROM kpi_matriz_evaluacion_detalles WHERE criterio_id = $1", cid) or 0)
    if n_det > 0:
        await db.execute("UPDATE kpi_matriz_criterios SET activo = FALSE WHERE id = $1", cid)
        modo = "desactivado"
    else:
        await db.execute("DELETE FROM kpi_matriz_criterios WHERE id = $1", cid)
        modo = "eliminado"
    return {"ok": True, "deleted_id": cid, "modo": modo, "matriz": await _cargar_estructura_matriz_async(db, current_user)}


@admin_router.post("/matriz/importar-excel", summary="Importar/actualizar matriz desde archivo .xlsx (Solo ADMIN)")
async def admin_importar_excel_matriz(
    archivo: UploadFile = File(...),
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    await asegurar_y_sembrar_kpi_matriz_async(db)
    raw = await archivo.read()
    if not raw:
        raise HTTPException(status_code=400, detail="El archivo Excel está vacío.")
    try:
        parsed = parsear_matriz_excel(raw)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"No se pudo leer el archivo Excel (.xlsx): {exc}") from exc
    if not parsed.get("puestos"):
        raise HTTPException(status_code=400, detail="No se detectaron hojas de puesto válidas en el Excel.")

    stats = await importar_matriz_desde_parsed_async(db, parsed, actualizar_existentes=True)
    return {
        "ok": True,
        "importado": stats,
        "matriz": await _cargar_estructura_matriz_async(db, current_user),
    }


async def _resolver_area_id_default_async(db, requested_area_id: Optional[int]) -> int:
    if requested_area_id is not None:
        r = await db.fetchrow("SELECT id FROM kpi_global_areas WHERE id = $1", int(requested_area_id))
        if r:
            return int(r["id"])
    r0 = await db.fetchrow("SELECT id FROM kpi_global_areas ORDER BY id ASC LIMIT 1")
    if r0:
        return int(r0["id"])
    r1 = await db.fetchrow(
        "INSERT INTO kpi_global_areas (nombre, descripcion, activa) VALUES ('General', 'Área general', TRUE) RETURNING id"
    )
    return int(r1["id"])


@admin_router.post("/personal", status_code=status.HTTP_201_CREATED, summary="Crear colaborador con asignación multi-puesto (Solo ADMIN)")
async def admin_crear_personal_matriz(
    body: PersonalMatrizUpsertBody,
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    await asegurar_y_sembrar_kpi_matriz_async(db)
    nom = str(body.nombre_completo or "").strip()
    if not nom:
        raise HTTPException(status_code=400, detail="El nombre completo es obligatorio.")
    if body.usuario_id is not None:
        dup = await db.fetchrow("SELECT id, nombre_completo FROM kpi_global_personal WHERE usuario_id = $1 LIMIT 1", int(body.usuario_id))
        if dup:
            raise HTTPException(status_code=400, detail=f"Ese usuario ya está vinculado a '{dict(dup).get('nombre_completo')}'.")

    area_id = await _resolver_area_id_default_async(db, body.area_id)
    cod = str(body.codigo_empleado or "").strip().upper() or f"EMP-{uuid.uuid4().hex[:8].upper()}"
    puesto_txt = str(body.puesto or "").strip()
    row = await db.fetchrow(
        """
        INSERT INTO kpi_global_personal (area_id, codigo_empleado, nombre_completo, puesto, usuario_id, activo)
        VALUES ($1, $2, $3, $4, $5, $6)
        RETURNING id
        """,
        area_id, cod, nom, puesto_txt, body.usuario_id, bool(body.activo),
    )
    pid = int(row["id"])
    if body.asignaciones is not None or body.puestos_ids is not None:
        await _sincronizar_asignaciones_puestos_async(
            db,
            pid,
            puestos_ids=body.puestos_ids,
            puesto_principal_id=body.puesto_principal_id,
            pesos_por_puesto=body.pesos_por_puesto,
            asignaciones=body.asignaciones,
            confirmar_admin=True,
        )
    return {"ok": True, "id": pid, "matriz": await _cargar_estructura_matriz_async(db, current_user)}


@admin_router.put("/personal/{personal_id}", summary="Editar colaborador y sus puestos asignados (Solo ADMIN)")
async def admin_editar_personal_matriz(
    personal_id: int,
    body: PersonalMatrizUpsertBody,
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    await asegurar_y_sembrar_kpi_matriz_async(db)
    eid = int(personal_id)
    ex = await db.fetchrow("SELECT id, puesto FROM kpi_global_personal WHERE id = $1", eid)
    if not ex:
        raise HTTPException(status_code=404, detail="Colaborador no encontrado.")
    nom = str(body.nombre_completo or "").strip()
    if not nom:
        raise HTTPException(status_code=400, detail="El nombre completo es obligatorio.")
    if body.usuario_id is not None:
        dup = await db.fetchrow(
            "SELECT id, nombre_completo FROM kpi_global_personal WHERE usuario_id = $1 AND id <> $2 LIMIT 1",
            int(body.usuario_id), eid,
        )
        if dup:
            raise HTTPException(status_code=400, detail=f"Ese usuario ya está vinculado a '{dict(dup).get('nombre_completo')}'.")

    puesto_txt = str(body.puesto if body.puesto is not None else (dict(ex).get("puesto") or "")).strip()
    await db.execute(
        """
        UPDATE kpi_global_personal
        SET nombre_completo = $1, puesto = $2, usuario_id = $3, activo = $4
        WHERE id = $5
        """,
        nom, puesto_txt, body.usuario_id, bool(body.activo), eid,
    )
    if body.asignaciones is not None or body.puestos_ids is not None:
        await _sincronizar_asignaciones_puestos_async(
            db,
            eid,
            puestos_ids=body.puestos_ids,
            puesto_principal_id=body.puesto_principal_id,
            pesos_por_puesto=body.pesos_por_puesto,
            asignaciones=body.asignaciones,
            confirmar_admin=True,
        )
    return {"ok": True, "id": eid, "matriz": await _cargar_estructura_matriz_async(db, current_user)}


@admin_router.put("/personal/{personal_id}/puestos", summary="Actualizar asignación multi-puesto de colaborador (Solo ADMIN)")
async def admin_actualizar_puestos_personal(
    personal_id: int,
    body: PersonalPuestosBody,
    periodo: str = Query(""),
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    return await _actualizar_puestos_personal_impl(personal_id, body, periodo, db, current_user)


@admin_router.delete("/personal/{personal_id}", summary="Eliminar o desactivar colaborador (Solo ADMIN)")
async def admin_eliminar_personal_matriz(
    personal_id: int,
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    await asegurar_y_sembrar_kpi_matriz_async(db)
    eid = int(personal_id)
    ex = await db.fetchrow("SELECT id FROM kpi_global_personal WHERE id = $1", eid)
    if not ex:
        raise HTTPException(status_code=404, detail="Colaborador no encontrado.")
    n1 = int(await db.fetchval("SELECT COUNT(*) FROM kpi_matriz_evaluaciones WHERE personal_id = $1", eid) or 0)
    n2 = int(await db.fetchval("SELECT COUNT(*) FROM kpi_global_evaluaciones WHERE empleado_id = $1", eid) or 0)
    if n1 > 0 or n2 > 0:
        await db.execute("UPDATE kpi_global_personal SET activo = FALSE WHERE id = $1", eid)
        await db.execute("UPDATE kpi_personal_puestos SET activo = FALSE WHERE personal_id = $1", eid)
        modo = "desactivado"
    else:
        await db.execute("DELETE FROM kpi_personal_puestos WHERE personal_id = $1", eid)
        await db.execute("DELETE FROM kpi_global_personal WHERE id = $1", eid)
        modo = "eliminado"
    return {"ok": True, "deleted_id": eid, "modo": modo, "matriz": await _cargar_estructura_matriz_async(db, current_user)}


@admin_router.post("/personal/sincronizar-tecnicos", summary="Sincronizar técnicos PESA hacia catálogo Multi-Puesto (Solo ADMIN)")
async def admin_sync_tecnicos_matriz(
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    await asegurar_y_sembrar_kpi_matriz_async(db)
    sync_stats = await sincronizar_tecnicos_default_kpi_global_async(db)
    backfill = await asegurar_y_sembrar_kpi_matriz_async(db)
    return {
        "ok": True,
        "sync": sync_stats,
        "backfill": backfill,
        "matriz": await _cargar_estructura_matriz_async(db, current_user),
    }
