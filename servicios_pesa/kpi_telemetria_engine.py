# -*- coding: utf-8 -*-
"""
kpi_telemetria_engine.py — Motor de Telemetría Automática ERP + Fórmulas Reales (3 Pilares)
para KPI Global Empresarial (Básculas PESA).

Características:
  - 100% Python puro (sin dependencias de PyQt6 ni matplotlib; apto para FastAPI/Render y Desktop).
  - Compatible con PostgreSQL (`asyncpg` / `psycopg2`) y SQLite (`sqlite3` / adaptador async en pruebas).
  - Calcula automáticamente indicadores desde tablas reales del ERP:
      * `ordenes_servicio` (excluyendo SIEMPRE Modo Entrenamiento `es_entrenamiento = TRUE` / `ENT-*`)
      * `auditoria_pdf_kpi` (Calidad PDF al primer intento BIEN vs CON_FALLAS)
      * `informes_servicio` (Informes de Ajuste aprobados sin corrección pendiente)
      * `control_recepcion` y `recepcion_descargas` (Facturación, Cert. B&S, Gestión documental)
      * `kpi_global_excepciones_erp` (Folios justificados por Admin/Delegado)
  - Regla anti-injusticia (`sin_muestra`): denominador == 0 => excluye indicador sin dividir entre 0
    ni penalizar al colaborador, redistribuyendo proporcionalmente el peso entre datos reales.
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
from datetime import date, datetime
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from services.control_recepcion_service import (
    calcular_certificado_bs,
    normalizar_factura_estatus,
    parsear_timestamp_mexico_naive,
    requiere_certificado_bs,
)
from services.kpi_global_service import (
    _nombre_coincide_inequivocamente,
    ahora_mexico_naive,
    normalizar_nombre_clave,
)

logger = logging.getLogger("kpi_telemetria_engine")

# ---------------------------------------------------------------------------
# Catálogo Oficial de Telemetría Automática ERP
# ---------------------------------------------------------------------------

CATALOGO_TELEMETRIA_ERP: Dict[str, Dict[str, Any]] = {
    "OS_CUMPLIMIENTO_CIERRE": {
        "clave": "OS_CUMPLIMIENTO_CIERRE",
        "nombre": "Cumplimiento y Cierre de OS",
        "categoria": "Operación Campo",
        "unidad": "%",
        "meta_default": 95.0,
        "direccion": "MAYOR_MEJOR",
        "formula_texto": "(OS cerradas / OS activas asignadas) × 100",
        "descripcion": "Porcentaje de Órdenes de Servicio asignadas que fueron cerradas y firmadas (excluye canceladas y entrenamiento).",
    },
    "CALIDAD_PDF_PRIMER_INTENTO": {
        "clave": "CALIDAD_PDF_PRIMER_INTENTO",
        "nombre": "Calidad PDF al 1.er Intento",
        "categoria": "Calidad Documental",
        "unidad": "%",
        "meta_default": 95.0,
        "direccion": "MAYOR_MEJOR",
        "formula_texto": "(PDFs BIEN / (BIEN + CON_FALLAS)) × 100",
        "descripcion": "Porcentaje de PDFs auditados aprobados a la primera sin devoluciones ni fallas.",
    },
    "SLA_ENVIO_CLIENTE_30M": {
        "clave": "SLA_ENVIO_CLIENTE_30M",
        "nombre": "Envío al Cliente en SLA (≤ 35 min / día)",
        "categoria": "Servicio al Cliente",
        "unidad": "%",
        "meta_default": 95.0,
        "direccion": "MAYOR_MEJOR",
        "formula_texto": "(OS concluidas enviadas oportunas / OS concluidas) × 100",
        "descripcion": "Órdenes cerradas enviadas al cliente dentro de la ventana SLA posterior a la firma.",
    },
    "CICLO_FIRMA_MISMO_DIA": {
        "clave": "CICLO_FIRMA_MISMO_DIA",
        "nombre": "Ciclo Atención y Firma Oportuna",
        "categoria": "Oportunidad",
        "unidad": "%",
        "meta_default": 90.0,
        "direccion": "MAYOR_MEJOR",
        "formula_texto": "(OS firmadas ≤ 1 día / Total OS activas) × 100",
        "descripcion": "Órdenes firmadas el mismo día o al día siguiente de su creación.",
    },
    "INFORMES_AJUSTE_APROBADOS": {
        "clave": "INFORMES_AJUSTE_APROBADOS",
        "nombre": "Informes de Ajuste Aprobados",
        "categoria": "Metrología",
        "unidad": "%",
        "meta_default": 95.0,
        "direccion": "MAYOR_MEJOR",
        "formula_texto": "(Informes APROBADO sin corrección / Total Informes) × 100",
        "descripcion": "Informes de Ajuste del periodo aprobados sin reapertura ni nota de corrección.",
    },
    "RECEPCION_FACTURACION_TIEMPO": {
        "clave": "RECEPCION_FACTURACION_TIEMPO",
        "nombre": "Facturación Gestionada en Recepción",
        "categoria": "Recepción",
        "unidad": "%",
        "meta_default": 95.0,
        "direccion": "MAYOR_MEJOR",
        "formula_texto": "(Grupos concluidos facturados / Grupos concluidos facturables) × 100",
        "descripcion": "Órdenes o lotes cerrados cuyo estatus de Factura ya fue gestionado (distinto de Pendiente).",
    },
    "RECEPCION_CERT_BS_TIEMPO": {
        "clave": "RECEPCION_CERT_BS_TIEMPO",
        "nombre": "Control de Certificados B&S (CCA/DVE)",
        "categoria": "Recepción",
        "unidad": "%",
        "meta_default": 95.0,
        "direccion": "MAYOR_MEJOR",
        "formula_texto": "(Servicios B&S atendidos / Servicios que requieren B&S) × 100",
        "descripcion": "Servicios con calibración/inspección que ya tienen certificado CCA/DVE anotado o entregado.",
    },
    "RECEPCION_GESTION_DOCUMENTAL": {
        "clave": "RECEPCION_GESTION_DOCUMENTAL",
        "nombre": "Confirmación y Trazabilidad Documental",
        "categoria": "Recepción",
        "unidad": "%",
        "meta_default": 95.0,
        "direccion": "MAYOR_MEJOR",
        "formula_texto": "(Grupos con Confirmación OS o PDF descargado / Grupos cerrados) × 100",
        "descripcion": "Grupos cerrados con confirmación operativa y trazabilidad documental de descarga/escaneo.",
    },
}

_MESES_CORTO = (
    "Ene", "Feb", "Mar", "Abr", "May", "Jun",
    "Jul", "Ago", "Sep", "Oct", "Nov", "Dic",
)

_CERRADAS_ESTADOS = frozenset({
    "CERRADO", "CERRADA", "COMPLETADA", "COMPLETADA_DIGITAL",
    "COMPLETADA_FISICA", "ESCANEADA", "FIRMADA", "TERMINADA", "FINALIZADA",
})
_CANCELADAS_ESTADOS = frozenset({
    "CANCELADA", "CANCELADO", "NO_UTILIZADA", "ELIMINADA", "ELIMINADO",
})


# ---------------------------------------------------------------------------
# Perfiles de 3 Pilares por Puesto (Operativo vs Administrativo/Comercial)
# ---------------------------------------------------------------------------

def es_puesto_recepcion(nombre_puesto: str, area: str = "") -> bool:
    txt = normalizar_nombre_clave(f"{nombre_puesto} {area}")
    return any(tok in txt for tok in ("recepcion", "facturac"))


def es_puesto_operativo_erp(nombre_puesto: str, area: str = "") -> bool:
    """True para puestos cuya operación diaria vive en OS / PDF / Informes / Recepción ERP."""
    txt = normalizar_nombre_clave(f"{nombre_puesto} {area}")
    if any(tok in txt for tok in (
        "programador", "ventas", "compras", "contabilidad", "recursos humanos",
        "direccion general", "gerencia administrativa", "jefe administrativo",
        "transporte",
    )):
        return False
    return any(tok in txt for tok in (
        "tecnico", "calibrac", "auxiliar", "inspector", "servicio",
        "operaciones", "recepcion", "facturac", "logistica",
    ))


def pesos_pilares_default_puesto(nombre_puesto: str, area: str = "") -> Tuple[float, float, float]:
    """Retorna `(peso_erp, peso_numerico, peso_competencias)` sumando 100.0."""
    p_low = normalizar_nombre_clave(nombre_puesto)
    if "transporte" in p_low:
        return (0.0, 70.0, 30.0)
    if es_puesto_operativo_erp(nombre_puesto, area):
        return (50.0, 30.0, 20.0)
    return (0.0, 60.0, 40.0)


def inferir_claves_telemetria_puesto(nombre_puesto: str, area: str = "") -> List[str]:
    """Determina las claves `AUTO_ERP` por defecto según el perfil real del puesto."""
    if es_puesto_recepcion(nombre_puesto, area):
        return [
            "RECEPCION_FACTURACION_TIEMPO",
            "RECEPCION_CERT_BS_TIEMPO",
            "RECEPCION_GESTION_DOCUMENTAL",
        ]
    if es_puesto_operativo_erp(nombre_puesto, area):
        return [
            "OS_CUMPLIMIENTO_CIERRE",
            "CALIDAD_PDF_PRIMER_INTENTO",
            "SLA_ENVIO_CLIENTE_30M",
            "CICLO_FIRMA_MISMO_DIA",
            "INFORMES_AJUSTE_APROBADOS",
        ]
    return []


def extraer_claves_telemetria_de_ramas(
    ramas: Sequence[Mapping[str, Any]],
    nombre_puesto: str = "",
    area: str = "",
    *,
    peso_pilar_erp: float = 50.0,
) -> List[str]:
    """Extrae claves explícitas configuradas en criterios `AUTO_ERP`, o infiere según el puesto."""
    claves: List[str] = []
    for rm in ramas or []:
        if not rm.get("activo", True):
            continue
        for cr in rm.get("criterios") or []:
            if not cr.get("activo", True):
                continue
            tm = str(cr.get("tipo_medicion") or "COMPETENCIA_NR").strip().upper()
            clv = str(cr.get("clave_telemetria") or "").strip().upper()
            if tm == "AUTO_ERP" and clv in CATALOGO_TELEMETRIA_ERP and clv not in claves:
                claves.append(clv)
    if claves:
        return claves
    if float(peso_pilar_erp or 0.0) <= 0.0:
        return []
    return inferir_claves_telemetria_puesto(nombre_puesto, area)


# ---------------------------------------------------------------------------
# Motor Matemático Puro (Real vs Meta + Consolidado de 3 Pilares)
# ---------------------------------------------------------------------------

def calcular_semaforo_ejecutivo(porcentaje: Optional[float]) -> str:
    if porcentaje is None:
        return "SIN_DATOS"
    val = float(porcentaje)
    if val >= 90.0:
        return "VERDE"
    if val >= 75.0:
        return "AMARILLO"
    return "ROJO"


def calcular_kpi_numerico(
    valor_real: Any,
    valor_meta: Any,
    direccion: str = "MAYOR_MEJOR",
    tope_max: float = 100.0,
) -> Dict[str, Any]:
    """
    Calcula cumplimiento verificable `Real vs. Meta` con fórmulas auditables:
      - MAYOR_MEJOR: `min(tope_max, max(0.0, (real / meta) * 100.0))`
      - MENOR_MEJOR: `100.0` si `real <= meta`, si no `max(0.0, 100.0 - ((real - meta) / max(meta, 1.0)) * 50.0)`
    """
    dir_norm = str(direccion or "MAYOR_MEJOR").strip().upper()
    if dir_norm not in ("MAYOR_MEJOR", "MENOR_MEJOR"):
        dir_norm = "MAYOR_MEJOR"

    try:
        real_f = float(valor_real)
    except Exception:
        real_f = 0.0
    try:
        meta_f = float(valor_meta)
    except Exception:
        meta_f = 100.0

    tope = max(100.0, float(tope_max or 100.0))

    if dir_norm == "MAYOR_MEJOR":
        if meta_f <= 0.0:
            pct = tope if real_f > 0.0 else 100.0
            formula_txt = f"{real_f:g} (meta 0) = {pct:.1f}%"
        else:
            pct = min(tope, max(0.0, (real_f / meta_f) * 100.0))
            formula_txt = f"mín({tope:g}%, ({real_f:g} / {meta_f:g}) × 100) = {pct:.1f}%"
    else:
        if real_f <= meta_f:
            pct = 100.0
            formula_txt = f"{real_f:g} ≤ {meta_f:g} (meta) = 100.0%"
        elif meta_f <= 0.0:
            pct = max(0.0, 100.0 - (real_f * 40.0))
            formula_txt = f"máx(0%, 100 - ({real_f:g} × 40)) = {pct:.1f}%"
        else:
            pen = ((real_f - meta_f) / meta_f) * 50.0
            pct = max(0.0, 100.0 - pen)
            formula_txt = f"máx(0%, 100 - (({real_f:g} - {meta_f:g}) / {meta_f:g}) × 50) = {pct:.1f}%"

    pct_r = round(float(pct), 2)
    pct_cap_100 = min(100.0, max(0.0, pct_r))
    nivel_1_5 = round(1.0 + (pct_cap_100 / 100.0) * 4.0, 2) if pct_cap_100 > 0.0 else 1.0
    sem = calcular_semaforo_ejecutivo(pct_r)
    return {
        "valor_real": round(real_f, 4),
        "valor_meta": round(meta_f, 4),
        "direccion": dir_norm,
        "porcentaje": pct_r,
        "nivel_1_5": nivel_1_5,
        "semaforo": sem,
        "formula_texto": formula_txt,
    }


def porcentaje_a_escala_5(pct: Optional[float], escala_max: float = 5.0) -> float:
    if pct is None:
        return 0.0
    v = min(100.0, max(0.0, float(pct)))
    if v <= 0.0:
        return 0.0
    top = float(escala_max or 5.0)
    return round(1.0 + (v / 100.0) * (top - 1.0), 2)


def calcular_consolidado_3_pilares(
    score_erp: Optional[float],
    score_numerico: Optional[float],
    score_comp: Optional[float],
    peso_erp: float = 50.0,
    peso_numerico: float = 30.0,
    peso_comp: float = 20.0,
    *,
    escala_max: float = 5.0,
    meta_verde_nr: float = 100.0,
    meta_amarillo_nr: float = 85.0,
    prom_comp_1_5: Optional[float] = None,
    usar_umbral_nr_si_solo_comp: bool = True,
) -> Dict[str, Any]:
    """
    Calcula el score consolidado ponderando los 3 pilares disponibles con datos:
      - Si un pilar tiene `score is None` (sin muestra / no aplica) o `peso <= 0`,
        su peso se redistribuye proporcionalmente entre los pilares que SÍ tienen evidencia.
      - Devuelve `porcentaje_datos_duros` = % del peso efectivo proveniente de ERP + Real/Meta.
    """
    activos: List[Tuple[str, float, float]] = []
    if score_erp is not None and float(peso_erp or 0.0) > 0.0:
        activos.append(("erp", max(0.0, float(score_erp)), max(0.0, float(peso_erp))))
    if score_numerico is not None and float(peso_numerico or 0.0) > 0.0:
        activos.append(("numerico", max(0.0, float(score_numerico)), max(0.0, float(peso_numerico))))
    if score_comp is not None and float(peso_comp or 0.0) > 0.0:
        activos.append(("competencias", max(0.0, float(score_comp)), max(0.0, float(peso_comp))))

    # Fallback si pesos sumaran 0 pero hay scores
    if not activos:
        if score_erp is not None:
            activos.append(("erp", max(0.0, float(score_erp)), 1.0))
        if score_numerico is not None:
            activos.append(("numerico", max(0.0, float(score_numerico)), 1.0))
        if score_comp is not None:
            activos.append(("competencias", max(0.0, float(score_comp)), 1.0))

    if not activos:
        return {
            "score_erp": None,
            "score_numerico": None,
            "score_comp": None,
            "cumplimiento_global": 0.0,
            "promedio_escala_5": 0.0,
            "semaforo": "SIN_DATOS",
            "porcentaje_datos_duros": 0.0,
            "pesos_configurados": {
                "erp": round(float(peso_erp or 0.0), 1),
                "numerico": round(float(peso_numerico or 0.0), 1),
                "competencias": round(float(peso_comp or 0.0), 1),
            },
            "pesos_efectivos": {"erp": 0.0, "numerico": 0.0, "competencias": 0.0},
            "solo_competencias": False,
        }

    tot_w = sum(w for _, _, w in activos) or 1.0
    eff_w = {"erp": 0.0, "numerico": 0.0, "competencias": 0.0}
    cump_global = 0.0
    for key, val, w in activos:
        frac = w / tot_w
        eff_w[key] = round(frac * 100.0, 1)
        cump_global += val * frac

    cump_global = round(cump_global, 2)
    pct_datos_duros = round(eff_w["erp"] + eff_w["numerico"], 1)

    solo_comp = (
        len(activos) == 1
        and activos[0][0] == "competencias"
        and usar_umbral_nr_si_solo_comp
    )
    if solo_comp:
        if cump_global >= float(meta_verde_nr):
            sem = "VERDE"
        elif cump_global >= float(meta_amarillo_nr):
            sem = "AMARILLO"
        else:
            sem = "ROJO"
        prom_5 = round(float(prom_comp_1_5), 2) if prom_comp_1_5 is not None else porcentaje_a_escala_5(cump_global, escala_max)
    else:
        sem = calcular_semaforo_ejecutivo(cump_global)
        # Escala 1-5 combinada proporcionalmente
        escala_parts: List[Tuple[float, float]] = []
        for key, val, w in activos:
            frac = w / tot_w
            if key == "competencias" and prom_comp_1_5 is not None and float(prom_comp_1_5) > 0.0:
                escala_parts.append((float(prom_comp_1_5), frac))
            else:
                escala_parts.append((porcentaje_a_escala_5(val, escala_max), frac))
        prom_5 = round(sum(s * f for s, f in escala_parts), 2)

    return {
        "score_erp": round(float(score_erp), 2) if score_erp is not None else None,
        "score_numerico": round(float(score_numerico), 2) if score_numerico is not None else None,
        "score_comp": round(float(score_comp), 2) if score_comp is not None else None,
        "cumplimiento_global": cump_global,
        "promedio_escala_5": prom_5,
        "semaforo": sem,
        "porcentaje_datos_duros": pct_datos_duros,
        "pesos_configurados": {
            "erp": round(float(peso_erp or 0.0), 1),
            "numerico": round(float(peso_numerico or 0.0), 1),
            "competencias": round(float(peso_comp or 0.0), 1),
        },
        "pesos_efectivos": eff_w,
        "solo_competencias": solo_comp,
    }


# ---------------------------------------------------------------------------
# Helpers de Periodo, Matching e Interpretación de Fuentes ERP
# ---------------------------------------------------------------------------

def _normalizar_periodo(periodo: Optional[str]) -> str:
    p = str(periodo or "").strip()
    if re.match(r"^\d{4}-\d{2}$", p):
        return p
    now_mx = ahora_mexico_naive()
    return f"{now_mx.year:04d}-{now_mx.month:02d}"


def _ultimos_6_meses(periodo: str) -> List[str]:
    p = _normalizar_periodo(periodo)
    y, m = int(p[:4]), int(p[5:7])
    res: List[str] = []
    for offset in range(5, -1, -1):
        mm = m - offset
        yy = y
        while mm <= 0:
            mm += 12
            yy -= 1
        res.append(f"{yy:04d}-{mm:02d}")
    return res


def _label_mes_corto(periodo: str) -> str:
    if not re.match(r"^\d{4}-\d{2}$", str(periodo or "")):
        return str(periodo or "")
    y, m = int(periodo[:4]), int(periodo[5:7])
    idx = max(0, min(11, m - 1))
    return f"{_MESES_CORTO[idx]} {str(y)[2:]}"


def _extraer_yyyy_mm(raw: Any) -> str:
    if raw is None:
        return ""
    if isinstance(raw, datetime):
        dt = parsear_timestamp_mexico_naive(raw) or raw
        return dt.strftime("%Y-%m")
    if isinstance(raw, date):
        return f"{raw.year:04d}-{raw.month:02d}"
    s = str(raw).strip()
    m = re.match(r"^(\d{4})-(\d{2})", s)
    if m:
        return f"{m.group(1)}-{m.group(2)}"
    m_dmy = re.match(r"^(\d{2})/(\d{2})/(\d{4})", s)
    if m_dmy:
        return f"{m_dmy.group(3)}-{m_dmy.group(2)}"
    dt = parsear_timestamp_mexico_naive(s)
    if dt is not None:
        return dt.strftime("%Y-%m")
    return ""


def _es_entrenamiento_row(row: Mapping[str, Any]) -> bool:
    val = row.get("es_entrenamiento")
    if isinstance(val, bool) and val:
        return True
    if str(val or "").strip().lower() in ("1", "true", "t", "si", "sí", "yes"):
        return True
    fol = str(row.get("folio_os") or row.get("folio") or row.get("numero_informe") or "").strip().upper()
    lote = str(row.get("id_lote") or "").strip().upper()
    return fol.startswith("ENT-") or lote.startswith("ENT-")


def _es_os_cancelada(row: Mapping[str, Any]) -> bool:
    est1 = str(row.get("estado") or "").strip().upper()
    est2 = str(row.get("estatus") or "").strip().upper()
    if est1 in _CANCELADAS_ESTADOS or est2 in _CANCELADAS_ESTADOS:
        return True
    return est1.startswith(("CANCEL", "ELIMINAD")) or est2.startswith(("CANCEL", "ELIMINAD"))


def _es_os_cerrada(row: Mapping[str, Any]) -> bool:
    if _es_os_cancelada(row):
        return False
    est1 = str(row.get("estado") or "").strip().upper()
    est2 = str(row.get("estatus") or "").strip().upper()
    if bool(row.get("pendiente_firma")) or est1 == "PENDIENTE_FIRMA" or est2 == "PENDIENTE_FIRMA":
        return False
    return (
        est1 in _CERRADAS_ESTADOS
        or est2 in _CERRADAS_ESTADOS
        or bool(row.get("firmado_at"))
        or bool(row.get("tiene_pdf"))
    )


def _persona_coincide(
    colaborador_nombre: str,
    colaborador_usuario_id: Optional[int],
    tecnico_id_row: Any,
    tecnico_nombre_row: Any,
    *,
    tec_ids_extra: Optional[set[int]] = None,
) -> bool:
    if tecnico_id_row is not None:
        try:
            tid = int(tecnico_id_row)
            if colaborador_usuario_id is not None and tid == int(colaborador_usuario_id):
                return True
            if tec_ids_extra and tid in tec_ids_extra:
                return True
        except Exception:
            pass
    tnom = str(tecnico_nombre_row or "").strip()
    if not tnom or not colaborador_nombre:
        return False
    return _nombre_coincide_inequivocamente(colaborador_nombre, tnom)


def _to_json_safe_str(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, datetime):
        return val.strftime("%Y-%m-%d %H:%M")
    if isinstance(val, date):
        return val.isoformat()
    return str(val)


def _computar_telemetria_desde_fuentes(
    *,
    colaborador: Mapping[str, Any],
    periodo: str,
    claves_objetivo: Sequence[str],
    ordenes_rows: Sequence[Mapping[str, Any]],
    auditoria_rows: Sequence[Mapping[str, Any]],
    informes_rows: Sequence[Mapping[str, Any]],
    control_recepcion_map: Mapping[str, Mapping[str, Any]],
    descargas_folios: set[str],
    descargas_grupos: set[str],
    excepciones_rows: Sequence[Mapping[str, Any]],
    tendencia_6m: List[Dict[str, Any]],
    tec_ids_extra: Optional[set[int]] = None,
    puesto_info: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Núcleo puro compartido para construir los indicadores `AUTO_ERP` + folios auditables."""
    pid = int(colaborador["id"])
    colab_nombre = str(colaborador.get("nombre_completo") or "").strip()
    colab_uid = int(colaborador["usuario_id"]) if colaborador.get("usuario_id") is not None else None
    per = _normalizar_periodo(periodo)

    # Indexar excepciones aprobadas por (clave_telemetria -> {folio_up: exc_dict})
    exc_by_key: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for ex in excepciones_rows or []:
        clv = str(ex.get("clave_telemetria") or "").strip().upper()
        fol = str(ex.get("folio") or "").strip().upper()
        if not clv or not fol:
            continue
        exc_by_key.setdefault(clv, {})[fol] = {
            "id": int(ex["id"]) if ex.get("id") is not None else None,
            "folio": str(ex.get("folio") or "").strip(),
            "motivo": str(ex.get("motivo") or "").strip(),
            "aprobado_por": str(ex.get("aprobado_por") or "").strip(),
            "created_at": _to_json_safe_str(ex.get("created_at")),
        }

    # Filtrar y deduplicar órdenes reales (NO entrenamiento) del periodo
    dedup_os: Dict[str, Dict[str, Any]] = {}
    for raw in ordenes_rows or []:
        if _es_entrenamiento_row(raw):
            continue
        fol = str(raw.get("folio_os") or raw.get("folio") or "").strip()
        if not fol:
            continue
        ym = _extraer_yyyy_mm(
            raw.get("firmado_at") or raw.get("fecha") or raw.get("creado_formato_at") or raw.get("created_at")
        )
        ym_cre = _extraer_yyyy_mm(raw.get("creado_formato_at") or raw.get("created_at") or raw.get("fecha"))
        if ym != per and ym_cre != per:
            continue
        fk = fol.upper()
        prev = dedup_os.get(fk)
        if prev is None or int(raw.get("id") or 0) >= int(prev.get("id") or 0):
            dedup_os[fk] = dict(raw)

    os_colab_activas: List[Dict[str, Any]] = []
    for o in dedup_os.values():
        if _es_os_cancelada(o):
            continue
        if _persona_coincide(
            colab_nombre,
            colab_uid,
            o.get("id_tecnico"),
            o.get("tecnico_nombre") or o.get("tecnico"),
            tec_ids_extra=tec_ids_extra,
        ):
            os_colab_activas.append(o)

    os_colab_cerradas = [o for o in os_colab_activas if _es_os_cerrada(o)]

    # Filtrar auditoría calidad PDF
    aud_colab: List[Dict[str, Any]] = []
    for a in auditoria_rows or []:
        if _es_entrenamiento_row(a):
            continue
        est = str(a.get("estatus_auditoria") or "").strip().upper()
        if est not in ("BIEN", "CON_FALLAS"):
            continue
        ym = _extraer_yyyy_mm(a.get("fecha_documento") or a.get("auditado_at"))
        if ym and ym != per:
            continue
        if _persona_coincide(
            colab_nombre,
            colab_uid,
            a.get("tecnico_id"),
            a.get("tecnico_nombre"),
            tec_ids_extra=tec_ids_extra,
        ):
            aud_colab.append(dict(a))

    # Filtrar informes de ajuste
    inf_colab: List[Dict[str, Any]] = []
    for inf in informes_rows or []:
        if _es_entrenamiento_row(inf):
            continue
        est_i = str(inf.get("estado") or "").strip().upper()
        if est_i in ("ELIMINADO", "ELIMINADA", "CANCELADO", "CANCELADA"):
            continue
        ym = _extraer_yyyy_mm(inf.get("fecha_servicio") or inf.get("created_at"))
        if ym != per:
            continue
        if _persona_coincide(
            colab_nombre,
            colab_uid,
            inf.get("tecnico_id"),
            inf.get("tecnico_nombre"),
            tec_ids_extra=tec_ids_extra,
        ):
            inf_colab.append(dict(inf))

    indicadores: List[Dict[str, Any]] = []
    pcts_con_muestra: List[float] = []

    def _registrar_indicador(
        clv: str,
        cumplidos: List[Dict[str, Any]],
        incumplidos: List[Dict[str, Any]],
    ) -> None:
        meta_cat = CATALOGO_TELEMETRIA_ERP[clv]
        ex_map = exc_by_key.get(clv, {})
        exc_usadas: List[Dict[str, Any]] = []
        inc_filtrados: List[Dict[str, Any]] = []

        for item in incumplidos:
            f_up = str(item.get("folio") or "").strip().upper()
            if f_up in ex_map:
                ex_info = dict(ex_map[f_up])
                ex_info["detalle"] = item.get("motivo_incumplimiento") or item.get("detalle") or ""
                ex_info["cliente"] = item.get("cliente") or ""
                exc_usadas.append(ex_info)
            else:
                inc_filtrados.append(item)

        # Incluir excepciones cuya llave corresponda aunque ya no estén en incumplidos
        seen_exc = {str(x["folio"]).upper() for x in exc_usadas}
        for f_up, ex_info in ex_map.items():
            if f_up not in seen_exc and any(str(c.get("folio") or "").strip().upper() == f_up for c in cumplidos):
                pass  # si ya se cumplió en ERP, no duplicar como excepción aplicada a incumplimiento

        num = len(cumplidos)
        den = num + len(inc_filtrados)
        sin_muestra = den == 0
        meta_val = float(meta_cat.get("meta_default") or 95.0)
        if sin_muestra:
            pct = None
            nivel = None
            sem = "SIN_MUESTRA"
        else:
            pct = round((num / den) * 100.0, 2)
            calc_num = calcular_kpi_numerico(pct, meta_val, "MAYOR_MEJOR", tope_max=100.0)
            nivel = calc_num["nivel_1_5"]
            sem = calc_num["semaforo"]
            pcts_con_muestra.append(pct)

        indicadores.append({
            "clave": clv,
            "nombre": meta_cat["nombre"],
            "categoria": meta_cat["categoria"],
            "unidad": meta_cat["unidad"],
            "meta": meta_val,
            "direccion": meta_cat["direccion"],
            "formula_texto": meta_cat["formula_texto"],
            "descripcion": meta_cat["descripcion"],
            "numerador": num,
            "denominador": den,
            "excepciones_count": len(exc_usadas),
            "porcentaje": pct,
            "nivel_1_5": nivel,
            "semaforo": sem,
            "sin_muestra": sin_muestra,
            "cumplidos": cumplidos,
            "incumplidos": inc_filtrados,
            "excepciones": exc_usadas,
        })

    for clv in claves_objetivo:
        if clv not in CATALOGO_TELEMETRIA_ERP:
            continue

        cumplidos_l: List[Dict[str, Any]] = []
        incumplidos_l: List[Dict[str, Any]] = []

        if clv == "OS_CUMPLIMIENTO_CIERRE":
            for o in os_colab_activas:
                fol = str(o.get("folio_os") or "")
                cli = str(o.get("cliente_nombre") or o.get("razon_social") or o.get("empresa") or "Cliente")
                f_str = _to_json_safe_str(o.get("firmado_at") or o.get("fecha"))
                est = str(o.get("estatus") or o.get("estado") or "")
                if _es_os_cerrada(o):
                    cumplidos_l.append({"folio": fol, "fecha": f_str, "cliente": cli, "estado": est, "detalle": "Cerrada y firmada"})
                else:
                    incumplidos_l.append({
                        "folio": fol, "fecha": f_str, "cliente": cli, "estado": est,
                        "detalle": f"Estado: {est or 'Pendiente'}",
                        "motivo_incumplimiento": f"Sin cierre/firma ({est or 'En Proceso'})",
                    })

        elif clv == "CALIDAD_PDF_PRIMER_INTENTO":
            for a in aud_colab:
                fol = str(a.get("folio") or "")
                cli = str(a.get("cliente_nombre") or "Cliente")
                f_str = _to_json_safe_str(a.get("fecha_documento") or a.get("auditado_at"))
                est = str(a.get("estatus_auditoria") or "").upper()
                if est == "BIEN":
                    cumplidos_l.append({"folio": fol, "fecha": f_str, "cliente": cli, "estado": est, "detalle": "Auditado BIEN"})
                else:
                    obs_f = str(a.get("observaciones_falla") or "Con fallas detectadas en revisión")
                    incumplidos_l.append({
                        "folio": fol, "fecha": f_str, "cliente": cli, "estado": est,
                        "detalle": obs_f,
                        "motivo_incumplimiento": obs_f,
                    })

        elif clv == "SLA_ENVIO_CLIENTE_30M":
            for o in os_colab_cerradas:
                fol = str(o.get("folio_os") or "")
                cli = str(o.get("cliente_nombre") or o.get("razon_social") or o.get("empresa") or "Cliente")
                fir_raw = o.get("firmado_at")
                fir_dt = parsear_timestamp_mexico_naive(fir_raw)
                f_str = _to_json_safe_str(fir_raw or o.get("fecha"))
                sent_flag = bool(o.get("correo_enviado") or o.get("email_enviado") or o.get("sin_correo_cliente"))
                sent_raw = o.get("enviado_cliente_at") or o.get("fecha_envio_correo") or o.get("fecha_envio_email")
                sent_dt = parsear_timestamp_mexico_naive(sent_raw)
                if sent_dt is not None:
                    sent_flag = True

                if not sent_flag:
                    incumplidos_l.append({
                        "folio": fol, "fecha": f_str, "cliente": cli, "estado": "SIN_ENVIAR",
                        "detalle": "Orden cerrada sin envío al cliente",
                        "motivo_incumplimiento": "No enviada al cliente por correo",
                    })
                elif bool(o.get("sin_correo_cliente")):
                    cumplidos_l.append({"folio": fol, "fecha": f_str, "cliente": cli, "estado": "SIN_CORREO_JUST", "detalle": "Sin correo cliente marcado"})
                elif fir_dt is not None and sent_dt is not None:
                    # Si ambos tienen hora real, verificar ventana <= 35 min; si alguno vino solo como fecha (00:00), aceptar mismo día
                    has_time_fir = not (fir_dt.hour == 0 and fir_dt.minute == 0 and fir_dt.second == 0)
                    has_time_snt = not (sent_dt.hour == 0 and sent_dt.minute == 0 and sent_dt.second == 0)
                    diff_min = (sent_dt - fir_dt).total_seconds() / 60.0
                    if has_time_fir and has_time_snt:
                        if diff_min <= 35.0:
                            cumplidos_l.append({
                                "folio": fol, "fecha": f_str, "cliente": cli, "estado": "EN_SLA",
                                "detalle": f"Enviado en {max(0, int(round(diff_min)))} min",
                            })
                        else:
                            hrs = diff_min / 60.0
                            atraso = f"+{hrs:.1f} h" if hrs >= 1.0 else f"+{int(round(diff_min))} min"
                            incumplidos_l.append({
                                "folio": fol, "fecha": f_str, "cliente": cli, "estado": "FUERA_SLA",
                                "detalle": f"Enviado {atraso} después de firma",
                                "motivo_incumplimiento": f"Envío tardío ({atraso} vs SLA 35 min)",
                            })
                    else:
                        if (sent_dt.date() - fir_dt.date()).days <= 0:
                            cumplidos_l.append({"folio": fol, "fecha": f_str, "cliente": cli, "estado": "EN_SLA", "detalle": "Enviado mismo día"})
                        else:
                            d_at = (sent_dt.date() - fir_dt.date()).days
                            incumplidos_l.append({
                                "folio": fol, "fecha": f_str, "cliente": cli, "estado": "FUERA_SLA",
                                "detalle": f"Enviado +{d_at} día(s) después",
                                "motivo_incumplimiento": f"Envío tardío (+{d_at} días)",
                            })
                else:
                    cumplidos_l.append({"folio": fol, "fecha": f_str, "cliente": cli, "estado": "ENVIADO", "detalle": "Enviado al cliente"})

        elif clv == "CICLO_FIRMA_MISMO_DIA":
            for o in os_colab_activas:
                fol = str(o.get("folio_os") or "")
                cli = str(o.get("cliente_nombre") or o.get("razon_social") or o.get("empresa") or "Cliente")
                cre_raw = o.get("creado_formato_at") or o.get("created_at") or o.get("fecha")
                fir_raw = o.get("firmado_at")
                cre_dt = parsear_timestamp_mexico_naive(cre_raw)
                fir_dt = parsear_timestamp_mexico_naive(fir_raw)
                f_str = _to_json_safe_str(fir_raw or cre_raw)
                if _es_os_cerrada(o) and fir_dt is not None:
                    diff_d = (fir_dt.date() - cre_dt.date()).days if cre_dt is not None else 0
                    if diff_d <= 1:
                        lbl = "Mismo día" if diff_d <= 0 else "+1 día"
                        cumplidos_l.append({"folio": fol, "fecha": f_str, "cliente": cli, "estado": "OPORTUNA", "detalle": lbl})
                    else:
                        incumplidos_l.append({
                            "folio": fol, "fecha": f_str, "cliente": cli, "estado": "TARDIA",
                            "detalle": f"Firmada +{diff_d} días tras creación",
                            "motivo_incumplimiento": f"Ciclo de firma de +{diff_d} días",
                        })
                elif _es_os_cerrada(o):
                    cumplidos_l.append({"folio": fol, "fecha": f_str, "cliente": cli, "estado": "OPORTUNA", "detalle": "Cerrada"})
                else:
                    incumplidos_l.append({
                        "folio": fol, "fecha": f_str, "cliente": cli, "estado": "PENDIENTE",
                        "detalle": "Sin firma del cliente aún",
                        "motivo_incumplimiento": "Aún pendiente de firma",
                    })

        elif clv == "INFORMES_AJUSTE_APROBADOS":
            for inf in inf_colab:
                fol = str(inf.get("numero_informe") or inf.get("folio_os") or f"INF-{inf.get('id')}")
                cli = str(inf.get("cliente_nombre") or "Cliente")
                f_str = _to_json_safe_str(inf.get("fecha_servicio") or inf.get("created_at"))
                est = str(inf.get("estado") or "").upper()
                nota = str(inf.get("nota_correccion") or "").strip()
                if est == "APROBADO" and not nota:
                    cumplidos_l.append({"folio": fol, "fecha": f_str, "cliente": cli, "estado": est, "detalle": "Informe aprobado"})
                else:
                    mot = nota or f"Estado actual: {est or 'BORRADOR'}"
                    incumplidos_l.append({
                        "folio": fol, "fecha": f_str, "cliente": cli, "estado": est,
                        "detalle": mot,
                        "motivo_incumplimiento": mot,
                    })

        elif clv in ("RECEPCION_FACTURACION_TIEMPO", "RECEPCION_CERT_BS_TIEMPO", "RECEPCION_GESTION_DOCUMENTAL"):
            # Agrupación recepcion por grupo_key (id_lote or folio_os) de órdenes cerradas en el periodo
            grupos_rec: Dict[str, List[Dict[str, Any]]] = {}
            for o in dedup_os.values():
                if not _es_os_cerrada(o):
                    continue
                fol = str(o.get("folio_os") or "")
                lote = str(o.get("id_lote") or "").strip()
                if lote.lower() in ("none", "null", "0"):
                    lote = ""
                gkey = lote or fol
                grupos_rec.setdefault(gkey, []).append(o)

            for gkey, items in grupos_rec.items():
                first = items[0]
                cli = str(first.get("cliente_nombre") or first.get("razon_social") or first.get("empresa") or "Cliente")
                f_str = _to_json_safe_str(first.get("firmado_at") or first.get("fecha"))
                ov = control_recepcion_map.get(gkey) or control_recepcion_map.get(str(first.get("folio_os") or "")) or {}
                fols_g = [str(x.get("folio_os") or "") for x in items]
                lbl_g = gkey if len(fols_g) == 1 else f"{fols_g[0]}..{fols_g[-1]} ({len(fols_g)})"

                if clv == "RECEPCION_FACTURACION_TIEMPO":
                    fac = normalizar_factura_estatus(ov.get("factura_estatus"))
                    if fac.upper() == "N/A":
                        continue
                    if fac.upper() != "PENDIENTE":
                        cumplidos_l.append({"folio": gkey, "fecha": f_str, "cliente": cli, "estado": fac, "detalle": f"Factura: {fac} ({lbl_g})"})
                    else:
                        incumplidos_l.append({
                            "folio": gkey, "fecha": f_str, "cliente": cli, "estado": "PENDIENTE",
                            "detalle": f"Sin factura ({lbl_g})",
                            "motivo_incumplimiento": "Factura pendiente en Control de Recepción",
                        })

                elif clv == "RECEPCION_CERT_BS_TIEMPO":
                    req_bs = any(
                        requiere_certificado_bs(
                            x.get("tipo_servicio") or "",
                            str(x.get("folio_os") or ""),
                            x.get("numero_cca") or "",
                            x.get("numero_dve") or "",
                        )
                        for x in items
                    )
                    if not req_bs:
                        continue
                    cbs = calcular_certificado_bs(
                        ov.get("certificado_bs"),
                        first.get("tipo_servicio") or "",
                        str(first.get("folio_os") or ""),
                        first.get("numero_cca") or "",
                        first.get("numero_dve") or "",
                    )
                    if cbs.upper() == "N/A":
                        continue
                    if cbs.upper() != "PENDIENTE":
                        cumplidos_l.append({"folio": gkey, "fecha": f_str, "cliente": cli, "estado": cbs, "detalle": f"Cert. B&S: {cbs}"})
                    else:
                        incumplidos_l.append({
                            "folio": gkey, "fecha": f_str, "cliente": cli, "estado": "PENDIENTE",
                            "detalle": f"Cert. B&S pendiente ({lbl_g})",
                            "motivo_incumplimiento": "Certificado de B&S pendiente",
                        })

                else:  # RECEPCION_GESTION_DOCUMENTAL
                    conf = bool(ov.get("confirmacion_os"))
                    desc_ok = (gkey.upper() in descargas_grupos) or any(f.upper() in descargas_folios for f in fols_g)
                    if conf or desc_ok:
                        razon = "Confirmada OS" if conf else "PDF descargado"
                        cumplidos_l.append({"folio": gkey, "fecha": f_str, "cliente": cli, "estado": "OK", "detalle": f"{razon} ({lbl_g})"})
                    else:
                        incumplidos_l.append({
                            "folio": gkey, "fecha": f_str, "cliente": cli, "estado": "PENDIENTE",
                            "detalle": f"Sin confirmación ni descarga ({lbl_g})",
                            "motivo_incumplimiento": "Pendiente confirmación/trazabilidad documental",
                        })

        _registrar_indicador(clv, cumplidos_l, incumplidos_l)

    score_erp = round(sum(pcts_con_muestra) / len(pcts_con_muestra), 2) if pcts_con_muestra else None
    sin_muestra_global = score_erp is None

    return {
        "ok": True,
        "personal_id": pid,
        "colaborador_nombre": colab_nombre,
        "periodo": per,
        "puesto_id": int(puesto_info["id"]) if puesto_info and puesto_info.get("id") is not None else None,
        "puesto_nombre": str((puesto_info or {}).get("nombre") or ""),
        "peso_pilar_erp": float((puesto_info or {}).get("peso_pilar_erp") or 50.0) if puesto_info else 50.0,
        "score_erp": score_erp,
        "nivel_1_5": porcentaje_a_escala_5(score_erp) if score_erp is not None else None,
        "semaforo": calcular_semaforo_ejecutivo(score_erp) if score_erp is not None else "SIN_MUESTRA",
        "sin_muestra": sin_muestra_global,
        "indicadores": indicadores,
        "excepciones_totales": sum(int(i["excepciones_count"]) for i in indicadores),
        "tendencia_6m": tendencia_6m,
    }


# ---------------------------------------------------------------------------
# Conectores Async (asyncpg / SQLite async test adapter) y Sync (psycopg2 / sqlite3)
# ---------------------------------------------------------------------------

def _es_db_sqlite_obj(db) -> bool:
    conn = getattr(db, "conn", None)
    return isinstance(conn, sqlite3.Connection) or "sqlite" in type(db).__name__.lower()


async def _columnas_tabla_async(db, table_name: str) -> set[str]:
    try:
        if _es_db_sqlite_obj(db):
            conn = db.conn
            cur_chk = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND LOWER(name)=LOWER(?)",
                (table_name,),
            )
            if cur_chk.fetchone() is None:
                return set()
            rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
            return {str(r[1]).lower() for r in rows}
        rows = await db.fetch(
            "SELECT column_name FROM information_schema.columns WHERE LOWER(table_name) = LOWER($1)",
            table_name,
        )
        return {str(r["column_name"]).lower() for r in rows}
    except Exception:
        return set()


def _columnas_tabla_sync(conn, table_name: str, is_pg: bool) -> set[str]:
    try:
        if not is_pg:
            cur = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND LOWER(name)=LOWER(?)",
                (table_name,),
            )
            if cur.fetchone() is None:
                return set()
            return {str(r[1]).lower() for r in conn.execute(f"PRAGMA table_info({table_name})").fetchall()}
        with conn.cursor() as cur:
            cur.execute(
                "SELECT column_name FROM information_schema.columns WHERE LOWER(table_name) = LOWER(%s)",
                (table_name,),
            )
            return {str(r[0]).lower() for r in cur.fetchall()}
    except Exception:
        return set()


def _build_ordenes_telemetria_sql(
    cols_os: set[str],
    cols_tec: set[str],
    cols_cli: set[str],
    *,
    include_pdf: bool = True,
) -> str:
    """Construye el SELECT de `ordenes_servicio` compatible con esquemas PostgreSQL y SQLite."""
    tec_fk = "id_tecnico" if "id_tecnico" in cols_os else ("tecnico_id" if "tecnico_id" in cols_os else None)
    sel = [
        "os.id",
        "os.folio_os",
        "os.id_lote" if "id_lote" in cols_os else "'' AS id_lote",
        f"os.{tec_fk} AS id_tecnico" if tec_fk else "NULL AS id_tecnico",
        "os.estado" if "estado" in cols_os else "'' AS estado",
        "os.estatus" if "estatus" in cols_os else "'' AS estatus",
        "os.pendiente_firma" if "pendiente_firma" in cols_os else "0 AS pendiente_firma",
        "os.es_entrenamiento" if "es_entrenamiento" in cols_os else "0 AS es_entrenamiento",
        "os.fecha" if "fecha" in cols_os else "'' AS fecha",
        "os.created_at" if "created_at" in cols_os else "NULL AS created_at",
        "os.creado_formato_at" if "creado_formato_at" in cols_os else "NULL AS creado_formato_at",
        "os.firmado_at" if "firmado_at" in cols_os else "NULL AS firmado_at",
        "os.correo_enviado" if "correo_enviado" in cols_os else "0 AS correo_enviado",
        "os.email_enviado" if "email_enviado" in cols_os else "0 AS email_enviado",
        "os.sin_correo_cliente" if "sin_correo_cliente" in cols_os else "0 AS sin_correo_cliente",
        "os.fecha_envio_correo" if "fecha_envio_correo" in cols_os else "NULL AS fecha_envio_correo",
        "os.fecha_envio_email" if "fecha_envio_email" in cols_os else "NULL AS fecha_envio_email",
        "os.enviado_cliente_at" if "enviado_cliente_at" in cols_os else "NULL AS enviado_cliente_at",
        "os.tipo_servicio" if "tipo_servicio" in cols_os else "'' AS tipo_servicio",
        "os.numero_cca" if "numero_cca" in cols_os else "'' AS numero_cca",
        "os.numero_dve" if "numero_dve" in cols_os else "'' AS numero_dve",
    ]
    if include_pdf:
        pdf_parts = [f"os.{c} IS NOT NULL" for c in ("pdf_b64", "pdf_base64", "pdf_path", "pdf_url") if c in cols_os]
        if "has_pdf" in cols_os:
            pdf_parts.append("COALESCE(os.has_pdf, FALSE) = TRUE")
        if "pdf_generado" in cols_os:
            pdf_parts.append("COALESCE(os.pdf_generado, FALSE) = TRUE")
        sel.append(f"({' OR '.join(pdf_parts)}) AS tiene_pdf" if pdf_parts else "FALSE AS tiene_pdf")
    else:
        sel.append("0 AS tiene_pdf")

    joins: List[str] = []
    if cols_tec and tec_fk:
        joins.append(f"LEFT JOIN cat_tecnicos tc ON tc.id = os.{tec_fk}")
        if "tecnico_nombre" in cols_os:
            sel.append("COALESCE(NULLIF(os.tecnico_nombre, ''), tc.nombre_completo, '') AS tecnico_nombre")
        elif "tecnico" in cols_os:
            sel.append("COALESCE(NULLIF(os.tecnico, ''), tc.nombre_completo, '') AS tecnico_nombre")
        else:
            sel.append("COALESCE(tc.nombre_completo, '') AS tecnico_nombre")
    elif "tecnico_nombre" in cols_os:
        sel.append("COALESCE(os.tecnico_nombre, '') AS tecnico_nombre")
    elif "tecnico" in cols_os:
        sel.append("COALESCE(os.tecnico, '') AS tecnico_nombre")
    else:
        sel.append("'' AS tecnico_nombre")

    if cols_cli and "id_cliente" in cols_os:
        joins.append("LEFT JOIN cat_clientes cl ON cl.id = os.id_cliente")
        if "cliente_nombre" in cols_os:
            sel.append("COALESCE(NULLIF(os.cliente_nombre, ''), cl.razon_social, '') AS cliente_nombre")
        else:
            sel.append("COALESCE(cl.razon_social, '') AS cliente_nombre")
    elif "cliente_nombre" in cols_os:
        sel.append("COALESCE(os.cliente_nombre, '') AS cliente_nombre")
    elif "cliente" in cols_os:
        sel.append("COALESCE(os.cliente, '') AS cliente_nombre")
    else:
        sel.append("'' AS cliente_nombre")

    return f"SELECT {', '.join(sel)} FROM ordenes_servicio os {' '.join(joins)}"


async def _cargar_fuentes_erp_async(db, per: str) -> Dict[str, Any]:
    """Carga en una sola pasada todas las tablas ligeras del ERP necesarias para telemetría."""
    cols_tec = await _columnas_tabla_async(db, "cat_tecnicos")
    tec_rows: List[Dict[str, Any]] = []
    if cols_tec:
        try:
            tec_rows = [dict(r) for r in await db.fetch("SELECT id, nombre_completo FROM cat_tecnicos")]
        except Exception:
            tec_rows = []

    ordenes_rows: List[Dict[str, Any]] = []
    cols_os = await _columnas_tabla_async(db, "ordenes_servicio")
    if cols_os:
        cols_cli = await _columnas_tabla_async(db, "cat_clientes")
        sql_os = _build_ordenes_telemetria_sql(cols_os, cols_tec, cols_cli, include_pdf=True)
        try:
            ordenes_rows = [dict(r) for r in await db.fetch(sql_os)]
        except Exception as exc:
            logger.debug("Query ordenes_servicio telemetria fallback: %s", exc)
            ordenes_rows = []

    auditoria_rows: List[Dict[str, Any]] = []
    cols_aud = await _columnas_tabla_async(db, "auditoria_pdf_kpi")
    if cols_aud:
        try:
            auditoria_rows = [
                dict(r)
                for r in await db.fetch(
                    """
                    SELECT origen, folio, tipo_documento, tecnico_id, tecnico_nombre,
                           cliente_nombre, fecha_documento, estatus_auditoria,
                           observaciones_falla, auditado_at
                    FROM auditoria_pdf_kpi
                    """
                )
            ]
        except Exception:
            auditoria_rows = []

    informes_rows: List[Dict[str, Any]] = []
    cols_inf = await _columnas_tabla_async(db, "informes_servicio")
    if cols_inf:
        sel_i = [
            "id",
            "numero_informe" if "numero_informe" in cols_inf else "'' AS numero_informe",
            "folio_os" if "folio_os" in cols_inf else "'' AS folio_os",
            "cliente_nombre" if "cliente_nombre" in cols_inf else "'' AS cliente_nombre",
            "fecha_servicio" if "fecha_servicio" in cols_inf else "'' AS fecha_servicio",
            "tecnico_id" if "tecnico_id" in cols_inf else "NULL AS tecnico_id",
            "tecnico_nombre" if "tecnico_nombre" in cols_inf else "'' AS tecnico_nombre",
            "estado" if "estado" in cols_inf else "'' AS estado",
            "es_entrenamiento" if "es_entrenamiento" in cols_inf else "0 AS es_entrenamiento",
            "nota_correccion" if "nota_correccion" in cols_inf else "'' AS nota_correccion",
            "created_at" if "created_at" in cols_inf else "NULL AS created_at",
        ]
        try:
            informes_rows = [dict(r) for r in await db.fetch(f"SELECT {', '.join(sel_i)} FROM informes_servicio")]
        except Exception:
            informes_rows = []

    cr_map: Dict[str, Dict[str, Any]] = {}
    cols_cr_tbl = await _columnas_tabla_async(db, "control_recepcion")
    if cols_cr_tbl:
        try:
            for r in await db.fetch("SELECT grupo_key, factura_estatus, certificado_bs, confirmacion_os FROM control_recepcion"):
                rd = dict(r)
                cr_map[str(rd["grupo_key"] or "").strip()] = rd
        except Exception:
            pass

    desc_fols: set[str] = set()
    desc_grps: set[str] = set()
    cols_rd = await _columnas_tabla_async(db, "recepcion_descargas")
    if cols_rd:
        try:
            for r in await db.fetch("SELECT folio, grupo_key FROM recepcion_descargas"):
                rd = dict(r)
                f = str(rd.get("folio") or "").strip().upper()
                g = str(rd.get("grupo_key") or "").strip().upper()
                if f:
                    desc_fols.add(f)
                if g:
                    desc_grps.add(g)
        except Exception:
            pass

    excepciones_by_emp: Dict[int, List[Dict[str, Any]]] = {}
    cols_ex = await _columnas_tabla_async(db, "kpi_global_excepciones_erp")
    if cols_ex:
        try:
            for r in await db.fetch(
                """
                SELECT id, personal_id, periodo, clave_telemetria, folio, motivo, aprobado_por, created_at
                FROM kpi_global_excepciones_erp
                WHERE periodo = $1
                ORDER BY created_at DESC, id DESC
                """,
                per,
            ):
                rd = dict(r)
                excepciones_by_emp.setdefault(int(rd["personal_id"]), []).append(rd)
        except Exception:
            excepciones_by_emp = {}

    return {
        "tec_rows": tec_rows,
        "ordenes_rows": ordenes_rows,
        "auditoria_rows": auditoria_rows,
        "informes_rows": informes_rows,
        "cr_map": cr_map,
        "desc_fols": desc_fols,
        "desc_grps": desc_grps,
        "excepciones_by_emp": excepciones_by_emp,
    }


def _tec_ids_for_colaborador(colaborador: Mapping[str, Any], tec_rows: Sequence[Mapping[str, Any]]) -> set[int]:
    ids: set[int] = set()
    if colaborador.get("usuario_id") is not None:
        ids.add(int(colaborador["usuario_id"]))
    nom = str(colaborador.get("nombre_completo") or "")
    for td in tec_rows:
        if td.get("id") is not None and _nombre_coincide_inequivocamente(nom, str(td.get("nombre_completo") or "")):
            ids.add(int(td["id"]))
    return ids


async def calcular_telemetria_colaborador_async(
    db,
    personal_id: int,
    periodo: Optional[str] = None,
    *,
    puesto_id: Optional[int] = None,
    claves_override: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Calcula la telemetría ERP en vivo + tendencia 6m desde PostgreSQL asyncpg (o SQLite test adapter)."""
    per = _normalizar_periodo(periodo)
    eid = int(personal_id)

    colab_row = await db.fetchrow(
        "SELECT id, nombre_completo, puesto, usuario_id FROM kpi_global_personal WHERE id = $1",
        eid,
    )
    if not colab_row:
        raise ValueError(f"Colaborador #{eid} no encontrado.")
    colaborador = dict(colab_row)

    fuentes = await _cargar_fuentes_erp_async(db, per)
    tec_ids_extra = _tec_ids_for_colaborador(colaborador, fuentes["tec_rows"])

    puesto_info: Optional[Dict[str, Any]] = None
    claves_obj: List[str] = list(claves_override or [])

    cols_puestos = await _columnas_tabla_async(db, "kpi_matriz_puestos")
    if puesto_id is not None and cols_puestos:
        has_pesos = "peso_pilar_erp" in cols_puestos
        sql_p = (
            "SELECT id, nombre, area, peso_pilar_erp, peso_pilar_numerico, peso_pilar_competencias FROM kpi_matriz_puestos WHERE id = $1"
            if has_pesos
            else "SELECT id, nombre, area FROM kpi_matriz_puestos WHERE id = $1"
        )
        pr = await db.fetchrow(sql_p, int(puesto_id))
        if pr:
            puesto_info = dict(pr)
            if not has_pesos:
                pe, pn, pc = pesos_pilares_default_puesto(puesto_info.get("nombre", ""), puesto_info.get("area", ""))
                puesto_info.update({"peso_pilar_erp": pe, "peso_pilar_numerico": pn, "peso_pilar_competencias": pc})

    if not claves_obj:
        p_cands: List[Dict[str, Any]] = []
        if puesto_info:
            p_cands.append(puesto_info)
        elif cols_puestos:
            has_pesos = "peso_pilar_erp" in cols_puestos
            sql_as = (
                """
                SELECT p.id, p.nombre, p.area, p.peso_pilar_erp
                FROM kpi_personal_puestos pp
                JOIN kpi_matriz_puestos p ON p.id = pp.puesto_id
                WHERE pp.personal_id = $1 AND pp.activo = TRUE
                """
                if has_pesos
                else """
                SELECT p.id, p.nombre, p.area
                FROM kpi_personal_puestos pp
                JOIN kpi_matriz_puestos p ON p.id = pp.puesto_id
                WHERE pp.personal_id = $1 AND pp.activo = TRUE
                """
            )
            try:
                p_cands = [dict(r) for r in await db.fetch(sql_as, eid)]
            except Exception:
                p_cands = []

        cols_cr = await _columnas_tabla_async(db, "kpi_matriz_criterios")
        if cols_cr and "tipo_medicion" in cols_cr and p_cands:
            target_pids = [int(p["id"]) for p in p_cands]
            try:
                rows_ex = await db.fetch(
                    """
                    SELECT DISTINCT UPPER(TRIM(c.clave_telemetria)) AS clave
                    FROM kpi_matriz_criterios c
                    JOIN kpi_matriz_ramas rm ON rm.id = c.rama_id
                    WHERE rm.puesto_id = ANY($1::int[])
                      AND c.activo = TRUE
                      AND UPPER(COALESCE(c.tipo_medicion, '')) = 'AUTO_ERP'
                      AND (c.personal_id IS NULL OR c.personal_id = $2)
                      AND COALESCE(TRIM(c.clave_telemetria), '') <> ''
                    """,
                    target_pids,
                    eid,
                )
                for r in rows_ex:
                    c_u = str(r.get("clave") or "").strip().upper()
                    if c_u in CATALOGO_TELEMETRIA_ERP and c_u not in claves_obj:
                        claves_obj.append(c_u)
            except Exception:
                pass

        if not claves_obj:
            for p_item in p_cands:
                pe = p_item.get("peso_pilar_erp")
                if pe is None:
                    pe, _, _ = pesos_pilares_default_puesto(p_item.get("nombre", ""), p_item.get("area", ""))
                if float(pe or 0.0) <= 0.0:
                    continue
                for ck in inferir_claves_telemetria_puesto(str(p_item.get("nombre") or ""), str(p_item.get("area") or "")):
                    if ck not in claves_obj:
                        claves_obj.append(ck)
            if not p_cands and not claves_obj:
                claves_obj = inferir_claves_telemetria_puesto(str(colaborador.get("puesto") or ""), "")

    meses_6 = _ultimos_6_meses(per)
    tendencia_6m: List[Dict[str, Any]] = []
    cols_ev = await _columnas_tabla_async(db, "kpi_matriz_evaluaciones")
    ev_by_mes: Dict[str, List[Dict[str, Any]]] = {}
    if cols_ev:
        has_pilares = "score_erp" in cols_ev
        sel_ev = (
            "periodo, puesto_id, porcentaje_cumplimiento, score_erp, score_numerico, score_comp"
            if has_pilares
            else "periodo, puesto_id, porcentaje_cumplimiento"
        )
        sql_ev = f"SELECT {sel_ev} FROM kpi_matriz_evaluaciones WHERE personal_id = $1 AND periodo = ANY($2::text[])"
        args_ev: List[Any] = [eid, meses_6]
        if puesto_id is not None:
            sql_ev += " AND puesto_id = $3"
            args_ev.append(int(puesto_id))
        try:
            for r in await db.fetch(sql_ev, *args_ev):
                rd = dict(r)
                ev_by_mes.setdefault(str(rd.get("periodo") or ""), []).append(rd)
        except Exception:
            ev_by_mes = {}

    for m in meses_6:
        evs_m = ev_by_mes.get(m, [])
        if evs_m:
            sg = round(sum(float(x.get("porcentaje_cumplimiento") or 0.0) for x in evs_m) / len(evs_m), 1)
            erps = [float(x["score_erp"]) for x in evs_m if x.get("score_erp") is not None]
            nums = [float(x["score_numerico"]) for x in evs_m if x.get("score_numerico") is not None]
            cmps = [float(x["score_comp"]) for x in evs_m if x.get("score_comp") is not None]
            tendencia_6m.append({
                "periodo": m,
                "label": _label_mes_corto(m),
                "score_global": sg,
                "score_erp": round(sum(erps) / len(erps), 1) if erps else None,
                "score_numerico": round(sum(nums) / len(nums), 1) if nums else None,
                "score_comp": round(sum(cmps) / len(cmps), 1) if cmps else sg,
                "tiene_datos": True,
            })
        else:
            tendencia_6m.append({
                "periodo": m,
                "label": _label_mes_corto(m),
                "score_global": None,
                "score_erp": None,
                "score_numerico": None,
                "score_comp": None,
                "tiene_datos": False,
            })

    return _computar_telemetria_desde_fuentes(
        colaborador=colaborador,
        periodo=per,
        claves_objetivo=claves_obj,
        ordenes_rows=fuentes["ordenes_rows"],
        auditoria_rows=fuentes["auditoria_rows"],
        informes_rows=fuentes["informes_rows"],
        control_recepcion_map=fuentes["cr_map"],
        descargas_folios=fuentes["desc_fols"],
        descargas_grupos=fuentes["desc_grps"],
        excepciones_rows=fuentes["excepciones_by_emp"].get(eid, []),
        tendencia_6m=tendencia_6m,
        tec_ids_extra=tec_ids_extra,
        puesto_info=puesto_info,
    )


async def calcular_telemetria_lote_async(
    db,
    colaboradores: Sequence[Mapping[str, Any]],
    periodo: Optional[str] = None,
    *,
    puestos_by_id: Optional[Mapping[int, Mapping[str, Any]]] = None,
) -> Dict[int, Dict[str, Any]]:
    """Calcula la telemetría ERP en una única lectura de tablas para todo el tablero."""
    per = _normalizar_periodo(periodo)
    if not colaboradores:
        return {}
    fuentes = await _cargar_fuentes_erp_async(db, per)
    pmap = {int(k): v for k, v in (puestos_by_id or {}).items()}
    out: Dict[int, Dict[str, Any]] = {}
    for emp in colaboradores:
        eid = int(emp["id"])
        claves_obj: List[str] = []
        for pa in emp.get("puestos_asignados") or []:
            pid_p = pa.get("puesto_id")
            p_meta = pmap.get(int(pid_p)) if pid_p is not None else None
            if p_meta is not None:
                clv_p = extraer_claves_telemetria_de_ramas(
                    p_meta.get("ramas") or [],
                    str(p_meta.get("nombre") or ""),
                    str(p_meta.get("area") or ""),
                    peso_pilar_erp=float(p_meta["peso_pilar_erp"]) if p_meta.get("peso_pilar_erp") is not None else 50.0,
                )
            else:
                clv_p = inferir_claves_telemetria_puesto(str(pa.get("puesto_nombre") or ""), str(pa.get("area") or ""))
            for ck in clv_p:
                if ck not in claves_obj:
                    claves_obj.append(ck)
        if not claves_obj:
            claves_obj = inferir_claves_telemetria_puesto(str(emp.get("puesto") or ""), "")
        tec_ids = _tec_ids_for_colaborador(emp, fuentes["tec_rows"])
        out[eid] = _computar_telemetria_desde_fuentes(
            colaborador=emp,
            periodo=per,
            claves_objetivo=claves_obj,
            ordenes_rows=fuentes["ordenes_rows"],
            auditoria_rows=fuentes["auditoria_rows"],
            informes_rows=fuentes["informes_rows"],
            control_recepcion_map=fuentes["cr_map"],
            descargas_folios=fuentes["desc_fols"],
            descargas_grupos=fuentes["desc_grps"],
            excepciones_rows=fuentes["excepciones_by_emp"].get(eid, []),
            tendencia_6m=[],
            tec_ids_extra=tec_ids,
            puesto_info=None,
        )
    return out


def calcular_telemetria_colaborador_sync(
    conn,
    personal_id: int,
    periodo: Optional[str] = None,
    *,
    puesto_id: Optional[int] = None,
    is_pg: Optional[bool] = None,
    claves_override: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Versión sincrónica para `psycopg2` o `sqlite3`."""
    if is_pg is None:
        is_pg = not isinstance(conn, sqlite3.Connection)
    ph = "%s" if is_pg else "?"
    per = _normalizar_periodo(periodo)
    eid = int(personal_id)

    def _fetchall_dict(sql_q: str, params_q: tuple = ()) -> List[Dict[str, Any]]:
        if not is_pg:
            cur = conn.execute(sql_q, params_q)
            cols = [d[0] for d in cur.description] if cur.description else []
            return [dict(zip(cols, r)) for r in cur.fetchall()]
        with conn.cursor() as cur:
            cur.execute(sql_q, params_q)
            cols = [d[0] for d in cur.description] if cur.description else []
            return [dict(zip(cols, r)) for r in cur.fetchall()]

    col_rows = _fetchall_dict(
        f"SELECT id, nombre_completo, puesto, usuario_id FROM kpi_global_personal WHERE id = {ph}",
        (eid,),
    )
    if not col_rows:
        raise ValueError(f"Colaborador #{eid} no encontrado.")
    colaborador = col_rows[0]

    tec_ids_extra: set[int] = set()
    if colaborador.get("usuario_id") is not None:
        tec_ids_extra.add(int(colaborador["usuario_id"]))
    cols_tec = _columnas_tabla_sync(conn, "cat_tecnicos", is_pg)
    if cols_tec:
        try:
            for td in _fetchall_dict("SELECT id, nombre_completo FROM cat_tecnicos"):
                if td.get("id") is not None and _nombre_coincide_inequivocamente(
                    str(colaborador.get("nombre_completo") or ""),
                    str(td.get("nombre_completo") or ""),
                ):
                    tec_ids_extra.add(int(td["id"]))
        except Exception:
            pass

    puesto_info: Optional[Dict[str, Any]] = None
    claves_obj: List[str] = list(claves_override or [])
    cols_p = _columnas_tabla_sync(conn, "kpi_matriz_puestos", is_pg)
    if puesto_id is not None and cols_p:
        has_pesos = "peso_pilar_erp" in cols_p
        sql_p = (
            f"SELECT id, nombre, area, peso_pilar_erp, peso_pilar_numerico, peso_pilar_competencias FROM kpi_matriz_puestos WHERE id = {ph}"
            if has_pesos
            else f"SELECT id, nombre, area FROM kpi_matriz_puestos WHERE id = {ph}"
        )
        prs = _fetchall_dict(sql_p, (int(puesto_id),))
        if prs:
            puesto_info = prs[0]
            if not has_pesos:
                pe, pn, pc = pesos_pilares_default_puesto(puesto_info.get("nombre", ""), puesto_info.get("area", ""))
                puesto_info.update({"peso_pilar_erp": pe, "peso_pilar_numerico": pn, "peso_pilar_competencias": pc})

    if not claves_obj:
        if puesto_info and float(puesto_info.get("peso_pilar_erp") or 0.0) > 0.0:
            claves_obj = inferir_claves_telemetria_puesto(str(puesto_info.get("nombre") or ""), str(puesto_info.get("area") or ""))
        elif not puesto_info:
            claves_obj = inferir_claves_telemetria_puesto(str(colaborador.get("puesto") or ""), "")

    ordenes_rows: List[Dict[str, Any]] = []
    cols_os = _columnas_tabla_sync(conn, "ordenes_servicio", is_pg)
    if cols_os:
        cols_cli = _columnas_tabla_sync(conn, "cat_clientes", is_pg)
        sql_os_sync = _build_ordenes_telemetria_sql(cols_os, cols_tec, cols_cli, include_pdf=False)
        try:
            ordenes_rows = _fetchall_dict(sql_os_sync)
        except Exception:
            ordenes_rows = []

    auditoria_rows: List[Dict[str, Any]] = []
    if _columnas_tabla_sync(conn, "auditoria_pdf_kpi", is_pg):
        try:
            auditoria_rows = _fetchall_dict(
                "SELECT origen, folio, tipo_documento, tecnico_id, tecnico_nombre, cliente_nombre, fecha_documento, estatus_auditoria, observaciones_falla, auditado_at FROM auditoria_pdf_kpi"
            )
        except Exception:
            pass

    informes_rows: List[Dict[str, Any]] = []
    cols_inf = _columnas_tabla_sync(conn, "informes_servicio", is_pg)
    if cols_inf:
        try:
            informes_rows = _fetchall_dict(
                "SELECT id, numero_informe, folio_os, cliente_nombre, fecha_servicio, tecnico_id, tecnico_nombre, estado, es_entrenamiento, nota_correccion, created_at FROM informes_servicio"
            )
        except Exception:
            pass

    cr_map: Dict[str, Dict[str, Any]] = {}
    if _columnas_tabla_sync(conn, "control_recepcion", is_pg):
        try:
            for r in _fetchall_dict("SELECT grupo_key, factura_estatus, certificado_bs, confirmacion_os FROM control_recepcion"):
                cr_map[str(r.get("grupo_key") or "").strip()] = r
        except Exception:
            pass

    desc_fols: set[str] = set()
    desc_grps: set[str] = set()
    if _columnas_tabla_sync(conn, "recepcion_descargas", is_pg):
        try:
            for r in _fetchall_dict("SELECT folio, grupo_key FROM recepcion_descargas"):
                f = str(r.get("folio") or "").strip().upper()
                g = str(r.get("grupo_key") or "").strip().upper()
                if f:
                    desc_fols.add(f)
                if g:
                    desc_grps.add(g)
        except Exception:
            pass

    exc_rows: List[Dict[str, Any]] = []
    if _columnas_tabla_sync(conn, "kpi_global_excepciones_erp", is_pg):
        try:
            exc_rows = _fetchall_dict(
                f"SELECT id, personal_id, periodo, clave_telemetria, folio, motivo, aprobado_por, created_at FROM kpi_global_excepciones_erp WHERE personal_id = {ph} AND periodo = {ph}",
                (eid, per),
            )
        except Exception:
            pass

    meses_6 = _ultimos_6_meses(per)
    tendencia_6m = [
        {"periodo": m, "label": _label_mes_corto(m), "score_global": None, "score_erp": None, "score_numerico": None, "score_comp": None, "tiene_datos": False}
        for m in meses_6
    ]
    return _computar_telemetria_desde_fuentes(
        colaborador=colaborador,
        periodo=per,
        claves_objetivo=claves_obj,
        ordenes_rows=ordenes_rows,
        auditoria_rows=auditoria_rows,
        informes_rows=informes_rows,
        control_recepcion_map=cr_map,
        descargas_folios=desc_fols,
        descargas_grupos=desc_grps,
        excepciones_rows=exc_rows,
        tendencia_6m=tendencia_6m,
        tec_ids_extra=tec_ids_extra,
        puesto_info=puesto_info,
    )
