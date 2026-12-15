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
from pesa_api.core.security import es_admin, get_current_user, require_kpi_global, require_roles
from pesa_api.routers.kpi_global_router import _cargar_calidad_pdf_ref_async

_SERVICIOS_DIR = str(Path(__file__).resolve().parents[2] / "servicios_pesa")
if _SERVICIOS_DIR not in sys.path:
    sys.path.insert(0, _SERVICIOS_DIR)

from kpi_matriz_export import generar_excel_kpi_matriz, generar_pdf_kpi_matriz  # noqa: E402
from kpi_telemetria_engine import (  # noqa: E402
    CATALOGO_TELEMETRIA_ERP,
    _normalizar_periodo,
    calcular_telemetria_colaborador_async,
    calcular_telemetria_lote_async,
    pesos_pilares_default_puesto,
)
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
    resolver_ramas_efectivas_colaborador,
    validar_sin_ciclo_organigrama,
)

logger = logging.getLogger("pesa_api.kpi_matriz")

router = APIRouter()
admin_router = APIRouter()

_ADMIN_ONLY = Depends(require_roles("admin", "administrador"))


async def obtener_alcance_kpi_global(current_user: Optional[dict], db) -> Dict[str, Any]:
    """Resuelve alcance efectivo de KPI Global: Admin total o Evaluador Delegado granular."""
    user = dict(current_user or {})
    uid = user.get("id")
    is_adm = es_admin(user)
    mi_personal_id: Optional[int] = None
    if uid is not None:
        try:
            prow = await db.fetchrow(
                "SELECT id FROM kpi_global_personal WHERE usuario_id = $1 LIMIT 1",
                int(uid),
            )
            if prow and prow.get("id") is not None:
                mi_personal_id = int(prow["id"])
        except Exception:
            mi_personal_id = None

    if is_adm:
        return {
            "es_admin": True,
            "tiene_acceso": True,
            "mi_personal_id": mi_personal_id,
            "evaluados_permitidos": [],
            "evaluados_ids": set(),
            "permisos_por_evaluado": {},
        }

    if uid is None:
        return {
            "es_admin": False,
            "tiene_acceso": False,
            "mi_personal_id": None,
            "evaluados_permitidos": [],
            "evaluados_ids": set(),
            "permisos_por_evaluado": {},
        }

    evaluados_permitidos: List[Dict[str, Any]] = []
    permisos_por_evaluado: Dict[int, Dict[str, Any]] = {}
    evaluados_ids: set[int] = set()
    try:
        if mi_personal_id is not None:
            rows = await db.fetch(
                """
                SELECT d.evaluado_personal_id,
                       COALESCE(d.puede_evaluar, TRUE) AS puede_evaluar,
                       COALESCE(d.puede_asignar_perfiles, TRUE) AS puede_asignar_perfiles,
                       COALESCE(d.puede_editar_metricas, TRUE) AS puede_editar_metricas,
                       p.nombre_completo
                FROM kpi_global_delegaciones d
                JOIN kpi_global_personal p ON p.id = d.evaluado_personal_id
                WHERE (d.evaluador_usuario_id = $1 OR d.evaluador_personal_id = $2)
                  AND COALESCE(p.activo, TRUE) = TRUE
                ORDER BY p.nombre_completo ASC
                """,
                int(uid),
                int(mi_personal_id),
            )
        else:
            rows = await db.fetch(
                """
                SELECT d.evaluado_personal_id,
                       COALESCE(d.puede_evaluar, TRUE) AS puede_evaluar,
                       COALESCE(d.puede_asignar_perfiles, TRUE) AS puede_asignar_perfiles,
                       COALESCE(d.puede_editar_metricas, TRUE) AS puede_editar_metricas,
                       p.nombre_completo
                FROM kpi_global_delegaciones d
                JOIN kpi_global_personal p ON p.id = d.evaluado_personal_id
                WHERE d.evaluador_usuario_id = $1
                  AND COALESCE(p.activo, TRUE) = TRUE
                ORDER BY p.nombre_completo ASC
                """,
                int(uid),
            )
        for r in rows:
            rd = dict(r)
            eid = int(rd["evaluado_personal_id"])
            pe = bool(rd.get("puede_evaluar", True))
            pa = bool(rd.get("puede_asignar_perfiles", True))
            pm = bool(rd.get("puede_editar_metricas", True))
            if not (pe or pa or pm):
                continue
            evaluados_ids.add(eid)
            prev = permisos_por_evaluado.get(eid)
            perm = {
                "evaluado_personal_id": eid,
                "nombre_completo": str(rd.get("nombre_completo") or ""),
                "puede_evaluar": bool(prev["puede_evaluar"] or pe) if prev else pe,
                "puede_asignar_perfiles": bool(prev["puede_asignar_perfiles"] or pa) if prev else pa,
                "puede_editar_metricas": bool(prev["puede_editar_metricas"] or pm) if prev else pm,
            }
            permisos_por_evaluado[eid] = perm
        evaluados_permitidos = sorted(
            permisos_por_evaluado.values(),
            key=lambda x: str(x.get("nombre_completo") or "").lower(),
        )
    except Exception:
        pass

    return {
        "es_admin": False,
        "tiene_acceso": len(evaluados_ids) > 0,
        "mi_personal_id": mi_personal_id,
        "evaluados_permitidos": evaluados_permitidos,
        "evaluados_ids": evaluados_ids,
        "permisos_por_evaluado": permisos_por_evaluado,
    }


async def require_kpi_global_scope(
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
) -> Dict[str, Any]:
    await asegurar_y_sembrar_kpi_matriz_async(db)
    alcance = await obtener_alcance_kpi_global(current_user, db)
    if not alcance["tiene_acceso"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="No tienes acceso a KPI Global. Solicita al Administrador que te asigne colaboradores para evaluar.",
        )
    return {"user": current_user, "alcance": alcance}


def _assert_alcance_colaborador(
    scope: Dict[str, Any],
    personal_id: int,
    permiso: Optional[str] = None,
) -> None:
    alc = scope.get("alcance") or {}
    if alc.get("es_admin"):
        return
    eid = int(personal_id)
    perm = (alc.get("permisos_por_evaluado") or {}).get(eid)
    if not perm:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="No tienes permiso asignado para este colaborador.",
        )
    if permiso and not bool(perm.get(permiso, False)):
        labels = {
            "puede_evaluar": "evaluar a este colaborador",
            "puede_asignar_perfiles": "asignar perfiles/puestos a este colaborador",
            "puede_editar_metricas": "editar métricas o medidores de este colaborador",
        }
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Tu delegación no incluye permiso para {labels.get(permiso, permiso)}.",
        )


_KPI_SCOPE = Depends(require_kpi_global_scope)


# ---------------------------------------------------------------------------
# Modelos Pydantic
# ---------------------------------------------------------------------------

class DetalleEvaluacionInput(BaseModel):
    criterio_id: int
    valor_numerico: Optional[float] = None
    comentario: str = ""
    valor_real: Optional[float] = None
    valor_meta: Optional[float] = None
    evidencia_texto: str = ""
    fuente_datos: Optional[str] = None
    detalle_folios_json: Optional[str] = None


class EvaluacionMatrizBody(BaseModel):
    personal_id: int
    puesto_id: int
    periodo: Optional[str] = None
    fecha: Optional[str] = None
    folio_referencia: str = ""
    observaciones: str = ""
    plan_accion: str = ""
    incluir_telemetria_erp: bool = True
    detalles: List[DetalleEvaluacionInput] = Field(default_factory=list)


class ExcepcionErpBody(BaseModel):
    personal_id: int
    periodo: str
    clave_telemetria: str
    folio: str
    motivo: str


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
    peso_pilar_erp: float = 50.0
    peso_pilar_numerico: float = 30.0
    peso_pilar_competencias: float = 20.0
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
    meta_referencia: str = ""
    tipo_medicion: str = "COMPETENCIA_NR"
    clave_telemetria: str = ""
    unidad_medida: str = ""
    meta_numerica: Optional[float] = None
    direccion_meta: str = "MAYOR_MEJOR"
    requiere_evidencia: bool = True
    rubrica_json: Any = Field(default_factory=dict)
    personal_id: Optional[int] = None
    orden: int = 0
    activo: bool = True


class DelegacionItemBody(BaseModel):
    evaluado_personal_id: int
    puede_evaluar: bool = True
    puede_asignar_perfiles: bool = True
    puede_editar_metricas: bool = True


class DelegacionesEvaluadorBody(BaseModel):
    items: List[DelegacionItemBody] = Field(default_factory=list)


class MetricaGestionBody(BaseModel):
    rama_id: int
    nombre: str
    nivel_requerido: float = 4.0
    peso_criterio: float = 0.0
    meta_referencia: str = ""
    tipo_medicion: str = "COMPETENCIA_NR"
    clave_telemetria: str = ""
    unidad_medida: str = ""
    meta_numerica: Optional[float] = None
    direccion_meta: str = "MAYOR_MEJOR"
    requiere_evidencia: bool = True
    rubrica_json: Any = Field(default_factory=dict)
    alcance: str = "COLABORADOR"  # "COLABORADOR" | "PUESTO"
    orden: Optional[int] = None
    activo: Optional[bool] = None


class MetricaUpdateBody(BaseModel):
    rama_id: Optional[int] = None
    nombre: Optional[str] = None
    nivel_requerido: Optional[float] = None
    peso_criterio: Optional[float] = None
    meta_referencia: Optional[str] = None
    tipo_medicion: Optional[str] = None
    clave_telemetria: Optional[str] = None
    unidad_medida: Optional[str] = None
    meta_numerica: Optional[float] = None
    direccion_meta: Optional[str] = None
    requiere_evidencia: Optional[bool] = None
    rubrica_json: Any = None
    alcance: str = "COLABORADOR"  # "COLABORADOR" | "PUESTO"
    activo: Optional[bool] = None


class OrganigramaNodoBody(BaseModel):
    reporta_a_personal_id: Optional[int] = None
    es_raiz_organigrama: bool = False
    nivel_organigrama: int = 0
    orden_organigrama: int = 0
    etiqueta_organigrama: str = ""


class OrganigramaEstructuraItem(BaseModel):
    personal_id: int
    reporta_a_personal_id: Optional[int] = None
    es_raiz_organigrama: bool = False
    nivel_organigrama: int = 0
    orden_organigrama: int = 0
    etiqueta_organigrama: Optional[str] = None


class OrganigramaEstructuraBody(BaseModel):
    nodos: List[OrganigramaEstructuraItem] = Field(default_factory=list)


class OrganigramaSyncDelegBody(BaseModel):
    modo: str = "agregar"  # "agregar" | "reemplazar"
    incluir_subordinados_indirectos: bool = False
    puede_evaluar: bool = True
    puede_asignar_perfiles: bool = True
    puede_editar_metricas: bool = True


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


async def _cargar_overrides_map_async(db) -> Dict[tuple[int, int], Dict[int, Dict[str, Any]]]:
    out: Dict[tuple[int, int], Dict[int, Dict[str, Any]]] = {}
    try:
        rows = await db.fetch(
            """
            SELECT id, personal_id, puesto_id, criterio_id,
                   rama_id_override, nombre_override, nivel_requerido_override,
                   peso_criterio_override,
                   COALESCE(meta_referencia_override, '') AS meta_referencia_override,
                   tipo_medicion_override, clave_telemetria_override,
                   unidad_medida_override, meta_numerica_override,
                   direccion_meta_override, requiere_evidencia_override,
                   rubrica_json_override,
                   COALESCE(activo, TRUE) AS activo
            FROM kpi_global_personal_criterio_overrides
            """
        )
    except Exception:
        return out
    for r in rows:
        rd = dict(r)
        key = (int(rd["personal_id"]), int(rd["puesto_id"]))
        cid = int(rd["criterio_id"])
        rub_raw = rd.get("rubrica_json_override")
        rub_obj = _parse_rubrica_obj(rub_raw) if rub_raw else None
        out.setdefault(key, {})[cid] = {
            "id": int(rd["id"]),
            "personal_id": int(rd["personal_id"]),
            "puesto_id": int(rd["puesto_id"]),
            "criterio_id": cid,
            "rama_id_override": rd.get("rama_id_override"),
            "activo": bool(rd.get("activo", True)),
            "nombre_override": rd.get("nombre_override"),
            "nivel_requerido_override": rd.get("nivel_requerido_override"),
            "peso_criterio_override": rd.get("peso_criterio_override"),
            "meta_referencia_override": str(rd.get("meta_referencia_override") or ""),
            "tipo_medicion_override": rd.get("tipo_medicion_override"),
            "clave_telemetria_override": rd.get("clave_telemetria_override"),
            "unidad_medida_override": rd.get("unidad_medida_override"),
            "meta_numerica_override": rd.get("meta_numerica_override"),
            "direccion_meta_override": rd.get("direccion_meta_override"),
            "requiere_evidencia_override": rd.get("requiere_evidencia_override"),
            "rubrica_json_override": str(rub_raw) if rub_raw else None,
            "rubrica_override": rub_obj if rub_obj else None,
        }
    return out


async def _cargar_usuarios_pesa_async(db) -> List[Dict[str, Any]]:
    usuarios_pesa: List[Dict[str, Any]] = []
    try:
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
        except Exception:
            u_rows = await db.fetch(
                """
                SELECT id, COALESCE(usuario, '') AS usuario,
                       COALESCE(nombre_completo, '') AS nombre_completo,
                       COALESCE(rol, '') AS rol,
                       '' AS roles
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
    return usuarios_pesa


async def _cargar_delegaciones_map_async(
    db,
    usuarios_pesa: Optional[List[Dict[str, Any]]] = None,
    personal_list: Optional[List[Dict[str, Any]]] = None,
) -> tuple[List[Dict[str, Any]], Dict[int, List[Dict[str, Any]]]]:
    if usuarios_pesa is None:
        usuarios_pesa = await _cargar_usuarios_pesa_async(db)
    users_by_id = {int(u["id"]): u for u in usuarios_pesa if u.get("id") is not None}
    pers_by_id = {int(p["id"]): p for p in (personal_list or []) if p.get("id") is not None}
    pers_by_uid = {int(p["usuario_id"]): p for p in (personal_list or []) if p.get("usuario_id") is not None}

    deleg_rows: List[Dict[str, Any]] = []
    by_eval: Dict[int, List[Dict[str, Any]]] = {}
    try:
        rows = await db.fetch(
            """
            SELECT id, evaluador_usuario_id, evaluador_personal_id, evaluado_personal_id,
                   COALESCE(puede_evaluar, TRUE) AS puede_evaluar,
                   COALESCE(puede_asignar_perfiles, TRUE) AS puede_asignar_perfiles,
                   COALESCE(puede_editar_metricas, TRUE) AS puede_editar_metricas,
                   COALESCE(asignado_por, '') AS asignado_por
            FROM kpi_global_delegaciones
            ORDER BY id ASC
            """
        )
    except Exception:
        return deleg_rows, by_eval

    for r in rows:
        rd = dict(r)
        uid = rd.get("evaluador_usuario_id")
        epid = rd.get("evaluador_personal_id")
        evid = int(rd["evaluado_personal_id"])
        uinfo = users_by_id.get(int(uid)) if uid is not None else None
        ep_info = (
            pers_by_id.get(int(epid)) if epid is not None
            else (pers_by_uid.get(int(uid)) if uid is not None else None)
        )
        ev_info = pers_by_id.get(evid) or {}
        eval_nom = str(
            (uinfo or {}).get("nombre_completo")
            or (ep_info or {}).get("nombre_completo")
            or (f"Usuario #{uid}" if uid is not None else "Sin cuenta")
        ).strip()
        item = {
            "id": int(rd["id"]),
            "evaluador_usuario_id": int(uid) if uid is not None else None,
            "evaluador_personal_id": int(epid) if epid is not None else (int(ep_info["id"]) if ep_info else None),
            "evaluador_nombre": eval_nom,
            "evaluador_usuario": str((uinfo or {}).get("usuario") or ""),
            "evaluador_rol": str((uinfo or {}).get("rol") or ""),
            "evaluado_personal_id": evid,
            "evaluado_nombre": str(ev_info.get("nombre_completo") or ""),
            "puede_evaluar": bool(rd.get("puede_evaluar", True)),
            "puede_asignar_perfiles": bool(rd.get("puede_asignar_perfiles", True)),
            "puede_editar_metricas": bool(rd.get("puede_editar_metricas", True)),
            "asignado_por": str(rd.get("asignado_por") or ""),
        }
        deleg_rows.append(item)
        by_eval.setdefault(evid, []).append(item)
    return deleg_rows, by_eval


async def _cargar_estructura_matriz_async(
    db,
    current_user: Optional[dict] = None,
    *,
    scope: Optional[Dict[str, Any]] = None,
    filtrar_por_scope: bool = True,
) -> Dict[str, Any]:
    await asegurar_y_sembrar_kpi_matriz_async(db)

    puestos = [
        dict(r)
        for r in await db.fetch(
            """
            SELECT id, codigo, nombre, area, reporta_a, nivel_riesgo, descripcion,
                   escala_max, meta_verde, meta_amarillo,
                   COALESCE(peso_pilar_erp, 50.0) AS peso_pilar_erp,
                   COALESCE(peso_pilar_numerico, 30.0) AS peso_pilar_numerico,
                   COALESCE(peso_pilar_competencias, 20.0) AS peso_pilar_competencias,
                   orden, activo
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
            SELECT id, rama_id, codigo, nombre, nivel_requerido, peso_criterio,
                   COALESCE(meta_referencia, '') AS meta_referencia,
                   COALESCE(tipo_medicion, 'COMPETENCIA_NR') AS tipo_medicion,
                   COALESCE(clave_telemetria, '') AS clave_telemetria,
                   COALESCE(unidad_medida, '') AS unidad_medida,
                   meta_numerica,
                   COALESCE(direccion_meta, 'MAYOR_MEJOR') AS direccion_meta,
                   COALESCE(requiere_evidencia, TRUE) AS requiere_evidencia,
                   rubrica_json, personal_id, orden, activo
            FROM kpi_matriz_criterios
            ORDER BY rama_id ASC, orden ASC, id ASC
            """
        )
    ]

    crits_by_rama: Dict[int, List[Dict[str, Any]]] = {}
    for c in criterios:
        cd = dict(c)
        cd["rubrica"] = _parse_rubrica_obj(cd.get("rubrica_json"))
        cd["meta_referencia"] = str(cd.get("meta_referencia") or "")
        tm_n = str(cd.get("tipo_medicion") or "COMPETENCIA_NR").strip().upper()
        cd["tipo_medicion"] = tm_n if tm_n in ("AUTO_ERP", "NUMERICO_META", "COMPETENCIA_NR") else "COMPETENCIA_NR"
        cd["clave_telemetria"] = str(cd.get("clave_telemetria") or "").strip().upper()
        cd["unidad_medida"] = str(cd.get("unidad_medida") or "").strip()
        cd["meta_numerica"] = float(cd["meta_numerica"]) if cd.get("meta_numerica") is not None else None
        dm_n = str(cd.get("direccion_meta") or "MAYOR_MEJOR").strip().upper()
        cd["direccion_meta"] = dm_n if dm_n in ("MAYOR_MEJOR", "MENOR_MEJOR") else "MAYOR_MEJOR"
        cd["requiere_evidencia"] = bool(cd.get("requiere_evidencia", True))
        cd["personal_id"] = int(cd["personal_id"]) if cd.get("personal_id") is not None else None
        cd["es_personalizado"] = cd["personal_id"] is not None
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
               reporta_a_personal_id,
               COALESCE(es_raiz_organigrama, FALSE) AS es_raiz_organigrama,
               COALESCE(nivel_organigrama, 0) AS nivel_organigrama,
               COALESCE(orden_organigrama, 0) AS orden_organigrama,
               COALESCE(etiqueta_organigrama, '') AS etiqueta_organigrama,
               activo
        FROM kpi_global_personal
        ORDER BY nombre_completo ASC
        """
    ):
        ed = dict(r)
        ed["puestos_confirmados_admin"] = bool(ed.get("puestos_confirmados_admin", False))
        ed["es_raiz_organigrama"] = bool(ed.get("es_raiz_organigrama", False))
        ed["reporta_a_personal_id"] = int(ed["reporta_a_personal_id"]) if ed.get("reporta_a_personal_id") is not None else None
        ed["nivel_organigrama"] = int(ed.get("nivel_organigrama") or 0)
        ed["orden_organigrama"] = int(ed.get("orden_organigrama") or 0)
        ed["etiqueta_organigrama"] = str(ed.get("etiqueta_organigrama") or "")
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

    usuarios_pesa = await _cargar_usuarios_pesa_async(db)
    _, deleg_by_eval = await _cargar_delegaciones_map_async(db, usuarios_pesa=usuarios_pesa, personal_list=personal)

    user_eff = (scope or {}).get("user") or current_user
    alc = (scope or {}).get("alcance")
    if alc is None and user_eff is not None:
        alc = await obtener_alcance_kpi_global(user_eff, db)
    is_adm = bool((alc or {}).get("es_admin", es_admin(user_eff) if user_eff else False))
    evaluados_ids = set((alc or {}).get("evaluados_ids") or ())
    perms_map = (alc or {}).get("permisos_por_evaluado") or {}

    for emp in personal:
        eid = int(emp["id"])
        emp["puestos_asignados"] = asig_by_emp.get(eid, [])
        emp["evaluadores_asignados"] = [
            {
                "evaluador_usuario_id": d["evaluador_usuario_id"],
                "evaluador_personal_id": d["evaluador_personal_id"],
                "evaluador_nombre": d["evaluador_nombre"],
                "puede_evaluar": d["puede_evaluar"],
                "puede_asignar_perfiles": d["puede_asignar_perfiles"],
                "puede_editar_metricas": d["puede_editar_metricas"],
            }
            for d in deleg_by_eval.get(eid, [])
        ]
        if is_adm or alc is None:
            emp["mi_permiso"] = {"puede_evaluar": True, "puede_asignar_perfiles": True, "puede_editar_metricas": True}
        else:
            pm = perms_map.get(eid) or {}
            emp["mi_permiso"] = {
                "puede_evaluar": bool(pm.get("puede_evaluar", False)),
                "puede_asignar_perfiles": bool(pm.get("puede_asignar_perfiles", False)),
                "puede_editar_metricas": bool(pm.get("puede_editar_metricas", False)),
            }

    if filtrar_por_scope and alc is not None and not is_adm:
        personal = [e for e in personal if int(e["id"]) in evaluados_ids]
        asignaciones = [a for a in asignaciones if int(a["personal_id"]) in evaluados_ids]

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

    return {
        "ok": True,
        "escala_niveles": seed_meta.get("escala_niveles") or [],
        "reglas_calculo": seed_meta.get("reglas_calculo") or [],
        "puestos": puestos,
        "areas": areas_unicas,
        "personal": personal,
        "asignaciones": asignaciones,
        "usuarios_pesa": usuarios_pesa if is_adm else [],
        "delegaciones_por_evaluado": deleg_by_eval if is_adm else {},
        "periodos_disponibles": periodos,
        "permisos": {
            "es_admin": is_adm,
            "tiene_acceso": bool((alc or {}).get("tiene_acceso", is_adm)),
            "puede_configurar": is_adm,
            "puede_eliminar": is_adm,
            "puede_evaluar": True,
            "puede_ver_organigrama": True,
            "puede_editar_organigrama": is_adm,
            "rol": str((user_eff or {}).get("role") or ""),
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
               COALESCE(e.plan_accion, '') AS plan_accion,
               e.promedios_ramas_json, e.promedio_nr_global,
               e.promedio_global, e.porcentaje_cumplimiento, e.semaforo,
               e.score_erp, e.score_numerico, e.score_comp,
               COALESCE(e.porcentaje_datos_duros, 0.0) AS porcentaje_datos_duros,
               COALESCE(e.pilares_json, '{}') AS pilares_json,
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
                   COALESCE(c.tipo_medicion, 'COMPETENCIA_NR') AS tipo_medicion,
                   d.valor_numerico, d.nivel_requerido_snap,
                   d.porcentaje_equivalente, d.comentario,
                   d.valor_real, d.valor_meta,
                   COALESCE(d.evidencia_texto, '') AS evidencia_texto,
                   COALESCE(d.fuente_datos, 'EVALUACION_NR') AS fuente_datos,
                   d.detalle_folios_json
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
        try:
            ev["pilares"] = json.loads(str(ev.get("pilares_json") or "{}"))
        except Exception:
            ev["pilares"] = {}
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
    scope: Optional[Dict[str, Any]] = None,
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
    est = await _cargar_estructura_matriz_async(db, current_user, scope=scope)
    overrides_by_pp = await _cargar_overrides_map_async(db)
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
        overrides_by_pp=overrides_by_pp,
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


def _construir_rubrica_default(nivel_req: float, rubrica_raw: Any) -> Dict[str, str]:
    obj = _parse_rubrica_obj(rubrica_raw)
    if any(str(obj.get(str(k)) or "").strip() for k in range(1, 6)):
        return {str(k): str(obj.get(str(k)) or "") for k in range(1, 6)}
    nr = int(round(max(1.0, min(5.0, float(nivel_req or 4.0)))))
    return {
        "1": "No cumple; requiere atención inmediata.",
        "2": "Cumplimiento básico con áreas de mejora.",
        "3": f"Desempeño aceptable (meta base NR {nr}).",
        "4": "Cumple consistentemente con el estándar esperado.",
        "5": "Supera el estándar y sirve como referencia.",
    }


async def _construir_metricas_puesto_colaborador_async(
    db,
    personal_id: int,
    puesto_id: int,
    *,
    scope: Dict[str, Any],
) -> Dict[str, Any]:
    est = await _cargar_estructura_matriz_async(db, scope["user"], scope=scope, filtrar_por_scope=False)
    overrides_by_pp = await _cargar_overrides_map_async(db)
    eid = int(personal_id)
    pid = int(puesto_id)
    colab = next((p for p in est["personal"] if int(p["id"]) == eid), None)
    if not colab:
        raise HTTPException(status_code=404, detail="Colaborador no encontrado.")
    puesto = next((p for p in est["puestos"] if int(p["id"]) == pid), None)
    if not puesto:
        raise HTTPException(status_code=404, detail="Puesto de matriz no encontrado.")

    ov_map = overrides_by_pp.get((eid, pid), {})
    ramas_raw = puesto.get("ramas") or []
    ramas_eff = resolver_ramas_efectivas_colaborador(
        ramas_raw,
        personal_id=eid,
        overrides_por_criterio=ov_map,
    )

    ramas_gestion: List[Dict[str, Any]] = []
    for rm in ramas_raw:
        if not rm.get("activo", True):
            continue
        rm_out = {
            "id": int(rm["id"]),
            "puesto_id": int(rm["puesto_id"]),
            "codigo": str(rm.get("codigo") or ""),
            "nombre": str(rm.get("nombre") or ""),
            "tipo_captura": str(rm.get("tipo_captura") or "ESCALA_1_5"),
            "peso_rama": float(rm.get("peso_rama") or 0.0),
            "criterios": [],
        }
        for c in (rm.get("criterios") or []):
            cid = int(c["id"])
            c_pid = c.get("personal_id")
            if c_pid is not None and int(c_pid) != eid:
                continue
            ov = ov_map.get(cid)
            base_activo = bool(c.get("activo", True))
            if not base_activo and c_pid is None and ov is None:
                continue
            activo_pers = bool(ov.get("activo", True)) if ov else base_activo
            rub = (ov.get("rubrica_override") if ov and ov.get("rubrica_override") else c.get("rubrica")) or _parse_rubrica_obj(c.get("rubrica_json"))
            rm_out["criterios"].append({
                "id": cid,
                "rama_id": int(rm["id"]),
                "codigo": str(c.get("codigo") or ""),
                "nombre": str((ov.get("nombre_override") if ov and ov.get("nombre_override") else c.get("nombre")) or ""),
                "nivel_requerido": float(ov["nivel_requerido_override"]) if ov and ov.get("nivel_requerido_override") is not None else float(c.get("nivel_requerido") or 4.0),
                "peso_criterio": float(ov["peso_criterio_override"]) if ov and ov.get("peso_criterio_override") is not None else float(c.get("peso_criterio") or 0.0),
                "meta_referencia": str((ov.get("meta_referencia_override") if ov and ov.get("meta_referencia_override") else c.get("meta_referencia")) or ""),
                "tipo_medicion": str((ov.get("tipo_medicion_override") if ov and ov.get("tipo_medicion_override") else c.get("tipo_medicion")) or "COMPETENCIA_NR").upper(),
                "clave_telemetria": str((ov.get("clave_telemetria_override") if ov and ov.get("clave_telemetria_override") is not None else c.get("clave_telemetria")) or "").upper(),
                "unidad_medida": str((ov.get("unidad_medida_override") if ov and ov.get("unidad_medida_override") is not None else c.get("unidad_medida")) or ""),
                "meta_numerica": float(ov["meta_numerica_override"]) if ov and ov.get("meta_numerica_override") is not None else (float(c["meta_numerica"]) if c.get("meta_numerica") is not None else None),
                "direccion_meta": str((ov.get("direccion_meta_override") if ov and ov.get("direccion_meta_override") else c.get("direccion_meta")) or "MAYOR_MEJOR").upper(),
                "requiere_evidencia": bool(ov["requiere_evidencia_override"]) if ov and ov.get("requiere_evidencia_override") is not None else bool(c.get("requiere_evidencia", True)),
                "rubrica": rub,
                "personal_id": int(c_pid) if c_pid is not None else None,
                "es_personalizado": bool(c_pid is not None or (ov is not None and activo_pers)),
                "es_privado_colaborador": bool(c_pid is not None),
                "tiene_override": bool(ov is not None),
                "oculto_colaborador": bool((ov is not None and not activo_pers) or (c_pid is not None and not base_activo)),
                "activo_efectivo": bool(base_activo and activo_pers),
            })
        ramas_gestion.append(rm_out)

    return {
        "ok": True,
        "personal_id": eid,
        "colaborador_nombre": str(colab.get("nombre_completo") or ""),
        "puesto_id": pid,
        "puesto_nombre": str(puesto.get("nombre") or ""),
        "es_admin": bool((scope.get("alcance") or {}).get("es_admin", False)),
        "ramas": ramas_eff,
        "ramas_gestion": ramas_gestion,
    }


def _iniciales_nombre(nombre: str) -> str:
    parts = [p for p in str(nombre or "").strip().split() if p]
    if not parts:
        return "PE"
    if len(parts) == 1:
        return parts[0][:2].upper()
    return (parts[0][0] + parts[1][0]).upper()


async def _construir_organigrama_payload_async(
    db,
    scope: Dict[str, Any],
    *,
    periodo: str = "",
) -> Dict[str, Any]:
    est = await _cargar_estructura_matriz_async(db, scope["user"], scope=scope, filtrar_por_scope=False)
    overrides_by_pp = await _cargar_overrides_map_async(db)
    personal_activos = [p for p in est["personal"] if p.get("activo", True)]
    periodos = est["periodos_disponibles"]
    per_eff = str(periodo or "").strip() or (periodos[0] if periodos else ahora_mexico_naive().strftime("%Y-%m"))
    evals, det_by_eval = await _cargar_evaluaciones_matriz_async(db, periodo=per_eff)
    calidad_pdf = await _cargar_calidad_pdf_ref_async(db)
    tablero = calcular_tablero_multi_puesto(
        personal=personal_activos,
        asignaciones=est["asignaciones"],
        puestos=est["puestos"],
        evaluaciones=evals,
        detalles_by_eval=det_by_eval,
        calidad_pdf_map=calidad_pdf,
        periodo=per_eff,
        overrides_by_pp=overrides_by_pp,
        delegaciones_by_eval=est.get("delegaciones_por_evaluado"),
    )
    row_by_id = {int(r["personal_id"]): r for r in (tablero.get("ranking") or [])}
    active_ids = {int(p["id"]) for p in personal_activos}
    padres_map = {}
    for p in personal_activos:
        eid = int(p["id"])
        pid_raw = p.get("reporta_a_personal_id")
        pid = int(pid_raw) if pid_raw is not None else None
        if pid is not None and (pid not in active_ids or pid == eid):
            pid = None
        if bool(p.get("es_raiz_organigrama", False)):
            pid = None
        padres_map[eid] = pid
    referenced_parents = {int(pid) for pid in padres_map.values() if pid is not None}

    def _calc_nivel(eid: int) -> int:
        vis: set[int] = set()
        cur = eid
        lvl = 0
        while cur in padres_map and padres_map[cur] is not None and cur not in vis:
            vis.add(cur)
            cur = int(padres_map[cur])
            lvl += 1
            if lvl > 32:
                break
        return lvl

    alc = scope.get("alcance") or {}
    is_adm = bool(alc.get("es_admin", False))
    eval_ids_perm = set(alc.get("evaluados_ids") or ())
    mi_pid = alc.get("mi_personal_id")
    perms_map = alc.get("permisos_por_evaluado") or {}

    deleg_all, _ = await _cargar_delegaciones_map_async(db, personal_list=personal_activos)

    nodos: List[Dict[str, Any]] = []
    conexiones_jerarquicas: List[Dict[str, Any]] = []
    ubicados_count = 0
    sin_ubicar_count = 0

    for p in personal_activos:
        eid = int(p["id"])
        parent_id = padres_map.get(eid)
        es_raiz_explicit = bool(p.get("es_raiz_organigrama", False))
        es_raiz_implicita = bool((not es_raiz_explicit) and (parent_id is None) and (eid in referenced_parents))
        es_raiz = bool(es_raiz_explicit or es_raiz_implicita)
        ubicado = bool(es_raiz or parent_id is not None)
        if ubicado:
            ubicados_count += 1
        else:
            sin_ubicar_count += 1
        if parent_id is not None:
            conexiones_jerarquicas.append({
                "desde_personal_id": int(parent_id),
                "hasta_personal_id": eid,
            })

        tb = row_by_id.get(eid) or {}
        puede_ver_kpi = bool(is_adm or eid in eval_ids_perm or (mi_pid is not None and int(mi_pid) == eid))
        puede_eval_yo = bool(is_adm or ((perms_map.get(eid) or {}).get("puede_evaluar", False)))
        puestos_nombres = [str(x.get("puesto_nombre") or "") for x in (p.get("puestos_asignados") or []) if x.get("puesto_nombre")]
        areas_p = [str(x.get("area") or "").strip() for x in (p.get("puestos_asignados") or []) if str(x.get("area") or "").strip()]
        etiqueta = str(p.get("etiqueta_organigrama") or "").strip()
        puestos_resumen = etiqueta or (" + ".join(puestos_nombres) if puestos_nombres else (str(p.get("puesto") or "").strip() or "Sin perfil definido"))
        nivel_eff = int(p.get("nivel_organigrama") or 0) or _calc_nivel(eid)
        if es_raiz:
            nivel_eff = 0

        evaluadores_node = []
        if is_adm:
            evaluadores_node = list(p.get("evaluadores_asignados") or [])
        else:
            for d in (p.get("evaluadores_asignados") or []):
                if mi_pid is not None and d.get("evaluador_personal_id") == mi_pid:
                    evaluadores_node.append(d)

        rcob = tb.get("cobertura_puestos") or {}
        n_ev = int(rcob.get("evaluados") or 0)
        n_as = int(rcob.get("asignados") or 0)
        nodos.append({
            "id": eid,
            "personal_id": eid,
            "nombre_completo": str(p.get("nombre_completo") or ""),
            "iniciales": _iniciales_nombre(str(p.get("nombre_completo") or "")),
            "usuario_id": p.get("usuario_id"),
            "vinculado_usuario": p.get("usuario_id") is not None,
            "area": areas_p[0] if areas_p else "General",
            "puesto_principal": puestos_nombres[0] if puestos_nombres else str(p.get("puesto") or ""),
            "puestos_nombres": puestos_nombres,
            "puestos_resumen": puestos_resumen,
            "puestos_confirmados_admin": bool(p.get("puestos_confirmados_admin", False)),
            "etiqueta_organigrama": etiqueta,
            "es_raiz_organigrama": es_raiz,
            "reporta_a_personal_id": parent_id,
            "ubicado": ubicado,
            "nivel_organigrama": nivel_eff if ubicado else -1,
            "orden_organigrama": int(p.get("orden_organigrama") or 0),
            "evaluadores_asignados": evaluadores_node,
            "puede_ver_kpi": puede_ver_kpi,
            "puede_evaluar_yo": puede_eval_yo,
            "cumplimiento_pct": (tb.get("cumplimiento_consolidado") if n_ev > 0 else None) if puede_ver_kpi else None,
            "promedio_global": (tb.get("promedio_consolidado") if n_ev > 0 else None) if puede_ver_kpi else None,
            "semaforo": (tb.get("semaforo_consolidado") if n_ev > 0 else "SIN_DATOS") if puede_ver_kpi else None,
            "cobertura_txt": f"{n_ev}/{n_as} puestos" if puede_ver_kpi else None,
            "puestos_evaluados": n_ev if puede_ver_kpi else None,
            "puestos_totales": n_as if puede_ver_kpi else None,
        })

    delegaciones_cruzadas: List[Dict[str, Any]] = []
    for d in deleg_all:
        ep = d.get("evaluador_personal_id")
        ev = int(d["evaluado_personal_id"])
        if ev not in active_ids or ep is None or int(ep) not in active_ids:
            continue
        if not is_adm and int(ep) != int(mi_pid or -1) and ev not in eval_ids_perm:
            continue
        delegaciones_cruzadas.append({
            "evaluador_personal_id": int(ep),
            "evaluador_nombre": str(d.get("evaluador_nombre") or ""),
            "evaluado_personal_id": ev,
            "evaluado_nombre": str(d.get("evaluado_nombre") or ""),
            "es_cruzada": padres_map.get(ev) != int(ep),
            "puede_evaluar": bool(d.get("puede_evaluar", True)),
            "puede_asignar_perfiles": bool(d.get("puede_asignar_perfiles", True)),
            "puede_editar_metricas": bool(d.get("puede_editar_metricas", True)),
        })

    return {
        "ok": True,
        "periodo": per_eff,
        "periodos_disponibles": periodos,
        "nodos": nodos,
        "conexiones_jerarquicas": conexiones_jerarquicas,
        "delegaciones_cruzadas": delegaciones_cruzadas,
        "ubicados_count": ubicados_count,
        "sin_ubicar_count": sin_ubicar_count,
        "total_colaboradores": len(nodos),
        "delegaciones_activas_count": len(deleg_all) if is_adm else len(delegaciones_cruzadas),
        "puede_editar": is_adm,
    }


# ---------------------------------------------------------------------------
# Endpoints de Alcance, Delegaciones, Métricas, Organigrama y Consulta
# ---------------------------------------------------------------------------

@router.get("/mi-alcance", summary="Alcance y colaboradores permitidos para el usuario actual")
async def get_mi_alcance_kpi_matriz(
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    await asegurar_y_sembrar_kpi_matriz_async(db)
    alc = await obtener_alcance_kpi_global(current_user, db)
    return {
        "ok": True,
        "es_admin": bool(alc["es_admin"]),
        "tiene_acceso": bool(alc["tiene_acceso"]),
        "mi_personal_id": alc["mi_personal_id"],
        "evaluados_permitidos": list(alc["evaluados_permitidos"]),
    }


@router.get("/delegaciones", summary="Catálogo completo de delegaciones de evaluadores (Solo ADMIN)")
async def get_delegaciones_kpi_matriz(
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    est = await _cargar_estructura_matriz_async(db, current_user)
    personal = est["personal"]
    usuarios_pesa = est["usuarios_pesa"]
    deleg_all, deleg_by_eval = await _cargar_delegaciones_map_async(db, usuarios_pesa=usuarios_pesa, personal_list=personal)
    pers_by_uid = {int(p["usuario_id"]): p for p in personal if p.get("usuario_id") is not None}

    by_uid: Dict[int, List[Dict[str, Any]]] = {}
    for d in deleg_all:
        if d.get("evaluador_usuario_id") is not None:
            by_uid.setdefault(int(d["evaluador_usuario_id"]), []).append(d)

    evaluadores = []
    for u in usuarios_pesa:
        uid = int(u["id"])
        p_link = pers_by_uid.get(uid)
        evaluadores.append({
            "usuario_id": uid,
            "usuario": str(u.get("usuario") or ""),
            "nombre_completo": str(u.get("nombre_completo") or ""),
            "rol": str(u.get("rol") or ""),
            "personal_id": int(p_link["id"]) if p_link else None,
            "es_admin": _es_rol_admin_texto(u.get("rol")),
            "delegaciones": by_uid.get(uid, []),
            "total_delegados": len(by_uid.get(uid, [])),
        })

    colaboradores_sin_usuario = [
        {
            "id": int(p["id"]),
            "nombre_completo": str(p.get("nombre_completo") or ""),
            "puesto": str(p.get("puesto") or ""),
        }
        for p in personal
        if p.get("activo", True) and p.get("usuario_id") is None
    ]

    return {
        "ok": True,
        "evaluadores": evaluadores,
        "colaboradores": personal,
        "usuarios_pesa": usuarios_pesa,
        "delegaciones": deleg_all,
        "delegaciones_por_evaluado": deleg_by_eval,
        "colaboradores_sin_usuario": colaboradores_sin_usuario,
    }


def _es_rol_admin_texto(rol_txt: Any) -> bool:
    r = str(rol_txt or "").strip().lower()
    return "admin" in r


@router.put("/delegaciones/{evaluador_usuario_id}", summary="Guardar lista de colaboradores delegados a un evaluador (Solo ADMIN)")
async def put_delegaciones_evaluador(
    evaluador_usuario_id: int,
    body: DelegacionesEvaluadorBody,
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    await asegurar_y_sembrar_kpi_matriz_async(db)
    uid = int(evaluador_usuario_id)
    usuarios_pesa = await _cargar_usuarios_pesa_async(db)
    if usuarios_pesa and not any(int(u["id"]) == uid for u in usuarios_pesa):
        raise HTTPException(status_code=404, detail="Cuenta de usuario evaluador no encontrada.")

    pers_link = await db.fetchrow("SELECT id FROM kpi_global_personal WHERE usuario_id = $1 LIMIT 1", uid)
    ev_pid = int(pers_link["id"]) if pers_link and pers_link.get("id") is not None else None
    actor_nom = str(current_user.get("nombre_completo") or current_user.get("username") or "Admin").strip()
    now_dt = ahora_mexico_naive()

    valid_emp_ids = {
        int(r["id"])
        for r in await db.fetch("SELECT id FROM kpi_global_personal WHERE COALESCE(activo, TRUE) = TRUE")
    }

    await db.execute("DELETE FROM kpi_global_delegaciones WHERE evaluador_usuario_id = $1", uid)
    seen_ev: set[int] = set()
    guardados = 0
    for it in (body.items or []):
        evid = int(it.evaluado_personal_id)
        if evid in seen_ev or evid not in valid_emp_ids:
            continue
        if not (it.puede_evaluar or it.puede_asignar_perfiles or it.puede_editar_metricas):
            continue
        seen_ev.add(evid)
        await db.execute(
            """
            INSERT INTO kpi_global_delegaciones (
                evaluador_usuario_id, evaluador_personal_id, evaluado_personal_id,
                puede_evaluar, puede_asignar_perfiles, puede_editar_metricas,
                asignado_por, created_at, updated_at
            )
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $8)
            ON CONFLICT (evaluador_usuario_id, evaluado_personal_id) DO UPDATE SET
                evaluador_personal_id = EXCLUDED.evaluador_personal_id,
                puede_evaluar = EXCLUDED.puede_evaluar,
                puede_asignar_perfiles = EXCLUDED.puede_asignar_perfiles,
                puede_editar_metricas = EXCLUDED.puede_editar_metricas,
                asignado_por = EXCLUDED.asignado_por,
                updated_at = EXCLUDED.updated_at
            """,
            uid,
            ev_pid,
            evid,
            bool(it.puede_evaluar),
            bool(it.puede_asignar_perfiles),
            bool(it.puede_editar_metricas),
            actor_nom,
            now_dt,
        )
        guardados += 1

    est = await _cargar_estructura_matriz_async(db, current_user)
    deleg_all, deleg_by_eval = await _cargar_delegaciones_map_async(db, usuarios_pesa=est["usuarios_pesa"], personal_list=est["personal"])
    return {
        "ok": True,
        "evaluador_usuario_id": uid,
        "guardados": guardados,
        "delegaciones": [d for d in deleg_all if d.get("evaluador_usuario_id") == uid],
        "delegaciones_por_evaluado": deleg_by_eval,
    }


@router.get("/personal/{personal_id}/puestos/{puesto_id}/metricas", summary="Listar métricas efectivas de un colaborador en un puesto")
async def get_metricas_colaborador_puesto(
    personal_id: int,
    puesto_id: int,
    db=Depends(get_db),
    scope: dict = _KPI_SCOPE,
):
    _assert_alcance_colaborador(scope, personal_id)
    return await _construir_metricas_puesto_colaborador_async(db, personal_id, puesto_id, scope=scope)


@router.post("/personal/{personal_id}/puestos/{puesto_id}/metricas", status_code=status.HTTP_201_CREATED, summary="Crear medidor/criterio individual o para todo el puesto")
async def post_metrica_colaborador_puesto(
    personal_id: int,
    puesto_id: int,
    body: MetricaGestionBody,
    db=Depends(get_db),
    scope: dict = _KPI_SCOPE,
):
    _assert_alcance_colaborador(scope, personal_id, "puede_editar_metricas")
    alc = scope.get("alcance") or {}
    alcance_str = str(body.alcance or "COLABORADOR").strip().upper()
    if alcance_str == "PUESTO" and not alc.get("es_admin"):
        raise HTTPException(status_code=403, detail="Solo el Administrador puede agregar medidores para todo el puesto.")

    nom = str(body.nombre or "").strip()
    if not nom:
        raise HTTPException(status_code=400, detail="El nombre del medidor/criterio es obligatorio.")

    rm = await db.fetchrow("SELECT id, puesto_id FROM kpi_matriz_ramas WHERE id = $1", int(body.rama_id))
    if not rm or int(rm["puesto_id"]) != int(puesto_id):
        raise HTTPException(status_code=400, detail="La rama seleccionada no pertenece a este puesto.")

    ex_col = await db.fetchrow("SELECT id FROM kpi_global_personal WHERE id = $1", int(personal_id))
    if not ex_col:
        raise HTTPException(status_code=404, detail="Colaborador no encontrado.")

    rub = _construir_rubrica_default(body.nivel_requerido, body.rubrica_json)
    cod = f"{_slug_codigo(nom, max_len=24)}_{uuid.uuid4().hex[:5].upper()}"
    target_pid = None if alcance_str == "PUESTO" else int(personal_id)
    tm_val = str(body.tipo_medicion or "COMPETENCIA_NR").strip().upper()
    if tm_val not in ("AUTO_ERP", "NUMERICO_META", "COMPETENCIA_NR"):
        tm_val = "COMPETENCIA_NR"
    clv_val = str(body.clave_telemetria or "").strip().upper()
    uni_val = str(body.unidad_medida or "").strip()
    dir_val = str(body.direccion_meta or "MAYOR_MEJOR").strip().upper()
    if dir_val not in ("MAYOR_MEJOR", "MENOR_MEJOR"):
        dir_val = "MAYOR_MEJOR"
    ord_val = int(body.orden) if body.orden is not None else (
        int(await db.fetchval("SELECT COALESCE(MAX(orden), 0) + 1 FROM kpi_matriz_criterios WHERE rama_id = $1", int(body.rama_id)) or 1)
    )
    row = await db.fetchrow(
        """
        INSERT INTO kpi_matriz_criterios (
            rama_id, codigo, nombre, nivel_requerido, peso_criterio,
            meta_referencia, tipo_medicion, clave_telemetria, unidad_medida,
            meta_numerica, direccion_meta, requiere_evidencia,
            rubrica_json, personal_id, orden, activo
        )
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, TRUE)
        RETURNING id
        """,
        int(body.rama_id),
        cod,
        nom,
        float(body.nivel_requerido or 4.0),
        max(0.0, float(body.peso_criterio or 0.0)),
        str(body.meta_referencia or "").strip(),
        tm_val,
        clv_val,
        uni_val,
        body.meta_numerica,
        dir_val,
        bool(body.requiere_evidencia if body.requiere_evidencia is not None else True),
        json.dumps(rub, ensure_ascii=False),
        target_pid,
        ord_val,
    )
    res = await _construir_metricas_puesto_colaborador_async(db, personal_id, puesto_id, scope=scope)
    res["created_id"] = int(row["id"])
    return res


@router.put("/personal/{personal_id}/puestos/{puesto_id}/metricas/{criterio_id}", summary="Editar métrica o aplicar override por colaborador")
async def put_metrica_colaborador_puesto(
    personal_id: int,
    puesto_id: int,
    criterio_id: int,
    body: MetricaUpdateBody,
    db=Depends(get_db),
    scope: dict = _KPI_SCOPE,
):
    _assert_alcance_colaborador(scope, personal_id, "puede_editar_metricas")
    alc = scope.get("alcance") or {}
    alcance_str = str(body.alcance or "COLABORADOR").strip().upper()
    if alcance_str == "PUESTO" and not alc.get("es_admin"):
        raise HTTPException(status_code=403, detail="Solo el Administrador puede editar métricas globales del puesto.")

    crit = await db.fetchrow(
        """
        SELECT c.id, c.rama_id, c.nombre, c.nivel_requerido, c.peso_criterio,
               COALESCE(c.meta_referencia, '') AS meta_referencia,
               COALESCE(c.tipo_medicion, 'COMPETENCIA_NR') AS tipo_medicion,
               COALESCE(c.clave_telemetria, '') AS clave_telemetria,
               COALESCE(c.unidad_medida, '') AS unidad_medida,
               c.meta_numerica,
               COALESCE(c.direccion_meta, 'MAYOR_MEJOR') AS direccion_meta,
               COALESCE(c.requiere_evidencia, TRUE) AS requiere_evidencia,
               c.rubrica_json, c.personal_id, c.activo, rm.puesto_id
        FROM kpi_matriz_criterios c
        JOIN kpi_matriz_ramas rm ON rm.id = c.rama_id
        WHERE c.id = $1
        """,
        int(criterio_id),
    )
    if not crit or int(crit["puesto_id"]) != int(puesto_id):
        raise HTTPException(status_code=404, detail="Métrica/criterio no encontrado en este puesto.")

    cd = dict(crit)
    c_pid = cd.get("personal_id")
    eid = int(personal_id)
    if c_pid is not None and int(c_pid) != eid:
        raise HTTPException(status_code=403, detail="Este medidor privado pertenece a otro colaborador.")

    if alcance_str == "PUESTO" or (c_pid is not None and int(c_pid) == eid):
        nom_new = str(body.nombre if body.nombre is not None else cd["nombre"]).strip()
        if not nom_new:
            raise HTTPException(status_code=400, detail="El nombre del criterio no puede quedar vacío.")
        nr_new = float(body.nivel_requerido if body.nivel_requerido is not None else cd["nivel_requerido"])
        peso_new = float(body.peso_criterio if body.peso_criterio is not None else cd["peso_criterio"])
        meta_new = str(body.meta_referencia if body.meta_referencia is not None else cd["meta_referencia"]).strip()
        tm_new = str(body.tipo_medicion if body.tipo_medicion is not None else cd["tipo_medicion"]).strip().upper()
        if tm_new not in ("AUTO_ERP", "NUMERICO_META", "COMPETENCIA_NR"):
            tm_new = "COMPETENCIA_NR"
        clv_new = str(body.clave_telemetria if body.clave_telemetria is not None else cd["clave_telemetria"]).strip().upper()
        uni_new = str(body.unidad_medida if body.unidad_medida is not None else cd["unidad_medida"]).strip()
        mnum_new = body.meta_numerica if body.meta_numerica is not None else cd.get("meta_numerica")
        dir_new = str(body.direccion_meta if body.direccion_meta is not None else cd["direccion_meta"]).strip().upper()
        if dir_new not in ("MAYOR_MEJOR", "MENOR_MEJOR"):
            dir_new = "MAYOR_MEJOR"
        req_ev_new = bool(body.requiere_evidencia if body.requiere_evidencia is not None else cd["requiere_evidencia"])
        act_new = bool(body.activo if body.activo is not None else cd["activo"])
        rub_str = (
            cd["rubrica_json"]
            if body.rubrica_json is None
            else (body.rubrica_json if isinstance(body.rubrica_json, str) else json.dumps(body.rubrica_json or {}, ensure_ascii=False))
        )
        rama_new = int(cd["rama_id"])
        if body.rama_id is not None:
            rm_chk = await db.fetchrow("SELECT id, puesto_id FROM kpi_matriz_ramas WHERE id = $1", int(body.rama_id))
            if not rm_chk or int(rm_chk["puesto_id"]) != int(puesto_id):
                raise HTTPException(status_code=400, detail="Rama destino inválida para este puesto.")
            rama_new = int(body.rama_id)
        await db.execute(
            """
            UPDATE kpi_matriz_criterios
            SET rama_id = $1, nombre = $2, nivel_requerido = $3, peso_criterio = $4,
                meta_referencia = $5, tipo_medicion = $6, clave_telemetria = $7,
                unidad_medida = $8, meta_numerica = $9, direccion_meta = $10,
                requiere_evidencia = $11, rubrica_json = $12, activo = $13
            WHERE id = $14
            """,
            rama_new, nom_new, nr_new, peso_new, meta_new,
            tm_new, clv_new, uni_new, mnum_new, dir_new, req_ev_new,
            rub_str, act_new, int(criterio_id),
        )
    else:
        ex_ov = await db.fetchrow(
            """
            SELECT activo, rama_id_override, nombre_override, nivel_requerido_override,
                   peso_criterio_override, meta_referencia_override,
                   tipo_medicion_override, clave_telemetria_override,
                   unidad_medida_override, meta_numerica_override,
                   direccion_meta_override, requiere_evidencia_override,
                   rubrica_json_override
            FROM kpi_global_personal_criterio_overrides
            WHERE personal_id = $1 AND puesto_id = $2 AND criterio_id = $3
            """,
            eid, int(puesto_id), int(criterio_id),
        )
        prev = dict(ex_ov) if ex_ov else {}
        act_p = bool(body.activo) if body.activo is not None else bool(prev.get("activo", True))
        rama_ov = prev.get("rama_id_override")
        if body.rama_id is not None:
            rm_chk = await db.fetchrow("SELECT id, puesto_id FROM kpi_matriz_ramas WHERE id = $1", int(body.rama_id))
            if not rm_chk or int(rm_chk["puesto_id"]) != int(puesto_id):
                raise HTTPException(status_code=400, detail="Rama destino inválida para este puesto.")
            rama_ov = int(body.rama_id) if int(body.rama_id) != int(cd["rama_id"]) else None
        nom_ov = str(body.nombre).strip() if body.nombre is not None and str(body.nombre).strip() else prev.get("nombre_override")
        nr_ov = float(body.nivel_requerido) if body.nivel_requerido is not None else prev.get("nivel_requerido_override")
        peso_ov = float(body.peso_criterio) if body.peso_criterio is not None else prev.get("peso_criterio_override")
        meta_ov = str(body.meta_referencia).strip() if body.meta_referencia is not None else prev.get("meta_referencia_override")
        tm_ov = str(body.tipo_medicion).strip().upper() if body.tipo_medicion is not None else prev.get("tipo_medicion_override")
        clv_ov = str(body.clave_telemetria).strip().upper() if body.clave_telemetria is not None else prev.get("clave_telemetria_override")
        uni_ov = str(body.unidad_medida).strip() if body.unidad_medida is not None else prev.get("unidad_medida_override")
        mnum_ov = float(body.meta_numerica) if body.meta_numerica is not None else prev.get("meta_numerica_override")
        dir_ov = str(body.direccion_meta).strip().upper() if body.direccion_meta is not None else prev.get("direccion_meta_override")
        req_ev_ov = bool(body.requiere_evidencia) if body.requiere_evidencia is not None else prev.get("requiere_evidencia_override")
        if body.rubrica_json is not None:
            rub_ov = body.rubrica_json if isinstance(body.rubrica_json, str) else json.dumps(body.rubrica_json or {}, ensure_ascii=False)
        else:
            rub_ov = prev.get("rubrica_json_override")
        actor_nom = str((scope.get("user") or {}).get("nombre_completo") or (scope.get("user") or {}).get("username") or "").strip()
        await db.execute(
            """
            INSERT INTO kpi_global_personal_criterio_overrides (
                personal_id, puesto_id, criterio_id, rama_id_override, activo,
                nombre_override, nivel_requerido_override, peso_criterio_override,
                meta_referencia_override, tipo_medicion_override, clave_telemetria_override,
                unidad_medida_override, meta_numerica_override, direccion_meta_override,
                requiere_evidencia_override, rubrica_json_override, updated_by, updated_at
            )
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18)
            ON CONFLICT (personal_id, puesto_id, criterio_id) DO UPDATE SET
                rama_id_override = EXCLUDED.rama_id_override,
                activo = EXCLUDED.activo,
                nombre_override = EXCLUDED.nombre_override,
                nivel_requerido_override = EXCLUDED.nivel_requerido_override,
                peso_criterio_override = EXCLUDED.peso_criterio_override,
                meta_referencia_override = EXCLUDED.meta_referencia_override,
                tipo_medicion_override = EXCLUDED.tipo_medicion_override,
                clave_telemetria_override = EXCLUDED.clave_telemetria_override,
                unidad_medida_override = EXCLUDED.unidad_medida_override,
                meta_numerica_override = EXCLUDED.meta_numerica_override,
                direccion_meta_override = EXCLUDED.direccion_meta_override,
                requiere_evidencia_override = EXCLUDED.requiere_evidencia_override,
                rubrica_json_override = EXCLUDED.rubrica_json_override,
                updated_by = EXCLUDED.updated_by,
                updated_at = EXCLUDED.updated_at
            """,
            eid, int(puesto_id), int(criterio_id), rama_ov, act_p,
            nom_ov, nr_ov, peso_ov, meta_ov, tm_ov, clv_ov, uni_ov, mnum_ov, dir_ov, req_ev_ov,
            rub_ov, actor_nom, ahora_mexico_naive(),
        )
    return await _construir_metricas_puesto_colaborador_async(db, eid, int(puesto_id), scope=scope)


@router.delete("/personal/{personal_id}/puestos/{puesto_id}/metricas/{criterio_id}", summary="Ocultar/quitar métrica individual o eliminar del puesto")
async def delete_metrica_colaborador_puesto(
    personal_id: int,
    puesto_id: int,
    criterio_id: int,
    alcance: str = Query("COLABORADOR"),
    db=Depends(get_db),
    scope: dict = _KPI_SCOPE,
):
    _assert_alcance_colaborador(scope, personal_id, "puede_editar_metricas")
    alc = scope.get("alcance") or {}
    alcance_str = str(alcance or "COLABORADOR").strip().upper()
    if alcance_str == "PUESTO" and not alc.get("es_admin"):
        raise HTTPException(status_code=403, detail="Solo el Administrador puede eliminar métricas globales del puesto.")

    crit = await db.fetchrow(
        """
        SELECT c.id, c.personal_id, rm.puesto_id
        FROM kpi_matriz_criterios c
        JOIN kpi_matriz_ramas rm ON rm.id = c.rama_id
        WHERE c.id = $1
        """,
        int(criterio_id),
    )
    if not crit or int(crit["puesto_id"]) != int(puesto_id):
        raise HTTPException(status_code=404, detail="Métrica/criterio no encontrado en este puesto.")
    cd = dict(crit)
    c_pid = cd.get("personal_id")
    eid = int(personal_id)
    if c_pid is not None and int(c_pid) != eid:
        raise HTTPException(status_code=403, detail="Este medidor privado pertenece a otro colaborador.")

    if alcance_str == "PUESTO" or (c_pid is not None and int(c_pid) == eid):
        n_det = int(await db.fetchval("SELECT COUNT(*) FROM kpi_matriz_evaluacion_detalles WHERE criterio_id = $1", int(criterio_id)) or 0)
        if n_det > 0:
            await db.execute("UPDATE kpi_matriz_criterios SET activo = FALSE WHERE id = $1", int(criterio_id))
        else:
            await db.execute("DELETE FROM kpi_global_personal_criterio_overrides WHERE criterio_id = $1", int(criterio_id))
            await db.execute("DELETE FROM kpi_matriz_criterios WHERE id = $1", int(criterio_id))
    else:
        actor_nom = str((scope.get("user") or {}).get("nombre_completo") or (scope.get("user") or {}).get("username") or "").strip()
        await db.execute(
            """
            INSERT INTO kpi_global_personal_criterio_overrides (
                personal_id, puesto_id, criterio_id, activo, updated_by, updated_at
            )
            VALUES ($1, $2, $3, FALSE, $4, $5)
            ON CONFLICT (personal_id, puesto_id, criterio_id) DO UPDATE SET
                activo = FALSE,
                updated_by = EXCLUDED.updated_by,
                updated_at = EXCLUDED.updated_at
            """,
            eid, int(puesto_id), int(criterio_id), actor_nom, ahora_mexico_naive(),
        )
    return await _construir_metricas_puesto_colaborador_async(db, eid, int(puesto_id), scope=scope)


@router.get("/organigrama", summary="Árbol jerárquico del Organigrama y delegaciones cruzadas")
async def get_organigrama_kpi_matriz(
    periodo: str = Query(""),
    db=Depends(get_db),
    scope: dict = _KPI_SCOPE,
):
    return await _construir_organigrama_payload_async(db, scope, periodo=periodo)


@router.put("/organigrama/nodo/{personal_id}", summary="Ubicar o editar nodo jerárquico de colaborador (Solo ADMIN)")
async def put_organigrama_nodo(
    personal_id: int,
    body: OrganigramaNodoBody,
    periodo: str = Query(""),
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    await asegurar_y_sembrar_kpi_matriz_async(db)
    eid = int(personal_id)
    ex = await db.fetchrow("SELECT id FROM kpi_global_personal WHERE id = $1", eid)
    if not ex:
        raise HTTPException(status_code=404, detail="Colaborador no encontrado.")

    rows = await db.fetch("SELECT id, reporta_a_personal_id, COALESCE(es_raiz_organigrama, FALSE) AS es_raiz FROM kpi_global_personal")
    padres_map = {int(r["id"]): (None if r.get("es_raiz") else r.get("reporta_a_personal_id")) for r in rows}
    es_raiz_by_id = {int(r["id"]): bool(r.get("es_raiz")) for r in rows}
    parent_id = None if body.es_raiz_organigrama else body.reporta_a_personal_id
    if parent_id is not None:
        parent_id = int(parent_id)
        if parent_id not in padres_map:
            raise HTTPException(status_code=400, detail="El superior seleccionado no existe.")

    try:
        validar_sin_ciclo_organigrama(eid, parent_id, padres_map)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    nivel = 0 if body.es_raiz_organigrama else max(0, int(body.nivel_organigrama or 0))
    await db.execute(
        """
        UPDATE kpi_global_personal
        SET reporta_a_personal_id = $1,
            es_raiz_organigrama = $2,
            nivel_organigrama = $3,
            orden_organigrama = $4,
            etiqueta_organigrama = $5
        WHERE id = $6
        """,
        parent_id,
        bool(body.es_raiz_organigrama),
        nivel,
        int(body.orden_organigrama or 0),
        str(body.etiqueta_organigrama or "").strip(),
        eid,
    )
    # Regla anti-huérfanos: si el superior aún estaba 'Sin ubicar', hacerlo visible como raíz del árbol
    if parent_id is not None and padres_map.get(parent_id) is None and not es_raiz_by_id.get(parent_id, False):
        await db.execute(
            "UPDATE kpi_global_personal SET es_raiz_organigrama = TRUE, nivel_organigrama = 0 WHERE id = $1",
            parent_id,
        )
    scope = {"user": current_user, "alcance": await obtener_alcance_kpi_global(current_user, db)}
    return await _construir_organigrama_payload_async(db, scope, periodo=periodo)


@router.put("/organigrama/estructura", summary="Guardar orden y estructura completa del Organigrama (Solo ADMIN)")
async def put_organigrama_estructura(
    body: OrganigramaEstructuraBody,
    periodo: str = Query(""),
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    await asegurar_y_sembrar_kpi_matriz_async(db)
    rows = await db.fetch("SELECT id, reporta_a_personal_id, COALESCE(es_raiz_organigrama, FALSE) AS es_raiz FROM kpi_global_personal")
    padres_map = {int(r["id"]): (None if r.get("es_raiz") else r.get("reporta_a_personal_id")) for r in rows}
    es_raiz_by_id = {int(r["id"]): bool(r.get("es_raiz")) for r in rows}

    updates: List[Dict[str, Any]] = []
    updates_by_id: Dict[int, Dict[str, Any]] = {}
    for item in (body.nodos or []):
        eid = int(item.personal_id)
        if eid not in padres_map:
            raise HTTPException(status_code=404, detail=f"Colaborador #{eid} no encontrado.")
        pid = None if item.es_raiz_organigrama else (int(item.reporta_a_personal_id) if item.reporta_a_personal_id is not None else None)
        if pid is not None and pid not in padres_map:
            raise HTTPException(status_code=400, detail=f"Superior #{pid} no existe.")
        padres_map[eid] = pid
        es_raiz_by_id[eid] = bool(item.es_raiz_organigrama)
        u_obj = {
            "personal_id": eid,
            "reporta_a_personal_id": pid,
            "es_raiz_organigrama": bool(item.es_raiz_organigrama),
            "nivel_organigrama": 0 if item.es_raiz_organigrama else max(0, int(item.nivel_organigrama or 0)),
            "orden_organigrama": int(item.orden_organigrama or 0),
            "etiqueta_organigrama": item.etiqueta_organigrama,
        }
        updates.append(u_obj)
        updates_by_id[eid] = u_obj

    for eid, pid in padres_map.items():
        try:
            validar_sin_ciclo_organigrama(eid, pid, padres_map)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    referenced_parents = {int(pid) for pid in padres_map.values() if pid is not None}
    extra_roots: List[int] = []
    for pid in referenced_parents:
        if padres_map.get(pid) is None and not es_raiz_by_id.get(pid, False):
            if pid in updates_by_id:
                updates_by_id[pid]["es_raiz_organigrama"] = True
                updates_by_id[pid]["nivel_organigrama"] = 0
            else:
                extra_roots.append(pid)

    for u in updates:
        if u["etiqueta_organigrama"] is not None:
            await db.execute(
                """
                UPDATE kpi_global_personal
                SET reporta_a_personal_id = $1, es_raiz_organigrama = $2,
                    nivel_organigrama = $3, orden_organigrama = $4, etiqueta_organigrama = $5
                WHERE id = $6
                """,
                u["reporta_a_personal_id"], u["es_raiz_organigrama"],
                u["nivel_organigrama"], u["orden_organigrama"],
                str(u["etiqueta_organigrama"] or "").strip(), u["personal_id"],
            )
        else:
            await db.execute(
                """
                UPDATE kpi_global_personal
                SET reporta_a_personal_id = $1, es_raiz_organigrama = $2,
                    nivel_organigrama = $3, orden_organigrama = $4
                WHERE id = $5
                """,
                u["reporta_a_personal_id"], u["es_raiz_organigrama"],
                u["nivel_organigrama"], u["orden_organigrama"], u["personal_id"],
            )

    for root_pid in extra_roots:
        await db.execute(
            "UPDATE kpi_global_personal SET es_raiz_organigrama = TRUE, nivel_organigrama = 0 WHERE id = $1",
            root_pid,
        )

    scope = {"user": current_user, "alcance": await obtener_alcance_kpi_global(current_user, db)}
    return await _construir_organigrama_payload_async(db, scope, periodo=periodo)


@router.post("/organigrama/sincronizar-delegaciones", summary="Generar permisos de evaluación desde la jerarquía del Organigrama (Solo ADMIN)")
async def post_sincronizar_delegaciones_organigrama(
    body: OrganigramaSyncDelegBody,
    periodo: str = Query(""),
    db=Depends(get_db),
    current_user: dict = _ADMIN_ONLY,
):
    await asegurar_y_sembrar_kpi_matriz_async(db)
    modo = str(body.modo or "agregar").strip().lower()
    if modo not in ("agregar", "reemplazar"):
        raise HTTPException(status_code=400, detail="Modo inválido (usa 'agregar' o 'reemplazar').")

    rows = await db.fetch(
        """
        SELECT id, nombre_completo, usuario_id, reporta_a_personal_id,
               COALESCE(es_raiz_organigrama, FALSE) AS es_raiz_organigrama,
               COALESCE(activo, TRUE) AS activo
        FROM kpi_global_personal
        WHERE COALESCE(activo, TRUE) = TRUE
        """
    )
    pers = [dict(r) for r in rows]
    by_id = {int(p["id"]): p for p in pers}
    children_map: Dict[int, List[int]] = {}
    for p in pers:
        eid = int(p["id"])
        pid = p.get("reporta_a_personal_id")
        if not p.get("es_raiz_organigrama") and pid is not None and int(pid) in by_id and int(pid) != eid:
            children_map.setdefault(int(pid), []).append(eid)

    if modo == "reemplazar":
        await db.execute("DELETE FROM kpi_global_delegaciones")

    actor_nom = str(current_user.get("nombre_completo") or current_user.get("username") or "Admin").strip()
    now_dt = ahora_mexico_naive()
    creadas_o_actualizadas = 0
    omitidos_sin_usuario: List[str] = []

    for boss_id, direct_kids in children_map.items():
        if not direct_kids:
            continue
        boss = by_id[boss_id]
        boss_uid = boss.get("usuario_id")
        if boss_uid is None:
            omitidos_sin_usuario.append(str(boss.get("nombre_completo") or f"#{boss_id}"))
            continue
        targets: List[int] = []
        if body.incluir_subordinados_indirectos:
            vis: set[int] = {boss_id}
            queue = list(direct_kids)
            while queue:
                cur = queue.pop(0)
                if cur in vis:
                    continue
                vis.add(cur)
                targets.append(cur)
                queue.extend(children_map.get(cur, []))
        else:
            targets = list(direct_kids)

        for sub_id in targets:
            if modo == "agregar":
                await db.execute(
                    """
                    INSERT INTO kpi_global_delegaciones (
                        evaluador_usuario_id, evaluador_personal_id, evaluado_personal_id,
                        puede_evaluar, puede_asignar_perfiles, puede_editar_metricas,
                        asignado_por, created_at, updated_at
                    )
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $8)
                    ON CONFLICT (evaluador_usuario_id, evaluado_personal_id) DO NOTHING
                    """,
                    int(boss_uid), int(boss_id), int(sub_id),
                    bool(body.puede_evaluar), bool(body.puede_asignar_perfiles), bool(body.puede_editar_metricas),
                    actor_nom, now_dt,
                )
            else:
                await db.execute(
                    """
                    INSERT INTO kpi_global_delegaciones (
                        evaluador_usuario_id, evaluador_personal_id, evaluado_personal_id,
                        puede_evaluar, puede_asignar_perfiles, puede_editar_metricas,
                        asignado_por, created_at, updated_at
                    )
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $8)
                    ON CONFLICT (evaluador_usuario_id, evaluado_personal_id) DO UPDATE SET
                        evaluador_personal_id = EXCLUDED.evaluador_personal_id,
                        puede_evaluar = EXCLUDED.puede_evaluar,
                        puede_asignar_perfiles = EXCLUDED.puede_asignar_perfiles,
                        puede_editar_metricas = EXCLUDED.puede_editar_metricas,
                        asignado_por = EXCLUDED.asignado_por,
                        updated_at = EXCLUDED.updated_at
                    """,
                    int(boss_uid), int(boss_id), int(sub_id),
                    bool(body.puede_evaluar), bool(body.puede_asignar_perfiles), bool(body.puede_editar_metricas),
                    actor_nom, now_dt,
                )
            creadas_o_actualizadas += 1

    scope = {"user": current_user, "alcance": await obtener_alcance_kpi_global(current_user, db)}
    org_payload = await _construir_organigrama_payload_async(db, scope, periodo=periodo)
    return {
        "ok": True,
        "modo": modo,
        "procesadas": creadas_o_actualizadas,
        "omitidos_sin_usuario": omitidos_sin_usuario,
        "organigrama": org_payload,
    }


@router.get("/matriz", summary="Matriz completa de puestos, ramas, criterios, rúbricas y personal multi-puesto")
@router.get("/matriz/estructura", include_in_schema=False)
async def get_kpi_matriz(
    db=Depends(get_db),
    scope: dict = _KPI_SCOPE,
):
    return await _cargar_estructura_matriz_async(db, scope["user"], scope=scope)


@router.get("/personal", summary="Listado de personal con múltiples puestos asignados")
async def get_kpi_matriz_personal(
    db=Depends(get_db),
    scope: dict = _KPI_SCOPE,
):
    data = await _cargar_estructura_matriz_async(db, scope["user"], scope=scope)
    return {
        "ok": True,
        "personal": data["personal"],
        "puestos": data["puestos"],
        "usuarios_pesa": data["usuarios_pesa"],
    }


@router.put("/personal/{personal_id}/puestos", summary="Confirmar y guardar puestos multi-rama de un colaborador (ADMIN o Evaluador con permiso)")
async def router_actualizar_puestos_personal(
    personal_id: int,
    body: PersonalPuestosBody,
    periodo: str = Query(""),
    db=Depends(get_db),
    scope: dict = _KPI_SCOPE,
):
    _assert_alcance_colaborador(scope, personal_id, "puede_asignar_perfiles")
    return await _actualizar_puestos_personal_impl(personal_id, body, periodo, db, scope["user"], scope=scope)


@router.get("/telemetria/{personal_id}", summary="Telemetría ERP automática + folios auditables + tendencia 6m")
async def get_kpi_telemetria_colaborador(
    personal_id: int,
    periodo: str = Query(""),
    puesto_id: Optional[int] = Query(None),
    db=Depends(get_db),
    scope: dict = _KPI_SCOPE,
):
    _assert_alcance_colaborador(scope, personal_id)
    try:
        return await calcular_telemetria_colaborador_async(
            db,
            int(personal_id),
            periodo or None,
            puesto_id=puesto_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/excepciones-erp", status_code=status.HTTP_201_CREATED, summary="Registrar justificación de excepción ERP sobre folio")
async def post_excepcion_erp(
    body: ExcepcionErpBody,
    db=Depends(get_db),
    scope: dict = _KPI_SCOPE,
):
    _assert_alcance_colaborador(scope, body.personal_id, "puede_evaluar")
    motivo = str(body.motivo or "").strip()
    if len(motivo) < 10:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="El motivo de justificación de excepción ERP debe tener al menos 10 caracteres.",
        )
    clave = str(body.clave_telemetria or "").strip().upper()
    if clave not in CATALOGO_TELEMETRIA_ERP:
        raise HTTPException(status_code=400, detail=f"Clave de telemetría desconocida: {clave}")
    folio = str(body.folio or "").strip().upper()
    if not folio:
        raise HTTPException(status_code=400, detail="El folio de excepción es obligatorio.")
    per = _normalizar_periodo(body.periodo)

    ex_col = await db.fetchrow("SELECT id FROM kpi_global_personal WHERE id = $1", int(body.personal_id))
    if not ex_col:
        raise HTTPException(status_code=404, detail="Colaborador no encontrado.")

    actor_nom = str((scope.get("user") or {}).get("nombre_completo") or (scope.get("user") or {}).get("username") or "Admin").strip()
    now_dt = ahora_mexico_naive()

    row = await db.fetchrow(
        """
        INSERT INTO kpi_global_excepciones_erp (
            personal_id, periodo, clave_telemetria, folio, motivo, aprobado_por, created_at
        )
        VALUES ($1, $2, $3, $4, $5, $6, $7)
        ON CONFLICT (personal_id, periodo, clave_telemetria, folio) DO UPDATE SET
            motivo = EXCLUDED.motivo,
            aprobado_por = EXCLUDED.aprobado_por,
            created_at = EXCLUDED.created_at
        RETURNING id
        """,
        int(body.personal_id), per, clave, folio, motivo, actor_nom, now_dt,
    )
    telemetria = await calcular_telemetria_colaborador_async(db, int(body.personal_id), per)
    return {
        "ok": True,
        "id": int(row["id"]) if row and row.get("id") is not None else None,
        "excepcion": {
            "id": int(row["id"]) if row and row.get("id") is not None else None,
            "personal_id": int(body.personal_id),
            "periodo": per,
            "clave_telemetria": clave,
            "folio": folio,
            "motivo": motivo,
            "aprobado_por": actor_nom,
        },
        "telemetria": telemetria,
    }


@router.delete("/excepciones-erp/{excepcion_id}", summary="Revocar excepción ERP justificada")
async def delete_excepcion_erp(
    excepcion_id: int,
    db=Depends(get_db),
    scope: dict = _KPI_SCOPE,
):
    await asegurar_y_sembrar_kpi_matriz_async(db)
    ex = await db.fetchrow(
        "SELECT id, personal_id, periodo FROM kpi_global_excepciones_erp WHERE id = $1",
        int(excepcion_id),
    )
    if not ex:
        raise HTTPException(status_code=404, detail="Excepción ERP no encontrada.")
    eid = int(ex["personal_id"])
    per = str(ex["periodo"] or "")
    _assert_alcance_colaborador(scope, eid, "puede_evaluar")
    await db.execute("DELETE FROM kpi_global_excepciones_erp WHERE id = $1", int(excepcion_id))
    telemetria = await calcular_telemetria_colaborador_async(db, eid, per)
    return {"ok": True, "deleted_id": int(excepcion_id), "telemetria": telemetria}


@router.get("/tablero", summary="Tablero y ranking consolidado multi-puesto")
async def get_kpi_matriz_tablero(
    periodo: str = Query(""),
    puesto_id: Optional[int] = Query(None),
    area: str = Query(""),
    q: str = Query(""),
    db=Depends(get_db),
    scope: dict = _KPI_SCOPE,
):
    est = await _cargar_estructura_matriz_async(db, scope["user"], scope=scope)
    overrides_by_pp = await _cargar_overrides_map_async(db)
    all_evals, det_by_eval = await _cargar_evaluaciones_matriz_async(db, periodo="")
    per_clean = str(periodo or "").strip()
    if per_clean and per_clean.lower() not in ("todos", "all"):
        evals = [e for e in all_evals if str(e.get("periodo") or "").strip() == per_clean]
    else:
        evals = list(all_evals)
    alc = scope.get("alcance") or {}
    if not alc.get("es_admin"):
        allowed_ids = set(alc.get("evaluados_ids") or ())
        evals = [e for e in evals if int(e["personal_id"]) in allowed_ids]
        all_evals = [e for e in all_evals if int(e["personal_id"]) in allowed_ids]
    calidad_pdf = await _cargar_calidad_pdf_ref_async(db)
    per_tel = per_clean if (per_clean and per_clean.lower() not in ("todos", "all")) else (
        est["periodos_disponibles"][0] if est["periodos_disponibles"] else ahora_mexico_naive().strftime("%Y-%m")
    )
    puestos_by_id = {int(p["id"]): p for p in est["puestos"]}
    tel_map = await calcular_telemetria_lote_async(db, est["personal"], per_tel, puestos_by_id=puestos_by_id)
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
        overrides_by_pp=overrides_by_pp,
        delegaciones_by_eval=est.get("delegaciones_por_evaluado"),
        all_evaluaciones_historicas=all_evals,
        telemetria_by_personal=tel_map,
    )
    res["periodos_disponibles"] = est["periodos_disponibles"]
    res["areas"] = est["areas"]
    return res


@router.get("/evaluaciones/estado-colaborador/{personal_id}", summary="Estado multi-puesto de un colaborador en el periodo")
async def get_estado_colaborador_matriz(
    personal_id: int,
    periodo: str = Query(""),
    db=Depends(get_db),
    scope: dict = _KPI_SCOPE,
):
    _assert_alcance_colaborador(scope, personal_id)
    est = await _cargar_estructura_matriz_async(db, scope["user"], scope=scope)
    overrides_by_pp = await _cargar_overrides_map_async(db)
    colab = next((p for p in est["personal"] if int(p["id"]) == int(personal_id)), None)
    if not colab:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Colaborador no encontrado.")
    per_eff = str(periodo or "").strip() or (est["periodos_disponibles"][0] if est["periodos_disponibles"] else ahora_mexico_naive().strftime("%Y-%m"))
    evals, det_by_eval = await _cargar_evaluaciones_matriz_async(
        db,
        periodo=per_eff,
        personal_id=int(personal_id),
    )
    estado = construir_estado_colaborador(
        colaborador=colab,
        asignaciones=est["asignaciones"],
        puestos_completos=est["puestos"],
        evaluaciones_periodo=evals,
        detalles_by_eval=det_by_eval,
        periodo=per_eff,
        overrides_by_pp=overrides_by_pp,
    )
    try:
        estado["telemetria"] = await calcular_telemetria_colaborador_async(db, int(personal_id), per_eff)
    except Exception:
        estado["telemetria"] = {"ok": False, "indicadores": [], "score_erp": None, "sin_muestra": True, "tendencia_6m": []}
    return estado


@router.get("/evaluaciones-matriz", summary="Historial paginado de evaluaciones multi-puesto")
async def get_evaluaciones_matriz(
    periodo: str = Query(""),
    personal_id: Optional[int] = Query(None),
    puesto_id: Optional[int] = Query(None),
    q: str = Query(""),
    page: int = Query(1, ge=1),
    limit: int = Query(35, ge=1, le=35),
    db=Depends(get_db),
    scope: dict = _KPI_SCOPE,
):
    await asegurar_y_sembrar_kpi_matriz_async(db)
    alc = scope.get("alcance") or {}
    if personal_id is not None and not alc.get("es_admin"):
        _assert_alcance_colaborador(scope, personal_id)
    evals, _ = await _cargar_evaluaciones_matriz_async(
        db,
        periodo=periodo,
        personal_id=personal_id,
        puesto_id=puesto_id,
    )
    if not alc.get("es_admin"):
        allowed_ids = set(alc.get("evaluados_ids") or ())
        evals = [e for e in evals if int(e["personal_id"]) in allowed_ids]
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
    overrides_by_pp = await _cargar_overrides_map_async(db)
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

    ramas_eff = resolver_ramas_efectivas_colaborador(
        puesto.get("ramas") or [],
        personal_id=int(colab["id"]),
        overrides_por_criterio=overrides_by_pp.get((int(colab["id"]), int(puesto["id"]))),
    )

    # Candado anti-subjetividad en COMPETENCIA_NR: si valor < NR o >= 5.0 exige evidencia_texto >= 8 chars
    det_by_cid = {int(d.criterio_id): d for d in (body.detalles or []) if d.criterio_id is not None}
    for rm in ramas_eff:
        for cr in rm.get("criterios") or []:
            cid = int(cr["id"])
            tm = str(cr.get("tipo_medicion") or "COMPETENCIA_NR").strip().upper()
            if tm != "COMPETENCIA_NR" or not bool(cr.get("requiere_evidencia", True)):
                continue
            d_in = det_by_cid.get(cid)
            if not d_in or d_in.valor_numerico is None:
                continue
            v_f = float(d_in.valor_numerico)
            nr_v = float(cr.get("nivel_requerido") if cr.get("nivel_requerido") is not None else 4.0)
            evid = str(d_in.evidencia_texto or d_in.comentario or "").strip()
            if (v_f < nr_v or v_f >= 5.0) and len(evid) < 8:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail=(
                        f"Evidencia obligatoria faltante en '{cr.get('nombre')}' "
                        f"(calificación {v_f:g} vs NR {nr_v:g}): describe un hecho concreto del periodo (mín. 8 caracteres)."
                    ),
                )

    tel_data: Optional[Dict[str, Any]] = None
    peso_erp = float(puesto["peso_pilar_erp"]) if puesto.get("peso_pilar_erp") is not None else pesos_pilares_default_puesto(puesto.get("nombre", ""), puesto.get("area", ""))[0]
    if bool(body.incluir_telemetria_erp) and peso_erp > 0.0:
        try:
            tel_data = await calcular_telemetria_colaborador_async(
                db,
                int(colab["id"]),
                periodo_eff,
                puesto_id=int(puesto["id"]),
            )
        except Exception:
            tel_data = None

    calc = calcular_evaluacion_puesto(
        puesto,
        ramas_eff,
        [d.model_dump() for d in (body.detalles or [])],
        telemetria_data=tel_data,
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
        "plan_accion": str(body.plan_accion or "").strip(),
        "calc": calc,
    }


@router.post("/evaluaciones-matriz", status_code=status.HTTP_201_CREATED, summary="Registrar evaluación multi-puesto por ramas")
async def post_evaluacion_matriz(
    body: EvaluacionMatrizBody,
    db=Depends(get_db),
    scope: dict = _KPI_SCOPE,
):
    _assert_alcance_colaborador(scope, body.personal_id, "puede_evaluar")
    current_user = scope["user"]
    datos = await _resolver_y_calcular_eval_matriz(db, body)
    calc = datos["calc"]
    actor_id = current_user.get("id")
    actor_nom = str(current_user.get("nombre_completo") or current_user.get("username") or "Usuario").strip()
    now_dt = ahora_mexico_naive()

    row = await db.fetchrow(
        """
        INSERT INTO kpi_matriz_evaluaciones (
            personal_id, puesto_id, periodo, fecha, evaluador_id, evaluador_nombre,
            folio_referencia, observaciones, plan_accion, promedios_ramas_json,
            promedio_nr_global, promedio_global, porcentaje_cumplimiento, semaforo,
            score_erp, score_numerico, score_comp, porcentaje_datos_duros, pilares_json,
            created_at, updated_at
        )
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18, $19, $20, $20)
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
        datos["plan_accion"],
        json.dumps(calc["promedios_ramas"], ensure_ascii=False),
        float(calc["promedio_nr_global"]),
        float(calc["promedio_global"]),
        float(calc["porcentaje_cumplimiento"]),
        str(calc["semaforo"]),
        calc.get("score_erp"),
        calc.get("score_numerico"),
        calc.get("score_comp"),
        float(calc.get("porcentaje_datos_duros") or 0.0),
        json.dumps(calc.get("pilares") or {}, ensure_ascii=False),
        now_dt,
    )
    eval_id = int(row["id"])
    for det in calc["detalles"]:
        await db.execute(
            """
            INSERT INTO kpi_matriz_evaluacion_detalles (
                evaluacion_id, rama_id, criterio_id, valor_numerico,
                nivel_requerido_snap, porcentaje_equivalente, comentario,
                valor_real, valor_meta, evidencia_texto, fuente_datos, detalle_folios_json
            )
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)
            """,
            eval_id,
            int(det["rama_id"]),
            int(det["criterio_id"]),
            det["valor_numerico"],
            float(det["nivel_requerido_snap"]),
            det["porcentaje_equivalente"],
            str(det.get("comentario") or ""),
            det.get("valor_real"),
            det.get("valor_meta"),
            str(det.get("evidencia_texto") or ""),
            str(det.get("fuente_datos") or "EVALUACION_NR"),
            det.get("detalle_folios_json"),
        )
    return {
        "ok": True,
        "id": eval_id,
        "evaluacion": {
            **calc,
            "id": eval_id,
            "periodo": datos["periodo"],
            "fecha": datos["fecha"].isoformat(),
            "plan_accion": datos["plan_accion"],
        },
    }


@router.put("/evaluaciones-matriz/{eval_id}", summary="Actualizar evaluación multi-puesto existente")
async def put_evaluacion_matriz(
    eval_id: int,
    body: EvaluacionMatrizBody,
    db=Depends(get_db),
    scope: dict = _KPI_SCOPE,
):
    _assert_alcance_colaborador(scope, body.personal_id, "puede_evaluar")
    current_user = scope["user"]
    await asegurar_y_sembrar_kpi_matriz_async(db)
    ex = await db.fetchrow("SELECT id, personal_id FROM kpi_matriz_evaluaciones WHERE id = $1", int(eval_id))
    if not ex:
        raise HTTPException(status_code=404, detail="Evaluación no encontrada.")
    if ex.get("personal_id") is not None:
        _assert_alcance_colaborador(scope, int(ex["personal_id"]), "puede_evaluar")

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
            observaciones = $8, plan_accion = $9, promedios_ramas_json = $10,
            promedio_nr_global = $11, promedio_global = $12,
            porcentaje_cumplimiento = $13, semaforo = $14,
            score_erp = $15, score_numerico = $16, score_comp = $17,
            porcentaje_datos_duros = $18, pilares_json = $19, updated_at = $20
        WHERE id = $21
        """,
        datos["personal_id"],
        datos["puesto_id"],
        datos["periodo"],
        datos["fecha"],
        actor_id,
        actor_nom,
        datos["folio_referencia"],
        datos["observaciones"],
        datos["plan_accion"],
        json.dumps(calc["promedios_ramas"], ensure_ascii=False),
        float(calc["promedio_nr_global"]),
        float(calc["promedio_global"]),
        float(calc["porcentaje_cumplimiento"]),
        str(calc["semaforo"]),
        calc.get("score_erp"),
        calc.get("score_numerico"),
        calc.get("score_comp"),
        float(calc.get("porcentaje_datos_duros") or 0.0),
        json.dumps(calc.get("pilares") or {}, ensure_ascii=False),
        now_dt,
        int(eval_id),
    )
    await db.execute("DELETE FROM kpi_matriz_evaluacion_detalles WHERE evaluacion_id = $1", int(eval_id))
    for det in calc["detalles"]:
        await db.execute(
            """
            INSERT INTO kpi_matriz_evaluacion_detalles (
                evaluacion_id, rama_id, criterio_id, valor_numerico,
                nivel_requerido_snap, porcentaje_equivalente, comentario,
                valor_real, valor_meta, evidencia_texto, fuente_datos, detalle_folios_json
            )
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)
            """,
            int(eval_id),
            int(det["rama_id"]),
            int(det["criterio_id"]),
            det["valor_numerico"],
            float(det["nivel_requerido_snap"]),
            det["porcentaje_equivalente"],
            str(det.get("comentario") or ""),
            det.get("valor_real"),
            det.get("valor_meta"),
            str(det.get("evidencia_texto") or ""),
            str(det.get("fuente_datos") or "EVALUACION_NR"),
            det.get("detalle_folios_json"),
        )
    return {
        "ok": True,
        "id": int(eval_id),
        "evaluacion": {
            **calc,
            "id": int(eval_id),
            "periodo": datos["periodo"],
            "fecha": datos["fecha"].isoformat(),
            "plan_accion": datos["plan_accion"],
        },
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
@router.get("/export/excel", include_in_schema=False)
async def export_excel_kpi_matriz(
    periodo: str = Query(""),
    puesto_id: Optional[int] = Query(None),
    db=Depends(get_db),
    scope: dict = _KPI_SCOPE,
):
    est = await _cargar_estructura_matriz_async(db, scope["user"], scope=scope)
    overrides_by_pp = await _cargar_overrides_map_async(db)
    evals, det_by_eval = await _cargar_evaluaciones_matriz_async(db, periodo=periodo, puesto_id=puesto_id)
    alc = scope.get("alcance") or {}
    if not alc.get("es_admin"):
        allowed_ids = set(alc.get("evaluados_ids") or ())
        evals = [e for e in evals if int(e["personal_id"]) in allowed_ids]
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
        overrides_by_pp=overrides_by_pp,
        delegaciones_by_eval=est.get("delegaciones_por_evaluado"),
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
@router.get("/export/pdf", include_in_schema=False)
async def export_pdf_kpi_matriz(
    periodo: str = Query(""),
    personal_id: Optional[int] = Query(None),
    puesto_id: Optional[int] = Query(None),
    db=Depends(get_db),
    scope: dict = _KPI_SCOPE,
):
    alc = scope.get("alcance") or {}
    if personal_id is not None and not alc.get("es_admin"):
        _assert_alcance_colaborador(scope, personal_id)
    est = await _cargar_estructura_matriz_async(db, scope["user"], scope=scope)
    overrides_by_pp = await _cargar_overrides_map_async(db)
    evals, det_by_eval = await _cargar_evaluaciones_matriz_async(
        db, periodo=periodo, personal_id=personal_id, puesto_id=puesto_id,
    )
    if not alc.get("es_admin"):
        allowed_ids = set(alc.get("evaluados_ids") or ())
        evals = [e for e in evals if int(e["personal_id"]) in allowed_ids]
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
        overrides_by_pp=overrides_by_pp,
        delegaciones_by_eval=est.get("delegaciones_por_evaluado"),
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
            escala_max, meta_verde, meta_amarillo,
            peso_pilar_erp, peso_pilar_numerico, peso_pilar_competencias, pilares_inicializados,
            orden, activo, updated_at
        )
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, TRUE, $13, $14, $15)
        RETURNING id
        """,
        cod, nom, str(body.area or "General").strip(), str(body.reporta_a or "").strip(),
        str(body.nivel_riesgo or "").strip(), str(body.descripcion or "").strip(),
        float(body.escala_max or 5.0), float(body.meta_verde), float(body.meta_amarillo),
        float(body.peso_pilar_erp), float(body.peso_pilar_numerico), float(body.peso_pilar_competencias),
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
            meta_amarillo = $8, peso_pilar_erp = $9, peso_pilar_numerico = $10,
            peso_pilar_competencias = $11, pilares_inicializados = TRUE,
            orden = $12, activo = $13, updated_at = $14
        WHERE id = $15
        """,
        nom, str(body.area or "General").strip(), str(body.reporta_a or "").strip(),
        str(body.nivel_riesgo or "").strip(), str(body.descripcion or "").strip(),
        float(body.escala_max or 5.0), float(body.meta_verde), float(body.meta_amarillo),
        float(body.peso_pilar_erp), float(body.peso_pilar_numerico), float(body.peso_pilar_competencias),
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
            rama_id, codigo, nombre, nivel_requerido, peso_criterio, meta_referencia,
            tipo_medicion, clave_telemetria, unidad_medida, meta_numerica, direccion_meta, requiere_evidencia,
            rubrica_json, personal_id, orden, activo
        )
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16)
        RETURNING id
        """,
        int(body.rama_id), cod, nom, float(body.nivel_requerido or 4.0),
        float(body.peso_criterio or 0.0), str(body.meta_referencia or "").strip(),
        str(body.tipo_medicion or "COMPETENCIA_NR").strip().upper(),
        str(body.clave_telemetria or "").strip().upper(),
        str(body.unidad_medida or "").strip(),
        body.meta_numerica,
        str(body.direccion_meta or "MAYOR_MEJOR").strip().upper(),
        bool(body.requiere_evidencia),
        rub_str, body.personal_id, int(body.orden or 0), bool(body.activo),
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
            meta_referencia = $4, tipo_medicion = $5, clave_telemetria = $6,
            unidad_medida = $7, meta_numerica = $8, direccion_meta = $9,
            requiere_evidencia = $10, rubrica_json = $11, orden = $12, activo = $13
        WHERE id = $14
        """,
        nom, float(body.nivel_requerido or 4.0), float(body.peso_criterio or 0.0),
        str(body.meta_referencia or "").strip(),
        str(body.tipo_medicion or "COMPETENCIA_NR").strip().upper(),
        str(body.clave_telemetria or "").strip().upper(),
        str(body.unidad_medida or "").strip(),
        body.meta_numerica,
        str(body.direccion_meta or "MAYOR_MEJOR").strip().upper(),
        bool(body.requiere_evidencia),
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
        await db.execute("DELETE FROM kpi_global_delegaciones WHERE evaluado_personal_id = $1 OR evaluador_personal_id = $1", eid)
        await db.execute("UPDATE kpi_global_personal SET reporta_a_personal_id = NULL WHERE reporta_a_personal_id = $1", eid)
        modo = "desactivado"
    else:
        await db.execute("DELETE FROM kpi_global_delegaciones WHERE evaluado_personal_id = $1 OR evaluador_personal_id = $1", eid)
        await db.execute("DELETE FROM kpi_global_personal_criterio_overrides WHERE personal_id = $1", eid)
        await db.execute("UPDATE kpi_global_personal SET reporta_a_personal_id = NULL WHERE reporta_a_personal_id = $1", eid)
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
