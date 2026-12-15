# -*- coding: utf-8 -*-
"""
services/kpi_matriz_engine.py — Motor relacional Multi-Puesto y Multi-Rama para `KPI Global`.

Fuente oficial:
  `./Matriz de Competencias y KPIs por Puesto - Básculas PESA.xlsx`
  (materializada en `./servicios_pesa/data/kpi_matriz_seed.json` e importable en vivo
   vía `POST /api/admin/kpi-global/matriz/importar-excel`).

Características clave:
  - Arquitectura N:M (`kpi_personal_puestos`): un colaborador puede tener 1, 2 o más puestos
    asignados, evaluándose cada puesto en sus propias ramas sin mezclar criterios.
  - Cálculo metrológico idéntico al libro oficial (`Promedio Rama`, `Promedio Global`,
    `Promedio NR Global`, `% de Cumplimiento = Promedio Global / Promedio NR Global × 100%`)
    con protección total contra división por cero (`0.0`, jamás `#DIV/0!`).
  - Migración aditiva e idempotente para PostgreSQL (asyncpg / psycopg2) y SQLite.
  - Cero dependencias de PyQt6 (apto para FastAPI/Render y modo headless).
"""
from __future__ import annotations

import io
import json
import logging
import re
import sys
import unicodedata
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple, Union

from services.kpi_global_service import (
    _nombre_coincide_inequivocamente,
    ahora_mexico_naive,
    asegurar_tablas_kpi_global_async,
    asegurar_tablas_kpi_global_sync,
    normalizar_nombre_clave,
    sincronizar_tecnicos_default_kpi_global_async,
    sincronizar_tecnicos_default_kpi_global_sync,
)

_ROOT_SERVICIOS = str(Path(__file__).resolve().parents[1])
if _ROOT_SERVICIOS not in sys.path:
    sys.path.insert(0, _ROOT_SERVICIOS)

from kpi_telemetria_engine import (  # noqa: E402
    _label_mes_corto,
    _ultimos_6_meses,
    calcular_consolidado_3_pilares,
    calcular_kpi_numerico,
    pesos_pilares_default_puesto,
)

logger = logging.getLogger("services.kpi_matriz_engine")

COLABORADORES_CORPORATIVOS_SEED: Tuple[Tuple[str, str], ...] = (
    ("EMP-CESAR-CA", "César Colín Aviles"),
    ("EMP-ADRIANA-AL", "Adriana Guadalupe Arias Lopez"),
    ("EMP-MARIA-AR", "Maria Isabel Arias Rivera"),
    ("EMP-DULCE-AR", "Dulce Maria Arias Rivera"),
    ("EMP-JESSICA-CA", "Jessica Isabel Colín Arias"),
)


PUESTO_OPERADOR_TRANSPORTE_SPEC: Dict[str, Any] = {
    "codigo": "OPERADOR_TRANSPORTE",
    "nombre": "Operador de Transporte",
    "area": "Operaciones",
    "reporta_a": "Gerencia de Operaciones",
    "nivel_riesgo": "Alto",
    "descripcion": (
        "Operador de camión con pesas patrón de 500 kg · "
        "Traslado, maniobra segura y mantenimiento preventivo de unidad"
    ),
    "escala_max": 5.0,
    "meta_verde": 90.0,
    "meta_amarillo": 75.0,
    "peso_pilar_erp": 0.0,
    "peso_pilar_numerico": 70.0,
    "peso_pilar_competencias": 30.0,
    "orden": 16,
    "ramas": [
        {
            "codigo": "DESEMPENO",
            "nombre": "Desempeño / KPIs (Real vs. Meta)",
            "tipo_captura": "ESCALA_1_5",
            "peso_rama": 70.0,
            "orden": 1,
            "criterios": [
                {
                    "codigo": "OP_TRANSP_PUNTUALIDAD",
                    "nombre": "Puntualidad de llegada a planta con camión de pesas de 500 kg",
                    "nivel_requerido": 5.0,
                    "peso_criterio": 25.0,
                    "tipo_medicion": "NUMERICO_META",
                    "unidad_medida": "%",
                    "meta_numerica": 95.0,
                    "direccion_meta": "MAYOR_MEJOR",
                    "meta_referencia": "≥ 95% puntualidad en planta",
                    "requiere_evidencia": True,
                    "orden": 1,
                    "rubrica": {
                        "1": "< 80% de llegadas puntuales; retrasos recurrentes en ventanas de calibración con clientes.",
                        "2": "80% a 87%; demoras frecuentes por salida tardía o mala planeación de ruta.",
                        "3": "88% a 94%; cumple mayoría de arribos con desviaciones menores avisadas.",
                        "4": "95% a 98%; llega puntual con pesas de 500 kg listas al inicio de cada servicio.",
                        "5": "99% a 100%; puntualidad ejemplar anticipando tráfico, accesos y pesajes de entrada.",
                        "objetivo": "Garantizar la llegada puntual del camión con pesas patrón de 500 kg para iniciar calibraciones sin tiempos muertos.",
                        "formula": "(Arribos puntuales a planta en ventana programada / Total de viajes programados) × 100",
                        "evidencia": "Bitácora de salida/llegada GPS, pases de acceso en planta y confirmación del técnico líder.",
                        "frecuencia": "Mensual | Gerencia de Operaciones",
                        "meta": "≥ 95% (NR: 5)",
                        "nr": 5.0,
                    },
                },
                {
                    "codigo": "OP_TRANSP_MANIOBRA_PESAS",
                    "nombre": "Cero incidentes o daños en carga, traslado y maniobra de pesas patrón de 500 kg",
                    "nivel_requerido": 5.0,
                    "peso_criterio": 25.0,
                    "tipo_medicion": "NUMERICO_META",
                    "unidad_medida": "incidentes",
                    "meta_numerica": 0.0,
                    "direccion_meta": "MENOR_MEJOR",
                    "meta_referencia": "≤ 0 incidentes en maniobra",
                    "requiere_evidencia": True,
                    "orden": 2,
                    "rubrica": {
                        "1": "3 o más incidentes/golpes a pesas de 500 kg, grúa o instalaciones durante maniobra.",
                        "2": "2 incidentes de sujeción, desplazamiento de carga o riesgo grave en descarga.",
                        "3": "1 incidente menor sin daño estructural ni lesión, pero con falla de procedimiento.",
                        "4": "0 incidentes con ejecución estándar; observaciones menores en estiba corregidas en sitio.",
                        "5": "0 incidentes; sujeción impecable con eslingas/cadenas, cero golpes a pesas y protección total de carga.",
                        "objetivo": "Eliminar daños físicos a las pesas patrón de 500 kg, unidad, grúa e instalaciones del cliente durante izaje y traslado.",
                        "formula": "Conteo total de incidentes, golpes, caídas o daños reportados en maniobra de pesas patrón.",
                        "evidencia": "Reportes de viaje, inspección visual de pesas de 500 kg y bitácora de seguridad/supervisión.",
                        "frecuencia": "Mensual | Gerencia de Operaciones",
                        "meta": "≤ 0 incidentes (NR: 5)",
                        "nr": 5.0,
                    },
                },
                {
                    "codigo": "OP_TRANSP_CHECKLIST",
                    "nombre": "Cumplimiento de checklist pre-viaje (unidad, frenos, llantas, eslingas, grúa y documentos)",
                    "nivel_requerido": 5.0,
                    "peso_criterio": 20.0,
                    "tipo_medicion": "NUMERICO_META",
                    "unidad_medida": "%",
                    "meta_numerica": 100.0,
                    "direccion_meta": "MAYOR_MEJOR",
                    "meta_referencia": "100% checklist pre-viaje",
                    "requiere_evidencia": True,
                    "orden": 3,
                    "rubrica": {
                        "1": "< 80% de checklists entregados; sale a ruta sin revisar frenos, grúa, amarres o documentación.",
                        "2": "80% a 89%; llenado incompleto o posterior a la salida.",
                        "3": "90% a 96%; cumple la mayoría de inspecciones con omisiones menores de registro.",
                        "4": "97% a 99%; checklist pre-viaje verificado antes de arrancar en casi la totalidad de salidas.",
                        "5": "100%; cada salida cuenta con checklist firmado (frenos, llantas, niveles, grúa, eslingas y póliza/licencia).",
                        "objetivo": "Asegurar condiciones mecánicas, hidráulicas y documentales antes de movilizar el camión con carga pesada.",
                        "formula": "(Salidas con checklist pre-viaje completo y firmado / Total de salidas) × 100",
                        "evidencia": "Checklists pre-viaje diarios digitales o físicos archivados con firma.",
                        "frecuencia": "Mensual | Gerencia de Operaciones",
                        "meta": "100% (NR: 5)",
                        "nr": 5.0,
                    },
                },
                {
                    "codigo": "OP_TRANSP_SEGURIDAD_VIAL",
                    "nombre": "Cero infracciones viales, siniestros o paros evitables en ruta",
                    "nivel_requerido": 5.0,
                    "peso_criterio": 15.0,
                    "tipo_medicion": "NUMERICO_META",
                    "unidad_medida": "eventos",
                    "meta_numerica": 0.0,
                    "direccion_meta": "MENOR_MEJOR",
                    "meta_referencia": "≤ 0 eventos viales",
                    "requiere_evidencia": True,
                    "orden": 4,
                    "rubrica": {
                        "1": "3 o más multas, infracciones por exceso de velocidad/carga o percances viales.",
                        "2": "2 eventos viales o retenciones por incumplimiento documental/tránsito.",
                        "3": "1 infracción o desvío menor sin siniestro.",
                        "4": "0 infracciones y 0 siniestros cumpliendo velocidades permitidas con carga pesada.",
                        "5": "0 eventos viales; conducción defensiva ejemplar, respeto estricto a límites y documentación vigente.",
                        "objetivo": "Mantener cero infracciones de tránsito, cero accidentes viales y cero detenciones evitables en carretera.",
                        "formula": "Suma de infracciones, siniestros y paros evitables atribuibles al operador en el periodo.",
                        "evidencia": "Historial GPS de velocidad/ruta, boletas de tránsito, reportes de casetas y bitácora operativa.",
                        "frecuencia": "Mensual | Gerencia de Operaciones",
                        "meta": "≤ 0 eventos (NR: 5)",
                        "nr": 5.0,
                    },
                },
                {
                    "codigo": "OP_TRANSP_MANTENIMIENTO",
                    "nombre": "Cumplimiento de mantenimiento preventivo, reporte de fallas y limpieza del camión",
                    "nivel_requerido": 4.0,
                    "peso_criterio": 15.0,
                    "tipo_medicion": "NUMERICO_META",
                    "unidad_medida": "%",
                    "meta_numerica": 95.0,
                    "direccion_meta": "MAYOR_MEJOR",
                    "meta_referencia": "≥ 95% mantenimiento preventivo",
                    "requiere_evidencia": True,
                    "orden": 5,
                    "rubrica": {
                        "1": "< 75%; omite reportar fallas mecánicas/hidráulicas y mantiene cabina y plataforma en mal estado.",
                        "2": "75% a 84%; reportes tardíos de anomalías y retrasos en llevar la unidad a servicio.",
                        "3": "85% a 94%; cumple programa básico de limpieza y reporta fallas cuando ya son visibles.",
                        "4": "95% a 98%; mantiene unidad limpia, en orden y coordina oportunamente mantenimientos preventivos.",
                        "5": "99% a 100%; detección temprana de desgastes en grúa/llantas/frenos, unidad impecable y cero paros correctivos evitables.",
                        "objetivo": "Preservar la disponibilidad, seguridad mecánica y buena imagen corporativa del camión de pesas patrón.",
                        "formula": "(Actividades preventivas, reportes oportunos y revisiones de limpieza cumplidas / Programadas) × 100",
                        "evidencia": "Órdenes de mantenimiento, bitácora de taller, fotos de limpieza e inspecciones semanales.",
                        "frecuencia": "Mensual | Gerencia de Operaciones",
                        "meta": "≥ 95% (NR: 4)",
                        "nr": 4.0,
                    },
                },
            ],
        },
        {
            "codigo": "HABILIDADES",
            "nombre": "Habilidades (NR)",
            "tipo_captura": "ESCALA_1_5",
            "peso_rama": 15.0,
            "orden": 2,
            "criterios": [
                {
                    "codigo": "OP_TRANSP_HAB_SEGURIDAD",
                    "nombre": "Conducción defensiva y seguridad en maniobra de carga pesada (500 kg)",
                    "nivel_requerido": 5.0,
                    "peso_criterio": 0.0,
                    "tipo_medicion": "COMPETENCIA_NR",
                    "requiere_evidencia": True,
                    "orden": 1,
                    "rubrica": {
                        "1": "Maniobra apresurada sin delimitar área de riesgo, sin calzas o sin verificar centro de gravedad de la carga.",
                        "2": "Requiere recordatorios constantes para usar estabilizadores, calzas, conos y guardar distancia de frenado.",
                        "3": "Conduce con precaución estándar y sigue pasos básicos de maniobra en terreno plano.",
                        "4": "Anticipa riesgos en ruta y rampas, nivela estabilizadores y asegura carga con doble verificación.",
                        "5": "Referente en conducción defensiva y maniobras críticas de 500 kg; corrige condiciones inseguras antes de operar.",
                        "objetivo": "Aplicar hábitos de conducción defensiva y control de riesgos durante el izaje y traslado de pesas de 500 kg.",
                        "formula": "Evaluación de desempeño en campo (1–5)",
                        "evidencia": "Supervisión en ruta/planta y checklists de seguridad.",
                        "frecuencia": "Mensual | Gerencia de Operaciones",
                        "meta": "NR: 5",
                        "nr": 5.0,
                    },
                },
                {
                    "codigo": "OP_TRANSP_HAB_COORD",
                    "nombre": "Coordinación en planta con el técnico de calibración (posicionamiento ágil y preciso de pesas)",
                    "nivel_requerido": 4.0,
                    "peso_criterio": 0.0,
                    "tipo_medicion": "COMPETENCIA_NR",
                    "requiere_evidencia": True,
                    "orden": 2,
                    "rubrica": {
                        "1": "Descoordinación frecuente; posiciona la unidad o pesas lejos del punto de prueba generando retrabajos.",
                        "2": "Requiere indicaciones repetidas del técnico para cada movimiento de descarga o retiro.",
                        "3": "Atiende instrucciones del técnico y coloca las pesas en posición funcional sin contratiempos mayores.",
                        "4": "Se coordina con fluidez mediante señas estándar y posiciona pesas ágilmente optimizando tiempos.",
                        "5": "Anticipa la secuencia de excentricidad/linealidad junto al técnico, acelerando el cierre en planta sin perder precisión.",
                        "objetivo": "Optimizar el tiempo en planta trabajando sincronizadamente con el equipo de calibración.",
                        "formula": "Evaluación de coordinación en sitio (1–5)",
                        "evidencia": "Retroalimentación del técnico titular / Jefe de Servicio y tiempos de servicio en planta.",
                        "frecuencia": "Mensual | Gerencia de Operaciones",
                        "meta": "NR: 4",
                        "nr": 4.0,
                    },
                },
                {
                    "codigo": "OP_TRANSP_HAB_BITACORA",
                    "nombre": "Organización de equipo de amarre/eslingas y llenado de bitácoras de viaje y combustible",
                    "nivel_requerido": 4.0,
                    "peso_criterio": 0.0,
                    "tipo_medicion": "COMPETENCIA_NR",
                    "requiere_evidencia": True,
                    "orden": 3,
                    "rubrica": {
                        "1": "Eslingas/grilletes desordenados o extraviados; omite tickets, odómetros o bitácoras de diésel y viaje.",
                        "2": "Entrega comprobantes y bitácoras incompletos o con retraso superior a 48 h.",
                        "3": "Mantiene el equipo básico y entrega bitácoras legibles con aclaraciones ocasionales.",
                        "4": "Resguarda ordenadamente eslingas, calzas y bitácoras diarias con rendimientos claros de combustible y casetas.",
                        "5": "Control administrativo y de aparejos impecable; lleva inventario actualizado y detección inmediata de variaciones de consumo.",
                        "objetivo": "Garantizar la integridad de accesorios de sujeción y la trazabilidad de viajes, kilometraje y combustible.",
                        "formula": "Auditoría de bitácoras e inventario de unidad (1–5)",
                        "evidencia": "Bitácora de viaje/combustible, tickets de carga e inspección de caja de herramientas.",
                        "frecuencia": "Mensual | Gerencia de Operaciones",
                        "meta": "NR: 4",
                        "nr": 4.0,
                    },
                },
                {
                    "codigo": "OP_TRANSP_HAB_PROTOCOLO",
                    "nombre": "Trato respetuoso, imagen y cumplimiento de protocolos de seguridad en planta del cliente",
                    "nivel_requerido": 4.0,
                    "peso_criterio": 0.0,
                    "tipo_medicion": "COMPETENCIA_NR",
                    "requiere_evidencia": True,
                    "orden": 4,
                    "rubrica": {
                        "1": "Incumple reglas internas de plantas (límites, portón, horarios o trato brusco) generando llamadas de atención.",
                        "2": "Olvida requisitos de acceso o vestimenta corporativa y requiere correcciones del vigilante/cliente.",
                        "3": "Trato cordial y acata indicaciones básicas de acceso en planta del cliente.",
                        "4": "Excelente presentación, trato amable y cumplimiento puntual de inducción y seguridad patrimonial del cliente.",
                        "5": "Embajador de la imagen Básculas PESA; recibe felicitaciones por orden, respeto y disciplina en plantas industriales.",
                        "objetivo": "Asegurar una atención profesional, ordenada y alineada a los reglamentos internos de cada cliente.",
                        "formula": "Evaluación de imagen y protocolo en cliente (1–5)",
                        "evidencia": "Encuestas/comentarios de clientes y reportes de incidencias de acceso.",
                        "frecuencia": "Mensual | Gerencia de Operaciones",
                        "meta": "NR: 4",
                        "nr": 4.0,
                    },
                },
            ],
        },
        {
            "codigo": "CONOCIMIENTOS",
            "nombre": "Conocimientos (NR)",
            "tipo_captura": "ESCALA_1_5",
            "peso_rama": 15.0,
            "orden": 3,
            "criterios": [
                {
                    "codigo": "OP_TRANSP_CON_TRANSITO",
                    "nombre": "Reglamento de tránsito federal/estatal y normativa de carga pesada",
                    "nivel_requerido": 5.0,
                    "peso_criterio": 0.0,
                    "tipo_medicion": "COMPETENCIA_NR",
                    "requiere_evidencia": True,
                    "orden": 1,
                    "rubrica": {
                        "1": "Desconoce pesos/dimensiones autorizados, restricciones de circulación o documentos obligatorios en carretera.",
                        "2": "Conocimiento superficial; comete errores en señalización de carga o carriles/horarios restringidos.",
                        "3": "Conoce reglas generales de circulación y portación básica de licencia/tarjeta de circulación.",
                        "4": "Domina reglamento estatal y federal de autotransporte de carga, límites de velocidad y documentación vigente.",
                        "5": "Dominio integral de normativa SCT/NOM-012 de carga y sujeción; resuelve inspecciones carreteras sin observaciones.",
                        "objetivo": "Asegurar conocimiento estricto del marco legal de tránsito para unidades pesadas.",
                        "formula": "Verificación teórica y cumplimiento en ruta (1–5)",
                        "evidencia": "Evaluación normativa, vigencia de licencia federal/estatal y cero observaciones en ruta.",
                        "frecuencia": "Mensual | Gerencia de Operaciones",
                        "meta": "NR: 5",
                        "nr": 5.0,
                    },
                },
                {
                    "codigo": "OP_TRANSP_CON_GRUA",
                    "nombre": "Operación segura del camión, sistema hidráulico/grúa y sujeción de pesas de 500 kg",
                    "nivel_requerido": 5.0,
                    "peso_criterio": 0.0,
                    "tipo_medicion": "COMPETENCIA_NR",
                    "requiere_evidencia": True,
                    "orden": 2,
                    "rubrica": {
                        "1": "Opera mandos hidráulicos/grúa sin conocer tabla de cargas, ángulos de eslinga ni límites de presión.",
                        "2": "Duda en toma de fuerza, nivelación de gatos estabilizadores o puntos seguros de amarre para bloques de 500 kg.",
                        "3": "Opera correctamente la grúa y amarres en maniobras rutinarias sin complejidad adicional.",
                        "4": "Domina diagrama de capacidad, inspección de eslingas/grilletes y balanceo de cargas de 500 kg.",
                        "5": "Experto en izaje hidráulico y amarre multipunto de pesas de 500 kg; detecta fatiga en cables/mangueras al instante.",
                        "objetivo": "Garantizar operación técnica exacta del sistema de levante, estabilización hidráulica y trincado de pesas.",
                        "formula": "Evaluación práctica de operación hidráulica y estiba (1–5)",
                        "evidencia": "Prueba práctica de izaje/descarga y revisión de plataforma.",
                        "frecuencia": "Mensual | Gerencia de Operaciones",
                        "meta": "NR: 5",
                        "nr": 5.0,
                    },
                },
                {
                    "codigo": "OP_TRANSP_CON_METROLOGIA",
                    "nombre": "Cuidados metrológicos básicos de pesas patrón de 500 kg (prevención de golpes, humedad y contaminación)",
                    "nivel_requerido": 4.0,
                    "peso_criterio": 0.0,
                    "tipo_medicion": "COMPETENCIA_NR",
                    "requiere_evidencia": True,
                    "orden": 3,
                    "rubrica": {
                        "1": "Trata las pesas patrón como chatarra; las arrastra sobre concreto, las expone a lluvia o permite contacto con grasa.",
                        "2": "Desconoce por qué un golpe, lodo o corrosión altera el valor nominal de calibración de una pesa de 500 kg.",
                        "3": "Evita golpes directos y mantiene tapadas las pesas durante traslados normales.",
                        "4": "Aplica calzas de goma/madera, cubre contra humedad/polvo, revisa cavidad de ajuste y vigila la limpieza al estibar.",
                        "5": "Domina buenas prácticas de resguardo metrológico para patrones de masa y protege su trazabilidad en todo momento.",
                        "objetivo": "Conservar la estabilidad metrológica y estado superficial/etiquetado de las pesas patrón de 500 kg.",
                        "formula": "Evaluación de cuidado metrológico de patrones (1–5)",
                        "evidencia": "Inspección periódica de estado físico de pesas de 500 kg y reportes de metrología.",
                        "frecuencia": "Mensual | Gerencia de Operaciones",
                        "meta": "NR: 4",
                        "nr": 4.0,
                    },
                },
                {
                    "codigo": "OP_TRANSP_CON_MECANICA_EPP",
                    "nombre": "Mecánica preventiva básica y uso correcto de EPP industrial",
                    "nivel_requerido": 4.0,
                    "peso_criterio": 0.0,
                    "tipo_medicion": "COMPETENCIA_NR",
                    "requiere_evidencia": True,
                    "orden": 4,
                    "rubrica": {
                        "1": "No identifica fallas básicas de aire/frenos/niveles y omite botas dieléctricas, casco, chaleco o guantes en maniobra.",
                        "2": "Uso intermitente de EPP o incapacidad para diagnosticar alertas simples del tablero y llantas.",
                        "3": "Usa EPP completo al ser supervisado y revisa niveles básicos de aceite, agua y presión de llantas.",
                        "4": "Porta EPP industrial al 100% en planta/maniobra e identifica a tiempo fugas hidráulicas, desgaste de balatas y anomalías.",
                        "5": "Alto dominio preventivo mecánico/hidráulico y cultura cero riesgo en uso de EPP y señalización de maniobra.",
                        "objetivo": "Prevenir fallas graves mediante inspección básica de unidad y proteger la integridad física con EPP adecuado.",
                        "formula": "Evaluación técnica de mecánica preventiva y EPP (1–5)",
                        "evidencia": "Auditorías de EPP en planta y reportes preventivos de unidad.",
                        "frecuencia": "Mensual | Gerencia de Operaciones",
                        "meta": "NR: 4",
                        "nr": 4.0,
                    },
                },
            ],
        },
    ],
}


# ---------------------------------------------------------------------------
# Helpers puros de texto, rutas y resolución del JSON semilla
# ---------------------------------------------------------------------------

def _slug_codigo(texto: str, prefix: str = "", max_len: int = 48) -> str:
    norm = normalizar_nombre_clave(texto).upper()
    slug = re.sub(r"[^A-Z0-9]+", "_", norm).strip("_")
    if not slug:
        slug = "ITEM"
    full = f"{prefix}{slug}" if prefix else slug
    return full[:max_len]


def _limpiar_area_resumen(raw_area: Any) -> str:
    s = " ".join(str(raw_area or "").strip().split())
    if not s:
        return "General"
    m = re.match(r"^Por confirmar\s*\(([^)]+)\)$", s, re.I)
    if m:
        s = m.group(1).strip()
    s = re.sub(r"\s*\(Por confirmar\)$", "", s, flags=re.I).strip()
    return s or "General"


def _limpiar_texto_campo(raw: Any) -> str:
    s = " ".join(str(raw or "").strip().split())
    m = re.match(r"^Por confirmar\s*\(([^)]+)\)$", s, re.I)
    if m:
        return m.group(1).strip()
    return s


def _normalizar_rama_puesto(nombre_puesto: str, area_excel: Any) -> str:
    """Devuelve la Rama organizacional coherente del puesto."""
    area_limpia = _limpiar_area_resumen(area_excel)
    p_low = normalizar_nombre_clave(nombre_puesto)
    if "program" in p_low and (not area_limpia or normalizar_nombre_clave(area_limpia) in ("operaciones", "general")):
        return "Sistemas / Programación"
    if "calibrac" in p_low and (not area_limpia or normalizar_nombre_clave(area_limpia) in ("servicio", "general")):
        return "Calibración"
    return area_limpia or "General"


def _locate_seed_json() -> Path:
    candidates: List[Path] = []
    if getattr(sys, "frozen", False) and getattr(sys, "_MEIPASS", None):
        meipass = Path(sys._MEIPASS)
        candidates.append(meipass / "data" / "kpi_matriz_seed.json")
        candidates.append(meipass / "servicios_pesa" / "data" / "kpi_matriz_seed.json")
    here = Path(__file__).resolve()
    candidates.append(here.parents[1] / "data" / "kpi_matriz_seed.json")
    candidates.append(here.parents[2] / "servicios_pesa" / "data" / "kpi_matriz_seed.json")
    for c in candidates:
        if c.exists() and c.is_file():
            return c
    return candidates[0]


def cargar_seed_matriz() -> Dict[str, Any]:
    """Carga `./servicios_pesa/data/kpi_matriz_seed.json`."""
    seed_path = _locate_seed_json()
    if not seed_path.exists():
        raise FileNotFoundError(f"No se encontró kpi_matriz_seed.json en {seed_path}")
    return json.loads(seed_path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Parser oficial desde Excel (.xlsx)
# ---------------------------------------------------------------------------

def _clasificar_rama_excel(grupo_nombre: str) -> Tuple[str, str, str]:
    """Retorna `(codigo_base, nombre_limpio, tipo_captura)`."""
    clean = " ".join(str(grupo_nombre or "").strip().split())
    low = normalizar_nombre_clave(clean)
    if "desempen" in low or "kpi" in low:
        return ("DESEMPENO", clean or "Desempeño / KPIs (NR)", "PORCENTAJE_0_100" if "(%)" in low else "ESCALA_1_5")
    if "habilidad" in low:
        return ("HABILIDADES", clean or "Habilidades (NR)", "PORCENTAJE_0_100" if "(%)" in low else "ESCALA_1_5")
    if "conocimiento" in low:
        return ("CONOCIMIENTOS", clean or "Conocimientos (NR)", "PORCENTAJE_0_100" if "(%)" in low else "ESCALA_1_5")
    tipo = "PORCENTAJE_0_100" if ("%" in clean or "porcentaje" in low) else "ESCALA_1_5"
    return (_slug_codigo(clean, max_len=24), clean, tipo)


def parsear_matriz_excel(source: Union[str, Path, bytes]) -> Dict[str, Any]:
    """
    Parsea `./Matriz de Competencias y KPIs por Puesto - Básculas PESA.xlsx`
    (o bytes equivalentes) extrayendo:
      - Escala oficial 1..5 y reglas de `Resumen y Escala`
      - Todos los puestos, sus metadatos, 3 ramas por puesto, criterios, `NR`
        y rúbricas completas `Nivel 1` a `Nivel 5`.
    """
    import openpyxl

    if isinstance(source, (bytes, bytearray)):
        wb = openpyxl.load_workbook(io.BytesIO(bytes(source)), data_only=False)
    else:
        wb = openpyxl.load_workbook(str(source), data_only=False)

    escala_niveles: List[Dict[str, Any]] = []
    reglas_calculo: List[Dict[str, str]] = []
    resumen_puestos: Dict[str, Dict[str, Any]] = {}

    if "Resumen y Escala" in wb.sheetnames:
        ws_res = wb["Resumen y Escala"]
        for r in range(6, 11):
            niv_raw = ws_res.cell(r, 2).value
            if niv_raw is not None:
                try:
                    niv = int(float(niv_raw))
                except Exception:
                    niv = r - 5
                escala_niveles.append({
                    "nivel": niv,
                    "titulo": str(ws_res.cell(r, 3).value or "").strip(),
                    "descripcion": str(ws_res.cell(r, 4).value or "").strip(),
                })
        for r in range(6, 10):
            concepto = str(ws_res.cell(r, 6).value or "").strip()
            regla = str(ws_res.cell(r, 8).value or "").strip()
            if concepto or regla:
                reglas_calculo.append({"concepto": concepto, "regla": regla})
        for r in range(13, ws_res.max_row + 1):
            p_nom = str(ws_res.cell(r, 3).value or "").strip()
            if not p_nom or "promedio" in normalizar_nombre_clave(p_nom):
                continue
            no_raw = ws_res.cell(r, 2).value
            try:
                orden = int(float(no_raw)) if no_raw is not None else (r - 12)
            except Exception:
                orden = r - 12
            resumen_puestos[normalizar_nombre_clave(p_nom)] = {
                "nombre": p_nom,
                "area": _limpiar_area_resumen(ws_res.cell(r, 4).value),
                "reporta_a": _limpiar_texto_campo(ws_res.cell(r, 5).value),
                "nivel_riesgo": _limpiar_texto_campo(ws_res.cell(r, 6).value),
                "orden": orden,
            }

    rubrica_escala_base: Dict[str, str] = {}
    for item in escala_niveles:
        niv_k = str(item["nivel"])
        tit = item.get("titulo") or f"Nivel {niv_k}"
        desc = item.get("descripcion") or ""
        rubrica_escala_base[niv_k] = f"{tit}: {desc}" if desc else tit

    puestos_out: List[Dict[str, Any]] = []
    sheet_order = 0
    for sname in wb.sheetnames:
        if normalizar_nombre_clave(sname) == "resumen y escala":
            continue
        ws = wb[sname]
        sheet_order += 1
        r_meta = resumen_puestos.get(normalizar_nombre_clave(sname), {})

        area = _normalizar_rama_puesto(sname, r_meta.get("area") or ws.cell(4, 9).value)
        reporta_a = r_meta.get("reporta_a") or _limpiar_texto_campo(ws.cell(5, 4).value)
        nivel_riesgo = r_meta.get("nivel_riesgo") or _limpiar_texto_campo(ws.cell(5, 9).value)
        doc_cod = str(ws.cell(4, 4).value or "").strip()
        orden_puesto = int(r_meta.get("orden") or sheet_order)
        puesto_codigo = _slug_codigo(sname, max_len=40)

        # Extraer tabla inferior de Guía Detallada de KPIs (rows >= 18)
        rubricas_por_idx: Dict[int, Dict[str, Any]] = {}
        rubricas_por_nombre: Dict[str, Dict[str, Any]] = {}
        for r in range(18, ws.max_row + 1):
            b_val = ws.cell(r, 2).value
            if b_val is None:
                continue
            try:
                kpi_num = int(float(str(b_val).strip()))
            except Exception:
                continue
            kpi_nom = " ".join(str(ws.cell(r, 3).value or "").strip().split())
            objetivo = " ".join(str(ws.cell(r, 4).value or "").strip().split())
            formula = " ".join(str(ws.cell(r, 5).value or "").strip().split())
            evidencia = " ".join(str(ws.cell(r, 6).value or "").strip().split())
            frecuencia = " ".join(str(ws.cell(r, 7).value or "").strip().split())
            meta_txt = " ".join(str(ws.cell(r, 8).value or "").strip().split())
            m_nr = re.search(r"NR\s*[:=]\s*(\d+(?:\.\d+)?)", meta_txt, re.I)
            nr_parsed = float(m_nr.group(1)) if m_nr else None

            rub_dict: Dict[str, Any] = {
                "1": " ".join(str(ws.cell(r, 9).value or "").strip().split()),
                "2": " ".join(str(ws.cell(r, 10).value or "").strip().split()),
                "3": " ".join(str(ws.cell(r, 11).value or "").strip().split()),
                "4": " ".join(str(ws.cell(r, 12).value or "").strip().split()),
                "5": " ".join(str(ws.cell(r, 13).value or "").strip().split()),
                "objetivo": objetivo,
                "formula": formula,
                "evidencia": evidencia,
                "frecuencia": frecuencia,
                "meta": meta_txt,
                "nr": nr_parsed,
            }
            rubricas_por_idx[kpi_num] = rub_dict
            if kpi_nom:
                rubricas_por_nombre[normalizar_nombre_clave(kpi_nom)] = rub_dict

        # Extraer bloques (Ramas) combinados en fila 8
        r8_groups: List[Tuple[int, int, str]] = []
        for m in sorted(ws.merged_cells.ranges, key=lambda x: (x.min_row, x.min_col)):
            if m.min_row == 8:
                g_txt = " ".join(str(ws.cell(8, m.min_col).value or "").strip().split())
                r8_groups.append((int(m.min_col), int(m.max_col), g_txt))

        ramas_raw: List[Dict[str, Any]] = []
        for c1, c2, gname in r8_groups:
            gn = normalizar_nombre_clave(gname)
            if "datos" in gn or "colaborador" in gn or "resultado" in gn:
                continue
            rama_cod, rama_nombre, tipo_captura = _clasificar_rama_excel(gname)
            criterios_rama: List[Dict[str, Any]] = []
            crit_ord = 0
            for c in range(c1, c2 + 1):
                h_raw = " ".join(str(ws.cell(9, c).value or "").strip().split())
                if not h_raw:
                    continue
                h_low = normalizar_nombre_clave(h_raw)
                if h_low.startswith("promedio") or h_low.startswith("% de") or h_low in ("resultados", "conclusiones"):
                    continue
                crit_ord += 1
                nr_r10 = ws.cell(10, c).value
                nr_val: Optional[float] = float(nr_r10) if isinstance(nr_r10, (int, float)) else None

                rub_info: Dict[str, Any]
                if rama_cod == "DESEMPENO":
                    matched = rubricas_por_nombre.get(h_low) or rubricas_por_idx.get(crit_ord)
                    if matched is not None:
                        rub_info = dict(matched)
                        if nr_val is None and matched.get("nr") is not None:
                            nr_val = float(matched["nr"])
                    else:
                        rub_info = dict(rubrica_escala_base)
                else:
                    rub_info = dict(rubrica_escala_base)
                    rub_info["meta"] = f"Nivel requerido estándar (NR: {int(nr_val) if nr_val is not None and nr_val.is_integer() else (nr_val if nr_val is not None else 4)})"

                if nr_val is None:
                    nr_val = 4.0

                criterios_rama.append({
                    "codigo": _slug_codigo(f"{rama_cod}_{crit_ord}_{h_raw[:16]}", max_len=40),
                    "nombre": h_raw,
                    "nivel_requerido": round(float(nr_val), 2),
                    "peso_criterio": 0.0,
                    "rubrica_json": json.dumps(rub_info, ensure_ascii=False),
                    "orden": crit_ord,
                    "activo": True,
                })

            ramas_raw.append({
                "codigo": rama_cod,
                "nombre": rama_nombre,
                "tipo_captura": tipo_captura,
                "peso_rama": 0.0,
                "orden": len(ramas_raw) + 1,
                "activo": True,
                "criterios": criterios_rama,
            })

        # Distribuir peso equitativo sumando 100.00 en la metadata de ramas
        if ramas_raw:
            base_w = round(100.0 / len(ramas_raw), 2)
            for idx_r, rr in enumerate(ramas_raw):
                if idx_r < len(ramas_raw) - 1:
                    rr["peso_rama"] = base_w
                else:
                    rr["peso_rama"] = round(100.0 - base_w * (len(ramas_raw) - 1), 2)

        desc_parts = [p for p in (doc_cod, f"Reporta a: {reporta_a}" if reporta_a else "", f"Riesgo: {nivel_riesgo}" if nivel_riesgo else "") if p]
        puestos_out.append({
            "codigo": puesto_codigo,
            "nombre": sname.strip(),
            "area": area,
            "reporta_a": reporta_a,
            "nivel_riesgo": nivel_riesgo,
            "descripcion": " · ".join(desc_parts),
            "escala_max": 5.0,
            "meta_verde": 100.0,
            "meta_amarillo": 85.0,
            "orden": orden_puesto,
            "activo": True,
            "ramas": ramas_raw,
        })

    return {
        "version": 1,
        "fuente": "Matriz de Competencias y KPIs por Puesto - Básculas PESA.xlsx",
        "generado_at": ahora_mexico_naive().isoformat(timespec="seconds"),
        "escala_niveles": escala_niveles,
        "reglas_calculo": reglas_calculo,
        "puestos": puestos_out,
    }


def generar_seed_json_desde_excel(xlsx_path: Union[str, Path], out_json_path: Union[str, Path]) -> Dict[str, Any]:
    parsed = parsear_matriz_excel(xlsx_path)
    out_p = Path(out_json_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text(json.dumps(parsed, ensure_ascii=False, indent=2), encoding="utf-8")
    return parsed


# ---------------------------------------------------------------------------
# Mapeo inteligente de puesto legacy (`kpi_global_personal.puesto`) -> matriz
# ---------------------------------------------------------------------------

_LEGACY_PUESTO_ALIASES: Tuple[Tuple[str, str], ...] = (
    ("auxiliar de calibracion", "Auxiliar de Calibración"),
    ("auxiliar calibracion", "Auxiliar de Calibración"),
    ("auxiliar tecnico", "Auxiliar Técnico"),
    ("inspector", "Inspector y Téc. Calibración"),
    ("tecnico calibracion", "Inspector y Téc. Calibración"),
    ("tecnico de calibracion", "Inspector y Téc. Calibración"),
    ("tecnico de programacion", "Técnico de Programación"),
    ("programador", "Programador"),
    ("gerente de operaciones", "Gerencia de Operaciones"),
    ("gerencia de operaciones", "Gerencia de Operaciones"),
    ("gerente administrativo", "Gerencia Administrativa"),
    ("gerencia administrativa", "Gerencia Administrativa"),
    ("jefe administrativo", "Jefe Administrativo"),
    ("recursos humanos", "Recursos Humanos"),
    ("contabilidad", "Contabilidad"),
    ("facturacion", "Facturación"),
    ("compras", "Compras"),
    ("ventas", "Ventas"),
    ("direccion general", "Dirección General"),
    ("tecnico de servicio", "Técnico de Servicio"),
    ("jefe de servicio", "Técnico de Servicio"),
    ("tecnico", "Técnico de Servicio"),
)


def mapear_puesto_legacy_a_matriz(
    puesto_texto: str,
    puestos: Sequence[Mapping[str, Any]],
) -> Optional[Dict[str, Any]]:
    """Resuelve el puesto oficial de la matriz que mejor corresponde al texto legacy."""
    if not puestos:
        return None
    norm = normalizar_nombre_clave(puesto_texto)
    by_norm = {normalizar_nombre_clave(p.get("nombre") or ""): dict(p) for p in puestos if p.get("activo", True)}
    if not by_norm:
        by_norm = {normalizar_nombre_clave(p.get("nombre") or ""): dict(p) for p in puestos}

    if norm and norm in by_norm:
        return by_norm[norm]
    for alias_key, target_name in _LEGACY_PUESTO_ALIASES:
        if alias_key in norm:
            t_norm = normalizar_nombre_clave(target_name)
            if t_norm in by_norm:
                return by_norm[t_norm]
    if norm:
        for p_norm, p_dict in by_norm.items():
            if norm in p_norm or p_norm in norm:
                return p_dict
    return None


# ---------------------------------------------------------------------------
# Motor matemático puro (exacto al Excel oficial, cero #DIV/0!)
# ---------------------------------------------------------------------------

def calcular_semaforo_matriz(
    porcentaje_cumplimiento: float,
    meta_verde: float = 100.0,
    meta_amarillo: float = 85.0,
) -> str:
    val = float(porcentaje_cumplimiento or 0.0)
    if val >= float(meta_verde):
        return "VERDE"
    if val >= float(meta_amarillo):
        return "AMARILLO"
    return "ROJO"


def _es_peso_uniforme(pesos: Sequence[float]) -> bool:
    if not pesos:
        return True
    pos = [float(x or 0.0) for x in pesos]
    if all(x <= 0.0 for x in pos):
        return True
    first = pos[0]
    return all(abs(x - first) < 1e-6 for x in pos)


def resolver_ramas_efectivas_colaborador(
    ramas_puesto: Sequence[Mapping[str, Any]],
    personal_id: Optional[int] = None,
    overrides_por_criterio: Optional[Mapping[int, Mapping[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """
    Combina criterios base de la Matriz (`personal_id IS NULL`) + medidores personalizados
    del colaborador (`personal_id == eid`) y overrides/ocultamientos individuales sin alterar
    la matriz base del resto del equipo.
    """
    ov_map = dict(overrides_por_criterio or {})
    ramas_activas = [dict(r) for r in (ramas_puesto or []) if r.get("activo", True)]
    if not ramas_activas:
        ramas_activas = [dict(r) for r in (ramas_puesto or [])]

    ramas_out: Dict[int, Dict[str, Any]] = {}
    crits_by_rama: Dict[int, List[Dict[str, Any]]] = {}
    for rm in sorted(ramas_activas, key=lambda x: (int(x.get("orden") or 0), int(x.get("id") or 0))):
        rid = int(rm["id"])
        rm_copy = dict(rm)
        rm_copy["criterios"] = []
        ramas_out[rid] = rm_copy
        crits_by_rama[rid] = []

    for rm in ramas_activas:
        orig_rid = int(rm["id"])
        for cr in rm.get("criterios") or []:
            cid = int(cr["id"])
            cr_pid = cr.get("personal_id")
            if cr_pid is not None:
                if personal_id is None or int(cr_pid) != int(personal_id):
                    continue
            ov = ov_map.get(cid)
            eff_active = bool(ov.get("activo", True)) if ov is not None and ov.get("activo") is not None else bool(cr.get("activo", True))
            if not eff_active:
                continue

            target_rid = orig_rid
            if ov is not None and ov.get("rama_id_override") is not None:
                cand_rid = int(ov["rama_id_override"])
                if cand_rid in ramas_out:
                    target_rid = cand_rid

            cd = dict(cr)
            cd["rama_id"] = target_rid
            cd["rama_id_original"] = orig_rid
            if ov is not None:
                if str(ov.get("nombre_override") or "").strip():
                    cd["nombre"] = str(ov["nombre_override"]).strip()
                if ov.get("nivel_requerido_override") is not None:
                    cd["nivel_requerido"] = float(ov["nivel_requerido_override"])
                if ov.get("peso_criterio_override") is not None:
                    cd["peso_criterio"] = float(ov["peso_criterio_override"])
                if ov.get("meta_referencia_override") is not None:
                    cd["meta_referencia"] = str(ov["meta_referencia_override"])
                if str(ov.get("tipo_medicion_override") or "").strip():
                    cd["tipo_medicion"] = str(ov["tipo_medicion_override"]).strip().upper()
                if ov.get("clave_telemetria_override") is not None:
                    cd["clave_telemetria"] = str(ov["clave_telemetria_override"])
                if ov.get("unidad_medida_override") is not None:
                    cd["unidad_medida"] = str(ov["unidad_medida_override"])
                if ov.get("meta_numerica_override") is not None:
                    cd["meta_numerica"] = float(ov["meta_numerica_override"])
                if str(ov.get("direccion_meta_override") or "").strip():
                    cd["direccion_meta"] = str(ov["direccion_meta_override"]).strip().upper()
                if ov.get("requiere_evidencia_override") is not None:
                    cd["requiere_evidencia"] = bool(ov["requiere_evidencia_override"])
                if str(ov.get("rubrica_json_override") or "").strip():
                    cd["rubrica_json"] = str(ov["rubrica_json_override"])
                    try:
                        cd["rubrica"] = json.loads(cd["rubrica_json"])
                    except Exception:
                        pass

            cd["meta_referencia"] = str(cd.get("meta_referencia") or "")
            tm_norm = str(cd.get("tipo_medicion") or "COMPETENCIA_NR").strip().upper()
            if tm_norm not in ("AUTO_ERP", "NUMERICO_META", "COMPETENCIA_NR"):
                tm_norm = "COMPETENCIA_NR"
            cd["tipo_medicion"] = tm_norm
            cd["clave_telemetria"] = str(cd.get("clave_telemetria") or "").strip().upper()
            cd["unidad_medida"] = str(cd.get("unidad_medida") or "").strip()
            cd["meta_numerica"] = float(cd["meta_numerica"]) if cd.get("meta_numerica") is not None else None
            dir_m = str(cd.get("direccion_meta") or "MAYOR_MEJOR").strip().upper()
            cd["direccion_meta"] = dir_m if dir_m in ("MAYOR_MEJOR", "MENOR_MEJOR") else "MAYOR_MEJOR"
            cd["requiere_evidencia"] = bool(cd.get("requiere_evidencia", True))
            is_pers = cr_pid is not None
            is_ov = ov is not None
            cd["es_personalizado"] = is_pers
            cd["es_override"] = is_ov
            cd["origen"] = "PERSONALIZADO" if (is_pers or is_ov) else "MATRIZ"
            crits_by_rama[target_rid].append(cd)

    res: List[Dict[str, Any]] = []
    for rid, rm_copy in ramas_out.items():
        lst = crits_by_rama.get(rid, [])
        lst.sort(key=lambda x: (int(x.get("orden") or 0), int(x.get("id") or 0)))
        rm_copy["criterios"] = lst
        res.append(rm_copy)
    return res


def _resumen_criterios_puesto(ramas_eff: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """Genera conteo real de criterios efectivos por rubro y tipo de medición."""
    counts = {
        "kpis": 0, "habilidades": 0, "conocimientos": 0,
        "total": 0, "personalizados": 0, "numericos": 0, "auto_erp": 0,
    }
    nrs: List[float] = []
    top_kpis: List[Dict[str, Any]] = []
    for idx_r, rm in enumerate(ramas_eff or []):
        cod_n = normalizar_nombre_clave(f"{rm.get('codigo', '')} {rm.get('nombre', '')}")
        crits = [c for c in (rm.get("criterios") or []) if c.get("activo", True)]
        n_c = len(crits)
        counts["total"] += n_c
        if "habilidad" in cod_n or (idx_r == 1 and "conocimiento" not in cod_n):
            counts["habilidades"] += n_c
        elif "conocimiento" in cod_n or idx_r == 2:
            counts["conocimientos"] += n_c
        else:
            counts["kpis"] += n_c
        for c in crits:
            nr = float(c.get("nivel_requerido") if c.get("nivel_requerido") is not None else 4.0)
            nrs.append(nr)
            tm = str(c.get("tipo_medicion") or "COMPETENCIA_NR").strip().upper()
            if tm == "NUMERICO_META":
                counts["numericos"] += 1
            elif tm == "AUTO_ERP":
                counts["auto_erp"] += 1
            if c.get("es_personalizado") or c.get("es_override"):
                counts["personalizados"] += 1
            if len(top_kpis) < 6 and ("desempen" in cod_n or "kpi" in cod_n or idx_r == 0 or c.get("es_personalizado")):
                top_kpis.append({
                    "id": int(c["id"]),
                    "nombre": str(c.get("nombre") or ""),
                    "nivel_requerido": round(nr, 2),
                    "meta_referencia": str(c.get("meta_referencia") or ""),
                    "tipo_medicion": tm,
                    "origen": str(c.get("origen") or "MATRIZ"),
                    "es_personalizado": bool(c.get("es_personalizado") or c.get("es_override")),
                })
    counts["nr_promedio"] = round(sum(nrs) / len(nrs), 2) if nrs else 4.0
    counts["top_kpis"] = top_kpis[:5]
    return counts


def validar_sin_ciclo_organigrama(
    personal_id: int,
    nuevo_padre_id: Optional[int],
    padres_map: Mapping[int, Optional[int]],
) -> None:
    """Impide auto-referencias y ciclos jerárquicos en el organigrama (`ValueError` claro)."""
    if nuevo_padre_id is None:
        return
    eid = int(personal_id)
    pid = int(nuevo_padre_id)
    if eid == pid:
        raise ValueError("Un colaborador no puede reportar a sí mismo en el organigrama.")
    seen: set[int] = {eid}
    curr: Optional[int] = pid
    while curr is not None:
        if curr == eid or curr in seen:
            raise ValueError("No se puede asignar un subordinado como superior porque crea un ciclo en el organigrama.")
        seen.add(curr)
        nxt = padres_map.get(curr)
        curr = int(nxt) if nxt is not None else None


def calcular_evaluacion_puesto(
    puesto: Mapping[str, Any],
    ramas_con_criterios: Sequence[Mapping[str, Any]],
    detalles_input: Sequence[Mapping[str, Any]],
    *,
    telemetria_data: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Calcula la evaluación del puesto soportando los 3 Pilares Data-Driven:
      1. `AUTO_ERP` (Telemetría automática desde PostgreSQL con snapshot de folios)
      2. `NUMERICO_META` (KPIs Numéricos Real vs. Meta)
      3. `COMPETENCIA_NR` (Escala 1–5 oficial con evidencia obligatoria)
    Preserva 100% de paridad matemática con el libro Excel cuando solo se evalúan competencias NR.
    """
    val_by_criterio: Dict[int, Mapping[str, Any]] = {}
    for det in detalles_input or []:
        cid = det.get("criterio_id")
        if cid is not None:
            val_by_criterio[int(cid)] = det

    tel_by_clave: Dict[str, Mapping[str, Any]] = {}
    for ind in ((telemetria_data or {}).get("indicadores") or []):
        ck = str(ind.get("clave") or "").strip().upper()
        if ck:
            tel_by_clave[ck] = ind

    escala_max = float(puesto.get("escala_max") or 5.0) or 5.0
    meta_verde = float(puesto.get("meta_verde") if puesto.get("meta_verde") is not None else 100.0)
    meta_amarillo = float(puesto.get("meta_amarillo") if puesto.get("meta_amarillo") is not None else 85.0)

    def_pe, def_pn, def_pc = pesos_pilares_default_puesto(
        str(puesto.get("nombre") or ""),
        str(puesto.get("area") or ""),
    )
    peso_erp = float(puesto["peso_pilar_erp"]) if puesto.get("peso_pilar_erp") is not None else def_pe
    peso_num = float(puesto["peso_pilar_numerico"]) if puesto.get("peso_pilar_numerico") is not None else def_pn
    peso_cmp = float(puesto["peso_pilar_competencias"]) if puesto.get("peso_pilar_competencias") is not None else def_pc

    promedios_ramas: List[Dict[str, Any]] = []
    detalles_norm: List[Dict[str, Any]] = []

    comp_pcts: List[float] = []
    comp_escs: List[float] = []
    comp_nrs: List[float] = []
    num_pcts: List[float] = []
    num_weighted: List[Tuple[float, float]] = []
    erp_pcts: List[float] = []
    num_detalles_snap: List[Dict[str, Any]] = []

    ramas_activas = [r for r in (ramas_con_criterios or []) if r.get("activo", True)]
    if not ramas_activas:
        ramas_activas = list(ramas_con_criterios or [])

    for rama in sorted(ramas_activas, key=lambda x: (int(x.get("orden") or 0), int(x.get("id") or 0))):
        rid = int(rama["id"])
        tipo = str(rama.get("tipo_captura") or "ESCALA_1_5").upper()
        criterios = [c for c in (rama.get("criterios") or []) if c.get("activo", True)]
        if not criterios:
            criterios = list(rama.get("criterios") or [])
        criterios_sorted = sorted(criterios, key=lambda x: (int(x.get("orden") or 0), int(x.get("id") or 0)))

        vals_escala: List[float] = []
        vals_raw: List[float] = []
        nrs_eval: List[float] = []
        nrs_all: List[float] = []
        brechas: List[Dict[str, Any]] = []

        for crit in criterios_sorted:
            cid = int(crit["id"])
            nr = float(crit.get("nivel_requerido") if crit.get("nivel_requerido") is not None else 4.0)
            nrs_all.append(nr)

            tipo_med = str(crit.get("tipo_medicion") or "COMPETENCIA_NR").strip().upper()
            clave_tel = str(crit.get("clave_telemetria") or "").strip().upper()
            dir_meta = str(crit.get("direccion_meta") or "MAYOR_MEJOR").strip().upper()
            meta_crit = crit.get("meta_numerica")

            inp = val_by_criterio.get(cid) or {}
            raw_v = inp.get("valor_numerico")
            val_real_in = inp.get("valor_real")
            val_meta_in = inp.get("valor_meta") if inp.get("valor_meta") is not None else meta_crit
            comentario = str(inp.get("comentario") or "").strip()
            evidencia_txt = str(inp.get("evidencia_texto") or comentario or "").strip()
            fuente_in = str(inp.get("fuente_datos") or "").strip().upper()
            det_folios_in = inp.get("detalle_folios_json")

            val_num: Optional[float] = None
            val_esc: Optional[float] = None
            pct_eq: Optional[float] = None
            val_real_out: Optional[float] = float(val_real_in) if val_real_in is not None and str(val_real_in).strip() != "" else None
            val_meta_out: Optional[float] = float(val_meta_in) if val_meta_in is not None and str(val_meta_in).strip() != "" else None
            fuente_out = fuente_in or "EVALUACION_NR"
            folios_json_out = det_folios_in if isinstance(det_folios_in, str) else (json.dumps(det_folios_in, ensure_ascii=False) if det_folios_in else None)

            if tipo_med == "AUTO_ERP" and clave_tel and clave_tel in tel_by_clave:
                ind = tel_by_clave[clave_tel]
                fuente_out = "AUTO_ERP"
                val_meta_out = float(ind.get("meta") or val_meta_out or 95.0)
                if not ind.get("sin_muestra") and ind.get("porcentaje") is not None:
                    pct_eq = round(float(ind["porcentaje"]), 2)
                    val_real_out = pct_eq
                    calc_eq = calcular_kpi_numerico(pct_eq, val_meta_out, "MAYOR_MEJOR")
                    val_esc = calc_eq["nivel_1_5"]
                    val_num = pct_eq if tipo == "PORCENTAJE_0_100" else val_esc
                    erp_pcts.append(pct_eq)
                    vals_raw.append(val_num)
                    vals_escala.append(val_esc)
                    nrs_eval.append(nr)
                folios_json_out = json.dumps({
                    "clave": clave_tel,
                    "numerador": ind.get("numerador", 0),
                    "denominador": ind.get("denominador", 0),
                    "cumplidos": ind.get("cumplidos", []),
                    "incumplidos": ind.get("incumplidos", []),
                    "excepciones": ind.get("excepciones", []),
                }, ensure_ascii=False)
            elif tipo_med == "NUMERICO_META" and val_real_out is not None:
                meta_eff = float(val_meta_out if val_meta_out is not None else 100.0)
                val_meta_out = meta_eff
                calc_num = calcular_kpi_numerico(val_real_out, meta_eff, dir_meta)
                pct_eq = calc_num["porcentaje"]
                val_esc = calc_num["nivel_1_5"]
                val_num = pct_eq if tipo == "PORCENTAJE_0_100" else val_esc
                fuente_out = "CAPTURA_NUMERICA"
                crit_w = max(0.0, float(crit.get("peso_criterio") or 0.0))
                num_pcts.append(pct_eq)
                num_weighted.append((pct_eq, crit_w))
                num_detalles_snap.append({
                    "criterio_id": cid,
                    "nombre": str(crit.get("nombre") or ""),
                    "unidad_medida": str(crit.get("unidad_medida") or ""),
                    "valor_real": val_real_out,
                    "valor_meta": meta_eff,
                    "direccion_meta": dir_meta,
                    "porcentaje": pct_eq,
                    "semaforo": calc_num["semaforo"],
                    "evidencia_texto": evidencia_txt,
                })
                vals_raw.append(val_num)
                vals_escala.append(val_esc)
                nrs_eval.append(nr)
                if val_esc < nr:
                    brechas.append({
                        "criterio_id": cid,
                        "nombre": str(crit.get("nombre") or ""),
                        "valor": val_esc,
                        "nivel_requerido": nr,
                        "diferencia": round(val_esc - nr, 2),
                    })
            elif raw_v is not None and str(raw_v).strip() != "":
                v_f = float(raw_v)
                if tipo == "PORCENTAJE_0_100":
                    v_f = max(0.0, min(100.0, v_f))
                    val_num = round(v_f, 2)
                    val_esc = round((v_f / 100.0) * escala_max, 4)
                    pct_eq = round((val_esc / nr) * 100.0, 2) if nr > 0 else round(v_f, 2)
                else:
                    v_f = max(1.0, min(escala_max, v_f))
                    val_num = round(v_f, 2)
                    val_esc = val_num
                    pct_eq = round((val_num / nr) * 100.0, 2) if nr > 0 else 0.0
                if tipo_med == "NUMERICO_META":
                    fuente_out = "CAPTURA_NUMERICA"
                    crit_w = max(0.0, float(crit.get("peso_criterio") or 0.0))
                    num_pcts.append(pct_eq)
                    num_weighted.append((pct_eq, crit_w))
                elif tipo_med == "AUTO_ERP":
                    fuente_out = "AUTO_ERP"
                    erp_pcts.append(pct_eq)
                else:
                    fuente_out = "EVALUACION_NR"
                    comp_pcts.append(pct_eq)
                    comp_escs.append(val_esc)
                    comp_nrs.append(nr)
                vals_raw.append(val_num)
                vals_escala.append(val_esc)
                nrs_eval.append(nr)
                if val_esc < nr:
                    brechas.append({
                        "criterio_id": cid,
                        "nombre": str(crit.get("nombre") or ""),
                        "valor": val_esc,
                        "nivel_requerido": nr,
                        "diferencia": round(val_esc - nr, 2),
                    })

            detalles_norm.append({
                "rama_id": rid,
                "criterio_id": cid,
                "criterio_nombre": str(crit.get("nombre") or ""),
                "tipo_medicion": tipo_med,
                "valor_numerico": val_num,
                "valor_escala": val_esc,
                "nivel_requerido_snap": round(nr, 2),
                "porcentaje_equivalente": pct_eq,
                "comentario": comentario,
                "valor_real": val_real_out,
                "valor_meta": val_meta_out,
                "evidencia_texto": evidencia_txt,
                "fuente_datos": fuente_out,
                "detalle_folios_json": folios_json_out,
            })

        n_eval = len(vals_escala)
        nr_prom = round(sum(nrs_eval) / len(nrs_eval), 4) if nrs_eval else (
            round(sum(nrs_all) / len(nrs_all), 4) if nrs_all else 4.0
        )
        prom_esc = round(sum(vals_escala) / n_eval, 4) if n_eval > 0 else 0.0
        prom_raw = round(sum(vals_raw) / n_eval, 2) if n_eval > 0 else 0.0
        pct_rama = round((prom_esc / nr_prom) * 100.0, 2) if (n_eval > 0 and nr_prom > 0) else 0.0

        promedios_ramas.append({
            "rama_id": rid,
            "codigo": str(rama.get("codigo") or ""),
            "nombre": str(rama.get("nombre") or ""),
            "tipo_captura": tipo,
            "peso_rama": float(rama.get("peso_rama") or 0.0),
            "promedio": round(prom_esc, 2),
            "promedio_exacto": prom_esc,
            "promedio_captura": prom_raw,
            "nr_promedio": round(nr_prom, 2),
            "nr_exacto": nr_prom,
            "porcentaje": pct_rama,
            "total_criterios": len(criterios_sorted),
            "evaluados": n_eval,
            "brechas": brechas,
        })

    ramas_eval = [r for r in promedios_ramas if int(r["evaluados"]) > 0]
    if not ramas_eval:
        prom_comp_exacto = 0.0
        prom_nr_global = round(
            sum(r["nr_exacto"] for r in promedios_ramas) / len(promedios_ramas), 2
        ) if promedios_ramas else 4.0
        pct_comp_ramas = None
    else:
        pesos = [float(r.get("peso_rama") or 0.0) for r in ramas_eval]
        if _es_peso_uniforme(pesos):
            prom_global_ex = sum(r["promedio_exacto"] for r in ramas_eval) / len(ramas_eval)
            prom_nr_ex = sum(r["nr_exacto"] for r in ramas_eval) / len(ramas_eval)
        else:
            tot_w = sum(max(0.0, w) for w in pesos) or 1.0
            prom_global_ex = sum(r["promedio_exacto"] * max(0.0, r["peso_rama"]) for r in ramas_eval) / tot_w
            prom_nr_ex = sum(r["nr_exacto"] * max(0.0, r["peso_rama"]) for r in ramas_eval) / tot_w

        prom_comp_exacto = round(prom_global_ex, 2)
        prom_nr_global = round(prom_nr_ex, 2)
        pct_comp_ramas = round((prom_global_ex / prom_nr_ex) * 100.0, 2) if prom_nr_ex > 0 else 0.0

    # Scores por Pilar
    score_erp_final: Optional[float] = None
    if peso_erp > 0.0 and telemetria_data and telemetria_data.get("score_erp") is not None:
        score_erp_final = round(float(telemetria_data["score_erp"]), 2)
    elif erp_pcts:
        score_erp_final = round(sum(erp_pcts) / len(erp_pcts), 2)

    score_num_final: Optional[float] = None
    if num_weighted:
        if sum(w for _, w in num_weighted) > 0.0:
            eff_nw = [(p, (w if w > 0.0 else 1.0)) for p, w in num_weighted]
            tot_nw = sum(w for _, w in eff_nw) or 1.0
            score_num_final = round(sum(p * w for p, w in eff_nw) / tot_nw, 2)
        else:
            score_num_final = round(sum(p for p, _ in num_weighted) / len(num_weighted), 2)

    score_comp_final: Optional[float] = None
    prom_comp_1_5_val: Optional[float] = None
    if comp_escs:
        if not num_pcts and not erp_pcts and pct_comp_ramas is not None:
            score_comp_final = pct_comp_ramas
            prom_comp_1_5_val = prom_comp_exacto
        else:
            avg_c_esc = sum(comp_escs) / len(comp_escs)
            avg_c_nr = sum(comp_nrs) / len(comp_nrs)
            prom_comp_1_5_val = round(avg_c_esc, 2)
            score_comp_final = round((avg_c_esc / avg_c_nr) * 100.0, 2) if avg_c_nr > 0 else 0.0

    consolidado_pilares = calcular_consolidado_3_pilares(
        score_erp_final,
        score_num_final,
        score_comp_final,
        peso_erp=peso_erp,
        peso_numerico=peso_num,
        peso_comp=peso_cmp,
        escala_max=escala_max,
        meta_verde_nr=meta_verde,
        meta_amarillo_nr=meta_amarillo,
        prom_comp_1_5=prom_comp_1_5_val,
        usar_umbral_nr_si_solo_comp=True,
    )

    pilares_snapshot = {
        "score_erp": consolidado_pilares["score_erp"],
        "score_numerico": consolidado_pilares["score_numerico"],
        "score_comp": consolidado_pilares["score_comp"],
        "porcentaje_datos_duros": consolidado_pilares["porcentaje_datos_duros"],
        "pesos_configurados": consolidado_pilares["pesos_configurados"],
        "pesos_efectivos": consolidado_pilares["pesos_efectivos"],
        "erp_indicadores": [
            {
                "clave": ind.get("clave"),
                "nombre": ind.get("nombre"),
                "meta": ind.get("meta"),
                "numerador": ind.get("numerador"),
                "denominador": ind.get("denominador"),
                "excepciones_count": ind.get("excepciones_count"),
                "porcentaje": ind.get("porcentaje"),
                "semaforo": ind.get("semaforo"),
                "sin_muestra": ind.get("sin_muestra"),
                "cumplidos": ind.get("cumplidos", []),
                "incumplidos": ind.get("incumplidos", []),
                "excepciones": ind.get("excepciones", []),
            }
            for ind in ((telemetria_data or {}).get("indicadores") or [])
        ],
        "numericos_detalle": num_detalles_snap,
    }

    total_criterios_puesto = sum(int(r["total_criterios"]) for r in promedios_ramas)
    total_eval_puesto = sum(int(r["evaluados"]) for r in promedios_ramas)
    if consolidado_pilares["score_erp"] is not None and total_eval_puesto == 0:
        total_eval_puesto = len(pilares_snapshot["erp_indicadores"])

    return {
        "puesto_id": int(puesto["id"]),
        "puesto_nombre": str(puesto.get("nombre") or ""),
        "promedios_ramas": promedios_ramas,
        "promedio_nr_global": prom_nr_global,
        "promedio_global": consolidado_pilares["promedio_escala_5"],
        "porcentaje_cumplimiento": consolidado_pilares["cumplimiento_global"],
        "semaforo": consolidado_pilares["semaforo"],
        "score_erp": consolidado_pilares["score_erp"],
        "score_numerico": consolidado_pilares["score_numerico"],
        "score_comp": consolidado_pilares["score_comp"],
        "porcentaje_datos_duros": consolidado_pilares["porcentaje_datos_duros"],
        "pilares": pilares_snapshot,
        "total_criterios": total_criterios_puesto,
        "criterios_evaluados": total_eval_puesto,
        "detalles": detalles_norm,
    }


def _match_calidad_pdf(emp: Mapping[str, Any], calidad_pdf_map: Mapping[str, Mapping[str, Any]]) -> Optional[float]:
    if not calidad_pdf_map:
        return None
    uid = emp.get("usuario_id")
    if uid is not None and f"uid:{int(uid)}" in calidad_pdf_map:
        return float(calidad_pdf_map[f"uid:{int(uid)}"]["porcentaje_calidad"])
    nk = normalizar_nombre_clave(emp.get("nombre_completo") or "")
    if nk and nk in calidad_pdf_map:
        return float(calidad_pdf_map[nk]["porcentaje_calidad"])
    return None


def _periodo_previo(periodo: str) -> str:
    p = str(periodo or "").strip()
    if not re.match(r"^\d{4}-\d{2}$", p):
        return ""
    y, m = int(p[:4]), int(p[5:7])
    m -= 1
    if m <= 0:
        m = 12
        y -= 1
    return f"{y:04d}-{m:02d}"


def calcular_tablero_multi_puesto(
    *,
    personal: Sequence[Mapping[str, Any]],
    asignaciones: Sequence[Mapping[str, Any]],
    puestos: Sequence[Mapping[str, Any]],
    evaluaciones: Sequence[Mapping[str, Any]],
    detalles_by_eval: Optional[Mapping[int, Sequence[Mapping[str, Any]]]] = None,
    calidad_pdf_map: Optional[Mapping[str, Mapping[str, Any]]] = None,
    overrides_by_pp: Optional[Mapping[Tuple[int, int], Mapping[int, Mapping[str, Any]]]] = None,
    delegaciones_by_eval: Optional[Mapping[int, Sequence[Mapping[str, Any]]]] = None,
    all_evaluaciones_historicas: Optional[Sequence[Mapping[str, Any]]] = None,
    telemetria_by_personal: Optional[Mapping[int, Mapping[str, Any]]] = None,
    periodo: Optional[str] = None,
    puesto_id: Optional[int] = None,
    area: Optional[str] = None,
    q: str = "",
) -> Dict[str, Any]:
    """
    Consolida el tablero multi-puesto manteniendo separados los resultados y ramas de cada puesto,
    los 3 Pilares Data-Driven (`AUTO_ERP`, `NUMERICO_META`, `COMPETENCIA_NR`), Índice de Objetividad,
    tendencia de 6 meses y cobertura real `puestos_evaluados / puestos_asignados`.
    """
    puestos_by_id = {int(p["id"]): dict(p) for p in puestos if p.get("activo", True)}
    all_puestos_by_id = {int(p["id"]): dict(p) for p in puestos}

    per_filter = str(periodo or "").strip()
    if per_filter.lower() in ("", "todos", "all"):
        per_filter = ""
    per_ref_6m = per_filter or ahora_mexico_naive().strftime("%Y-%m")
    meses_6 = _ultimos_6_meses(per_ref_6m)
    mes_anterior = _periodo_previo(per_ref_6m) if per_filter else ""
    area_filter = normalizar_nombre_clave(area or "")
    if area_filter in ("todas", "todas las areas", "all"):
        area_filter = ""
    q_norm = normalizar_nombre_clave(q)

    # Histórico de evaluaciones por (personal_id, periodo) para tendencia 6 meses y delta mes anterior
    hist_src = all_evaluaciones_historicas if all_evaluaciones_historicas is not None else evaluaciones
    hist_by_emp_per: Dict[Tuple[int, str], List[Mapping[str, Any]]] = {}
    for hev in hist_src or []:
        if hev.get("personal_id") is None or not hev.get("periodo"):
            continue
        hist_by_emp_per.setdefault((int(hev["personal_id"]), str(hev["periodo"]).strip()), []).append(hev)

    # Agrupar asignaciones por personal_id
    asig_by_emp: Dict[int, List[Dict[str, Any]]] = {}
    for a in asignaciones or []:
        if not a.get("activo", True):
            continue
        pid = int(a["puesto_id"])
        if pid not in all_puestos_by_id:
            continue
        asig_by_emp.setdefault(int(a["personal_id"]), []).append(dict(a))

    # Filtrar evaluaciones por periodo si aplica
    evals_filtradas: List[Dict[str, Any]] = []
    for ev in evaluaciones or []:
        if per_filter and str(ev.get("periodo") or "").strip() != per_filter:
            continue
        evals_filtradas.append(dict(ev))

    # Últimas evaluaciones por (personal_id, puesto_id)
    evals_emp_puesto: Dict[Tuple[int, int], List[Dict[str, Any]]] = {}
    for ev in sorted(
        evals_filtradas,
        key=lambda x: (str(x.get("fecha") or ""), int(x.get("id") or 0)),
        reverse=True,
    ):
        key = (int(ev["personal_id"]), int(ev["puesto_id"]))
        evals_emp_puesto.setdefault(key, []).append(ev)

    ranking: List[Dict[str, Any]] = []
    total_asig_global = 0
    total_eval_puestos_global = 0

    for emp in personal or []:
        if not emp.get("activo", True):
            continue
        eid = int(emp["id"])
        nombre = str(emp.get("nombre_completo") or "").strip()
        emp_asigs = asig_by_emp.get(eid, [])
        emp_asigs.sort(key=lambda x: (0 if x.get("es_principal") else 1, int(all_puestos_by_id[int(x["puesto_id"])].get("orden") or 0)))

        # Incluir también puestos evaluados históricamente aunque se hayan desasignado luego, solo si tienen evaluación en periodo
        puestos_ids_emp = [int(a["puesto_id"]) for a in emp_asigs]
        for (ev_eid, ev_pid) in evals_emp_puesto:
            if ev_eid == eid and ev_pid not in puestos_ids_emp and ev_pid in all_puestos_by_id:
                puestos_ids_emp.append(ev_pid)

        # Filtro por puesto_id / área
        if puesto_id is not None and int(puesto_id) not in puestos_ids_emp:
            continue
        if area_filter:
            areas_emp = [
                normalizar_nombre_clave(all_puestos_by_id[pid].get("area") or "")
                for pid in puestos_ids_emp
                if pid in all_puestos_by_id
            ]
            if area_filter not in areas_emp:
                continue

        if q_norm:
            nombres_p = " ".join(
                normalizar_nombre_clave(all_puestos_by_id[pid].get("nombre") or "")
                for pid in puestos_ids_emp
                if pid in all_puestos_by_id
            )
            if (
                q_norm not in normalizar_nombre_clave(nombre)
                and q_norm not in nombres_p
                and q_norm not in normalizar_nombre_clave(emp.get("puesto") or "")
            ):
                continue

        peso_map = {int(a["puesto_id"]): float(a.get("peso_en_perfil") or 0.0) for a in emp_asigs}
        principal_set = {int(a["puesto_id"]) for a in emp_asigs if a.get("es_principal")}

        puestos_detalle: List[Dict[str, Any]] = []
        evaluados_list: List[Dict[str, Any]] = []
        tel_emp = (telemetria_by_personal or {}).get(eid)

        for pid in puestos_ids_emp:
            if puesto_id is not None and pid != int(puesto_id):
                continue
            p_meta = all_puestos_by_id.get(pid) or puestos_by_id.get(pid)
            if not p_meta:
                continue
            if area_filter and normalizar_nombre_clave(p_meta.get("area") or "") != area_filter:
                continue

            def_pe, def_pn, def_pc = pesos_pilares_default_puesto(
                str(p_meta.get("nombre") or ""),
                str(p_meta.get("area") or ""),
            )
            w_erp = float(p_meta["peso_pilar_erp"]) if p_meta.get("peso_pilar_erp") is not None else def_pe
            w_num = float(p_meta["peso_pilar_numerico"]) if p_meta.get("peso_pilar_numerico") is not None else def_pn
            w_cmp = float(p_meta["peso_pilar_competencias"]) if p_meta.get("peso_pilar_competencias") is not None else def_pc

            ramas_eff = resolver_ramas_efectivas_colaborador(
                p_meta.get("ramas") or [],
                eid,
                (overrides_by_pp or {}).get((eid, pid), {}),
            )
            crit_res = _resumen_criterios_puesto(ramas_eff)

            evs = evals_emp_puesto.get((eid, pid), [])
            if evs:
                latest = evs[0]
                n_ev = len(evs)
                prom_g = round(sum(float(x.get("promedio_global") or 0.0) for x in evs) / n_ev, 2)
                pct_c = round(sum(float(x.get("porcentaje_cumplimiento") or 0.0) for x in evs) / n_ev, 2)
                sem_p = str(latest.get("semaforo") or "") or calcular_semaforo_matriz(
                    pct_c,
                    meta_verde=float(p_meta.get("meta_verde") or 100.0),
                    meta_amarillo=float(p_meta.get("meta_amarillo") or 85.0),
                )
                ramas_snap = latest.get("promedios_ramas")
                if not isinstance(ramas_snap, list):
                    try:
                        ramas_snap = json.loads(str(latest.get("promedios_ramas_json") or "[]"))
                    except Exception:
                        ramas_snap = []
                pilares_snap = latest.get("pilares")
                if not isinstance(pilares_snap, dict):
                    try:
                        pilares_snap = json.loads(str(latest.get("pilares_json") or "{}"))
                    except Exception:
                        pilares_snap = {}
                det_crit = list((detalles_by_eval or {}).get(int(latest["id"]), []))

                s_erp = float(latest["score_erp"]) if latest.get("score_erp") is not None else None
                s_num = float(latest["score_numerico"]) if latest.get("score_numerico") is not None else None
                s_cmp = float(latest["score_comp"]) if latest.get("score_comp") is not None else pct_c
                pct_duros = float(latest.get("porcentaje_datos_duros") or 0.0)
                if pct_duros <= 0.0 and (s_erp is not None or s_num is not None):
                    pct_duros = float(pilares_snap.get("porcentaje_datos_duros") or 0.0)

                item_p = {
                    "puesto_id": pid,
                    "puesto_nombre": str(p_meta.get("nombre") or ""),
                    "area": str(p_meta.get("area") or ""),
                    "peso_pilar_erp": w_erp,
                    "peso_pilar_numerico": w_num,
                    "peso_pilar_competencias": w_cmp,
                    "es_principal": pid in principal_set,
                    "peso_en_perfil": peso_map.get(pid, 0.0),
                    "estado": "EVALUADO",
                    "evaluacion_id": int(latest["id"]),
                    "periodo": str(latest.get("periodo") or ""),
                    "fecha": str(latest.get("fecha") or ""),
                    "evaluador_nombre": str(latest.get("evaluador_nombre") or ""),
                    "observaciones": str(latest.get("observaciones") or ""),
                    "plan_accion": str(latest.get("plan_accion") or ""),
                    "promedio_global": prom_g,
                    "promedio_nr_global": float(latest.get("promedio_nr_global") or 4.0),
                    "porcentaje_cumplimiento": pct_c,
                    "semaforo": sem_p,
                    "score_erp": s_erp,
                    "score_numerico": s_num,
                    "score_comp": s_cmp,
                    "porcentaje_datos_duros": round(pct_duros, 1),
                    "pilares": pilares_snap,
                    "ramas_desglose": ramas_snap,
                    "detalles_criterios": det_crit,
                    "criterios_resumen": crit_res,
                    "total_evaluaciones_puesto": n_ev,
                }
                evaluados_list.append(item_p)
            else:
                s_erp_live = (
                    float(tel_emp["score_erp"])
                    if (tel_emp and tel_emp.get("score_erp") is not None and w_erp > 0.0)
                    else None
                )
                item_p = {
                    "puesto_id": pid,
                    "puesto_nombre": str(p_meta.get("nombre") or ""),
                    "area": str(p_meta.get("area") or ""),
                    "peso_pilar_erp": w_erp,
                    "peso_pilar_numerico": w_num,
                    "peso_pilar_competencias": w_cmp,
                    "es_principal": pid in principal_set,
                    "peso_en_perfil": peso_map.get(pid, 0.0),
                    "estado": "PENDIENTE",
                    "evaluacion_id": None,
                    "periodo": per_filter,
                    "fecha": "",
                    "evaluador_nombre": "",
                    "observaciones": "",
                    "plan_accion": "",
                    "promedio_global": 0.0,
                    "promedio_nr_global": 4.0,
                    "porcentaje_cumplimiento": 0.0,
                    "semaforo": "SIN_DATOS",
                    "score_erp": s_erp_live,
                    "score_numerico": None,
                    "score_comp": None,
                    "porcentaje_datos_duros": 0.0,
                    "pilares": {},
                    "ramas_desglose": [],
                    "detalles_criterios": [],
                    "criterios_resumen": crit_res,
                    "total_evaluaciones_puesto": 0,
                }
            puestos_detalle.append(item_p)

        n_asig = len(puestos_detalle)
        n_eval = len(evaluados_list)
        if n_asig == 0 and not evaluados_list:
            # Colaborador aún sin puestos asignados: mostrar en tab si no hay filtro de puesto
            if puesto_id is not None or area_filter:
                continue

        total_asig_global += n_asig
        total_eval_puestos_global += n_eval

        if evaluados_list:
            pesos_ev = [float(x.get("peso_en_perfil") or 0.0) for x in evaluados_list]
            if all(w > 0.0 for w in pesos_ev) and not _es_peso_uniforme(pesos_ev):
                tw = sum(pesos_ev) or 1.0
                prom_con = round(sum(x["promedio_global"] * float(x["peso_en_perfil"]) for x in evaluados_list) / tw, 2)
                pct_con = round(sum(x["porcentaje_cumplimiento"] * float(x["peso_en_perfil"]) for x in evaluados_list) / tw, 2)
            else:
                prom_con = round(sum(x["promedio_global"] for x in evaluados_list) / n_eval, 2)
                pct_con = round(sum(x["porcentaje_cumplimiento"] for x in evaluados_list) / n_eval, 2)
            has_hard_data = any((x.get("porcentaje_datos_duros") or 0.0) > 0.0 for x in evaluados_list)
            sem_con = calcular_semaforo_matriz(
                pct_con,
                90.0 if has_hard_data else 100.0,
                75.0 if has_hard_data else 85.0,
            )
            erps_v = [float(x["score_erp"]) for x in evaluados_list if x.get("score_erp") is not None]
            nums_v = [float(x["score_numerico"]) for x in evaluados_list if x.get("score_numerico") is not None]
            cmps_v = [float(x["score_comp"]) for x in evaluados_list if x.get("score_comp") is not None]
            duros_v = [float(x.get("porcentaje_datos_duros") or 0.0) for x in evaluados_list]
            score_erp_emp: Optional[float] = round(sum(erps_v) / len(erps_v), 2) if erps_v else (
                round(float(tel_emp["score_erp"]), 2) if tel_emp and tel_emp.get("score_erp") is not None else None
            )
            score_num_emp: Optional[float] = round(sum(nums_v) / len(nums_v), 2) if nums_v else None
            score_cmp_emp: Optional[float] = round(sum(cmps_v) / len(cmps_v), 2) if cmps_v else None
            pct_duros_emp = round(sum(duros_v) / len(duros_v), 1) if duros_v else 0.0
        else:
            prom_con = 0.0
            pct_con = 0.0
            sem_con = "SIN_DATOS"
            score_erp_emp = round(float(tel_emp["score_erp"]), 2) if tel_emp and tel_emp.get("score_erp") is not None else None
            score_num_emp = None
            score_cmp_emp = None
            pct_duros_emp = 0.0

        # Tendencia 6 meses y delta vs mes anterior
        tendencia_6m: List[Dict[str, Any]] = []
        for m in meses_6:
            evs_m = hist_by_emp_per.get((eid, m), [])
            if evs_m:
                sg = round(sum(float(x.get("porcentaje_cumplimiento") or 0.0) for x in evs_m) / len(evs_m), 1)
                erps_m = [float(x["score_erp"]) for x in evs_m if x.get("score_erp") is not None]
                nums_m = [float(x["score_numerico"]) for x in evs_m if x.get("score_numerico") is not None]
                cmps_m = [float(x["score_comp"]) for x in evs_m if x.get("score_comp") is not None]
                tendencia_6m.append({
                    "periodo": m,
                    "label": _label_mes_corto(m),
                    "score_global": sg,
                    "score_erp": round(sum(erps_m) / len(erps_m), 1) if erps_m else None,
                    "score_numerico": round(sum(nums_m) / len(nums_m), 1) if nums_m else None,
                    "score_comp": round(sum(cmps_m) / len(cmps_m), 1) if cmps_m else sg,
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

        delta_mes: Optional[float] = None
        if n_eval > 0 and mes_anterior:
            prev_evs = hist_by_emp_per.get((eid, mes_anterior), [])
            if prev_evs:
                prev_pct = sum(float(x.get("porcentaje_cumplimiento") or 0.0) for x in prev_evs) / len(prev_evs)
                delta_mes = round(pct_con - prev_pct, 1)

        evals_emp_del = [dict(d) for d in (delegaciones_by_eval or {}).get(eid, [])]
        ranking.append({
            "personal_id": eid,
            "nombre": nombre,
            "puesto_legacy": str(emp.get("puesto") or ""),
            "usuario_id": emp.get("usuario_id"),
            "puestos_confirmados_admin": bool(emp.get("puestos_confirmados_admin", False)),
            "evaluadores_asignados": evals_emp_del,
            "puestos_asignados": puestos_detalle,
            "cobertura_puestos": {"evaluados": n_eval, "asignados": n_asig},
            "promedio_consolidado": prom_con,
            "cumplimiento_consolidado": pct_con,
            "semaforo_consolidado": sem_con,
            "score_erp": score_erp_emp,
            "score_numerico": score_num_emp,
            "score_comp": score_cmp_emp,
            "porcentaje_datos_duros": pct_duros_emp,
            "delta_mes_anterior": delta_mes,
            "tendencia_6m": tendencia_6m,
            "calidad_pdf_porcentaje": _match_calidad_pdf(emp, calidad_pdf_map or {}),
        })

    # Ordenar: primero los evaluados de mayor a menor % cumplimiento, luego pendientes alfabéticamente
    ranking.sort(
        key=lambda r: (
            0 if r["cobertura_puestos"]["evaluados"] > 0 else 1,
            -float(r["cumplimiento_consolidado"]),
            -float(r["promedio_consolidado"]),
            r["nombre"].lower(),
        )
    )
    for idx, row in enumerate(ranking, 1):
        row["posicion"] = idx

    evaluados_rows = [r for r in ranking if r["cobertura_puestos"]["evaluados"] > 0]
    prom_equipo = (
        round(sum(r["cumplimiento_consolidado"] for r in evaluados_rows) / len(evaluados_rows), 2)
        if evaluados_rows
        else 0.0
    )
    prom_escala_equipo = (
        round(sum(r["promedio_consolidado"] for r in evaluados_rows) / len(evaluados_rows), 2)
        if evaluados_rows
        else 0.0
    )
    if evaluados_rows:
        best_pct = max(r["cumplimiento_consolidado"] for r in evaluados_rows)
        lideres = [r["nombre"] for r in evaluados_rows if abs(r["cumplimiento_consolidado"] - best_pct) < 0.05]
        mejor_txt = f"{lideres[0]} ({best_pct:.1f}%)" if len(lideres) == 1 else f"{len(lideres)} empatados ({best_pct:.1f}%)"
    else:
        best_pct = 0.0
        lideres = []
        mejor_txt = "Sin evaluaciones"

    erp_team_vals = [float(r["score_erp"]) for r in ranking if r.get("score_erp") is not None]
    num_team_vals = [float(r["score_numerico"]) for r in evaluados_rows if r.get("score_numerico") is not None]
    cmp_team_vals = [float(r["score_comp"]) for r in evaluados_rows if r.get("score_comp") is not None]
    duros_team_vals = [float(r.get("porcentaje_datos_duros") or 0.0) for r in evaluados_rows]
    deltas_team_vals = [float(r["delta_mes_anterior"]) for r in evaluados_rows if r.get("delta_mes_anterior") is not None]

    puestos_act = [p for p in puestos if p.get("activo", True)]
    meta_v_ref = round(sum(float(p.get("meta_verde") or 100.0) for p in puestos_act) / len(puestos_act), 1) if puestos_act else 100.0
    meta_a_ref = round(sum(float(p.get("meta_amarillo") or 85.0) for p in puestos_act) / len(puestos_act), 1) if puestos_act else 85.0

    return {
        "ok": True,
        "kpis": {
            "promedio_cumplimiento": prom_equipo,
            "promedio_escala": prom_escala_equipo,
            "cumplimiento_erp_promedio": round(sum(erp_team_vals) / len(erp_team_vals), 1) if erp_team_vals else None,
            "cumplimiento_numerico_promedio": round(sum(num_team_vals) / len(num_team_vals), 1) if num_team_vals else None,
            "cumplimiento_competencias_promedio": round(sum(cmp_team_vals) / len(cmp_team_vals), 1) if cmp_team_vals else None,
            "indice_objetividad": round(sum(duros_team_vals) / len(duros_team_vals), 1) if duros_team_vals else 0.0,
            "delta_equipo_mes_anterior": round(sum(deltas_team_vals) / len(deltas_team_vals), 1) if deltas_team_vals else None,
            "mejor_desempeno": {"texto": mejor_txt, "cumplimiento": best_pct, "lideres": lideres},
            "cobertura_puestos": {
                "evaluados": total_eval_puestos_global,
                "asignados": total_asig_global,
                "colaboradores_evaluados": len(evaluados_rows),
                "total_colaboradores": len(ranking),
            },
            "semaforo_global": {
                "verde": sum(1 for r in evaluados_rows if r["semaforo_consolidado"] == "VERDE"),
                "amarillo": sum(1 for r in evaluados_rows if r["semaforo_consolidado"] == "AMARILLO"),
                "rojo": sum(1 for r in evaluados_rows if r["semaforo_consolidado"] == "ROJO"),
                "pendientes": sum(1 for r in ranking if r["cobertura_puestos"]["evaluados"] == 0),
                "meta_verde": meta_v_ref,
                "meta_amarillo": meta_a_ref,
            },
        },
        "ranking": ranking,
    }


def construir_estado_colaborador(
    *,
    colaborador: Mapping[str, Any],
    asignaciones: Sequence[Mapping[str, Any]],
    puestos_completos: Sequence[Mapping[str, Any]],
    evaluaciones_periodo: Sequence[Mapping[str, Any]],
    detalles_by_eval: Mapping[int, Sequence[Mapping[str, Any]]],
    periodo: str,
    overrides_by_pp: Optional[Mapping[Tuple[int, int], Mapping[int, Mapping[str, Any]]]] = None,
) -> Dict[str, Any]:
    """Construye el estado multi-puesto de un colaborador en un periodo para `Evaluar Personal`."""
    eid = int(colaborador["id"])
    puestos_map = {int(p["id"]): dict(p) for p in puestos_completos}
    emp_asigs = [
        dict(a) for a in asignaciones
        if int(a["personal_id"]) == eid and a.get("activo", True) and int(a["puesto_id"]) in puestos_map
    ]
    emp_asigs.sort(
        key=lambda a: (0 if a.get("es_principal") else 1, int(puestos_map[int(a["puesto_id"])].get("orden") or 0))
    )

    ev_by_puesto: Dict[int, Dict[str, Any]] = {}
    for ev in sorted(
        evaluaciones_periodo or [],
        key=lambda x: (str(x.get("fecha") or ""), int(x.get("id") or 0)),
        reverse=True,
    ):
        if int(ev["personal_id"]) == eid:
            pid = int(ev["puesto_id"])
            if pid not in ev_by_puesto:
                ev_by_puesto[pid] = dict(ev)

    puestos_estado: List[Dict[str, Any]] = []
    for a in emp_asigs:
        pid = int(a["puesto_id"])
        p_full = puestos_map[pid]
        def_pe, def_pn, def_pc = pesos_pilares_default_puesto(
            str(p_full.get("nombre") or ""),
            str(p_full.get("area") or ""),
        )
        w_erp = float(p_full["peso_pilar_erp"]) if p_full.get("peso_pilar_erp") is not None else def_pe
        w_num = float(p_full["peso_pilar_numerico"]) if p_full.get("peso_pilar_numerico") is not None else def_pn
        w_cmp = float(p_full["peso_pilar_competencias"]) if p_full.get("peso_pilar_competencias") is not None else def_pc

        ev = ev_by_puesto.get(pid)
        estado_ev = None
        if ev is not None:
            eid_ev = int(ev["id"])
            pil_raw = ev.get("pilares")
            if not isinstance(pil_raw, dict):
                try:
                    pil_raw = json.loads(str(ev.get("pilares_json") or "{}"))
                except Exception:
                    pil_raw = {}
            estado_ev = {
                "id": eid_ev,
                "periodo": str(ev.get("periodo") or periodo),
                "fecha": str(ev.get("fecha") or ""),
                "folio_referencia": str(ev.get("folio_referencia") or ""),
                "observaciones": str(ev.get("observaciones") or ""),
                "plan_accion": str(ev.get("plan_accion") or ""),
                "evaluador_nombre": str(ev.get("evaluador_nombre") or ""),
                "promedio_global": float(ev.get("promedio_global") or 0.0),
                "promedio_nr_global": float(ev.get("promedio_nr_global") or 4.0),
                "porcentaje_cumplimiento": float(ev.get("porcentaje_cumplimiento") or 0.0),
                "semaforo": str(ev.get("semaforo") or "ROJO"),
                "score_erp": float(ev["score_erp"]) if ev.get("score_erp") is not None else None,
                "score_numerico": float(ev["score_numerico"]) if ev.get("score_numerico") is not None else None,
                "score_comp": float(ev["score_comp"]) if ev.get("score_comp") is not None else None,
                "porcentaje_datos_duros": float(ev.get("porcentaje_datos_duros") or 0.0),
                "pilares": pil_raw,
                "promedios_ramas": json.loads(str(ev.get("promedios_ramas_json") or "[]"))
                if not isinstance(ev.get("promedios_ramas"), list)
                else ev["promedios_ramas"],
                "detalles": list(detalles_by_eval.get(eid_ev, [])),
            }
        puestos_estado.append({
            "puesto_id": pid,
            "nombre": str(p_full.get("nombre") or ""),
            "area": str(p_full.get("area") or ""),
            "reporta_a": str(p_full.get("reporta_a") or ""),
            "nivel_riesgo": str(p_full.get("nivel_riesgo") or ""),
            "escala_max": float(p_full.get("escala_max") or 5.0),
            "meta_verde": float(p_full.get("meta_verde") or 100.0),
            "meta_amarillo": float(p_full.get("meta_amarillo") or 85.0),
            "peso_pilar_erp": w_erp,
            "peso_pilar_numerico": w_num,
            "peso_pilar_competencias": w_cmp,
            "es_principal": bool(a.get("es_principal")),
            "peso_en_perfil": float(a.get("peso_en_perfil") or 0.0),
            "estado": "EVALUADO" if ev is not None else "PENDIENTE",
            "evaluacion": estado_ev,
            "ramas": resolver_ramas_efectivas_colaborador(
                p_full.get("ramas") or [],
                eid,
                (overrides_by_pp or {}).get((eid, pid), {}),
            ),
        })

    n_eval = sum(1 for x in puestos_estado if x["estado"] == "EVALUADO")
    colab_out = dict(colaborador)
    confirmado_admin = bool(colab_out.get("puestos_confirmados_admin", False))
    colab_out["puestos_confirmados_admin"] = confirmado_admin
    return {
        "ok": True,
        "personal": colab_out,
        "puestos_confirmados_admin": confirmado_admin,
        "periodo": str(periodo or ""),
        "cobertura": {"evaluados": n_eval, "asignados": len(puestos_estado)},
        "puestos": puestos_estado,
    }


# ---------------------------------------------------------------------------
# DDL idempotente (PostgreSQL & SQLite) + Seeder / Importador
# ---------------------------------------------------------------------------

DDL_MATRIZ_PG: Tuple[str, ...] = (
    "ALTER TABLE kpi_global_personal ADD COLUMN IF NOT EXISTS puestos_confirmados_admin BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE kpi_global_personal ADD COLUMN IF NOT EXISTS reporta_a_personal_id INTEGER REFERENCES kpi_global_personal(id) ON DELETE SET NULL",
    "ALTER TABLE kpi_global_personal ADD COLUMN IF NOT EXISTS es_raiz_organigrama BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE kpi_global_personal ADD COLUMN IF NOT EXISTS nivel_organigrama INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE kpi_global_personal ADD COLUMN IF NOT EXISTS orden_organigrama INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE kpi_global_personal ADD COLUMN IF NOT EXISTS etiqueta_organigrama TEXT NOT NULL DEFAULT ''",
    "CREATE INDEX IF NOT EXISTS idx_kpi_personal_reporta_a ON kpi_global_personal(reporta_a_personal_id)",
    """
    CREATE TABLE IF NOT EXISTS kpi_matriz_puestos (
        id            SERIAL PRIMARY KEY,
        codigo        TEXT NOT NULL UNIQUE,
        nombre        TEXT NOT NULL UNIQUE,
        area          TEXT NOT NULL DEFAULT 'General',
        reporta_a     TEXT NOT NULL DEFAULT '',
        nivel_riesgo  TEXT NOT NULL DEFAULT '',
        descripcion   TEXT NOT NULL DEFAULT '',
        escala_max    DOUBLE PRECISION NOT NULL DEFAULT 5.0,
        meta_verde    DOUBLE PRECISION NOT NULL DEFAULT 100.0,
        meta_amarillo DOUBLE PRECISION NOT NULL DEFAULT 85.0,
        orden         INTEGER NOT NULL DEFAULT 0,
        activo        BOOLEAN NOT NULL DEFAULT TRUE,
        updated_at    TIMESTAMP DEFAULT NOW()
    )
    """,
    "ALTER TABLE kpi_matriz_puestos ADD COLUMN IF NOT EXISTS reporta_a TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE kpi_matriz_puestos ADD COLUMN IF NOT EXISTS nivel_riesgo TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE kpi_matriz_puestos ADD COLUMN IF NOT EXISTS peso_pilar_erp DOUBLE PRECISION NOT NULL DEFAULT 50.0",
    "ALTER TABLE kpi_matriz_puestos ADD COLUMN IF NOT EXISTS peso_pilar_numerico DOUBLE PRECISION NOT NULL DEFAULT 30.0",
    "ALTER TABLE kpi_matriz_puestos ADD COLUMN IF NOT EXISTS peso_pilar_competencias DOUBLE PRECISION NOT NULL DEFAULT 20.0",
    "ALTER TABLE kpi_matriz_puestos ADD COLUMN IF NOT EXISTS pilares_inicializados BOOLEAN NOT NULL DEFAULT FALSE",
    """
    CREATE TABLE IF NOT EXISTS kpi_matriz_ramas (
        id           SERIAL PRIMARY KEY,
        puesto_id    INTEGER NOT NULL REFERENCES kpi_matriz_puestos(id) ON DELETE CASCADE,
        codigo       TEXT NOT NULL,
        nombre       TEXT NOT NULL,
        tipo_captura TEXT NOT NULL DEFAULT 'ESCALA_1_5',
        peso_rama    DOUBLE PRECISION NOT NULL DEFAULT 0.0,
        orden        INTEGER NOT NULL DEFAULT 0,
        activo       BOOLEAN NOT NULL DEFAULT TRUE,
        CONSTRAINT uq_kpi_matriz_rama_puesto_cod UNIQUE (puesto_id, codigo)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS kpi_matriz_criterios (
        id              SERIAL PRIMARY KEY,
        rama_id         INTEGER NOT NULL REFERENCES kpi_matriz_ramas(id) ON DELETE CASCADE,
        codigo          TEXT NOT NULL,
        nombre          TEXT NOT NULL,
        nivel_requerido DOUBLE PRECISION NOT NULL DEFAULT 4.0,
        peso_criterio   DOUBLE PRECISION NOT NULL DEFAULT 0.0,
        meta_referencia TEXT NOT NULL DEFAULT '',
        personal_id     INTEGER REFERENCES kpi_global_personal(id) ON DELETE CASCADE,
        tipo_medicion   TEXT NOT NULL DEFAULT 'COMPETENCIA_NR',
        clave_telemetria TEXT NOT NULL DEFAULT '',
        unidad_medida   TEXT NOT NULL DEFAULT '',
        meta_numerica   DOUBLE PRECISION,
        direccion_meta  TEXT NOT NULL DEFAULT 'MAYOR_MEJOR',
        requiere_evidencia BOOLEAN NOT NULL DEFAULT TRUE,
        rubrica_json    TEXT NOT NULL DEFAULT '{}',
        orden           INTEGER NOT NULL DEFAULT 0,
        activo          BOOLEAN NOT NULL DEFAULT TRUE,
        CONSTRAINT uq_kpi_matriz_crit_rama_cod UNIQUE (rama_id, codigo)
    )
    """,
    "ALTER TABLE kpi_matriz_criterios ADD COLUMN IF NOT EXISTS meta_referencia TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE kpi_matriz_criterios ADD COLUMN IF NOT EXISTS personal_id INTEGER REFERENCES kpi_global_personal(id) ON DELETE CASCADE",
    "ALTER TABLE kpi_matriz_criterios ADD COLUMN IF NOT EXISTS tipo_medicion TEXT NOT NULL DEFAULT 'COMPETENCIA_NR'",
    "ALTER TABLE kpi_matriz_criterios ADD COLUMN IF NOT EXISTS clave_telemetria TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE kpi_matriz_criterios ADD COLUMN IF NOT EXISTS unidad_medida TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE kpi_matriz_criterios ADD COLUMN IF NOT EXISTS meta_numerica DOUBLE PRECISION",
    "ALTER TABLE kpi_matriz_criterios ADD COLUMN IF NOT EXISTS direccion_meta TEXT NOT NULL DEFAULT 'MAYOR_MEJOR'",
    "ALTER TABLE kpi_matriz_criterios ADD COLUMN IF NOT EXISTS requiere_evidencia BOOLEAN NOT NULL DEFAULT TRUE",
    """
    CREATE TABLE IF NOT EXISTS kpi_personal_puestos (
        id             SERIAL PRIMARY KEY,
        personal_id    INTEGER NOT NULL REFERENCES kpi_global_personal(id) ON DELETE CASCADE,
        puesto_id      INTEGER NOT NULL REFERENCES kpi_matriz_puestos(id) ON DELETE CASCADE,
        es_principal   BOOLEAN NOT NULL DEFAULT FALSE,
        peso_en_perfil DOUBLE PRECISION NOT NULL DEFAULT 0.0,
        activo         BOOLEAN NOT NULL DEFAULT TRUE,
        asignado_at    TIMESTAMP DEFAULT NOW(),
        CONSTRAINT uq_kpi_personal_puesto UNIQUE (personal_id, puesto_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS kpi_global_delegaciones (
        id                    SERIAL PRIMARY KEY,
        evaluador_usuario_id  INTEGER,
        evaluador_personal_id INTEGER,
        evaluado_personal_id  INTEGER NOT NULL REFERENCES kpi_global_personal(id) ON DELETE CASCADE,
        puede_evaluar         BOOLEAN NOT NULL DEFAULT TRUE,
        puede_asignar_perfiles BOOLEAN NOT NULL DEFAULT TRUE,
        puede_editar_metricas BOOLEAN NOT NULL DEFAULT TRUE,
        asignado_por          TEXT NOT NULL DEFAULT '',
        created_at            TIMESTAMP NOT NULL DEFAULT NOW(),
        updated_at            TIMESTAMP NOT NULL DEFAULT NOW(),
        CONSTRAINT uq_kpi_deleg_eval_pers UNIQUE (evaluador_usuario_id, evaluado_personal_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_kpi_deleg_evaluador ON kpi_global_delegaciones(evaluador_usuario_id)",
    "CREATE INDEX IF NOT EXISTS idx_kpi_deleg_evaluado ON kpi_global_delegaciones(evaluado_personal_id)",
    """
    CREATE TABLE IF NOT EXISTS kpi_global_personal_criterio_overrides (
        id                       SERIAL PRIMARY KEY,
        personal_id              INTEGER NOT NULL REFERENCES kpi_global_personal(id) ON DELETE CASCADE,
        puesto_id                INTEGER NOT NULL REFERENCES kpi_matriz_puestos(id) ON DELETE CASCADE,
        criterio_id              INTEGER NOT NULL REFERENCES kpi_matriz_criterios(id) ON DELETE CASCADE,
        rama_id_override         INTEGER,
        nombre_override          TEXT,
        nivel_requerido_override DOUBLE PRECISION,
        peso_criterio_override   DOUBLE PRECISION,
        meta_referencia_override TEXT,
        rubrica_json_override    TEXT,
        activo                   BOOLEAN NOT NULL DEFAULT TRUE,
        updated_by               TEXT NOT NULL DEFAULT '',
        updated_at               TIMESTAMP NOT NULL DEFAULT NOW(),
        CONSTRAINT uq_kpi_per_crit_ov UNIQUE (personal_id, puesto_id, criterio_id)
    )
    """,
    "ALTER TABLE kpi_global_personal_criterio_overrides ADD COLUMN IF NOT EXISTS tipo_medicion_override TEXT",
    "ALTER TABLE kpi_global_personal_criterio_overrides ADD COLUMN IF NOT EXISTS clave_telemetria_override TEXT",
    "ALTER TABLE kpi_global_personal_criterio_overrides ADD COLUMN IF NOT EXISTS unidad_medida_override TEXT",
    "ALTER TABLE kpi_global_personal_criterio_overrides ADD COLUMN IF NOT EXISTS meta_numerica_override DOUBLE PRECISION",
    "ALTER TABLE kpi_global_personal_criterio_overrides ADD COLUMN IF NOT EXISTS direccion_meta_override TEXT",
    "ALTER TABLE kpi_global_personal_criterio_overrides ADD COLUMN IF NOT EXISTS requiere_evidencia_override BOOLEAN",
    "CREATE INDEX IF NOT EXISTS idx_kpi_per_crit_ov_pp ON kpi_global_personal_criterio_overrides(personal_id, puesto_id)",
    """
    CREATE TABLE IF NOT EXISTS kpi_matriz_evaluaciones (
        id                      SERIAL PRIMARY KEY,
        personal_id             INTEGER NOT NULL REFERENCES kpi_global_personal(id) ON DELETE CASCADE,
        puesto_id               INTEGER NOT NULL REFERENCES kpi_matriz_puestos(id) ON DELETE CASCADE,
        periodo                 TEXT NOT NULL,
        fecha                   DATE NOT NULL,
        evaluador_id            INTEGER,
        evaluador_nombre        TEXT NOT NULL DEFAULT 'Administrador',
        folio_referencia        TEXT NOT NULL DEFAULT '',
        observaciones           TEXT NOT NULL DEFAULT '',
        promedios_ramas_json    TEXT NOT NULL DEFAULT '[]',
        promedio_nr_global      DOUBLE PRECISION NOT NULL DEFAULT 4.0,
        promedio_global         DOUBLE PRECISION NOT NULL DEFAULT 0.0,
        porcentaje_cumplimiento DOUBLE PRECISION NOT NULL DEFAULT 0.0,
        semaforo                TEXT NOT NULL DEFAULT 'ROJO',
        score_erp               DOUBLE PRECISION,
        score_numerico          DOUBLE PRECISION,
        score_comp              DOUBLE PRECISION,
        porcentaje_datos_duros  DOUBLE PRECISION NOT NULL DEFAULT 0.0,
        pilares_json            TEXT NOT NULL DEFAULT '{}',
        plan_accion             TEXT NOT NULL DEFAULT '',
        created_at              TIMESTAMP DEFAULT NOW(),
        updated_at              TIMESTAMP DEFAULT NOW()
    )
    """,
    "ALTER TABLE kpi_matriz_evaluaciones ADD COLUMN IF NOT EXISTS score_erp DOUBLE PRECISION",
    "ALTER TABLE kpi_matriz_evaluaciones ADD COLUMN IF NOT EXISTS score_numerico DOUBLE PRECISION",
    "ALTER TABLE kpi_matriz_evaluaciones ADD COLUMN IF NOT EXISTS score_comp DOUBLE PRECISION",
    "ALTER TABLE kpi_matriz_evaluaciones ADD COLUMN IF NOT EXISTS porcentaje_datos_duros DOUBLE PRECISION NOT NULL DEFAULT 0.0",
    "ALTER TABLE kpi_matriz_evaluaciones ADD COLUMN IF NOT EXISTS pilares_json TEXT NOT NULL DEFAULT '{}'",
    "ALTER TABLE kpi_matriz_evaluaciones ADD COLUMN IF NOT EXISTS plan_accion TEXT NOT NULL DEFAULT ''",
    """
    CREATE TABLE IF NOT EXISTS kpi_matriz_evaluacion_detalles (
        id                     SERIAL PRIMARY KEY,
        evaluacion_id          INTEGER NOT NULL REFERENCES kpi_matriz_evaluaciones(id) ON DELETE CASCADE,
        rama_id                INTEGER NOT NULL REFERENCES kpi_matriz_ramas(id) ON DELETE CASCADE,
        criterio_id            INTEGER NOT NULL REFERENCES kpi_matriz_criterios(id) ON DELETE CASCADE,
        valor_numerico         DOUBLE PRECISION,
        nivel_requerido_snap   DOUBLE PRECISION NOT NULL DEFAULT 4.0,
        porcentaje_equivalente DOUBLE PRECISION,
        comentario             TEXT NOT NULL DEFAULT '',
        valor_real             DOUBLE PRECISION,
        valor_meta             DOUBLE PRECISION,
        evidencia_texto        TEXT NOT NULL DEFAULT '',
        fuente_datos           TEXT NOT NULL DEFAULT 'EVALUACION_NR',
        detalle_folios_json    TEXT,
        CONSTRAINT uq_kpi_matriz_det_eval_crit UNIQUE (evaluacion_id, criterio_id)
    )
    """,
    "ALTER TABLE kpi_matriz_evaluacion_detalles ADD COLUMN IF NOT EXISTS valor_real DOUBLE PRECISION",
    "ALTER TABLE kpi_matriz_evaluacion_detalles ADD COLUMN IF NOT EXISTS valor_meta DOUBLE PRECISION",
    "ALTER TABLE kpi_matriz_evaluacion_detalles ADD COLUMN IF NOT EXISTS evidencia_texto TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE kpi_matriz_evaluacion_detalles ADD COLUMN IF NOT EXISTS fuente_datos TEXT NOT NULL DEFAULT 'EVALUACION_NR'",
    "ALTER TABLE kpi_matriz_evaluacion_detalles ADD COLUMN IF NOT EXISTS detalle_folios_json TEXT",
    """
    CREATE TABLE IF NOT EXISTS kpi_global_excepciones_erp (
        id               SERIAL PRIMARY KEY,
        personal_id      INTEGER NOT NULL REFERENCES kpi_global_personal(id) ON DELETE CASCADE,
        periodo          TEXT NOT NULL,
        clave_telemetria TEXT NOT NULL,
        folio            TEXT NOT NULL,
        motivo           TEXT NOT NULL,
        aprobado_por     TEXT NOT NULL DEFAULT '',
        created_at       TIMESTAMP NOT NULL DEFAULT NOW(),
        CONSTRAINT uq_kpi_exc_erp UNIQUE (personal_id, periodo, clave_telemetria, folio)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_kpi_excepciones_personal_periodo ON kpi_global_excepciones_erp (personal_id, periodo)",
    "CREATE INDEX IF NOT EXISTS idx_kpi_m_eval_per_puesto ON kpi_matriz_evaluaciones (personal_id, puesto_id, periodo)",
    "CREATE INDEX IF NOT EXISTS idx_kpi_m_eval_periodo ON kpi_matriz_evaluaciones (periodo, fecha DESC)",
    "CREATE INDEX IF NOT EXISTS idx_kpi_m_det_eval ON kpi_matriz_evaluacion_detalles (evaluacion_id)",
)

DDL_MATRIZ_SQLITE: Tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS kpi_global_areas (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        nombre TEXT NOT NULL UNIQUE,
        descripcion TEXT,
        activa INTEGER NOT NULL DEFAULT 1,
        creado_en TEXT DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS kpi_global_personal (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        area_id INTEGER NOT NULL,
        codigo_empleado TEXT NOT NULL UNIQUE,
        nombre_completo TEXT NOT NULL,
        puesto TEXT NOT NULL DEFAULT '',
        usuario_id INTEGER,
        puestos_confirmados_admin INTEGER NOT NULL DEFAULT 0,
        reporta_a_personal_id INTEGER,
        es_raiz_organigrama INTEGER NOT NULL DEFAULT 0,
        nivel_organigrama INTEGER NOT NULL DEFAULT 0,
        orden_organigrama INTEGER NOT NULL DEFAULT 0,
        etiqueta_organigrama TEXT NOT NULL DEFAULT '',
        activo INTEGER NOT NULL DEFAULT 1,
        creado_en TEXT DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS kpi_matriz_puestos (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        codigo TEXT NOT NULL UNIQUE,
        nombre TEXT NOT NULL UNIQUE,
        area TEXT NOT NULL DEFAULT 'General',
        reporta_a TEXT NOT NULL DEFAULT '',
        nivel_riesgo TEXT NOT NULL DEFAULT '',
        descripcion TEXT NOT NULL DEFAULT '',
        escala_max REAL NOT NULL DEFAULT 5.0,
        meta_verde REAL NOT NULL DEFAULT 100.0,
        meta_amarillo REAL NOT NULL DEFAULT 85.0,
        peso_pilar_erp REAL NOT NULL DEFAULT 50.0,
        peso_pilar_numerico REAL NOT NULL DEFAULT 30.0,
        peso_pilar_competencias REAL NOT NULL DEFAULT 20.0,
        pilares_inicializados INTEGER NOT NULL DEFAULT 0,
        orden INTEGER NOT NULL DEFAULT 0,
        activo INTEGER NOT NULL DEFAULT 1,
        updated_at TEXT DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS kpi_matriz_ramas (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        puesto_id INTEGER NOT NULL REFERENCES kpi_matriz_puestos(id) ON DELETE CASCADE,
        codigo TEXT NOT NULL,
        nombre TEXT NOT NULL,
        tipo_captura TEXT NOT NULL DEFAULT 'ESCALA_1_5',
        peso_rama REAL NOT NULL DEFAULT 0.0,
        orden INTEGER NOT NULL DEFAULT 0,
        activo INTEGER NOT NULL DEFAULT 1,
        UNIQUE (puesto_id, codigo)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS kpi_matriz_criterios (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        rama_id INTEGER NOT NULL REFERENCES kpi_matriz_ramas(id) ON DELETE CASCADE,
        codigo TEXT NOT NULL,
        nombre TEXT NOT NULL,
        nivel_requerido REAL NOT NULL DEFAULT 4.0,
        peso_criterio REAL NOT NULL DEFAULT 0.0,
        meta_referencia TEXT NOT NULL DEFAULT '',
        personal_id INTEGER REFERENCES kpi_global_personal(id) ON DELETE CASCADE,
        tipo_medicion TEXT NOT NULL DEFAULT 'COMPETENCIA_NR',
        clave_telemetria TEXT NOT NULL DEFAULT '',
        unidad_medida TEXT NOT NULL DEFAULT '',
        meta_numerica REAL,
        direccion_meta TEXT NOT NULL DEFAULT 'MAYOR_MEJOR',
        requiere_evidencia INTEGER NOT NULL DEFAULT 1,
        rubrica_json TEXT NOT NULL DEFAULT '{}',
        orden INTEGER NOT NULL DEFAULT 0,
        activo INTEGER NOT NULL DEFAULT 1,
        UNIQUE (rama_id, codigo)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS kpi_personal_puestos (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        personal_id INTEGER NOT NULL REFERENCES kpi_global_personal(id) ON DELETE CASCADE,
        puesto_id INTEGER NOT NULL REFERENCES kpi_matriz_puestos(id) ON DELETE CASCADE,
        es_principal INTEGER NOT NULL DEFAULT 0,
        peso_en_perfil REAL NOT NULL DEFAULT 0.0,
        activo INTEGER NOT NULL DEFAULT 1,
        asignado_at TEXT DEFAULT CURRENT_TIMESTAMP,
        UNIQUE (personal_id, puesto_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS kpi_global_delegaciones (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        evaluador_usuario_id INTEGER,
        evaluador_personal_id INTEGER,
        evaluado_personal_id INTEGER NOT NULL REFERENCES kpi_global_personal(id) ON DELETE CASCADE,
        puede_evaluar INTEGER NOT NULL DEFAULT 1,
        puede_asignar_perfiles INTEGER NOT NULL DEFAULT 1,
        puede_editar_metricas INTEGER NOT NULL DEFAULT 1,
        asignado_por TEXT NOT NULL DEFAULT '',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
        UNIQUE (evaluador_usuario_id, evaluado_personal_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS kpi_global_personal_criterio_overrides (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        personal_id INTEGER NOT NULL REFERENCES kpi_global_personal(id) ON DELETE CASCADE,
        puesto_id INTEGER NOT NULL REFERENCES kpi_matriz_puestos(id) ON DELETE CASCADE,
        criterio_id INTEGER NOT NULL REFERENCES kpi_matriz_criterios(id) ON DELETE CASCADE,
        rama_id_override INTEGER,
        nombre_override TEXT,
        nivel_requerido_override REAL,
        peso_criterio_override REAL,
        meta_referencia_override TEXT,
        tipo_medicion_override TEXT,
        clave_telemetria_override TEXT,
        unidad_medida_override TEXT,
        meta_numerica_override REAL,
        direccion_meta_override TEXT,
        requiere_evidencia_override INTEGER,
        rubrica_json_override TEXT,
        activo INTEGER NOT NULL DEFAULT 1,
        updated_by TEXT NOT NULL DEFAULT '',
        updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
        UNIQUE (personal_id, puesto_id, criterio_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS kpi_matriz_evaluaciones (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        personal_id INTEGER NOT NULL REFERENCES kpi_global_personal(id) ON DELETE CASCADE,
        puesto_id INTEGER NOT NULL REFERENCES kpi_matriz_puestos(id) ON DELETE CASCADE,
        periodo TEXT NOT NULL,
        fecha TEXT NOT NULL,
        evaluador_id INTEGER,
        evaluador_nombre TEXT NOT NULL DEFAULT 'Administrador',
        folio_referencia TEXT NOT NULL DEFAULT '',
        observaciones TEXT NOT NULL DEFAULT '',
        promedios_ramas_json TEXT NOT NULL DEFAULT '[]',
        promedio_nr_global REAL NOT NULL DEFAULT 4.0,
        promedio_global REAL NOT NULL DEFAULT 0.0,
        porcentaje_cumplimiento REAL NOT NULL DEFAULT 0.0,
        semaforo TEXT NOT NULL DEFAULT 'ROJO',
        score_erp REAL,
        score_numerico REAL,
        score_comp REAL,
        porcentaje_datos_duros REAL NOT NULL DEFAULT 0.0,
        pilares_json TEXT NOT NULL DEFAULT '{}',
        plan_accion TEXT NOT NULL DEFAULT '',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS kpi_matriz_evaluacion_detalles (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        evaluacion_id INTEGER NOT NULL REFERENCES kpi_matriz_evaluaciones(id) ON DELETE CASCADE,
        rama_id INTEGER NOT NULL REFERENCES kpi_matriz_ramas(id) ON DELETE CASCADE,
        criterio_id INTEGER NOT NULL REFERENCES kpi_matriz_criterios(id) ON DELETE CASCADE,
        valor_numerico REAL,
        nivel_requerido_snap REAL NOT NULL DEFAULT 4.0,
        porcentaje_equivalente REAL,
        comentario TEXT NOT NULL DEFAULT '',
        valor_real REAL,
        valor_meta REAL,
        evidencia_texto TEXT NOT NULL DEFAULT '',
        fuente_datos TEXT NOT NULL DEFAULT 'EVALUACION_NR',
        detalle_folios_json TEXT,
        UNIQUE (evaluacion_id, criterio_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS kpi_global_excepciones_erp (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        personal_id INTEGER NOT NULL REFERENCES kpi_global_personal(id) ON DELETE CASCADE,
        periodo TEXT NOT NULL,
        clave_telemetria TEXT NOT NULL,
        folio TEXT NOT NULL,
        motivo TEXT NOT NULL,
        aprobado_por TEXT NOT NULL DEFAULT '',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        UNIQUE (personal_id, periodo, clave_telemetria, folio)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_kpi_excepciones_personal_periodo ON kpi_global_excepciones_erp (personal_id, periodo)",
)


async def importar_matriz_desde_parsed_async(
    db,
    parsed: Mapping[str, Any],
    *,
    actualizar_existentes: bool = True,
) -> Dict[str, Any]:
    """Importa/actualiza idempotentemente puestos, ramas y criterios desde dict parseado."""
    stats = {"puestos": 0, "ramas": 0, "criterios": 0}
    now_dt = ahora_mexico_naive()

    for p_item in parsed.get("puestos") or []:
        cod = str(p_item.get("codigo") or _slug_codigo(p_item.get("nombre") or "PUESTO")).strip().upper()
        nom = str(p_item.get("nombre") or "").strip()
        if not nom:
            continue
        area = str(p_item.get("area") or "General").strip()
        rep = str(p_item.get("reporta_a") or "").strip()
        ries = str(p_item.get("nivel_riesgo") or "").strip()
        desc = str(p_item.get("descripcion") or "").strip()
        esc_max = float(p_item.get("escala_max") or 5.0)
        m_v = float(p_item.get("meta_verde") if p_item.get("meta_verde") is not None else 100.0)
        m_a = float(p_item.get("meta_amarillo") if p_item.get("meta_amarillo") is not None else 85.0)
        orden = int(p_item.get("orden") or 0)

        existing = await db.fetchrow(
            "SELECT id FROM kpi_matriz_puestos WHERE codigo = $1 OR LOWER(TRIM(nombre)) = LOWER(TRIM($2)) LIMIT 1",
            cod,
            nom,
        )
        if existing:
            pid = int(existing["id"])
            if actualizar_existentes:
                await db.execute(
                    """
                    UPDATE kpi_matriz_puestos
                    SET nombre = $1, area = $2, reporta_a = $3, nivel_riesgo = $4,
                        descripcion = $5, escala_max = $6, meta_verde = $7,
                        meta_amarillo = $8, orden = $9, activo = TRUE, updated_at = $10
                    WHERE id = $11
                    """,
                    nom, area, rep, ries, desc, esc_max, m_v, m_a, orden, now_dt, pid,
                )
        else:
            row_p = await db.fetchrow(
                """
                INSERT INTO kpi_matriz_puestos (
                    codigo, nombre, area, reporta_a, nivel_riesgo, descripcion,
                    escala_max, meta_verde, meta_amarillo, orden, activo, updated_at
                )
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, TRUE, $11)
                RETURNING id
                """,
                cod, nom, area, rep, ries, desc, esc_max, m_v, m_a, orden, now_dt,
            )
            pid = int(row_p["id"])
        stats["puestos"] += 1

        for r_item in p_item.get("ramas") or []:
            rcod = str(r_item.get("codigo") or _slug_codigo(r_item.get("nombre") or "RAMA", max_len=24)).strip().upper()
            rnom = str(r_item.get("nombre") or rcod).strip()
            rtipo = str(r_item.get("tipo_captura") or "ESCALA_1_5").strip().upper()
            rpeso = float(r_item.get("peso_rama") or 0.0)
            rord = int(r_item.get("orden") or 0)

            ex_r = await db.fetchrow(
                "SELECT id FROM kpi_matriz_ramas WHERE puesto_id = $1 AND codigo = $2 LIMIT 1",
                pid, rcod,
            )
            if ex_r:
                rid = int(ex_r["id"])
                if actualizar_existentes:
                    await db.execute(
                        """
                        UPDATE kpi_matriz_ramas
                        SET nombre = $1, tipo_captura = $2, peso_rama = $3, orden = $4, activo = TRUE
                        WHERE id = $5
                        """,
                        rnom, rtipo, rpeso, rord, rid,
                    )
            else:
                row_r = await db.fetchrow(
                    """
                    INSERT INTO kpi_matriz_ramas (puesto_id, codigo, nombre, tipo_captura, peso_rama, orden, activo)
                    VALUES ($1, $2, $3, $4, $5, $6, TRUE)
                    RETURNING id
                    """,
                    pid, rcod, rnom, rtipo, rpeso, rord,
                )
                rid = int(row_r["id"])
            stats["ramas"] += 1

            for c_item in r_item.get("criterios") or []:
                ccod = str(c_item.get("codigo") or _slug_codigo(c_item.get("nombre") or "CRIT")).strip().upper()
                cnom = str(c_item.get("nombre") or "").strip()
                if not cnom:
                    continue
                cnr = float(c_item.get("nivel_requerido") if c_item.get("nivel_requerido") is not None else 4.0)
                cpeso = float(c_item.get("peso_criterio") or 0.0)
                rub_raw = c_item.get("rubrica_json")
                if not isinstance(rub_raw, str):
                    rub_raw = json.dumps(rub_raw or {}, ensure_ascii=False)
                cord = int(c_item.get("orden") or 0)

                ex_c = await db.fetchrow(
                    "SELECT id FROM kpi_matriz_criterios WHERE rama_id = $1 AND codigo = $2 LIMIT 1",
                    rid, ccod,
                )
                if ex_c:
                    cid = int(ex_c["id"])
                    if actualizar_existentes:
                        await db.execute(
                            """
                            UPDATE kpi_matriz_criterios
                            SET nombre = $1, nivel_requerido = $2, peso_criterio = $3,
                                rubrica_json = $4, orden = $5, activo = TRUE
                            WHERE id = $6
                            """,
                            cnom, cnr, cpeso, rub_raw, cord, cid,
                        )
                else:
                    await db.execute(
                        """
                        INSERT INTO kpi_matriz_criterios (
                            rama_id, codigo, nombre, nivel_requerido, peso_criterio, rubrica_json, orden, activo
                        )
                        VALUES ($1, $2, $3, $4, $5, $6, $7, TRUE)
                        """,
                        rid, ccod, cnom, cnr, cpeso, rub_raw, cord,
                    )
                stats["criterios"] += 1

    return stats


async def backfill_personal_puestos_async(db) -> int:
    """Asigna su puesto inicial en `kpi_personal_puestos` únicamente a personal aún no confirmado por Admin."""
    puestos = [dict(r) for r in await db.fetch("SELECT id, nombre, activo FROM kpi_matriz_puestos ORDER BY orden, id")]
    if not puestos:
        return 0
    personal = [
        dict(r)
        for r in await db.fetch(
            "SELECT id, puesto, COALESCE(puestos_confirmados_admin, FALSE) AS puestos_confirmados_admin, activo FROM kpi_global_personal"
        )
    ]
    ya_asignados = {
        int(r["personal_id"])
        for r in await db.fetch("SELECT DISTINCT personal_id FROM kpi_personal_puestos")
    }
    now_dt = ahora_mexico_naive()
    creados = 0
    for emp in personal:
        eid = int(emp["id"])
        if bool(emp.get("puestos_confirmados_admin")) or eid in ya_asignados:
            continue
        match = mapear_puesto_legacy_a_matriz(str(emp.get("puesto") or ""), puestos)
        if match is None:
            continue
        await db.execute(
            """
            INSERT INTO kpi_personal_puestos (personal_id, puesto_id, es_principal, peso_en_perfil, activo, asignado_at)
            VALUES ($1, $2, TRUE, 0.0, TRUE, $3)
            ON CONFLICT (personal_id, puesto_id) DO NOTHING
            """,
            eid, int(match["id"]), now_dt,
        )
        creados += 1
    return creados


async def asegurar_colaboradores_corporativos_async(db) -> int:
    """Da de alta idempotentemente a los 5 colaboradores corporativos y vincula usuario_id desde cat_tecnicos si coincide."""
    area_row = await db.fetchrow("SELECT id FROM kpi_global_areas ORDER BY id ASC LIMIT 1")
    if not area_row:
        area_row = await db.fetchrow(
            "INSERT INTO kpi_global_areas (nombre, descripcion, activa) VALUES ('Servicio', 'Soporte técnico y servicio', TRUE) RETURNING id"
        )
    area_id = int(area_row["id"]) if area_row else 1

    cat_users: List[Dict[str, Any]] = []
    try:
        cat_users = [
            dict(r)
            for r in await db.fetch(
                "SELECT id, nombre_completo FROM cat_tecnicos WHERE COALESCE(activo, TRUE) = TRUE"
            )
        ]
    except Exception:
        cat_users = []

    existentes = [dict(r) for r in await db.fetch("SELECT id, codigo_empleado, nombre_completo, usuario_id, activo FROM kpi_global_personal")]
    cods = {str(r.get("codigo_empleado") or "").strip().upper(): r for r in existentes}
    norms = {normalizar_nombre_clave(r.get("nombre_completo") or ""): r for r in existentes if str(r.get("nombre_completo") or "").strip()}
    used_uids = {int(r["usuario_id"]) for r in existentes if r.get("usuario_id") is not None}

    def _find_uid_match(nombre: str) -> Optional[int]:
        nk = normalizar_nombre_clave(nombre)
        if not nk:
            return None
        for cu in cat_users:
            uid = int(cu["id"])
            if uid in used_uids:
                continue
            cu_nom = str(cu.get("nombre_completo") or "").strip()
            if normalizar_nombre_clave(cu_nom) == nk or _nombre_coincide_inequivocamente(nombre, cu_nom):
                return uid
        return None

    insertados = 0
    for cod, nom in COLABORADORES_CORPORATIVOS_SEED:
        norm = normalizar_nombre_clave(nom)
        match = cods.get(cod.upper()) or norms.get(norm)
        if match is None:
            for ex in existentes:
                if _nombre_coincide_inequivocamente(nom, str(ex.get("nombre_completo") or "")):
                    match = ex
                    break
        if match is not None:
            uid_m = _find_uid_match(nom) if match.get("usuario_id") is None else None
            if not bool(match.get("activo", True)):
                await db.execute("UPDATE kpi_global_personal SET activo = TRUE WHERE id = $1", int(match["id"]))
            if uid_m is not None:
                await db.execute("UPDATE kpi_global_personal SET usuario_id = $1 WHERE id = $2", uid_m, int(match["id"]))
                used_uids.add(uid_m)
                match["usuario_id"] = uid_m
            continue
        uid_new = _find_uid_match(nom)
        row = await db.fetchrow(
            """
            INSERT INTO kpi_global_personal (
                area_id, codigo_empleado, nombre_completo, puesto, usuario_id, puestos_confirmados_admin, activo
            )
            VALUES ($1, $2, $3, '', $4, FALSE, TRUE)
            RETURNING id
            """,
            area_id, cod, nom, uid_new,
        )
        if uid_new is not None:
            used_uids.add(uid_new)
        if row and row.get("id") is not None:
            nuevo = {"id": int(row["id"]), "codigo_empleado": cod, "nombre_completo": nom, "usuario_id": uid_new, "activo": True}
            existentes.append(nuevo)
            cods[cod.upper()] = nuevo
            norms[norm] = nuevo
            insertados += 1
    return insertados


def _asegurar_colaboradores_corporativos_cursor(cur, dialect: str = "pg") -> int:
    ph = "%s" if dialect == "pg" else "?"
    true_v: Any = True if dialect == "pg" else 1
    false_v: Any = False if dialect == "pg" else 0

    cur.execute("SELECT id FROM kpi_global_areas ORDER BY id ASC LIMIT 1")
    row_a = cur.fetchone()
    if not row_a:
        cur.execute(
            f"INSERT INTO kpi_global_areas (nombre, descripcion, activa) VALUES ({ph}, {ph}, {ph})",
            ("Servicio", "Soporte técnico y servicio", true_v),
        )
        cur.execute("SELECT id FROM kpi_global_areas ORDER BY id ASC LIMIT 1")
        row_a = cur.fetchone()
    area_id = int(row_a[0]) if row_a else 1

    cat_users: List[Dict[str, Any]] = []
    try:
        cur.execute(f"SELECT id, nombre_completo FROM cat_tecnicos WHERE COALESCE(activo, {true_v}) = {true_v}")
        cat_users = [{"id": int(r[0]), "nombre_completo": str(r[1] or "")} for r in cur.fetchall() if r[0] is not None]
    except Exception:
        cat_users = []

    cur.execute("SELECT id, codigo_empleado, nombre_completo, usuario_id, activo FROM kpi_global_personal")
    existentes = [
        {"id": r[0], "codigo_empleado": r[1], "nombre_completo": r[2], "usuario_id": r[3], "activo": bool(r[4])}
        for r in cur.fetchall()
    ]
    cods = {str(r.get("codigo_empleado") or "").strip().upper(): r for r in existentes}
    norms = {normalizar_nombre_clave(r.get("nombre_completo") or ""): r for r in existentes if str(r.get("nombre_completo") or "").strip()}
    used_uids = {int(r["usuario_id"]) for r in existentes if r.get("usuario_id") is not None}

    def _find_uid_match(nombre: str) -> Optional[int]:
        nk = normalizar_nombre_clave(nombre)
        if not nk:
            return None
        for cu in cat_users:
            uid = int(cu["id"])
            if uid in used_uids:
                continue
            cu_nom = str(cu.get("nombre_completo") or "").strip()
            if normalizar_nombre_clave(cu_nom) == nk or _nombre_coincide_inequivocamente(nombre, cu_nom):
                return uid
        return None

    added = 0
    for cod, nom in COLABORADORES_CORPORATIVOS_SEED:
        norm = normalizar_nombre_clave(nom)
        match = cods.get(cod.upper()) or norms.get(norm)
        if match is None:
            for ex in existentes:
                if _nombre_coincide_inequivocamente(nom, str(ex.get("nombre_completo") or "")):
                    match = ex
                    break
        if match is not None:
            uid_m = _find_uid_match(nom) if match.get("usuario_id") is None else None
            if not bool(match.get("activo", True)):
                cur.execute(f"UPDATE kpi_global_personal SET activo = {ph} WHERE id = {ph}", (true_v, int(match["id"])))
            if uid_m is not None:
                cur.execute(f"UPDATE kpi_global_personal SET usuario_id = {ph} WHERE id = {ph}", (uid_m, int(match["id"])))
                used_uids.add(uid_m)
                match["usuario_id"] = uid_m
            continue
        uid_new = _find_uid_match(nom)
        cur.execute(
            f"""
            INSERT INTO kpi_global_personal (
                area_id, codigo_empleado, nombre_completo, puesto, usuario_id, puestos_confirmados_admin, activo
            )
            VALUES ({ph}, {ph}, {ph}, '', {ph}, {ph}, {ph})
            """,
            (area_id, cod, nom, uid_new, false_v, true_v),
        )
        if uid_new is not None:
            used_uids.add(uid_new)
        existentes.append({"id": None, "codigo_empleado": cod, "nombre_completo": nom, "usuario_id": uid_new, "activo": True})
        added += 1
    return added


async def _normalizar_ramas_puestos_existentes_async(db) -> None:
    await db.execute(
        "UPDATE kpi_matriz_puestos SET area = 'Sistemas / Programación' WHERE LOWER(nombre) LIKE '%program%' AND area = 'Operaciones'"
    )
    await db.execute(
        "UPDATE kpi_matriz_puestos SET area = 'Calibración' WHERE LOWER(nombre) LIKE '%calibraci%' AND area = 'Servicio'"
    )


async def _backfill_pilares_puestos_async(db) -> None:
    """Inicializa idempotentemente los pesos de 3 pilares en puestos existentes sin alterar ajustes manuales."""
    try:
        rows = await db.fetch(
            """
            SELECT id, nombre, area
            FROM kpi_matriz_puestos
            WHERE COALESCE(pilares_inicializados, FALSE) = FALSE
            """
        )
    except Exception:
        return
    for r in rows:
        rd = dict(r)
        pe, pn, pc = pesos_pilares_default_puesto(str(rd.get("nombre") or ""), str(rd.get("area") or ""))
        try:
            await db.execute(
                """
                UPDATE kpi_matriz_puestos
                SET peso_pilar_erp = $1,
                    peso_pilar_numerico = $2,
                    peso_pilar_competencias = $3,
                    pilares_inicializados = TRUE
                WHERE id = $4
                """,
                pe, pn, pc, int(rd["id"]),
            )
        except Exception:
            pass


_MATRIX_SEED_DONE_PG_ASYNC = False
_OP_TRANSPORTE_SEED_DONE_PG_ASYNC = False


async def _asegurar_operador_transporte_y_asignacion_async(db) -> Dict[str, Any]:
    """
    Siembra idempotentemente el puesto `Operador de Transporte` (camión con pesas patrón de 500 kg)
    con sus 3 ramas (5 medidores `NUMERICO_META` + 4 `HABILIDADES` + 4 `CONOCIMIENTOS` = 13 criterios)
    y lo asigna como puesto principal (`es_principal = TRUE`) a `Jose Angel Rosales` preservando sus puestos
    secundarios (ej. `Auxiliar Técnico`) y su ubicación en el Organigrama.
    """
    spec = PUESTO_OPERADOR_TRANSPORTE_SPEC
    now_dt = ahora_mexico_naive()

    area_row = await db.fetchrow(
        """
        SELECT area FROM kpi_matriz_puestos
        WHERE LOWER(TRIM(area)) IN ('operaciones', 'servicio')
        ORDER BY CASE WHEN LOWER(TRIM(area)) = 'operaciones' THEN 0 ELSE 1 END, id ASC
        LIMIT 1
        """
    )
    area_name = str(area_row["area"]).strip() if (area_row and str(area_row.get("area") or "").strip()) else str(spec["area"])

    p_row = await db.fetchrow(
        "SELECT id, COALESCE(pilares_inicializados, FALSE) AS pil_init FROM kpi_matriz_puestos "
        "WHERE codigo = $1 OR LOWER(TRIM(nombre)) = LOWER(TRIM($2)) LIMIT 1",
        spec["codigo"],
        spec["nombre"],
    )
    if p_row:
        puesto_id = int(p_row["id"])
        if not bool(p_row.get("pil_init")):
            await db.execute(
                """
                UPDATE kpi_matriz_puestos
                SET peso_pilar_erp = $1,
                    peso_pilar_numerico = $2,
                    peso_pilar_competencias = $3,
                    meta_verde = $4,
                    meta_amarillo = $5,
                    pilares_inicializados = TRUE,
                    updated_at = $6
                WHERE id = $7
                """,
                float(spec["peso_pilar_erp"]),
                float(spec["peso_pilar_numerico"]),
                float(spec["peso_pilar_competencias"]),
                float(spec["meta_verde"]),
                float(spec["meta_amarillo"]),
                now_dt,
                puesto_id,
            )
    else:
        ins_p = await db.fetchrow(
            """
            INSERT INTO kpi_matriz_puestos (
                codigo, nombre, area, reporta_a, nivel_riesgo, descripcion,
                escala_max, meta_verde, meta_amarillo,
                peso_pilar_erp, peso_pilar_numerico, peso_pilar_competencias,
                pilares_inicializados, orden, activo, updated_at
            )
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, TRUE, $13, TRUE, $14)
            ON CONFLICT (codigo) DO UPDATE SET updated_at = EXCLUDED.updated_at
            RETURNING id
            """,
            spec["codigo"],
            spec["nombre"],
            area_name,
            spec["reporta_a"],
            spec["nivel_riesgo"],
            spec["descripcion"],
            float(spec["escala_max"]),
            float(spec["meta_verde"]),
            float(spec["meta_amarillo"]),
            float(spec["peso_pilar_erp"]),
            float(spec["peso_pilar_numerico"]),
            float(spec["peso_pilar_competencias"]),
            int(spec["orden"]),
            now_dt,
        )
        puesto_id = int(ins_p["id"])

    criterios_seeded = 0
    for r_spec in spec["ramas"]:
        r_row = await db.fetchrow(
            "SELECT id FROM kpi_matriz_ramas WHERE puesto_id = $1 AND codigo = $2 LIMIT 1",
            puesto_id,
            r_spec["codigo"],
        )
        if r_row:
            rama_id = int(r_row["id"])
        else:
            ins_r = await db.fetchrow(
                """
                INSERT INTO kpi_matriz_ramas (puesto_id, codigo, nombre, tipo_captura, peso_rama, orden, activo)
                VALUES ($1, $2, $3, $4, $5, $6, TRUE)
                ON CONFLICT (puesto_id, codigo) DO NOTHING
                RETURNING id
                """,
                puesto_id,
                r_spec["codigo"],
                r_spec["nombre"],
                r_spec["tipo_captura"],
                float(r_spec["peso_rama"]),
                int(r_spec["orden"]),
            )
            if ins_r and ins_r.get("id") is not None:
                rama_id = int(ins_r["id"])
            else:
                r_row2 = await db.fetchrow(
                    "SELECT id FROM kpi_matriz_ramas WHERE puesto_id = $1 AND codigo = $2 LIMIT 1",
                    puesto_id,
                    r_spec["codigo"],
                )
                rama_id = int(r_row2["id"])

        for c_spec in r_spec["criterios"]:
            rub_json = json.dumps(c_spec.get("rubrica") or {}, ensure_ascii=False)
            await db.execute(
                """
                INSERT INTO kpi_matriz_criterios (
                    rama_id, codigo, nombre, nivel_requerido, peso_criterio,
                    meta_referencia, tipo_medicion, clave_telemetria, unidad_medida,
                    meta_numerica, direccion_meta, requiere_evidencia, rubrica_json,
                    orden, activo
                )
                VALUES ($1, $2, $3, $4, $5, $6, $7, '', $8, $9, $10, $11, $12, $13, TRUE)
                ON CONFLICT (rama_id, codigo) DO NOTHING
                """,
                rama_id,
                c_spec["codigo"],
                c_spec["nombre"],
                float(c_spec["nivel_requerido"]),
                float(c_spec.get("peso_criterio") or 0.0),
                str(c_spec.get("meta_referencia") or ""),
                str(c_spec.get("tipo_medicion") or "COMPETENCIA_NR"),
                str(c_spec.get("unidad_medida") or ""),
                float(c_spec["meta_numerica"]) if c_spec.get("meta_numerica") is not None else None,
                str(c_spec.get("direccion_meta") or "MAYOR_MEJOR"),
                bool(c_spec.get("requiere_evidencia", True)),
                rub_json,
                int(c_spec["orden"]),
            )
            criterios_seeded += 1

    # Localizar o crear a Jose Angel Rosales sin duplicar
    target_name = "Jose Angel Rosales"
    target_norm = normalizar_nombre_clave(target_name)
    existentes = [
        dict(r)
        for r in await db.fetch("SELECT id, nombre_completo, codigo_empleado, usuario_id, activo FROM kpi_global_personal ORDER BY id ASC")
    ]
    jose_row = next(
        (r for r in existentes if normalizar_nombre_clave(r.get("nombre_completo") or "") == target_norm),
        None,
    )
    if jose_row is None:
        jose_row = next(
            (r for r in existentes if _nombre_coincide_inequivocamente(target_name, str(r.get("nombre_completo") or ""))),
            None,
        )

    if jose_row is None:
        ar_row = await db.fetchrow(
            """
            SELECT id FROM kpi_global_areas
            WHERE LOWER(TRIM(nombre)) IN ('operaciones', 'servicio')
            ORDER BY CASE WHEN LOWER(TRIM(nombre)) = 'operaciones' THEN 0 ELSE 1 END, id ASC
            LIMIT 1
            """
        )
        if not ar_row:
            ar_row = await db.fetchrow("SELECT id FROM kpi_global_areas ORDER BY id ASC LIMIT 1")
        if not ar_row:
            ar_row = await db.fetchrow(
                "INSERT INTO kpi_global_areas (nombre, descripcion, activa) VALUES ('Servicio', 'Soporte técnico y servicio', TRUE) RETURNING id"
            )
        area_id = int(ar_row["id"]) if ar_row else 1

        used_uids = {int(r["usuario_id"]) for r in existentes if r.get("usuario_id") is not None}
        uid_match: Optional[int] = None
        try:
            for cu in await db.fetch("SELECT id, nombre_completo FROM cat_tecnicos WHERE COALESCE(activo, TRUE) = TRUE"):
                uid = int(cu["id"])
                if uid in used_uids:
                    continue
                cu_nom = str(cu.get("nombre_completo") or "").strip()
                if normalizar_nombre_clave(cu_nom) == target_norm or _nombre_coincide_inequivocamente(target_name, cu_nom):
                    uid_match = uid
                    break
        except Exception:
            uid_match = None

        ins_jose = await db.fetchrow(
            """
            INSERT INTO kpi_global_personal (
                area_id, codigo_empleado, nombre_completo, puesto, usuario_id, puestos_confirmados_admin, activo
            )
            VALUES ($1, 'EMP-JOSE-AR', $2, $3, $4, TRUE, TRUE)
            ON CONFLICT (codigo_empleado) DO UPDATE SET nombre_completo = EXCLUDED.nombre_completo
            RETURNING id
            """,
            area_id,
            target_name,
            spec["nombre"],
            uid_match,
        )
        jose_id = int(ins_jose["id"])
    else:
        jose_id = int(jose_row["id"])

    ex_link = await db.fetchrow(
        "SELECT id FROM kpi_personal_puestos WHERE personal_id = $1 AND puesto_id = $2 LIMIT 1",
        jose_id,
        puesto_id,
    )
    if not ex_link:
        await db.execute(
            "UPDATE kpi_personal_puestos SET es_principal = FALSE WHERE personal_id = $1",
            jose_id,
        )
        await db.execute(
            """
            INSERT INTO kpi_personal_puestos (personal_id, puesto_id, es_principal, peso_en_perfil, activo, asignado_at)
            VALUES ($1, $2, TRUE, 0.0, TRUE, $3)
            ON CONFLICT (personal_id, puesto_id) DO NOTHING
            """,
            jose_id,
            puesto_id,
            now_dt,
        )
        await db.execute(
            "UPDATE kpi_global_personal SET puestos_confirmados_admin = TRUE, puesto = $1, activo = TRUE WHERE id = $2",
            spec["nombre"],
            jose_id,
        )

    return {"puesto_id": puesto_id, "jose_id": jose_id, "criterios": criterios_seeded}


async def asegurar_y_sembrar_kpi_matriz_async(db, *, force_reseed: bool = False) -> Dict[str, Any]:
    """DDL idempotente + seed de puestos oficiales + Operador de Transporte + 5 colaboradores corporativos."""
    global _MATRIX_SEED_DONE_PG_ASYNC, _OP_TRANSPORTE_SEED_DONE_PG_ASYNC
    await asegurar_tablas_kpi_global_async(db)

    for ddl in DDL_MATRIZ_PG:
        await db.execute(ddl)

    await asegurar_colaboradores_corporativos_async(db)
    await sincronizar_tecnicos_default_kpi_global_async(db)

    n_puestos = int(await db.fetchval("SELECT COUNT(*) FROM kpi_matriz_puestos") or 0)
    stats: Dict[str, Any] = {"puestos": n_puestos, "ramas": 0, "criterios": 0, "backfill_personal": 0}
    if n_puestos == 0 or force_reseed or not _MATRIX_SEED_DONE_PG_ASYNC:
        seed = cargar_seed_matriz()
        stats.update(await importar_matriz_desde_parsed_async(db, seed, actualizar_existentes=(n_puestos == 0 or force_reseed)))
        _MATRIX_SEED_DONE_PG_ASYNC = True

    await _normalizar_ramas_puestos_existentes_async(db)
    await _backfill_pilares_puestos_async(db)
    stats["backfill_personal"] = await backfill_personal_puestos_async(db)
    if force_reseed or not _OP_TRANSPORTE_SEED_DONE_PG_ASYNC:
        await _asegurar_operador_transporte_y_asignacion_async(db)
        _OP_TRANSPORTE_SEED_DONE_PG_ASYNC = True
    return stats


def _importar_matriz_desde_parsed_cursor(
    cur,
    parsed: Mapping[str, Any],
    *,
    dialect: str = "pg",
    actualizar_existentes: bool = True,
) -> Dict[str, Any]:
    """Versión sincrónica compartida para psycopg2 (`%s`) y sqlite3 (`?`)."""
    ph = "%s" if dialect == "pg" else "?"
    stats = {"puestos": 0, "ramas": 0, "criterios": 0}
    now_str = ahora_mexico_naive().isoformat(timespec="seconds")

    for p_item in parsed.get("puestos") or []:
        cod = str(p_item.get("codigo") or _slug_codigo(p_item.get("nombre") or "PUESTO")).strip().upper()
        nom = str(p_item.get("nombre") or "").strip()
        if not nom:
            continue
        area = str(p_item.get("area") or "General").strip()
        rep = str(p_item.get("reporta_a") or "").strip()
        ries = str(p_item.get("nivel_riesgo") or "").strip()
        desc = str(p_item.get("descripcion") or "").strip()
        esc_max = float(p_item.get("escala_max") or 5.0)
        m_v = float(p_item.get("meta_verde") if p_item.get("meta_verde") is not None else 100.0)
        m_a = float(p_item.get("meta_amarillo") if p_item.get("meta_amarillo") is not None else 85.0)
        orden = int(p_item.get("orden") or 0)
        true_v: Any = True if dialect == "pg" else 1

        cur.execute(
            f"SELECT id FROM kpi_matriz_puestos WHERE codigo = {ph} OR LOWER(TRIM(nombre)) = LOWER(TRIM({ph})) LIMIT 1",
            (cod, nom),
        )
        ex = cur.fetchone()
        if ex:
            pid = int(ex[0])
            if actualizar_existentes:
                cur.execute(
                    f"""
                    UPDATE kpi_matriz_puestos
                    SET nombre={ph}, area={ph}, reporta_a={ph}, nivel_riesgo={ph},
                        descripcion={ph}, escala_max={ph}, meta_verde={ph},
                        meta_amarillo={ph}, orden={ph}, activo={ph}, updated_at={ph}
                    WHERE id={ph}
                    """,
                    (nom, area, rep, ries, desc, esc_max, m_v, m_a, orden, true_v, now_str, pid),
                )
        else:
            cur.execute(
                f"""
                INSERT INTO kpi_matriz_puestos (
                    codigo, nombre, area, reporta_a, nivel_riesgo, descripcion,
                    escala_max, meta_verde, meta_amarillo, orden, activo, updated_at
                )
                VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})
                """,
                (cod, nom, area, rep, ries, desc, esc_max, m_v, m_a, orden, true_v, now_str),
            )
            if dialect == "pg":
                cur.execute(f"SELECT id FROM kpi_matriz_puestos WHERE codigo = {ph}", (cod,))
                pid = int(cur.fetchone()[0])
            else:
                pid = int(cur.lastrowid)
        stats["puestos"] += 1

        for r_item in p_item.get("ramas") or []:
            rcod = str(r_item.get("codigo") or _slug_codigo(r_item.get("nombre") or "RAMA", max_len=24)).strip().upper()
            rnom = str(r_item.get("nombre") or rcod).strip()
            rtipo = str(r_item.get("tipo_captura") or "ESCALA_1_5").strip().upper()
            rpeso = float(r_item.get("peso_rama") or 0.0)
            rord = int(r_item.get("orden") or 0)

            cur.execute(
                f"SELECT id FROM kpi_matriz_ramas WHERE puesto_id={ph} AND codigo={ph} LIMIT 1",
                (pid, rcod),
            )
            ex_r = cur.fetchone()
            if ex_r:
                rid = int(ex_r[0])
                if actualizar_existentes:
                    cur.execute(
                        f"UPDATE kpi_matriz_ramas SET nombre={ph}, tipo_captura={ph}, peso_rama={ph}, orden={ph}, activo={ph} WHERE id={ph}",
                        (rnom, rtipo, rpeso, rord, true_v, rid),
                    )
            else:
                cur.execute(
                    f"""
                    INSERT INTO kpi_matriz_ramas (puesto_id, codigo, nombre, tipo_captura, peso_rama, orden, activo)
                    VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})
                    """,
                    (pid, rcod, rnom, rtipo, rpeso, rord, true_v),
                )
                if dialect == "pg":
                    cur.execute(f"SELECT id FROM kpi_matriz_ramas WHERE puesto_id={ph} AND codigo={ph}", (pid, rcod))
                    rid = int(cur.fetchone()[0])
                else:
                    rid = int(cur.lastrowid)
            stats["ramas"] += 1

            for c_item in r_item.get("criterios") or []:
                ccod = str(c_item.get("codigo") or _slug_codigo(c_item.get("nombre") or "CRIT")).strip().upper()
                cnom = str(c_item.get("nombre") or "").strip()
                if not cnom:
                    continue
                cnr = float(c_item.get("nivel_requerido") if c_item.get("nivel_requerido") is not None else 4.0)
                cpeso = float(c_item.get("peso_criterio") or 0.0)
                rub_raw = c_item.get("rubrica_json")
                if not isinstance(rub_raw, str):
                    rub_raw = json.dumps(rub_raw or {}, ensure_ascii=False)
                cord = int(c_item.get("orden") or 0)

                cur.execute(
                    f"SELECT id FROM kpi_matriz_criterios WHERE rama_id={ph} AND codigo={ph} LIMIT 1",
                    (rid, ccod),
                )
                ex_c = cur.fetchone()
                if ex_c:
                    if actualizar_existentes:
                        cur.execute(
                            f"""
                            UPDATE kpi_matriz_criterios
                            SET nombre={ph}, nivel_requerido={ph}, peso_criterio={ph},
                                rubrica_json={ph}, orden={ph}, activo={ph}
                            WHERE id={ph}
                            """,
                            (cnom, cnr, cpeso, rub_raw, cord, true_v, int(ex_c[0])),
                        )
                else:
                    cur.execute(
                        f"""
                        INSERT INTO kpi_matriz_criterios (
                            rama_id, codigo, nombre, nivel_requerido, peso_criterio, rubrica_json, orden, activo
                        )
                        VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})
                        """,
                        (rid, ccod, cnom, cnr, cpeso, rub_raw, cord, true_v),
                    )
                stats["criterios"] += 1

    return stats


def _backfill_personal_cursor(cur, dialect: str = "pg") -> int:
    ph = "%s" if dialect == "pg" else "?"
    true_v: Any = True if dialect == "pg" else 1
    now_str = ahora_mexico_naive().isoformat(timespec="seconds")

    cur.execute("SELECT id, nombre, activo FROM kpi_matriz_puestos ORDER BY orden, id")
    puestos = [{"id": r[0], "nombre": r[1], "activo": bool(r[2])} for r in cur.fetchall()]
    if not puestos:
        return 0
    cur.execute("SELECT id, puesto, COALESCE(puestos_confirmados_admin, 0), activo FROM kpi_global_personal")
    personal = [{"id": r[0], "puesto": r[1], "puestos_confirmados_admin": bool(r[2]), "activo": bool(r[3])} for r in cur.fetchall()]
    cur.execute("SELECT DISTINCT personal_id FROM kpi_personal_puestos")
    ya = {int(r[0]) for r in cur.fetchall()}

    added = 0
    for emp in personal:
        eid = int(emp["id"])
        if bool(emp.get("puestos_confirmados_admin")) or eid in ya:
            continue
        match = mapear_puesto_legacy_a_matriz(str(emp.get("puesto") or ""), puestos)
        if match is None:
            continue
        if dialect == "pg":
            cur.execute(
                """
                INSERT INTO kpi_personal_puestos (personal_id, puesto_id, es_principal, peso_en_perfil, activo, asignado_at)
                VALUES (%s, %s, TRUE, 0.0, TRUE, %s)
                ON CONFLICT (personal_id, puesto_id) DO NOTHING
                """,
                (eid, int(match["id"]), now_str),
            )
        else:
            cur.execute(
                f"""
                INSERT OR IGNORE INTO kpi_personal_puestos (personal_id, puesto_id, es_principal, peso_en_perfil, activo, asignado_at)
                VALUES ({ph}, {ph}, {ph}, 0.0, {ph}, {ph})
                """,
                (eid, int(match["id"]), true_v, true_v, now_str),
            )
        added += 1
    return added


def _normalizar_ramas_puestos_existentes_cursor(cur) -> None:
    cur.execute(
        "UPDATE kpi_matriz_puestos SET area = 'Sistemas / Programación' WHERE LOWER(nombre) LIKE '%program%' AND area = 'Operaciones'"
    )
    cur.execute(
        "UPDATE kpi_matriz_puestos SET area = 'Calibración' WHERE LOWER(nombre) LIKE '%calibraci%' AND area = 'Servicio'"
    )


def _backfill_pilares_puestos_cursor(cur, dialect: str = "pg") -> None:
    ph = "%s" if dialect == "pg" else "?"
    true_v: Any = True if dialect == "pg" else 1
    false_v: Any = False if dialect == "pg" else 0
    try:
        cur.execute(
            f"SELECT id, nombre, area FROM kpi_matriz_puestos WHERE COALESCE(pilares_inicializados, {false_v}) = {false_v}"
        )
        rows = cur.fetchall()
    except Exception:
        return
    for r in rows:
        pid, nom, ar = int(r[0]), str(r[1] or ""), str(r[2] or "")
        pe, pn, pc = pesos_pilares_default_puesto(nom, ar)
        cur.execute(
            f"""
            UPDATE kpi_matriz_puestos
            SET peso_pilar_erp={ph}, peso_pilar_numerico={ph}, peso_pilar_competencias={ph}, pilares_inicializados={ph}
            WHERE id={ph}
            """,
            (pe, pn, pc, true_v, pid),
        )


def _asegurar_operador_transporte_y_asignacion_cursor(cur, dialect: str = "pg") -> Dict[str, Any]:
    """Versión sincrónica idempotente para psycopg2 (`pg`) y sqlite3 (`sqlite`)."""
    ph = "%s" if dialect == "pg" else "?"
    true_v: Any = True if dialect == "pg" else 1
    false_v: Any = False if dialect == "pg" else 0
    spec = PUESTO_OPERADOR_TRANSPORTE_SPEC
    now_str = ahora_mexico_naive().isoformat(timespec="seconds")

    cur.execute(
        """
        SELECT area FROM kpi_matriz_puestos
        WHERE LOWER(TRIM(area)) IN ('operaciones', 'servicio')
        ORDER BY CASE WHEN LOWER(TRIM(area)) = 'operaciones' THEN 0 ELSE 1 END, id ASC
        LIMIT 1
        """
    )
    row_a = cur.fetchone()
    area_name = str(row_a[0]).strip() if (row_a and str(row_a[0] or "").strip()) else str(spec["area"])

    cur.execute(
        f"SELECT id, COALESCE(pilares_inicializados, {false_v}) FROM kpi_matriz_puestos "
        f"WHERE codigo = {ph} OR LOWER(TRIM(nombre)) = LOWER(TRIM({ph})) LIMIT 1",
        (spec["codigo"], spec["nombre"]),
    )
    p_row = cur.fetchone()
    if p_row:
        puesto_id = int(p_row[0])
        if not bool(p_row[1]):
            cur.execute(
                f"""
                UPDATE kpi_matriz_puestos
                SET peso_pilar_erp={ph}, peso_pilar_numerico={ph}, peso_pilar_competencias={ph},
                    meta_verde={ph}, meta_amarillo={ph}, pilares_inicializados={ph}, updated_at={ph}
                WHERE id={ph}
                """,
                (
                    float(spec["peso_pilar_erp"]),
                    float(spec["peso_pilar_numerico"]),
                    float(spec["peso_pilar_competencias"]),
                    float(spec["meta_verde"]),
                    float(spec["meta_amarillo"]),
                    true_v,
                    now_str,
                    puesto_id,
                ),
            )
    else:
        cur.execute(
            f"""
            INSERT INTO kpi_matriz_puestos (
                codigo, nombre, area, reporta_a, nivel_riesgo, descripcion,
                escala_max, meta_verde, meta_amarillo,
                peso_pilar_erp, peso_pilar_numerico, peso_pilar_competencias,
                pilares_inicializados, orden, activo, updated_at
            )
            VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})
            """,
            (
                spec["codigo"],
                spec["nombre"],
                area_name,
                spec["reporta_a"],
                spec["nivel_riesgo"],
                spec["descripcion"],
                float(spec["escala_max"]),
                float(spec["meta_verde"]),
                float(spec["meta_amarillo"]),
                float(spec["peso_pilar_erp"]),
                float(spec["peso_pilar_numerico"]),
                float(spec["peso_pilar_competencias"]),
                true_v,
                int(spec["orden"]),
                true_v,
                now_str,
            ),
        )
        if dialect == "pg":
            cur.execute(f"SELECT id FROM kpi_matriz_puestos WHERE codigo = {ph}", (spec["codigo"],))
            puesto_id = int(cur.fetchone()[0])
        else:
            puesto_id = int(cur.lastrowid)

    criterios_seeded = 0
    for r_spec in spec["ramas"]:
        cur.execute(
            f"SELECT id FROM kpi_matriz_ramas WHERE puesto_id={ph} AND codigo={ph} LIMIT 1",
            (puesto_id, r_spec["codigo"]),
        )
        r_row = cur.fetchone()
        if r_row:
            rama_id = int(r_row[0])
        else:
            cur.execute(
                f"""
                INSERT INTO kpi_matriz_ramas (puesto_id, codigo, nombre, tipo_captura, peso_rama, orden, activo)
                VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})
                """,
                (
                    puesto_id,
                    r_spec["codigo"],
                    r_spec["nombre"],
                    r_spec["tipo_captura"],
                    float(r_spec["peso_rama"]),
                    int(r_spec["orden"]),
                    true_v,
                ),
            )
            if dialect == "pg":
                cur.execute(
                    f"SELECT id FROM kpi_matriz_ramas WHERE puesto_id={ph} AND codigo={ph}",
                    (puesto_id, r_spec["codigo"]),
                )
                rama_id = int(cur.fetchone()[0])
            else:
                rama_id = int(cur.lastrowid)

        for c_spec in r_spec["criterios"]:
            cur.execute(
                f"SELECT id FROM kpi_matriz_criterios WHERE rama_id={ph} AND codigo={ph} LIMIT 1",
                (rama_id, c_spec["codigo"]),
            )
            if cur.fetchone():
                continue
            rub_json = json.dumps(c_spec.get("rubrica") or {}, ensure_ascii=False)
            cur.execute(
                f"""
                INSERT INTO kpi_matriz_criterios (
                    rama_id, codigo, nombre, nivel_requerido, peso_criterio,
                    meta_referencia, tipo_medicion, clave_telemetria, unidad_medida,
                    meta_numerica, direccion_meta, requiere_evidencia, rubrica_json,
                    orden, activo
                )
                VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, '', {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})
                """,
                (
                    rama_id,
                    c_spec["codigo"],
                    c_spec["nombre"],
                    float(c_spec["nivel_requerido"]),
                    float(c_spec.get("peso_criterio") or 0.0),
                    str(c_spec.get("meta_referencia") or ""),
                    str(c_spec.get("tipo_medicion") or "COMPETENCIA_NR"),
                    str(c_spec.get("unidad_medida") or ""),
                    float(c_spec["meta_numerica"]) if c_spec.get("meta_numerica") is not None else None,
                    str(c_spec.get("direccion_meta") or "MAYOR_MEJOR"),
                    true_v if bool(c_spec.get("requiere_evidencia", True)) else false_v,
                    rub_json,
                    int(c_spec["orden"]),
                    true_v,
                ),
            )
            criterios_seeded += 1

    target_name = "Jose Angel Rosales"
    target_norm = normalizar_nombre_clave(target_name)
    cur.execute("SELECT id, nombre_completo, codigo_empleado, usuario_id, activo FROM kpi_global_personal ORDER BY id ASC")
    existentes = [
        {"id": r[0], "nombre_completo": r[1], "codigo_empleado": r[2], "usuario_id": r[3], "activo": bool(r[4])}
        for r in cur.fetchall()
    ]
    jose_row = next(
        (r for r in existentes if normalizar_nombre_clave(r.get("nombre_completo") or "") == target_norm),
        None,
    )
    if jose_row is None:
        jose_row = next(
            (r for r in existentes if _nombre_coincide_inequivocamente(target_name, str(r.get("nombre_completo") or ""))),
            None,
        )

    if jose_row is None:
        cur.execute(
            """
            SELECT id FROM kpi_global_areas
            WHERE LOWER(TRIM(nombre)) IN ('operaciones', 'servicio')
            ORDER BY CASE WHEN LOWER(TRIM(nombre)) = 'operaciones' THEN 0 ELSE 1 END, id ASC
            LIMIT 1
            """
        )
        ar = cur.fetchone()
        if not ar:
            cur.execute("SELECT id FROM kpi_global_areas ORDER BY id ASC LIMIT 1")
            ar = cur.fetchone()
        if not ar:
            cur.execute(
                f"INSERT INTO kpi_global_areas (nombre, descripcion, activa) VALUES ({ph}, {ph}, {ph})",
                ("Servicio", "Soporte técnico y servicio", true_v),
            )
            cur.execute("SELECT id FROM kpi_global_areas ORDER BY id ASC LIMIT 1")
            ar = cur.fetchone()
        area_id = int(ar[0]) if ar else 1

        used_uids = {int(r["usuario_id"]) for r in existentes if r.get("usuario_id") is not None}
        uid_match: Optional[int] = None
        try:
            cur.execute(f"SELECT id, nombre_completo FROM cat_tecnicos WHERE COALESCE(activo, {true_v}) = {true_v}")
            for cu in cur.fetchall():
                if cu[0] is None:
                    continue
                uid = int(cu[0])
                if uid in used_uids:
                    continue
                cu_nom = str(cu[1] or "").strip()
                if normalizar_nombre_clave(cu_nom) == target_norm or _nombre_coincide_inequivocamente(target_name, cu_nom):
                    uid_match = uid
                    break
        except Exception:
            uid_match = None

        cur.execute(
            f"""
            INSERT INTO kpi_global_personal (
                area_id, codigo_empleado, nombre_completo, puesto, usuario_id, puestos_confirmados_admin, activo
            )
            VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})
            """,
            (area_id, "EMP-JOSE-AR", target_name, spec["nombre"], uid_match, true_v, true_v),
        )
        if dialect == "pg":
            cur.execute("SELECT id FROM kpi_global_personal WHERE codigo_empleado = %s", ("EMP-JOSE-AR",))
            jose_id = int(cur.fetchone()[0])
        else:
            jose_id = int(cur.lastrowid)
    else:
        jose_id = int(jose_row["id"])

    cur.execute(
        f"SELECT id FROM kpi_personal_puestos WHERE personal_id={ph} AND puesto_id={ph} LIMIT 1",
        (jose_id, puesto_id),
    )
    if not cur.fetchone():
        cur.execute(
            f"UPDATE kpi_personal_puestos SET es_principal={ph} WHERE personal_id={ph}",
            (false_v, jose_id),
        )
        cur.execute(
            f"""
            INSERT INTO kpi_personal_puestos (personal_id, puesto_id, es_principal, peso_en_perfil, activo, asignado_at)
            VALUES ({ph}, {ph}, {ph}, 0.0, {ph}, {ph})
            """,
            (jose_id, puesto_id, true_v, true_v, now_str),
        )
        cur.execute(
            f"UPDATE kpi_global_personal SET puestos_confirmados_admin={ph}, puesto={ph}, activo={ph} WHERE id={ph}",
            (true_v, spec["nombre"], true_v, jose_id),
        )

    return {"puesto_id": puesto_id, "jose_id": jose_id, "criterios": criterios_seeded}


def asegurar_y_sembrar_kpi_matriz_sync(conn) -> Dict[str, Any]:
    """DDL idempotente + seed para PostgreSQL psycopg2."""
    asegurar_tablas_kpi_global_sync(conn)
    with conn.cursor() as cur:
        for ddl in DDL_MATRIZ_PG:
            cur.execute(ddl)
        _asegurar_colaboradores_corporativos_cursor(cur, dialect="pg")
    conn.commit()
    sincronizar_tecnicos_default_kpi_global_sync(conn)
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM kpi_matriz_puestos")
        n_p = int(cur.fetchone()[0] or 0)
        stats: Dict[str, Any] = {"puestos": n_p, "ramas": 0, "criterios": 0}
        if n_p == 0:
            seed = cargar_seed_matriz()
            stats = _importar_matriz_desde_parsed_cursor(cur, seed, dialect="pg", actualizar_existentes=False)
        _normalizar_ramas_puestos_existentes_cursor(cur)
        _backfill_pilares_puestos_cursor(cur, dialect="pg")
        stats["backfill_personal"] = _backfill_personal_cursor(cur, dialect="pg")
        _asegurar_operador_transporte_y_asignacion_cursor(cur, dialect="pg")
    conn.commit()
    return stats


def asegurar_y_sembrar_kpi_matriz_sqlite(conn, *, seed_dict: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """DDL idempotente + seed para SQLite local/portátil."""
    cur = conn.cursor()
    for ddl in DDL_MATRIZ_SQLITE:
        cur.execute(ddl)
    cur.execute("PRAGMA table_info(kpi_global_personal)")
    cols_per = {str(r[1]).lower() for r in cur.fetchall()}
    for col_name, col_ddl in (
        ("puestos_confirmados_admin", "INTEGER NOT NULL DEFAULT 0"),
        ("reporta_a_personal_id", "INTEGER"),
        ("es_raiz_organigrama", "INTEGER NOT NULL DEFAULT 0"),
        ("nivel_organigrama", "INTEGER NOT NULL DEFAULT 0"),
        ("orden_organigrama", "INTEGER NOT NULL DEFAULT 0"),
        ("etiqueta_organigrama", "TEXT NOT NULL DEFAULT ''"),
    ):
        if col_name not in cols_per:
            cur.execute(f"ALTER TABLE kpi_global_personal ADD COLUMN {col_name} {col_ddl}")

    cur.execute("PRAGMA table_info(kpi_matriz_puestos)")
    cols_p = {str(r[1]).lower() for r in cur.fetchall()}
    for col_name, col_ddl in (
        ("peso_pilar_erp", "REAL NOT NULL DEFAULT 50.0"),
        ("peso_pilar_numerico", "REAL NOT NULL DEFAULT 30.0"),
        ("peso_pilar_competencias", "REAL NOT NULL DEFAULT 20.0"),
        ("pilares_inicializados", "INTEGER NOT NULL DEFAULT 0"),
    ):
        if col_name not in cols_p:
            cur.execute(f"ALTER TABLE kpi_matriz_puestos ADD COLUMN {col_name} {col_ddl}")

    cur.execute("PRAGMA table_info(kpi_matriz_criterios)")
    cols_cr = {str(r[1]).lower() for r in cur.fetchall()}
    for col_name, col_ddl in (
        ("meta_referencia", "TEXT NOT NULL DEFAULT ''"),
        ("personal_id", "INTEGER"),
        ("tipo_medicion", "TEXT NOT NULL DEFAULT 'COMPETENCIA_NR'"),
        ("clave_telemetria", "TEXT NOT NULL DEFAULT ''"),
        ("unidad_medida", "TEXT NOT NULL DEFAULT ''"),
        ("meta_numerica", "REAL"),
        ("direccion_meta", "TEXT NOT NULL DEFAULT 'MAYOR_MEJOR'"),
        ("requiere_evidencia", "INTEGER NOT NULL DEFAULT 1"),
    ):
        if col_name not in cols_cr:
            cur.execute(f"ALTER TABLE kpi_matriz_criterios ADD COLUMN {col_name} {col_ddl}")

    cur.execute("PRAGMA table_info(kpi_global_personal_criterio_overrides)")
    cols_ov = {str(r[1]).lower() for r in cur.fetchall()}
    for col_name, col_ddl in (
        ("tipo_medicion_override", "TEXT"),
        ("clave_telemetria_override", "TEXT"),
        ("unidad_medida_override", "TEXT"),
        ("meta_numerica_override", "REAL"),
        ("direccion_meta_override", "TEXT"),
        ("requiere_evidencia_override", "INTEGER"),
    ):
        if col_name not in cols_ov:
            cur.execute(f"ALTER TABLE kpi_global_personal_criterio_overrides ADD COLUMN {col_name} {col_ddl}")

    cur.execute("PRAGMA table_info(kpi_matriz_evaluaciones)")
    cols_ev = {str(r[1]).lower() for r in cur.fetchall()}
    for col_name, col_ddl in (
        ("score_erp", "REAL"),
        ("score_numerico", "REAL"),
        ("score_comp", "REAL"),
        ("porcentaje_datos_duros", "REAL NOT NULL DEFAULT 0.0"),
        ("pilares_json", "TEXT NOT NULL DEFAULT '{}'"),
        ("plan_accion", "TEXT NOT NULL DEFAULT ''"),
    ):
        if col_name not in cols_ev:
            cur.execute(f"ALTER TABLE kpi_matriz_evaluaciones ADD COLUMN {col_name} {col_ddl}")

    cur.execute("PRAGMA table_info(kpi_matriz_evaluacion_detalles)")
    cols_dt = {str(r[1]).lower() for r in cur.fetchall()}
    for col_name, col_ddl in (
        ("valor_real", "REAL"),
        ("valor_meta", "REAL"),
        ("evidencia_texto", "TEXT NOT NULL DEFAULT ''"),
        ("fuente_datos", "TEXT NOT NULL DEFAULT 'EVALUACION_NR'"),
        ("detalle_folios_json", "TEXT"),
    ):
        if col_name not in cols_dt:
            cur.execute(f"ALTER TABLE kpi_matriz_evaluacion_detalles ADD COLUMN {col_name} {col_ddl}")

    _asegurar_colaboradores_corporativos_cursor(cur, dialect="sqlite")
    cur.execute("SELECT COUNT(*) FROM kpi_matriz_puestos")
    n_p = int(cur.fetchone()[0] or 0)
    stats: Dict[str, Any] = {"puestos": n_p, "ramas": 0, "criterios": 0}
    if n_p == 0:
        data = dict(seed_dict) if seed_dict is not None else cargar_seed_matriz()
        stats = _importar_matriz_desde_parsed_cursor(cur, data, dialect="sqlite", actualizar_existentes=False)
    _normalizar_ramas_puestos_existentes_cursor(cur)
    _backfill_pilares_puestos_cursor(cur, dialect="sqlite")
    stats["backfill_personal"] = _backfill_personal_cursor(cur, dialect="sqlite")
    _asegurar_operador_transporte_y_asignacion_cursor(cur, dialect="sqlite")
    conn.commit()
    return stats


# ---------------------------------------------------------------------------
# Repositorio Desktop (`API Render` principal + fallback PG local opcional)
# ---------------------------------------------------------------------------

class KpiMatrizDesktopRepo:
    """Acceso unificado para `KpiGlobalTab` en PyQt6 (100% vía `api_client` en modo portátil)."""

    def __init__(self, db_pool=None, api=None) -> None:
        self._db = db_pool
        self._api = api
        self._schema_ready = False

    def _has_jwt(self) -> bool:
        try:
            from auth.session_context import session
            return bool(session.jwt_token)
        except Exception:
            return False

    def _get_api(self):
        if self._api is not None:
            return self._api
        from services.api_client import api_client
        return api_client

    @staticmethod
    def _raise_api_error(resp) -> None:
        detail = ""
        try:
            data = resp.json()
            detail = str(data.get("detail") or data.get("message") or "")
        except Exception:
            detail = (getattr(resp, "text", "") or "")[:240]
        code = getattr(resp, "status_code", 0)
        if code == 403:
            raise PermissionError(detail or "Acceso denegado a KPI Global.")
        if code in (400, 422):
            raise ValueError(detail or "Datos inválidos.")
        raise RuntimeError(f"HTTP {code}: {detail or 'Error en servidor'}")

    def _use_api(self) -> bool:
        api = self._get_api()
        return self._api is not None or self._has_jwt() or bool(getattr(api, "should_use_api", lambda: True)())

    def obtener_matriz(self) -> Dict[str, Any]:
        api = self._get_api()
        resp = api.get_kpi_matriz() if hasattr(api, "get_kpi_matriz") else api.get("/api/kpi-global/matriz")
        if resp.status_code == 200:
            return resp.json()
        self._raise_api_error(resp)
        return {}

    def obtener_tablero(
        self,
        *,
        periodo: str = "",
        puesto_id: Optional[int] = None,
        area: str = "",
        q: str = "",
    ) -> Dict[str, Any]:
        api = self._get_api()
        resp = api.get_kpi_tablero(periodo=periodo, puesto_id=puesto_id, area=area, q=q)
        if resp.status_code == 200:
            return resp.json()
        self._raise_api_error(resp)
        return {}

    def obtener_estado_colaborador(self, personal_id: int, *, periodo: str = "") -> Dict[str, Any]:
        api = self._get_api()
        resp = api.get_kpi_estado_colaborador(personal_id, periodo=periodo)
        if resp.status_code == 200:
            return resp.json()
        self._raise_api_error(resp)
        return {}

    def listar_evaluaciones(
        self,
        *,
        periodo: str = "",
        personal_id: Optional[int] = None,
        puesto_id: Optional[int] = None,
        q: str = "",
        page: int = 1,
        limit: int = 35,
    ) -> Dict[str, Any]:
        api = self._get_api()
        resp = api.get_kpi_evaluaciones_matriz(
            periodo=periodo,
            personal_id=personal_id,
            puesto_id=puesto_id,
            q=q,
            page=page,
            limit=limit,
        )
        if resp.status_code == 200:
            return resp.json()
        self._raise_api_error(resp)
        return {}

    def guardar_evaluacion(self, payload: Dict[str, Any], *, eval_id: Optional[int] = None) -> Dict[str, Any]:
        api = self._get_api()
        resp = api.guardar_kpi_evaluacion_matriz(payload, eval_id=eval_id)
        if resp.status_code in (200, 201):
            return resp.json()
        self._raise_api_error(resp)
        return {}

    def eliminar_evaluacion(self, eval_id: int) -> Dict[str, Any]:
        api = self._get_api()
        resp = api.eliminar_kpi_evaluacion_matriz(eval_id)
        if resp.status_code == 200:
            return resp.json()
        self._raise_api_error(resp)
        return {}

    def guardar_personal_multi_puesto(
        self,
        payload: Dict[str, Any],
        *,
        personal_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        api = self._get_api()
        resp = api.guardar_personal_kpi_matriz(payload, personal_id=personal_id)
        if resp.status_code in (200, 201):
            return resp.json()
        self._raise_api_error(resp)
        return {}

    def actualizar_puestos_personal(
        self,
        personal_id: int,
        payload: Dict[str, Any],
        *,
        periodo: str = "",
    ) -> Dict[str, Any]:
        api = self._get_api()
        resp = api.actualizar_puestos_personal_kpi_matriz(int(personal_id), payload, periodo=periodo)
        if resp.status_code == 200:
            return resp.json()
        self._raise_api_error(resp)
        return {}

    def eliminar_personal(self, personal_id: int) -> Dict[str, Any]:
        api = self._get_api()
        resp = api.eliminar_personal_kpi_matriz(personal_id)
        if resp.status_code == 200:
            return resp.json()
        self._raise_api_error(resp)
        return {}

    def sincronizar_tecnicos(self) -> Dict[str, Any]:
        api = self._get_api()
        resp = api.sincronizar_tecnicos_kpi_matriz()
        if resp.status_code == 200:
            return resp.json()
        self._raise_api_error(resp)
        return {}

    def guardar_puesto(self, payload: Dict[str, Any], *, puesto_id: Optional[int] = None) -> Dict[str, Any]:
        api = self._get_api()
        resp = api.guardar_puesto_kpi_matriz(payload, puesto_id=puesto_id)
        if resp.status_code in (200, 201):
            return resp.json()
        self._raise_api_error(resp)
        return {}

    def eliminar_puesto(self, puesto_id: int) -> Dict[str, Any]:
        api = self._get_api()
        resp = api.eliminar_puesto_kpi_matriz(puesto_id)
        if resp.status_code == 200:
            return resp.json()
        self._raise_api_error(resp)
        return {}

    def guardar_rama(self, payload: Dict[str, Any], *, rama_id: Optional[int] = None) -> Dict[str, Any]:
        api = self._get_api()
        resp = api.guardar_rama_kpi_matriz(payload, rama_id=rama_id)
        if resp.status_code in (200, 201):
            return resp.json()
        self._raise_api_error(resp)
        return {}

    def eliminar_rama(self, rama_id: int) -> Dict[str, Any]:
        api = self._get_api()
        resp = api.eliminar_rama_kpi_matriz(rama_id)
        if resp.status_code == 200:
            return resp.json()
        self._raise_api_error(resp)
        return {}

    def guardar_criterio(self, payload: Dict[str, Any], *, criterio_id: Optional[int] = None) -> Dict[str, Any]:
        api = self._get_api()
        resp = api.guardar_criterio_kpi_matriz(payload, criterio_id=criterio_id)
        if resp.status_code in (200, 201):
            return resp.json()
        self._raise_api_error(resp)
        return {}

    def eliminar_criterio(self, criterio_id: int) -> Dict[str, Any]:
        api = self._get_api()
        resp = api.eliminar_criterio_kpi_matriz(criterio_id)
        if resp.status_code == 200:
            return resp.json()
        self._raise_api_error(resp)
        return {}

    def importar_excel(self, file_path: Union[str, Path]) -> Dict[str, Any]:
        api = self._get_api()
        p = Path(file_path)
        resp = api.importar_excel_kpi_matriz(p.name, p.read_bytes())
        if resp.status_code == 200:
            return resp.json()
        self._raise_api_error(resp)
        return {}

    def exportar_excel_bytes(self, *, periodo: str = "", puesto_id: Optional[int] = None) -> bytes:
        api = self._get_api()
        resp = api.descargar_excel_kpi_matriz(periodo=periodo, puesto_id=puesto_id)
        if resp.status_code == 200:
            return bytes(resp.content)
        self._raise_api_error(resp)
        return b""

    def exportar_pdf_bytes(
        self,
        *,
        periodo: str = "",
        personal_id: Optional[int] = None,
        puesto_id: Optional[int] = None,
    ) -> bytes:
        api = self._get_api()
        resp = api.descargar_pdf_kpi_matriz(periodo=periodo, personal_id=personal_id, puesto_id=puesto_id)
        if resp.status_code == 200:
            return bytes(resp.content)
        self._raise_api_error(resp)
        return b""

    # ── Alcance, Delegaciones, Métricas Personalizadas y Organigrama ──────────

    def obtener_mi_alcance(self) -> Dict[str, Any]:
        api = self._get_api()
        resp = api.get_kpi_mi_alcance()
        if resp.status_code == 200:
            return resp.json()
        self._raise_api_error(resp)
        return {}

    def listar_delegaciones(self) -> Dict[str, Any]:
        api = self._get_api()
        resp = api.get_kpi_delegaciones()
        if resp.status_code == 200:
            return resp.json()
        self._raise_api_error(resp)
        return {}

    def guardar_delegaciones(self, evaluador_usuario_id: int, payload: Dict[str, Any]) -> Dict[str, Any]:
        api = self._get_api()
        resp = api.guardar_kpi_delegaciones(int(evaluador_usuario_id), payload)
        if resp.status_code == 200:
            return resp.json()
        self._raise_api_error(resp)
        return {}

    def listar_metricas(self, personal_id: int, puesto_id: int) -> Dict[str, Any]:
        api = self._get_api()
        resp = api.get_kpi_metricas(int(personal_id), int(puesto_id))
        if resp.status_code == 200:
            return resp.json()
        self._raise_api_error(resp)
        return {}

    def crear_metrica(self, personal_id: int, puesto_id: int, payload: Dict[str, Any]) -> Dict[str, Any]:
        api = self._get_api()
        resp = api.crear_kpi_metrica(int(personal_id), int(puesto_id), payload)
        if resp.status_code in (200, 201):
            return resp.json()
        self._raise_api_error(resp)
        return {}

    def editar_metrica(
        self,
        personal_id: int,
        puesto_id: int,
        criterio_id: int,
        payload: Dict[str, Any],
    ) -> Dict[str, Any]:
        api = self._get_api()
        resp = api.editar_kpi_metrica(int(personal_id), int(puesto_id), int(criterio_id), payload)
        if resp.status_code == 200:
            return resp.json()
        self._raise_api_error(resp)
        return {}

    def eliminar_metrica(
        self,
        personal_id: int,
        puesto_id: int,
        criterio_id: int,
        *,
        alcance: str = "COLABORADOR",
    ) -> Dict[str, Any]:
        api = self._get_api()
        resp = api.eliminar_kpi_metrica(int(personal_id), int(puesto_id), int(criterio_id), alcance=alcance)
        if resp.status_code == 200:
            return resp.json()
        self._raise_api_error(resp)
        return {}

    def obtener_organigrama(self, *, periodo: str = "") -> Dict[str, Any]:
        api = self._get_api()
        resp = api.get_kpi_organigrama(periodo=periodo)
        if resp.status_code == 200:
            return resp.json()
        self._raise_api_error(resp)
        return {}

    def guardar_nodo_organigrama(
        self,
        personal_id: int,
        payload: Dict[str, Any],
        *,
        periodo: str = "",
    ) -> Dict[str, Any]:
        api = self._get_api()
        resp = api.guardar_nodo_organigrama(int(personal_id), payload, periodo=periodo)
        if resp.status_code == 200:
            return resp.json()
        self._raise_api_error(resp)
        return {}

    def guardar_estructura_organigrama(self, payload: Dict[str, Any], *, periodo: str = "") -> Dict[str, Any]:
        api = self._get_api()
        resp = api.guardar_estructura_organigrama(payload, periodo=periodo)
        if resp.status_code == 200:
            return resp.json()
        self._raise_api_error(resp)
        return {}

    def sincronizar_delegaciones_organigrama(self, payload: Dict[str, Any], *, periodo: str = "") -> Dict[str, Any]:
        api = self._get_api()
        resp = api.sincronizar_delegaciones_organigrama(payload, periodo=periodo)
        if resp.status_code == 200:
            return resp.json()
        self._raise_api_error(resp)
        return {}

    def obtener_telemetria(
        self,
        personal_id: int,
        *,
        periodo: str = "",
        puesto_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        api = self._get_api()
        resp = api.get_kpi_telemetria(int(personal_id), periodo=periodo, puesto_id=puesto_id)
        if resp.status_code == 200:
            return resp.json()
        self._raise_api_error(resp)
        return {}

    def crear_excepcion_erp(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        api = self._get_api()
        resp = api.crear_kpi_excepcion_erp(payload)
        if resp.status_code in (200, 201):
            return resp.json()
        self._raise_api_error(resp)
        return {}

    def eliminar_excepcion_erp(self, excepcion_id: int) -> Dict[str, Any]:
        api = self._get_api()
        resp = api.eliminar_kpi_excepcion_erp(int(excepcion_id))
        if resp.status_code == 200:
            return resp.json()
        self._raise_api_error(resp)
        return {}
