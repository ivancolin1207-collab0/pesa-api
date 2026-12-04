# -*- coding: utf-8 -*-
"""
services/kpi_global_service.py — Motor de dominio, DDL idempotente, migración/seed
desde ./AppKPIs y repositorio desktop/PostgreSQL para el módulo independiente `KPI Global`.

Acceso estricto RBAC (en capa API y UI): ADMIN, LOGISTICA y RECEPCION.
NO altera ni depende del cálculo de `KPI Revisión Formatos` (`/api/admin/kpi-calidad/*`),
pudiendo mostrar únicamente `% Calidad PDF` como referencia informativa externa.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger("services.kpi_global")

try:
    from zoneinfo import ZoneInfo  # Python 3.9+
    _TZ_MEXICO = ZoneInfo("America/Mexico_City")
except Exception:  # pragma: no cover
    _TZ_MEXICO = None


def ahora_mexico_naive() -> datetime:
    """Retorna datetime naive en hora local de México (`America/Mexico_City`)."""
    if _TZ_MEXICO is not None:
        return datetime.now(_TZ_MEXICO).replace(tzinfo=None)
    return (datetime.now(timezone.utc) - timedelta(hours=6)).replace(tzinfo=None)


def normalizar_nombre_clave(texto: str) -> str:
    """Normaliza nombres/códigos sin tildes, lowercase y espacios colapsados."""
    raw = " ".join(str(texto or "").strip().lower().split())
    if not raw:
        return ""
    nfkd = unicodedata.normalize("NFKD", raw)
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


_CONNECTOR_TOKENS = frozenset({"de", "del", "la", "las", "los", "y"})


def _es_rol_tecnico(rol: Any, roles_raw: Any = None) -> bool:
    """Determina si el usuario tiene rol Técnico (maneja escapes JSON como `T\\u00e9cnico`)."""
    candidatos: List[str] = []
    if rol:
        candidatos.append(str(rol))
    if isinstance(roles_raw, (list, tuple, set)):
        candidatos.extend(str(x) for x in roles_raw if x)
    elif isinstance(roles_raw, str):
        s = roles_raw.strip()
        if s.startswith("["):
            try:
                parsed = json.loads(s)
                if isinstance(parsed, list):
                    candidatos.extend(str(x) for x in parsed if x)
            except Exception:
                candidatos.append(s)
        elif s:
            candidatos.extend(part.strip() for part in s.split(",") if part.strip())
    return any("tecnico" in normalizar_nombre_clave(c) for c in candidatos if c)


def _tokens_significativos_nombre(texto: str) -> set[str]:
    norm = normalizar_nombre_clave(texto)
    return {
        tok for tok in norm.split()
        if len(tok) >= 2 and tok not in _CONNECTOR_TOKENS
    }


def _nombre_coincide_inequivocamente(nombre_a: str, nombre_b: str) -> bool:
    """Coincide si son exactamente iguales o si uno es subconjunto >=2 tokens del otro."""
    na = normalizar_nombre_clave(nombre_a)
    nb = normalizar_nombre_clave(nombre_b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    ta = _tokens_significativos_nombre(na)
    tb = _tokens_significativos_nombre(nb)
    if len(ta) < 2 or len(tb) < 2:
        return False
    return ta.issubset(tb) or tb.issubset(ta)


# ---------------------------------------------------------------------------
# Catálogos y datos históricos migrados de ./AppKPIs/kpis.db (solo lectura)
# ---------------------------------------------------------------------------
SEED_AREAS: List[Dict[str, Any]] = [
    {
        "nombre": "Servicio",
        "descripcion": "Soporte técnico y mantenimiento en campo",
        "activa": True,
    },
    {
        "nombre": "Calibración",
        "descripcion": "Servicios metrológicos y calibración",
        "activa": True,
    },
]

SEED_PERSONAL: List[Dict[str, Any]] = [
    {
        "area": "Servicio",
        "codigo_empleado": "EMP-262D2263",
        "nombre_completo": "Alessandro Segovia Romo",
        "puesto": "Técnico calibración",
        "activo": True,
    },
    {
        "area": "Servicio",
        "codigo_empleado": "EMP-E5144F28",
        "nombre_completo": "Alan Alexis Guevara Villanueva",
        "puesto": "Jefe de servicio",
        "activo": True,
    },
    {
        "area": "Servicio",
        "codigo_empleado": "EMP-5D413E95",
        "nombre_completo": "Nestor Gabriel Orduña Arias",
        "puesto": "Auxiliar de calibración",
        "activo": True,
    },
    {
        "area": "Servicio",
        "codigo_empleado": "EMP-B557B396",
        "nombre_completo": "Jhonny Jimenez de Jesús",
        "puesto": "Técnico",
        "activo": True,
    },
    {
        "area": "Servicio",
        "codigo_empleado": "EMP-0CDE13AB",
        "nombre_completo": "Alan Terrazas Terrazas",
        "puesto": "Auxiliar técnico",
        "activo": True,
    },
    {
        "area": "Servicio",
        "codigo_empleado": "EMP-5263628E",
        "nombre_completo": "José Landaverde",
        "puesto": "Auxiliar técnico",
        "activo": True,
    },
    {
        "area": "Servicio",
        "codigo_empleado": "EMP-DBF3C543",
        "nombre_completo": "Cesar Iván Colín Arias",
        "puesto": "Gerente de operaciones",
        "activo": True,
    },
    {
        "area": "Servicio",
        "codigo_empleado": "EMP-3B3BDEC6",
        "nombre_completo": "Luis Fernando Orduña Arias",
        "puesto": "Programador",
        "activo": True,
    },
]

SEED_KPIS: List[Dict[str, Any]] = [
    {
        "area": "Servicio",
        "codigo": "DOC",
        "nombre": "Llenado de documentación",
        "descripcion": "Calidad y completitud en el llenado de formatos y documentación de servicio.",
        "tipo_medicion": "PORCENTAJE",
        "unidad": "%",
        "direccion": "MAYOR_MEJOR",
        "peso_porcentaje": 25.0,
        "meta_objetivo": 90.0,
        "umbral_amarillo": 75.0,
        "activo": True,
    },
    {
        "area": "Servicio",
        "codigo": "TIEMPO",
        "nombre": "Tiempo en tarea",
        "descripcion": "Cumplimiento de tiempos estándar de ejecución y puntualidad operativa.",
        "tipo_medicion": "TIEMPO_INDICE",
        "unidad": "min",
        "direccion": "MAYOR_MEJOR",
        "peso_porcentaje": 25.0,
        "meta_objetivo": 90.0,
        "umbral_amarillo": 75.0,
        "activo": True,
    },
    {
        "area": "Servicio",
        "codigo": "CALIDAD",
        "nombre": "Servicios concluidos",
        "descripcion": "Resolución técnica efectiva en primera visita sin garantías recurrentes.",
        "tipo_medicion": "PORCENTAJE",
        "unidad": "%",
        "direccion": "MAYOR_MEJOR",
        "peso_porcentaje": 30.0,
        "meta_objetivo": 95.0,
        "umbral_amarillo": 80.0,
        "activo": True,
    },
    {
        "area": "Servicio",
        "codigo": "ACTITUD",
        "nombre": "Actitud",
        "descripcion": "Atención al cliente, seguridad/EPP, trabajo en equipo y orden.",
        "tipo_medicion": "RUBRICA_PUNTOS",
        "unidad": "pts",
        "direccion": "MAYOR_MEJOR",
        "peso_porcentaje": 20.0,
        "meta_objetivo": 85.0,
        "umbral_amarillo": 70.0,
        "activo": True,
    },
]

SEED_CRITERIOS: List[Dict[str, Any]] = [
    # DOC (10 + 20 + 20 + 20 + 20 + 10 = 100 pts)
    {"kpi_codigo": "DOC", "nombre_criterio": "Faltas de ortografía", "puntos_maximos": 10.0, "es_penalizacion": True, "activo": True},
    {"kpi_codigo": "DOC", "nombre_criterio": "Datos mal capturados", "puntos_maximos": 20.0, "es_penalizacion": True, "activo": True},
    {"kpi_codigo": "DOC", "nombre_criterio": "Uso de formato incorrecto", "puntos_maximos": 20.0, "es_penalizacion": True, "activo": True},
    {"kpi_codigo": "DOC", "nombre_criterio": "Falta de documentación", "puntos_maximos": 20.0, "es_penalizacion": True, "activo": True},
    {"kpi_codigo": "DOC", "nombre_criterio": "Correo incorrecto", "puntos_maximos": 20.0, "es_penalizacion": True, "activo": True},
    {"kpi_codigo": "DOC", "nombre_criterio": "Lecturas incorrectas", "puntos_maximos": 10.0, "es_penalizacion": True, "activo": True},
    # CALIDAD (30 + 20 + 20 + 10 + 5 + 15 = 100 pts)
    {"kpi_codigo": "CALIDAD", "nombre_criterio": "Falla recurrente o garantía dentro de 15–30 días", "puntos_maximos": 30.0, "es_penalizacion": True, "activo": True},
    {"kpi_codigo": "CALIDAD", "nombre_criterio": "Requiere segunda visita por error técnico u omisión", "puntos_maximos": 20.0, "es_penalizacion": True, "activo": True},
    {"kpi_codigo": "CALIDAD", "nombre_criterio": "Diagnóstico incompleto o incorrecto", "puntos_maximos": 20.0, "es_penalizacion": True, "activo": True},
    {"kpi_codigo": "CALIDAD", "nombre_criterio": "Equipo entregado sin pruebas finales verificadas", "puntos_maximos": 10.0, "es_penalizacion": True, "activo": True},
    {"kpi_codigo": "CALIDAD", "nombre_criterio": "Pendiente menor sin resolver ni reportar al cierre", "puntos_maximos": 5.0, "es_penalizacion": True, "activo": True},
    {"kpi_codigo": "CALIDAD", "nombre_criterio": "Área de trabajo entregada sucia o desordenada", "puntos_maximos": 15.0, "es_penalizacion": True, "activo": True},
    # TIEMPO (40 + 10 + 20 + 20 + 10 = 100 pts)
    {"kpi_codigo": "TIEMPO", "nombre_criterio": "Excedió el tiempo estándar más de 30% sin causa justificada", "puntos_maximos": 40.0, "es_penalizacion": True, "activo": True},
    {"kpi_codigo": "TIEMPO", "nombre_criterio": "Excedió el tiempo estándar entre 15% y 30%", "puntos_maximos": 10.0, "es_penalizacion": True, "activo": True},
    {"kpi_codigo": "TIEMPO", "nombre_criterio": "Demora por falta de herramienta o mala planeación previa", "puntos_maximos": 20.0, "es_penalizacion": True, "activo": True},
    {"kpi_codigo": "TIEMPO", "nombre_criterio": "Inicio tardío de la actividad sin aviso", "puntos_maximos": 20.0, "es_penalizacion": True, "activo": True},
    {"kpi_codigo": "TIEMPO", "nombre_criterio": "No notificó retraso al cliente o a coordinación", "puntos_maximos": 10.0, "es_penalizacion": True, "activo": True},
    # ACTITUD (25 + 15 + 15 + 20 + 10 + 15 = 100 pts)
    {"kpi_codigo": "ACTITUD", "nombre_criterio": "Queja formal del cliente por trato o comunicación", "puntos_maximos": 25.0, "es_penalizacion": True, "activo": True},
    {"kpi_codigo": "ACTITUD", "nombre_criterio": "Incumplimiento de seguridad, EPP o uniforme", "puntos_maximos": 15.0, "es_penalizacion": True, "activo": True},
    {"kpi_codigo": "ACTITUD", "nombre_criterio": "Impuntualidad o inasistencia sin aviso previo", "puntos_maximos": 15.0, "es_penalizacion": True, "activo": True},
    {"kpi_codigo": "ACTITUD", "nombre_criterio": "Falta de apoyo o mala comunicación con el equipo", "puntos_maximos": 20.0, "es_penalizacion": True, "activo": True},
    {"kpi_codigo": "ACTITUD", "nombre_criterio": "No reportar hallazgos, riesgos o daños detectados", "puntos_maximos": 10.0, "es_penalizacion": True, "activo": True},
    {"kpi_codigo": "ACTITUD", "nombre_criterio": "Mal cuidado o desorden con herramienta / vehículo", "puntos_maximos": 15.0, "es_penalizacion": True, "activo": True},
]

# Las 16 evaluaciones reales activas registradas en ./AppKPIs/kpis.db (registros 9..24)
SEED_EVALUACIONES_HISTORICAS: List[Dict[str, Any]] = [
    {"seed_ref": "APPKPIS_REG_9", "area": "Servicio", "codigo_empleado": "EMP-5D413E95", "kpi_codigo": "DOC", "anio": 2026, "mes": 12, "fecha_evento": "2026-12-02", "referencia_externa": "OS-26-840", "puntaje_normalizado": 90.0, "comentario": "Faltas: Lecturas incorrectas", "evaluado_por_nombre": "Administrador", "faltas": [("Lecturas incorrectas", -10.0)]},
    {"seed_ref": "APPKPIS_REG_10", "area": "Servicio", "codigo_empleado": "EMP-E5144F28", "kpi_codigo": "DOC", "anio": 2026, "mes": 12, "fecha_evento": "2026-12-02", "referencia_externa": "OS-26-893", "puntaje_normalizado": 100.0, "comentario": "Sin faltas (100%)", "evaluado_por_nombre": "Administrador", "faltas": []},
    {"seed_ref": "APPKPIS_REG_11", "area": "Servicio", "codigo_empleado": "EMP-E5144F28", "kpi_codigo": "DOC", "anio": 2026, "mes": 12, "fecha_evento": "2026-12-03", "referencia_externa": "OS-26-892", "puntaje_normalizado": 100.0, "comentario": "Sin faltas (100%)", "evaluado_por_nombre": "Administrador", "faltas": []},
    {"seed_ref": "APPKPIS_REG_12", "area": "Servicio", "codigo_empleado": "EMP-3B3BDEC6", "kpi_codigo": "DOC", "anio": 2026, "mes": 12, "fecha_evento": "2026-12-03", "referencia_externa": "OSOCC-26-002", "puntaje_normalizado": 100.0, "comentario": "Sin faltas (100%)", "evaluado_por_nombre": "Administrador", "faltas": []},
    {"seed_ref": "APPKPIS_REG_13", "area": "Servicio", "codigo_empleado": "EMP-0CDE13AB", "kpi_codigo": "DOC", "anio": 2026, "mes": 12, "fecha_evento": "2026-12-01", "referencia_externa": "OS-26-894", "puntaje_normalizado": 90.0, "comentario": "Faltas: Faltas de ortografía | Almacen de Solidis", "evaluado_por_nombre": "Administrador", "faltas": [("Faltas de ortografía", -10.0)]},
    {"seed_ref": "APPKPIS_REG_14", "area": "Servicio", "codigo_empleado": "EMP-0CDE13AB", "kpi_codigo": "DOC", "anio": 2026, "mes": 12, "fecha_evento": "2026-12-01", "referencia_externa": "OS-26-895", "puntaje_normalizado": 90.0, "comentario": "Faltas: Faltas de ortografía | Almacen", "evaluado_por_nombre": "Administrador", "faltas": [("Faltas de ortografía", -10.0)]},
    {"seed_ref": "APPKPIS_REG_15", "area": "Servicio", "codigo_empleado": "EMP-5D413E95", "kpi_codigo": "DOC", "anio": 2026, "mes": 11, "fecha_evento": "2026-11-30", "referencia_externa": "OS-26-891", "puntaje_normalizado": 100.0, "comentario": "Sin faltas (100%)", "evaluado_por_nombre": "Administrador", "faltas": []},
    {"seed_ref": "APPKPIS_REG_16", "area": "Servicio", "codigo_empleado": "EMP-5D413E95", "kpi_codigo": "DOC", "anio": 2026, "mes": 11, "fecha_evento": "2026-11-30", "referencia_externa": "RMA-26-650", "puntaje_normalizado": 100.0, "comentario": "Sin faltas (100%)", "evaluado_por_nombre": "Administrador", "faltas": []},
    {"seed_ref": "APPKPIS_REG_17", "area": "Servicio", "codigo_empleado": "EMP-5D413E95", "kpi_codigo": "DOC", "anio": 2026, "mes": 12, "fecha_evento": "2026-12-03", "referencia_externa": "RE-26-631", "puntaje_normalizado": 80.0, "comentario": "Faltas: Datos mal capturados", "evaluado_por_nombre": "Administrador", "faltas": [("Datos mal capturados", -20.0)]},
    {"seed_ref": "APPKPIS_REG_18", "area": "Servicio", "codigo_empleado": "EMP-3B3BDEC6", "kpi_codigo": "DOC", "anio": 2026, "mes": 11, "fecha_evento": "2026-11-30", "referencia_externa": "OS-26-890", "puntaje_normalizado": 100.0, "comentario": "Sin faltas (100%)", "evaluado_por_nombre": "Administrador", "faltas": []},
    {"seed_ref": "APPKPIS_REG_19", "area": "Servicio", "codigo_empleado": "EMP-3B3BDEC6", "kpi_codigo": "DOC", "anio": 2026, "mes": 11, "fecha_evento": "2026-11-30", "referencia_externa": "RMA-26-649", "puntaje_normalizado": 100.0, "comentario": "Sin faltas (100%)", "evaluado_por_nombre": "Administrador", "faltas": []},
    {"seed_ref": "APPKPIS_REG_20", "area": "Servicio", "codigo_empleado": "EMP-0CDE13AB", "kpi_codigo": "DOC", "anio": 2026, "mes": 11, "fecha_evento": "2026-11-30", "referencia_externa": "OS-26-888", "puntaje_normalizado": 100.0, "comentario": "Sin faltas (100%)", "evaluado_por_nombre": "Administrador", "faltas": []},
    {"seed_ref": "APPKPIS_REG_21", "area": "Servicio", "codigo_empleado": "EMP-0CDE13AB", "kpi_codigo": "DOC", "anio": 2026, "mes": 11, "fecha_evento": "2026-11-30", "referencia_externa": "RMA-26-648", "puntaje_normalizado": 100.0, "comentario": "Sin faltas (100%)", "evaluado_por_nombre": "Administrador", "faltas": []},
    {"seed_ref": "APPKPIS_REG_22", "area": "Servicio", "codigo_empleado": "EMP-0CDE13AB", "kpi_codigo": "DOC", "anio": 2026, "mes": 11, "fecha_evento": "2026-11-30", "referencia_externa": "RE-26-629", "puntaje_normalizado": 100.0, "comentario": "Sin faltas (100%)", "evaluado_por_nombre": "Administrador", "faltas": []},
    {"seed_ref": "APPKPIS_REG_23", "area": "Servicio", "codigo_empleado": "EMP-0CDE13AB", "kpi_codigo": "DOC", "anio": 2026, "mes": 11, "fecha_evento": "2026-11-26", "referencia_externa": "OS-26-861", "puntaje_normalizado": 100.0, "comentario": "Sin faltas (100%)", "evaluado_por_nombre": "Administrador", "faltas": []},
    {"seed_ref": "APPKPIS_REG_24", "area": "Servicio", "codigo_empleado": "EMP-0CDE13AB", "kpi_codigo": "DOC", "anio": 2026, "mes": 11, "fecha_evento": "2026-11-26", "referencia_externa": "RE-26-628", "puntaje_normalizado": 100.0, "comentario": "Sin faltas (100%)", "evaluado_por_nombre": "Administrador", "faltas": []},
]


# ---------------------------------------------------------------------------
# Motor de cálculo puro (paridad exacta 0.00 vs AppKPIs)
# ---------------------------------------------------------------------------
def calcular_semaforo(puntaje: float, meta: float = 90.0, umbral_amarillo: float = 75.0) -> str:
    """Semáforo idéntico a AppKPIs: VERDE (>= meta), AMARILLO (>= umbral), ROJO (< umbral)."""
    val = float(puntaje or 0.0)
    if val >= float(meta):
        return "VERDE"
    if val >= float(umbral_amarillo):
        return "AMARILLO"
    return "ROJO"


def calcular_puntaje_desde_criterios(
    criterios_seleccionados: Iterable[Dict[str, Any]],
) -> Tuple[float, float, str]:
    """Calcula puntaje normalizado desde criterios de penalización (`max(0, 100 - sum)`).

    Retorna `(puntaje_normalizado, descuento_total, resumen_faltas)`.
    """
    nombres: List[str] = []
    descuento = 0.0
    for c in criterios_seleccionados or []:
        pts = abs(float(c.get("puntos_maximos") or c.get("puntos") or 0.0))
        nom = str(c.get("nombre_criterio") or c.get("nombre") or "").strip()
        descuento += pts
        if nom:
            nombres.append(nom)
    puntaje = round(max(0.0, 100.0 - descuento), 2)
    resumen = ("Faltas: " + ", ".join(nombres)) if nombres else "Sin faltas (100%)"
    return puntaje, round(descuento, 2), resumen


def calcular_calificacion_global(
    promedios_por_kpi: Dict[int, float],
    pesos_por_kpi: Dict[int, float],
) -> float:
    """Promedio ponderado sobre KPIs evaluados (`SUM(p * w) / SUM(w)`), paridad exacta AppKPIs."""
    num = 0.0
    den = 0.0
    for kpi_id, prom in (promedios_por_kpi or {}).items():
        w = float(pesos_por_kpi.get(kpi_id, 0.0) or 0.0)
        if w > 0.0:
            num += float(prom) * w
            den += w
    if den <= 0.0:
        return 0.0
    return round(num / den, 2)


def validar_ponderaciones_area(kpis_area: Iterable[Dict[str, Any]]) -> Tuple[bool, float, str]:
    """Valida reglas estrictas de AppKPIs para un área: pesos > 0, 0<=amarillo<=meta<=100 y suma=100%."""
    activos = [k for k in (kpis_area or []) if k.get("activo", True)]
    if not activos:
        return False, 0.0, "El área debe tener al menos un KPI activo."
    suma = 0.0
    for k in activos:
        nom = str(k.get("nombre") or "KPI").strip()
        if not nom:
            return False, 0.0, "El nombre del KPI no puede estar vacío."
        try:
            peso = float(k.get("peso_porcentaje") or 0.0)
            meta = float(k.get("meta_objetivo") if k.get("meta_objetivo") is not None else 90.0)
            amar = float(k.get("umbral_amarillo") if k.get("umbral_amarillo") is not None else 75.0)
        except (TypeError, ValueError):
            return False, 0.0, f"Valores numéricos inválidos en KPI '{nom}'."
        if peso <= 0.0 or peso > 100.0:
            return False, round(suma, 2), f"La ponderación de '{nom}' debe ser > 0% y <= 100%."
        if not (0.0 <= amar <= meta <= 100.0):
            return False, round(suma, 2), f"Umbrales inválidos en '{nom}': requiere 0 <= Amarillo <= Verde <= 100."
        suma += peso
    suma_r = round(suma, 2)
    if abs(suma_r - 100.0) > 0.01:
        return False, suma_r, f"La suma de ponderaciones debe ser exactamente 100.00% (actual: {suma_r:.2f}%)."
    return True, suma_r, ""


def calcular_resumen_kpi_global(
    *,
    evaluaciones: List[Dict[str, Any]],
    personal: List[Dict[str, Any]],
    kpis: List[Dict[str, Any]],
    areas: Optional[List[Dict[str, Any]]] = None,
    detalles_faltas: Optional[List[Dict[str, Any]]] = None,
    calidad_pdf_map: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Calcula ranking, KPIs ejecutivos, desglose por KPI, semáforo y faltas frecuentes."""
    areas_by_id = {int(a["id"]): str(a.get("nombre") or "") for a in (areas or []) if a.get("id") is not None}
    emp_by_id: Dict[int, Dict[str, Any]] = {}
    for emp in personal or []:
        if not emp.get("activo", True):
            continue
        eid = int(emp["id"])
        area_nom = str(emp.get("area_nombre") or areas_by_id.get(int(emp.get("area_id") or 0), "") or "Servicio")
        emp_by_id[eid] = {
            **emp,
            "id": eid,
            "area_nombre": area_nom,
        }

    kpi_by_id: Dict[int, Dict[str, Any]] = {}
    for k in kpis or []:
        if k.get("id") is None:
            continue
        kpi_by_id[int(k["id"])] = dict(k)

    # Agrupar puntajes por (empleado_id, kpi_id) y por kpi_id global
    emp_kpi_scores: Dict[int, Dict[int, List[float]]] = {}
    kpi_global_scores: Dict[int, List[float]] = {}
    eval_ids_validos: set[int] = set()

    for ev in evaluaciones or []:
        eid = int(ev.get("empleado_id") or 0)
        kid = int(ev.get("kpi_id") or 0)
        if eid not in emp_by_id or kid not in kpi_by_id:
            continue
        score = float(ev.get("puntaje_normalizado") or 0.0)
        emp_kpi_scores.setdefault(eid, {}).setdefault(kid, []).append(score)
        kpi_global_scores.setdefault(kid, []).append(score)
        if ev.get("id") is not None:
            eval_ids_validos.add(int(ev["id"]))

    pdf_lookup: Dict[str, Dict[str, Any]] = {}
    pdf_name_keys: List[str] = []
    for k, v in (calidad_pdf_map or {}).items():
        raw_k = str(k or "").strip()
        if not raw_k:
            continue
        if raw_k.startswith("uid:"):
            pdf_lookup[raw_k] = v
        else:
            nk = normalizar_nombre_clave(raw_k)
            if nk:
                pdf_lookup[nk] = v
                pdf_name_keys.append(nk)

    ranking: List[Dict[str, Any]] = []
    for eid, kpi_map in emp_kpi_scores.items():
        emp = emp_by_id[eid]
        proms_kpi: Dict[int, float] = {}
        pesos_kpi: Dict[int, float] = {}
        desglose_kpis: Dict[str, Dict[str, Any]] = {}
        total_evals_emp = 0

        for kid, vals in kpi_map.items():
            kmeta = kpi_by_id[kid]
            prom = sum(vals) / len(vals)
            prom_round = round(prom, 2)
            peso = float(kmeta.get("peso_porcentaje") or 0.0)
            meta_obj = float(kmeta.get("meta_objetivo") or 90.0)
            umbral_am = float(kmeta.get("umbral_amarillo") or 75.0)
            proms_kpi[kid] = prom
            pesos_kpi[kid] = peso
            total_evals_emp += len(vals)
            cod = str(kmeta.get("codigo") or f"KPI_{kid}")
            desglose_kpis[cod] = {
                "kpi_id": kid,
                "codigo": cod,
                "nombre": str(kmeta.get("nombre") or cod),
                "promedio": prom_round,
                "n": len(vals),
                "peso_porcentaje": peso,
                "meta_objetivo": meta_obj,
                "umbral_amarillo": umbral_am,
                "semaforo": calcular_semaforo(prom, meta_obj, umbral_am),
            }

        calif = calcular_calificacion_global(proms_kpi, pesos_kpi)
        sem = calcular_semaforo(calif, 90.0, 75.0)

        uid_val = emp.get("usuario_id")
        pdf_ref = pdf_lookup.get(f"uid:{int(uid_val)}") if uid_val is not None else None
        if not isinstance(pdf_ref, dict):
            norm_emp_name = normalizar_nombre_clave(emp.get("nombre_completo") or "")
            pdf_ref = pdf_lookup.get(norm_emp_name)
            if not isinstance(pdf_ref, dict) and norm_emp_name:
                matches = [nk for nk in pdf_name_keys if _nombre_coincide_inequivocamente(norm_emp_name, nk)]
                if len(matches) == 1:
                    pdf_ref = pdf_lookup.get(matches[0])

        ranking.append(
            {
                "empleado_id": eid,
                "usuario_id": int(uid_val) if uid_val is not None else None,
                "codigo_empleado": str(emp.get("codigo_empleado") or ""),
                "nombre_completo": str(emp.get("nombre_completo") or ""),
                "area_id": int(emp.get("area_id") or 0),
                "area": str(emp.get("area_nombre") or ""),
                "puesto": str(emp.get("puesto") or ""),
                "calificacion": calif,
                "semaforo": sem,
                "total_evaluaciones": total_evals_emp,
                "desglose_kpis": desglose_kpis,
                "calidad_pdf_pct": pdf_ref.get("porcentaje_calidad") if isinstance(pdf_ref, dict) else None,
                "calidad_pdf_auditados": pdf_ref.get("auditados") if isinstance(pdf_ref, dict) else None,
            }
        )

    ranking.sort(key=lambda r: (-float(r["calificacion"]), normalizar_nombre_clave(r["nombre_completo"])))
    for idx, row in enumerate(ranking, 1):
        row["posicion"] = idx

    promedio_equipo = round(sum(r["calificacion"] for r in ranking) / len(ranking), 2) if ranking else 0.0
    lideres: List[str] = []
    max_calif = 0.0
    if ranking:
        max_calif = float(ranking[0]["calificacion"])
        lideres = [r["nombre_completo"] for r in ranking if abs(float(r["calificacion"]) - max_calif) < 0.01]

    if len(lideres) == 1:
        mejor_texto = f"{lideres[0]} ({max_calif:.2f})"
    elif len(lideres) > 1:
        mejor_texto = f"{len(lideres)} empatados ({max_calif:.2f}): " + ", ".join(lideres[:3])
    else:
        mejor_texto = "Sin evaluaciones"

    n_verde = sum(1 for r in ranking if r["semaforo"] == "VERDE")
    n_amarillo = sum(1 for r in ranking if r["semaforo"] == "AMARILLO")
    n_rojo = sum(1 for r in ranking if r["semaforo"] == "ROJO")

    promedios_por_kpi: List[Dict[str, Any]] = []
    for kid, kmeta in sorted(kpi_by_id.items(), key=lambda item: item[0]):
        if not kmeta.get("activo", True):
            continue
        vals = kpi_global_scores.get(kid, [])
        prom_val = round(sum(vals) / len(vals), 1) if vals else 0.0
        promedios_por_kpi.append(
            {
                "kpi_id": kid,
                "codigo": str(kmeta.get("codigo") or ""),
                "nombre": str(kmeta.get("nombre") or ""),
                "peso_porcentaje": float(kmeta.get("peso_porcentaje") or 0.0),
                "meta_objetivo": float(kmeta.get("meta_objetivo") or 90.0),
                "umbral_amarillo": float(kmeta.get("umbral_amarillo") or 75.0),
                "total_registros": len(vals),
                "promedio": prom_val,
                "semaforo": calcular_semaforo(
                    prom_val,
                    float(kmeta.get("meta_objetivo") or 90.0),
                    float(kmeta.get("umbral_amarillo") or 75.0),
                )
                if vals
                else "SIN_DATOS",
            }
        )

    # Faltas más frecuentes
    faltas_counter: Dict[str, Dict[str, Any]] = {}
    for det in detalles_faltas or []:
        ev_id = det.get("evaluacion_id") or det.get("registro_id")
        if eval_ids_validos and ev_id is not None and int(ev_id) not in eval_ids_validos:
            continue
        nom = str(det.get("criterio_nombre") or det.get("nombre_criterio") or "").strip()
        if not nom:
            continue
        bucket = faltas_counter.setdefault(
            nom,
            {"criterio_nombre": nom, "veces": 0, "descuento_acumulado": 0.0},
        )
        bucket["veces"] += 1
        bucket["descuento_acumulado"] += abs(float(det.get("puntaje_obtenido") or 0.0))

    faltas_frecuentes = sorted(
        faltas_counter.values(),
        key=lambda f: (-f["veces"], -f["descuento_acumulado"], f["criterio_nombre"].lower()),
    )[:8]

    return {
        "promedio_equipo": promedio_equipo,
        "mejor_desempeno": {
            "texto": mejor_texto,
            "calificacion": max_calif,
            "lideres": lideres,
        },
        "personal_evaluado": len(ranking),
        "total_personal_activo": len(emp_by_id),
        "total_evaluaciones": sum(r["total_evaluaciones"] for r in ranking),
        "distribucion_semaforo": {
            "verde": n_verde,
            "amarillo": n_amarillo,
            "rojo": n_rojo,
        },
        "promedios_por_kpi": promedios_por_kpi,
        "faltas_frecuentes": faltas_frecuentes,
        "ranking": ranking,
    }


def leer_snapshot_appkpis_sqlite(
    db_path: str | Path,
    *,
    anio: Optional[int] = None,
    mes: Optional[int] = None,
) -> Dict[str, Any]:
    """Lee ./AppKPIs/kpis.db en estricto modo SOLO LECTURA (`mode=ro`) para auditoría/paridad."""
    p = Path(db_path).resolve()
    uri = f"file:{p.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    try:
        areas = [dict(r) for r in conn.execute("SELECT id, nombre, descripcion, activa FROM areas ORDER BY id").fetchall()]
        personal = [
            {
                "id": r["id"],
                "area_id": r["area_id"],
                "codigo_empleado": r["codigo_empleado"],
                "nombre_completo": r["nombre_completo"],
                "puesto": r["puesto"],
                "activo": bool(r["activo"]),
            }
            for r in conn.execute("SELECT * FROM empleados ORDER BY id").fetchall()
        ]
        kpis = [
            {
                "id": r["id"],
                "area_id": r["area_id"],
                "codigo": r["codigo"],
                "nombre": r["nombre"],
                "tipo_medicion": r["tipo_medicion"],
                "unidad": r["unidad"],
                "direccion": r["direccion"],
                "peso_porcentaje": float(r["peso_porcentaje"]),
                "meta_objetivo": float(r["meta_objetivo"]),
                "umbral_amarillo": float(r["umbral_amarillo"]),
                "activo": bool(r["activo"]),
            }
            for r in conn.execute(
                """
                SELECT k.*, v.peso_porcentaje, v.meta_objetivo, v.umbral_amarillo
                FROM kpis k
                JOIN kpi_config_vigencia v ON v.kpi_id = k.id AND v.vigente_hasta IS NULL
                ORDER BY k.id
                """
            ).fetchall()
        ]
        where = "WHERE 1=1"
        params: List[Any] = []
        if anio is not None and mes is not None:
            where += " AND pm.anio = ? AND pm.mes = ?"
            params.extend([int(anio), int(mes)])
        evaluaciones = [
            dict(r)
            for r in conn.execute(
                f"""
                SELECT r.id, pm.area_id, r.empleado_id, r.kpi_id, pm.anio, pm.mes,
                       r.fecha_evento, r.referencia_externa, r.valor_objetivo,
                       r.valor_real, r.puntaje_normalizado, r.comentario
                FROM registros_kpi r
                JOIN periodos_mensuales pm ON pm.id = r.periodo_id
                {where}
                ORDER BY r.fecha_evento DESC, r.id DESC
                """,
                params,
            ).fetchall()
        ]
        detalles = [
            dict(r)
            for r in conn.execute(
                """
                SELECT d.id, d.registro_id AS evaluacion_id, d.criterio_id,
                       c.nombre_criterio AS criterio_nombre, d.puntaje_obtenido
                FROM registros_kpi_detalle d
                JOIN kpi_criterios c ON c.id = d.criterio_id
                """
            ).fetchall()
        ]
        return {
            "areas": areas,
            "personal": personal,
            "kpis": kpis,
            "evaluaciones": evaluaciones,
            "detalles": detalles,
        }
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# DDL Idempotente PostgreSQL (AsyncPG & Psycopg2) + Seed Inicial AppKPIs
# ---------------------------------------------------------------------------
KPI_GLOBAL_DDL_STATEMENTS: Tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS kpi_global_areas (
        id          SERIAL PRIMARY KEY,
        nombre      TEXT NOT NULL UNIQUE,
        descripcion TEXT,
        activa      BOOLEAN NOT NULL DEFAULT TRUE,
        creado_en   TIMESTAMP DEFAULT NOW()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS kpi_global_personal (
        id              SERIAL PRIMARY KEY,
        area_id         INTEGER NOT NULL REFERENCES kpi_global_areas(id),
        codigo_empleado TEXT NOT NULL UNIQUE,
        nombre_completo TEXT NOT NULL,
        puesto          TEXT NOT NULL DEFAULT '',
        usuario_id      INTEGER,
        activo          BOOLEAN NOT NULL DEFAULT TRUE,
        creado_en       TIMESTAMP DEFAULT NOW()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS kpi_global_kpis (
        id              SERIAL PRIMARY KEY,
        area_id         INTEGER NOT NULL REFERENCES kpi_global_areas(id),
        codigo          TEXT NOT NULL,
        nombre          TEXT NOT NULL,
        descripcion     TEXT,
        tipo_medicion   TEXT NOT NULL DEFAULT 'PORCENTAJE',
        unidad          TEXT NOT NULL DEFAULT '%',
        direccion       TEXT NOT NULL DEFAULT 'MAYOR_MEJOR',
        peso_porcentaje DOUBLE PRECISION NOT NULL DEFAULT 25.0,
        meta_objetivo   DOUBLE PRECISION NOT NULL DEFAULT 90.0,
        umbral_amarillo DOUBLE PRECISION NOT NULL DEFAULT 75.0,
        activo          BOOLEAN NOT NULL DEFAULT TRUE,
        CONSTRAINT uq_kpi_global_area_codigo UNIQUE (area_id, codigo)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS kpi_global_criterios (
        id              SERIAL PRIMARY KEY,
        kpi_id          INTEGER NOT NULL REFERENCES kpi_global_kpis(id) ON DELETE CASCADE,
        nombre_criterio TEXT NOT NULL,
        puntos_maximos  DOUBLE PRECISION NOT NULL DEFAULT 10.0,
        es_penalizacion BOOLEAN NOT NULL DEFAULT TRUE,
        activo          BOOLEAN NOT NULL DEFAULT TRUE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS kpi_global_evaluaciones (
        id                  SERIAL PRIMARY KEY,
        area_id             INTEGER NOT NULL REFERENCES kpi_global_areas(id),
        empleado_id         INTEGER NOT NULL REFERENCES kpi_global_personal(id),
        kpi_id              INTEGER NOT NULL REFERENCES kpi_global_kpis(id),
        anio                INTEGER NOT NULL,
        mes                 INTEGER NOT NULL,
        fecha_evento        TEXT NOT NULL,
        referencia_externa  TEXT,
        valor_objetivo      DOUBLE PRECISION DEFAULT 100.0,
        valor_real          DOUBLE PRECISION NOT NULL,
        puntaje_normalizado DOUBLE PRECISION NOT NULL,
        comentario          TEXT,
        evaluado_por_id     INTEGER,
        evaluado_por_nombre TEXT,
        evaluado_por_rol    TEXT,
        seed_ref            TEXT UNIQUE,
        created_at          TIMESTAMP DEFAULT NOW(),
        updated_at          TIMESTAMP DEFAULT NOW()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS kpi_global_evaluacion_detalle (
        id               SERIAL PRIMARY KEY,
        evaluacion_id    INTEGER NOT NULL REFERENCES kpi_global_evaluaciones(id) ON DELETE CASCADE,
        criterio_id      INTEGER NOT NULL REFERENCES kpi_global_criterios(id),
        criterio_nombre  TEXT NOT NULL,
        puntaje_obtenido DOUBLE PRECISION NOT NULL,
        observacion      TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_kpi_global_eval_periodo_area ON kpi_global_evaluaciones (anio, mes, area_id)",
    "CREATE INDEX IF NOT EXISTS idx_kpi_global_eval_emp_periodo ON kpi_global_evaluaciones (empleado_id, anio, mes)",
    "CREATE INDEX IF NOT EXISTS idx_kpi_global_eval_kpi ON kpi_global_evaluaciones (kpi_id)",
    "CREATE INDEX IF NOT EXISTS idx_kpi_global_det_eval ON kpi_global_evaluacion_detalle (evaluacion_id)",
    "ALTER TABLE kpi_global_evaluaciones ADD COLUMN IF NOT EXISTS origen TEXT NOT NULL DEFAULT 'MANUAL'",
    "ALTER TABLE kpi_global_personal ADD COLUMN IF NOT EXISTS usuario_id INTEGER",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_kpi_global_personal_usuario_id ON kpi_global_personal (usuario_id) WHERE usuario_id IS NOT NULL",
)


async def _ejecutar_seed_inicial_async(conn) -> None:
    """Siembra idempotente del catálogo, personal y registros reales migrados de AppKPIs."""
    area_map: Dict[str, int] = {}
    for area in SEED_AREAS:
        row = await conn.fetchrow(
            """
            INSERT INTO kpi_global_areas (nombre, descripcion, activa)
            VALUES ($1, $2, $3)
            ON CONFLICT (nombre) DO UPDATE SET nombre = EXCLUDED.nombre
            RETURNING id
            """,
            area["nombre"],
            area["descripcion"],
            bool(area["activa"]),
        )
        area_map[area["nombre"]] = int(row["id"])

    emp_map: Dict[str, int] = {}
    for emp in SEED_PERSONAL:
        row = await conn.fetchrow(
            """
            INSERT INTO kpi_global_personal (area_id, codigo_empleado, nombre_completo, puesto, activo)
            VALUES ($1, $2, $3, $4, $5)
            ON CONFLICT (codigo_empleado) DO UPDATE SET nombre_completo = EXCLUDED.nombre_completo
            RETURNING id
            """,
            area_map[emp["area"]],
            emp["codigo_empleado"],
            emp["nombre_completo"],
            emp["puesto"],
            bool(emp["activo"]),
        )
        emp_map[emp["codigo_empleado"]] = int(row["id"])

    kpi_map: Dict[str, int] = {}
    for k in SEED_KPIS:
        row = await conn.fetchrow(
            """
            INSERT INTO kpi_global_kpis (
                area_id, codigo, nombre, descripcion, tipo_medicion, unidad,
                direccion, peso_porcentaje, meta_objetivo, umbral_amarillo, activo
            )
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
            ON CONFLICT (area_id, codigo) DO UPDATE SET nombre = EXCLUDED.nombre
            RETURNING id
            """,
            area_map[k["area"]],
            k["codigo"],
            k["nombre"],
            k["descripcion"],
            k["tipo_medicion"],
            k["unidad"],
            k["direccion"],
            float(k["peso_porcentaje"]),
            float(k["meta_objetivo"]),
            float(k["umbral_amarillo"]),
            bool(k["activo"]),
        )
        kpi_map[k["codigo"]] = int(row["id"])

    crit_map: Dict[Tuple[int, str], int] = {}
    for c in SEED_CRITERIOS:
        kid = kpi_map[c["kpi_codigo"]]
        existing = await conn.fetchrow(
            "SELECT id FROM kpi_global_criterios WHERE kpi_id = $1 AND LOWER(nombre_criterio) = LOWER($2) LIMIT 1",
            kid,
            c["nombre_criterio"],
        )
        if existing:
            crit_map[(kid, c["nombre_criterio"])] = int(existing["id"])
        else:
            row = await conn.fetchrow(
                """
                INSERT INTO kpi_global_criterios (kpi_id, nombre_criterio, puntos_maximos, es_penalizacion, activo)
                VALUES ($1, $2, $3, $4, $5)
                RETURNING id
                """,
                kid,
                c["nombre_criterio"],
                float(c["puntos_maximos"]),
                bool(c["es_penalizacion"]),
                bool(c["activo"]),
            )
            crit_map[(kid, c["nombre_criterio"])] = int(row["id"])

    for reg in SEED_EVALUACIONES_HISTORICAS:
        kid = kpi_map[reg["kpi_codigo"]]
        eid = emp_map[reg["codigo_empleado"]]
        aid = area_map[reg["area"]]
        existing = await conn.fetchrow(
            "SELECT id FROM kpi_global_evaluaciones WHERE seed_ref = $1 LIMIT 1",
            reg["seed_ref"],
        )
        if existing:
            continue
        row = await conn.fetchrow(
            """
            INSERT INTO kpi_global_evaluaciones (
                area_id, empleado_id, kpi_id, anio, mes, fecha_evento,
                referencia_externa, valor_objetivo, valor_real, puntaje_normalizado,
                comentario, evaluado_por_nombre, evaluado_por_rol, seed_ref
            )
            VALUES ($1, $2, $3, $4, $5, $6, $7, 100.0, $8, $8, $9, $10, 'ADMIN', $11)
            RETURNING id
            """,
            aid,
            eid,
            kid,
            int(reg["anio"]),
            int(reg["mes"]),
            reg["fecha_evento"],
            reg["referencia_externa"],
            float(reg["puntaje_normalizado"]),
            reg["comentario"],
            reg["evaluado_por_nombre"],
            reg["seed_ref"],
        )
        eval_id = int(row["id"])
        for cname, pts_neg in reg.get("faltas", []):
            cid = crit_map.get((kid, cname))
            if cid:
                await conn.execute(
                    """
                    INSERT INTO kpi_global_evaluacion_detalle (
                        evaluacion_id, criterio_id, criterio_nombre, puntaje_obtenido
                    )
                    VALUES ($1, $2, $3, $4)
                    """,
                    eval_id,
                    cid,
                    cname,
                    float(pts_neg),
                )


def _planear_sync_tecnicos_default(
    usuarios: List[Dict[str, Any]],
    personal: List[Dict[str, Any]],
) -> Tuple[List[Tuple[int, int]], List[Dict[str, Any]], int]:
    """Calcula vínculos (persona_id, usuario_id) e inserciones faltantes sin duplicados."""
    claimed_user_ids = {int(p["usuario_id"]) for p in personal if p.get("usuario_id") is not None}
    unlinked = [p for p in personal if p.get("usuario_id") is None]
    assigned_pids: set[int] = set()

    vinculos: List[Tuple[int, int]] = []
    # Paso A: Vincular usuarios existentes en kpi_global_personal sin crear duplicados
    for u in usuarios:
        uid = int(u["id"])
        if uid in claimed_user_ids:
            continue
        unom = str(u.get("nombre_completo") or "").strip()
        if not unom:
            continue
        unorm = normalizar_nombre_clave(unom)
        exact = [
            p for p in unlinked
            if int(p["id"]) not in assigned_pids
            and normalizar_nombre_clave(p.get("nombre_completo") or "") == unorm
        ]
        candidato = exact[0] if len(exact) == 1 else None
        if candidato is None:
            fuzzy = [
                p for p in unlinked
                if int(p["id"]) not in assigned_pids
                and _nombre_coincide_inequivocamente(unom, p.get("nombre_completo") or "")
            ]
            if len(fuzzy) == 1:
                candidato = fuzzy[0]
        if candidato is not None:
            pid = int(candidato["id"])
            vinculos.append((pid, uid))
            claimed_user_ids.add(uid)
            assigned_pids.add(pid)

    # Paso B: Insertar técnicos activos que todavía no existían en kpi_global_personal
    inserciones: List[Dict[str, Any]] = []
    n_tecnicos = 0
    for u in usuarios:
        if not _es_rol_tecnico(u.get("rol"), u.get("roles")):
            continue
        n_tecnicos += 1
        uid = int(u["id"])
        if uid in claimed_user_ids:
            continue
        unom = str(u.get("nombre_completo") or u.get("usuario") or f"Técnico {uid}").strip()
        inserciones.append(
            {
                "usuario_id": uid,
                "codigo_empleado": f"TEC-{uid:03d}",
                "nombre_completo": unom,
                "puesto": "Técnico",
            }
        )
        claimed_user_ids.add(uid)

    return vinculos, inserciones, n_tecnicos


async def sincronizar_tecnicos_default_kpi_global_async(conn) -> Dict[str, int]:
    """Sincroniza idempotente todos los usuarios TECNICO activos hacia `kpi_global_personal`."""
    try:
        area_row = await conn.fetchrow(
            "SELECT id FROM kpi_global_areas WHERE LOWER(TRIM(nombre)) = 'servicio' ORDER BY id LIMIT 1"
        )
        if not area_row:
            area_row = await conn.fetchrow(
                """
                INSERT INTO kpi_global_areas (nombre, descripcion, activa)
                VALUES ('Servicio', 'Soporte técnico y mantenimiento en campo', TRUE)
                ON CONFLICT (nombre) DO UPDATE SET activa = TRUE
                RETURNING id
                """
            )
        servicio_area_id = int(area_row["id"]) if area_row else 1

        try:
            u_rows = await conn.fetch(
                """
                SELECT id, COALESCE(usuario, '') AS usuario,
                       COALESCE(nombre_completo, '') AS nombre_completo,
                       COALESCE(rol, '') AS rol,
                       COALESCE(to_jsonb(cat_tecnicos)->>'roles', '') AS roles
                FROM cat_tecnicos
                WHERE COALESCE(activo, TRUE) = TRUE
                ORDER BY id
                """
            )
        except Exception:
            return {"vinculados": 0, "insertados": 0, "total_tecnicos_activos": 0}

        p_rows = await conn.fetch(
            "SELECT id, area_id, codigo_empleado, nombre_completo, puesto, usuario_id, activo FROM kpi_global_personal ORDER BY id"
        )
        usuarios = [dict(r) for r in u_rows]
        personal = [dict(r) for r in p_rows]
        vinculos, inserciones, n_tecnicos = _planear_sync_tecnicos_default(usuarios, personal)

        for pid, uid in vinculos:
            await conn.execute(
                "UPDATE kpi_global_personal SET usuario_id = $1 WHERE id = $2 AND usuario_id IS NULL",
                uid,
                pid,
            )

        for ins in inserciones:
            await conn.execute(
                """
                INSERT INTO kpi_global_personal (
                    area_id, codigo_empleado, nombre_completo, puesto, usuario_id, activo
                )
                VALUES ($1, $2, $3, $4, $5, TRUE)
                ON CONFLICT DO NOTHING
                """,
                servicio_area_id,
                ins["codigo_empleado"],
                ins["nombre_completo"],
                ins["puesto"],
                ins["usuario_id"],
            )

        return {
            "vinculados": len(vinculos),
            "insertados": len(inserciones),
            "total_tecnicos_activos": n_tecnicos,
        }
    except Exception as exc:
        logger.debug("sincronizar_tecnicos_default_kpi_global_async omitido: %s", exc)
        return {"vinculados": 0, "insertados": 0, "total_tecnicos_activos": 0}


def sincronizar_tecnicos_default_kpi_global_sync(conn) -> Dict[str, int]:
    """Versión síncrona psycopg2 de sincronización idempotente de técnicos por default."""
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM kpi_global_areas WHERE LOWER(TRIM(nombre)) = 'servicio' ORDER BY id LIMIT 1")
            row_a = cur.fetchone()
            if not row_a:
                cur.execute(
                    """
                    INSERT INTO kpi_global_areas (nombre, descripcion, activa)
                    VALUES ('Servicio', 'Soporte técnico y mantenimiento en campo', TRUE)
                    ON CONFLICT (nombre) DO UPDATE SET activa = TRUE
                    RETURNING id
                    """
                )
                row_a = cur.fetchone()
            servicio_area_id = int(row_a[0]) if row_a else 1

            try:
                cur.execute(
                    """
                    SELECT id, COALESCE(usuario, '') AS usuario,
                           COALESCE(nombre_completo, '') AS nombre_completo,
                           COALESCE(rol, '') AS rol,
                           COALESCE(to_jsonb(cat_tecnicos)->>'roles', '') AS roles
                    FROM cat_tecnicos
                    WHERE COALESCE(activo, TRUE) = TRUE
                    ORDER BY id
                    """
                )
                u_cols = [d[0] for d in cur.description]
                usuarios = [dict(zip(u_cols, r)) for r in cur.fetchall()]
            except Exception:
                return {"vinculados": 0, "insertados": 0, "total_tecnicos_activos": 0}

            cur.execute(
                "SELECT id, area_id, codigo_empleado, nombre_completo, puesto, usuario_id, activo FROM kpi_global_personal ORDER BY id"
            )
            p_cols = [d[0] for d in cur.description]
            personal = [dict(zip(p_cols, r)) for r in cur.fetchall()]

            vinculos, inserciones, n_tecnicos = _planear_sync_tecnicos_default(usuarios, personal)
            for pid, uid in vinculos:
                cur.execute(
                    "UPDATE kpi_global_personal SET usuario_id = %s WHERE id = %s AND usuario_id IS NULL",
                    (uid, pid),
                )
            for ins in inserciones:
                cur.execute(
                    """
                    INSERT INTO kpi_global_personal (
                        area_id, codigo_empleado, nombre_completo, puesto, usuario_id, activo
                    )
                    VALUES (%s, %s, %s, %s, %s, TRUE)
                    ON CONFLICT DO NOTHING
                    """,
                    (
                        servicio_area_id,
                        ins["codigo_empleado"],
                        ins["nombre_completo"],
                        ins["puesto"],
                        ins["usuario_id"],
                    ),
                )
            return {
                "vinculados": len(vinculos),
                "insertados": len(inserciones),
                "total_tecnicos_activos": n_tecnicos,
            }
    except Exception as exc:
        logger.debug("sincronizar_tecnicos_default_kpi_global_sync omitido: %s", exc)
        return {"vinculados": 0, "insertados": 0, "total_tecnicos_activos": 0}


def sincronizar_tecnicos_default_kpi_global(conn):
    """Ejecuta sincronización idempotente (retorna corrutina en asyncpg o dict en psycopg2)."""
    if hasattr(conn, "fetch") and hasattr(conn, "fetchrow"):
        return sincronizar_tecnicos_default_kpi_global_async(conn)
    return sincronizar_tecnicos_default_kpi_global_sync(conn)


async def asegurar_tablas_kpi_global_async(conn) -> None:
    """Crea tablas `kpi_global_*` e índices, ejecuta seed inicial y sincroniza técnicos."""
    for ddl in KPI_GLOBAL_DDL_STATEMENTS:
        await conn.execute(ddl)
    count_areas = await conn.fetchval("SELECT COUNT(*) FROM kpi_global_areas")
    if int(count_areas or 0) == 0:
        await _ejecutar_seed_inicial_async(conn)
    await sincronizar_tecnicos_default_kpi_global_async(conn)


def _ejecutar_seed_inicial_sync(cur) -> None:
    area_map: Dict[str, int] = {}
    for area in SEED_AREAS:
        cur.execute(
            """
            INSERT INTO kpi_global_areas (nombre, descripcion, activa)
            VALUES (%s, %s, %s)
            ON CONFLICT (nombre) DO UPDATE SET nombre = EXCLUDED.nombre
            RETURNING id
            """,
            (area["nombre"], area["descripcion"], bool(area["activa"])),
        )
        area_map[area["nombre"]] = int(cur.fetchone()[0])

    emp_map: Dict[str, int] = {}
    for emp in SEED_PERSONAL:
        cur.execute(
            """
            INSERT INTO kpi_global_personal (area_id, codigo_empleado, nombre_completo, puesto, activo)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (codigo_empleado) DO UPDATE SET nombre_completo = EXCLUDED.nombre_completo
            RETURNING id
            """,
            (area_map[emp["area"]], emp["codigo_empleado"], emp["nombre_completo"], emp["puesto"], bool(emp["activo"])),
        )
        emp_map[emp["codigo_empleado"]] = int(cur.fetchone()[0])

    kpi_map: Dict[str, int] = {}
    for k in SEED_KPIS:
        cur.execute(
            """
            INSERT INTO kpi_global_kpis (
                area_id, codigo, nombre, descripcion, tipo_medicion, unidad,
                direccion, peso_porcentaje, meta_objetivo, umbral_amarillo, activo
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (area_id, codigo) DO UPDATE SET nombre = EXCLUDED.nombre
            RETURNING id
            """,
            (
                area_map[k["area"]],
                k["codigo"],
                k["nombre"],
                k["descripcion"],
                k["tipo_medicion"],
                k["unidad"],
                k["direccion"],
                float(k["peso_porcentaje"]),
                float(k["meta_objetivo"]),
                float(k["umbral_amarillo"]),
                bool(k["activo"]),
            ),
        )
        kpi_map[k["codigo"]] = int(cur.fetchone()[0])

    crit_map: Dict[Tuple[int, str], int] = {}
    for c in SEED_CRITERIOS:
        kid = kpi_map[c["kpi_codigo"]]
        cur.execute(
            "SELECT id FROM kpi_global_criterios WHERE kpi_id = %s AND LOWER(nombre_criterio) = LOWER(%s) LIMIT 1",
            (kid, c["nombre_criterio"]),
        )
        ex = cur.fetchone()
        if ex:
            crit_map[(kid, c["nombre_criterio"])] = int(ex[0])
        else:
            cur.execute(
                """
                INSERT INTO kpi_global_criterios (kpi_id, nombre_criterio, puntos_maximos, es_penalizacion, activo)
                VALUES (%s, %s, %s, %s, %s)
                RETURNING id
                """,
                (kid, c["nombre_criterio"], float(c["puntos_maximos"]), bool(c["es_penalizacion"]), bool(c["activo"])),
            )
            crit_map[(kid, c["nombre_criterio"])] = int(cur.fetchone()[0])

    for reg in SEED_EVALUACIONES_HISTORICAS:
        kid = kpi_map[reg["kpi_codigo"]]
        eid = emp_map[reg["codigo_empleado"]]
        aid = area_map[reg["area"]]
        cur.execute("SELECT id FROM kpi_global_evaluaciones WHERE seed_ref = %s LIMIT 1", (reg["seed_ref"],))
        if cur.fetchone():
            continue
        cur.execute(
            """
            INSERT INTO kpi_global_evaluaciones (
                area_id, empleado_id, kpi_id, anio, mes, fecha_evento,
                referencia_externa, valor_objetivo, valor_real, puntaje_normalizado,
                comentario, evaluado_por_nombre, evaluado_por_rol, seed_ref
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, 100.0, %s, %s, %s, %s, 'ADMIN', %s)
            RETURNING id
            """,
            (
                aid,
                eid,
                kid,
                int(reg["anio"]),
                int(reg["mes"]),
                reg["fecha_evento"],
                reg["referencia_externa"],
                float(reg["puntaje_normalizado"]),
                float(reg["puntaje_normalizado"]),
                reg["comentario"],
                reg["evaluado_por_nombre"],
                reg["seed_ref"],
            ),
        )
        eval_id = int(cur.fetchone()[0])
        for cname, pts_neg in reg.get("faltas", []):
            cid = crit_map.get((kid, cname))
            if cid:
                cur.execute(
                    """
                    INSERT INTO kpi_global_evaluacion_detalle (
                        evaluacion_id, criterio_id, criterio_nombre, puntaje_obtenido
                    )
                    VALUES (%s, %s, %s, %s)
                    """,
                    (eval_id, cid, cname, float(pts_neg)),
                )


def asegurar_tablas_kpi_global_sync(conn) -> None:
    """Versión síncrona psycopg2 del DDL + seed inicial idempotente + sync técnicos."""
    with conn.cursor() as cur:
        for ddl in KPI_GLOBAL_DDL_STATEMENTS:
            cur.execute(ddl)
        cur.execute("SELECT COUNT(*) FROM kpi_global_areas")
        total = int((cur.fetchone() or [0])[0] or 0)
        if total == 0:
            _ejecutar_seed_inicial_sync(cur)
    sincronizar_tecnicos_default_kpi_global_sync(conn)


# ---------------------------------------------------------------------------
# Repositorio Desktop Portable (API Render Keep-Alive + fallback PostgreSQL)
# ---------------------------------------------------------------------------
class KpiGlobalDesktopRepo:
    """Consume `/api/kpi-global/*` vía HTTP Keep-Alive o PostgreSQL directo si aplica."""

    def __init__(self, db_conn=None, api=None) -> None:
        self._db = db_conn
        self._api = api
        self._schema_ready = False

    def _has_jwt(self) -> bool:
        try:
            from auth.session_context import session
            return bool(getattr(session, "jwt_token", None))
        except Exception:
            return False

    def _get_api(self):
        if self._api is not None:
            return self._api
        from services.api_client import api_client
        return api_client

    def _raise_api_error(self, resp) -> None:
        detail = ""
        try:
            data = resp.json()
            detail = str(data.get("detail") or data.get("message") or "")
        except Exception:
            detail = (resp.text or "")[:200]
        if resp.status_code == 403:
            raise PermissionError(detail or "Acceso denegado a KPI Global.")
        if resp.status_code == 400:
            raise ValueError(detail or "Datos inválidos.")
        raise RuntimeError(f"HTTP {resp.status_code}: {detail or 'Error en servidor'}")

    def _get_pg_conn(self):
        if self._db is None:
            from database.connection import db_pool
            self._db = db_pool
        try:
            conn = self._db.get_connection()
            if not self._schema_ready:
                conn.autocommit = True
                asegurar_tablas_kpi_global_sync(conn)
                conn.autocommit = False
                self._schema_ready = True
            return conn
        except Exception:
            return None

    def _put_pg_conn(self, conn) -> None:
        if conn is not None and self._db is not None:
            try:
                self._db.release_connection(conn)
            except Exception:
                pass

    def _actor_meta(self) -> Tuple[Optional[int], str, str]:
        try:
            from auth.session_context import session
            return (
                session.user_id,
                str(session.nombre_completo or session.username or "Administrador"),
                str(session.role or "").upper(),
            )
        except Exception:
            return (None, "Administrador", "ADMIN")

    def obtener_config(self) -> Dict[str, Any]:
        if self._has_jwt() or self._api is not None:
            resp = self._get_api().get("/api/kpi-global/config")
            if resp.status_code == 200:
                return resp.json()
            self._raise_api_error(resp)

        conn = self._get_pg_conn()
        if conn is None:
            raise RuntimeError("Sin sesión API ni conexión a PostgreSQL.")
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT id, nombre, descripcion, activa FROM kpi_global_areas ORDER BY id")
                areas = [dict(zip([d[0] for d in cur.description], r)) for r in cur.fetchall()]
                cur.execute("SELECT id, area_id, codigo_empleado, nombre_completo, puesto, usuario_id, activo FROM kpi_global_personal ORDER BY nombre_completo")
                personal = [dict(zip([d[0] for d in cur.description], r)) for r in cur.fetchall()]
                cur.execute("SELECT id, area_id, codigo, nombre, descripcion, tipo_medicion, unidad, direccion, peso_porcentaje, meta_objetivo, umbral_amarillo, activo FROM kpi_global_kpis ORDER BY id")
                kpis = [dict(zip([d[0] for d in cur.description], r)) for r in cur.fetchall()]
                cur.execute("SELECT id, kpi_id, nombre_criterio, puntos_maximos, es_penalizacion, activo FROM kpi_global_criterios ORDER BY id")
                criterios = [dict(zip([d[0] for d in cur.description], r)) for r in cur.fetchall()]
                cur.execute("SELECT DISTINCT anio, mes FROM kpi_global_evaluaciones ORDER BY anio DESC, mes DESC")
                periodos = [f"{int(r[0]):04d}-{int(r[1]):02d}" for r in cur.fetchall()]
                usuarios_pesa: List[Dict[str, Any]] = []
                try:
                    cur.execute(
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
                    for uid, usr, unom, urol, uroles in cur.fetchall():
                        usuarios_pesa.append(
                            {
                                "id": int(uid),
                                "usuario": usr,
                                "nombre_completo": unom,
                                "rol": urol,
                                "roles": uroles,
                                "es_tecnico": _es_rol_tecnico(urol, uroles),
                            }
                        )
                except Exception:
                    usuarios_pesa = []

            crit_by_kpi: Dict[int, List[Dict[str, Any]]] = {}
            for c in criterios:
                crit_by_kpi.setdefault(int(c["kpi_id"]), []).append(c)
            for k in kpis:
                k["criterios"] = crit_by_kpi.get(int(k["id"]), [])

            now = ahora_mexico_naive()
            cur_p = f"{now.year:04d}-{now.month:02d}"
            if cur_p not in periodos:
                periodos.insert(0, cur_p)

            _, _, rol = self._actor_meta()
            is_admin = rol in ("ADMIN", "ADMINISTRADOR", "SUPERADMIN", "JEFE", "GERENTE")
            return {
                "areas": areas,
                "personal": personal,
                "kpis": kpis,
                "usuarios_pesa": usuarios_pesa,
                "periodos_disponibles": periodos,
                "permisos": {"puede_configurar": is_admin, "puede_eliminar": is_admin, "rol": rol},
            }
        finally:
            self._put_pg_conn(conn)

    def _cargar_calidad_pdf_pg(self, cur) -> Dict[str, Dict[str, Any]]:
        try:
            cur.execute(
                """
                SELECT a.tecnico_id,
                       COALESCE(NULLIF(TRIM(a.tecnico_nombre), ''), '') AS tec,
                       COALESCE(NULLIF(TRIM(t.nombre_completo), ''), '') AS tec_cat,
                       a.estatus_auditoria
                FROM auditoria_pdf_kpi a
                LEFT JOIN cat_tecnicos t ON t.id = a.tecnico_id
                WHERE COALESCE(a.es_entrenamiento, FALSE) = FALSE
                  AND a.estatus_auditoria IN ('BIEN', 'CON_FALLAS')
                """
            )
            buckets: Dict[str, Dict[str, int]] = {}
            for tid, tec, tec_cat, est in cur.fetchall():
                is_bien = str(est).upper() == "BIEN"
                keys: set[str] = set()
                if tid is not None:
                    keys.add(f"uid:{int(tid)}")
                for raw_n in (tec, tec_cat):
                    nk = normalizar_nombre_clave(raw_n)
                    if nk:
                        keys.add(nk)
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
        except Exception:
            return {}

    def obtener_resumen(
        self,
        *,
        anio: Optional[int] = None,
        mes: Optional[int] = None,
        area_id: Optional[int] = None,
        q: str = "",
    ) -> Dict[str, Any]:
        if self._has_jwt() or self._api is not None:
            params: Dict[str, Any] = {}
            if anio is not None and mes is not None:
                params["anio"] = int(anio)
                params["mes"] = int(mes)
            if area_id is not None:
                params["area_id"] = int(area_id)
            if q:
                params["q"] = q
            resp = self._get_api().get("/api/kpi-global/resumen", params=params)
            if resp.status_code == 200:
                return resp.json()
            self._raise_api_error(resp)

        cfg = self.obtener_config()
        conn = self._get_pg_conn()
        if conn is None:
            raise RuntimeError("Sin conexión a PostgreSQL.")
        try:
            with conn.cursor() as cur:
                sql = """
                    SELECT id, area_id, empleado_id, kpi_id, anio, mes, fecha_evento,
                           referencia_externa, valor_objetivo, valor_real, puntaje_normalizado,
                           comentario, evaluado_por_id, evaluado_por_nombre, evaluado_por_rol
                    FROM kpi_global_evaluaciones
                    WHERE 1=1
                """
                args: List[Any] = []
                if anio is not None and mes is not None:
                    sql += " AND anio = %s AND mes = %s"
                    args.extend([int(anio), int(mes)])
                if area_id is not None:
                    sql += " AND area_id = %s"
                    args.append(int(area_id))
                cur.execute(sql + " ORDER BY fecha_evento DESC, id DESC", args)
                cols = [d[0] for d in cur.description]
                evals = [dict(zip(cols, r)) for r in cur.fetchall()]

                cur.execute("SELECT evaluacion_id, criterio_id, criterio_nombre, puntaje_obtenido FROM kpi_global_evaluacion_detalle")
                dcols = [d[0] for d in cur.description]
                detalles = [dict(zip(dcols, r)) for r in cur.fetchall()]
                calidad_map = self._cargar_calidad_pdf_pg(cur)

            res = calcular_resumen_kpi_global(
                evaluaciones=evals,
                personal=cfg["personal"],
                kpis=cfg["kpis"],
                areas=cfg["areas"],
                detalles_faltas=detalles,
                calidad_pdf_map=calidad_map,
            )
            if q.strip():
                qn = normalizar_nombre_clave(q)
                res["ranking"] = [
                    r for r in res["ranking"]
                    if qn in normalizar_nombre_clave(r["nombre_completo"])
                    or qn in normalizar_nombre_clave(r["puesto"])
                    or qn in normalizar_nombre_clave(r["area"])
                ]
            return res
        finally:
            self._put_pg_conn(conn)

    def listar_evaluaciones(
        self,
        *,
        anio: Optional[int] = None,
        mes: Optional[int] = None,
        area_id: Optional[int] = None,
        empleado_id: Optional[int] = None,
        kpi_id: Optional[int] = None,
        q: str = "",
        page: int = 1,
        limit: int = 35,
    ) -> Dict[str, Any]:
        eff_limit = max(1, min(35, int(limit or 35)))
        if self._has_jwt() or self._api is not None:
            params: Dict[str, Any] = {"page": int(page), "limit": eff_limit}
            if anio is not None and mes is not None:
                params["anio"] = int(anio)
                params["mes"] = int(mes)
            if area_id is not None:
                params["area_id"] = int(area_id)
            if empleado_id is not None:
                params["empleado_id"] = int(empleado_id)
            if kpi_id is not None:
                params["kpi_id"] = int(kpi_id)
            if q:
                params["q"] = q
            resp = self._get_api().get("/api/kpi-global/evaluaciones", params=params)
            if resp.status_code == 200:
                return resp.json()
            self._raise_api_error(resp)

        conn = self._get_pg_conn()
        if conn is None:
            raise RuntimeError("Sin conexión a PostgreSQL.")
        try:
            with conn.cursor() as cur:
                where = "WHERE 1=1"
                args: List[Any] = []
                if anio is not None and mes is not None:
                    where += " AND e.anio = %s AND e.mes = %s"
                    args.extend([int(anio), int(mes)])
                if area_id is not None:
                    where += " AND e.area_id = %s"
                    args.append(int(area_id))
                if empleado_id is not None:
                    where += " AND e.empleado_id = %s"
                    args.append(int(empleado_id))
                if kpi_id is not None:
                    where += " AND e.kpi_id = %s"
                    args.append(int(kpi_id))
                if q.strip():
                    where += " AND (LOWER(p.nombre_completo) LIKE %s OR LOWER(COALESCE(e.referencia_externa,'')) LIKE %s OR LOWER(COALESCE(e.comentario,'')) LIKE %s)"
                    pat = f"%{q.strip().lower()}%"
                    args.extend([pat, pat, pat])

                cur.execute(
                    f"""
                    SELECT e.id, e.area_id, a.nombre AS area_nombre, e.empleado_id,
                           p.nombre_completo AS empleado_nombre, e.kpi_id, k.codigo AS kpi_codigo,
                           k.nombre AS kpi_nombre, e.anio, e.mes, e.fecha_evento,
                           e.referencia_externa, e.puntaje_normalizado, e.comentario,
                           e.evaluado_por_nombre, e.evaluado_por_rol,
                           COALESCE(NULLIF(TRIM(e.origen), ''), 'MANUAL') AS origen
                    FROM kpi_global_evaluaciones e
                    JOIN kpi_global_areas a ON a.id = e.area_id
                    JOIN kpi_global_personal p ON p.id = e.empleado_id
                    JOIN kpi_global_kpis k ON k.id = e.kpi_id
                    {where}
                    ORDER BY e.fecha_evento DESC, e.id DESC
                    """,
                    args,
                )
                cols = [d[0] for d in cur.description]
                rows = [dict(zip(cols, r)) for r in cur.fetchall()]
                cur.execute("SELECT evaluacion_id, criterio_id FROM kpi_global_evaluacion_detalle")
                det_map: Dict[int, List[int]] = {}
                for ev_id, cid in cur.fetchall():
                    det_map.setdefault(int(ev_id), []).append(int(cid))
                for r in rows:
                    r["criterios_ids"] = det_map.get(int(r["id"]), [])

            total = len(rows)
            total_pages = max(1, (total + eff_limit - 1) // eff_limit)
            eff_page = max(1, min(int(page or 1), total_pages))
            start = (eff_page - 1) * eff_limit
            return {
                "items": rows[start : start + eff_limit],
                "total": total,
                "page": eff_page,
                "limit": eff_limit,
                "total_pages": total_pages,
            }
        finally:
            self._put_pg_conn(conn)

    def crear_evaluacion(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        if self._has_jwt() or self._api is not None:
            resp = self._get_api().post("/api/kpi-global/evaluaciones", json_body=payload)
            if resp.status_code in (200, 201):
                return resp.json()
            self._raise_api_error(resp)
        raise RuntimeError("La captura directa requiere sesión HTTP autenticada.")

    def actualizar_evaluacion(self, eval_id: int, payload: Dict[str, Any]) -> Dict[str, Any]:
        if self._has_jwt() or self._api is not None:
            resp = self._get_api().put(f"/api/kpi-global/evaluaciones/{int(eval_id)}", json_body=payload)
            if resp.status_code == 200:
                return resp.json()
            self._raise_api_error(resp)
        raise RuntimeError("La edición requiere sesión HTTP autenticada.")

    def eliminar_evaluacion(self, eval_id: Any) -> Dict[str, Any]:
        eid_str = str(eval_id or "").strip()
        if self._has_jwt() or self._api is not None:
            resp = self._get_api().delete(f"/api/kpi-global/evaluaciones/{eid_str}")
            if resp.status_code == 200:
                return resp.json()
            self._raise_api_error(resp)
        conn = self._get_pg_conn()
        if conn is None:
            raise RuntimeError("La eliminación requiere sesión HTTP autenticada.")
        try:
            with conn.cursor() as cur:
                if eid_str.isdigit():
                    cur.execute("DELETE FROM kpi_global_evaluaciones WHERE id = %s", (int(eid_str),))
                conn.commit()
            return {"ok": True, "deleted_id": eid_str, "already_deleted": False}
        finally:
            self._put_pg_conn(conn)

    def guardar_config(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        if self._has_jwt() or self._api is not None:
            resp = self._get_api().put("/api/kpi-global/config", json_body=payload)
            if resp.status_code == 200:
                return resp.json()
            self._raise_api_error(resp)
        raise RuntimeError("Guardar configuración requiere sesión HTTP autenticada.")

    def crear_area(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        if self._has_jwt() or self._api is not None:
            resp = self._get_api().post("/api/kpi-global/areas", json_body=payload)
            if resp.status_code in (200, 201):
                return resp.json()
            self._raise_api_error(resp)
        raise RuntimeError("Gestionar áreas requiere sesión HTTP autenticada.")

    def actualizar_area(self, area_id: int, payload: Dict[str, Any]) -> Dict[str, Any]:
        if self._has_jwt() or self._api is not None:
            resp = self._get_api().put(f"/api/kpi-global/areas/{int(area_id)}", json_body=payload)
            if resp.status_code == 200:
                return resp.json()
            self._raise_api_error(resp)
        raise RuntimeError("Gestionar áreas requiere sesión HTTP autenticada.")

    def eliminar_area(self, area_id: int, reasignar_a_area_id: Optional[int] = None) -> Dict[str, Any]:
        if self._has_jwt() or self._api is not None:
            params = {"reasignar_a_area_id": int(reasignar_a_area_id)} if reasignar_a_area_id is not None else None
            resp = self._get_api().delete(f"/api/kpi-global/areas/{int(area_id)}", params=params)
            if resp.status_code == 200:
                return resp.json()
            self._raise_api_error(resp)
        raise RuntimeError("Gestionar áreas requiere sesión HTTP autenticada.")

    def guardar_personal(self, payload: Dict[str, Any], empleado_id: Optional[int] = None) -> Dict[str, Any]:
        if self._has_jwt() or self._api is not None:
            if empleado_id is not None:
                resp = self._get_api().put(f"/api/kpi-global/personal/{int(empleado_id)}", json_body=payload)
            else:
                resp = self._get_api().post("/api/kpi-global/personal", json_body=payload)
            if resp.status_code in (200, 201):
                return resp.json()
            self._raise_api_error(resp)
        raise RuntimeError("Gestionar personal requiere sesión HTTP autenticada.")

    def eliminar_personal(self, empleado_id: int) -> Dict[str, Any]:
        if self._has_jwt() or self._api is not None:
            resp = self._get_api().delete(f"/api/kpi-global/personal/{int(empleado_id)}")
            if resp.status_code == 200:
                return resp.json()
            self._raise_api_error(resp)
        raise RuntimeError("Gestionar personal requiere sesión HTTP autenticada.")

    def sincronizar_tecnicos(self) -> Dict[str, Any]:
        if self._has_jwt() or self._api is not None:
            resp = self._get_api().post("/api/kpi-global/personal/sincronizar-tecnicos", json_body={})
            if resp.status_code == 200:
                return resp.json()
            self._raise_api_error(resp)
        conn = self._get_pg_conn()
        if conn is None:
            raise RuntimeError("Sin sesión API ni conexión PostgreSQL.")
        try:
            conn.autocommit = True
            sync = sincronizar_tecnicos_default_kpi_global_sync(conn)
            conn.autocommit = False
            return {"ok": True, "sync": sync, "config": self.obtener_config()}
        finally:
            self._put_pg_conn(conn)

    def descargar_pdf_bytes(
        self,
        *,
        anio: Optional[int] = None,
        mes: Optional[int] = None,
        area_id: Optional[int] = None,
    ) -> bytes:
        if self._has_jwt() or self._api is not None:
            params: Dict[str, Any] = {}
            if anio is not None and mes is not None:
                params["anio"] = int(anio)
                params["mes"] = int(mes)
            if area_id is not None:
                params["area_id"] = int(area_id)
            resp = self._get_api().get("/api/kpi-global/exportar/pdf", params=params)
            if resp.status_code == 200:
                return resp.content
            self._raise_api_error(resp)
        from kpi_global_pdf import generar_pdf_kpi_global
        res = self.obtener_resumen(anio=anio, mes=mes, area_id=area_id)
        ev = self.listar_evaluaciones(anio=anio, mes=mes, area_id=area_id, page=1, limit=35).get("items", [])
        p_lbl = f"{anio:04d}-{mes:02d}" if (anio and mes) else "Todos los periodos"
        return generar_pdf_kpi_global(res, ev, p_lbl, "Todas" if not area_id else f"Área #{area_id}")

    def descargar_excel_bytes(
        self,
        *,
        anio: Optional[int] = None,
        mes: Optional[int] = None,
        area_id: Optional[int] = None,
    ) -> bytes:
        if self._has_jwt() or self._api is not None:
            params: Dict[str, Any] = {}
            if anio is not None and mes is not None:
                params["anio"] = int(anio)
                params["mes"] = int(mes)
            if area_id is not None:
                params["area_id"] = int(area_id)
            resp = self._get_api().get("/api/kpi-global/exportar/excel", params=params)
            if resp.status_code == 200:
                return resp.content
            self._raise_api_error(resp)
        from kpi_global_pdf import generar_excel_kpi_global
        res = self.obtener_resumen(anio=anio, mes=mes, area_id=area_id)
        ev = self.listar_evaluaciones(anio=anio, mes=mes, area_id=area_id, page=1, limit=35).get("items", [])
        p_lbl = f"{anio:04d}-{mes:02d}" if (anio and mes) else "Todos los periodos"
        return generar_excel_kpi_global(res, ev, p_lbl, "Todas" if not area_id else f"Área #{area_id}")
