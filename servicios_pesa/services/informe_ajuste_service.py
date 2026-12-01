# -*- coding: utf-8 -*-
"""Servicio y repositorios para Informes de Servicio (Ajuste) y Catálogo de Patrones.

Compartido entre FastAPI (`pesa_api`) y Desktop PyQt6 (`servicios_pesa`).
Gestiona:
  - DDL idempotente PostgreSQL y SQLite (`cat_tecnicos` columnas de firma,
    `patrones_pesas`, `informes_servicio`) + seed oficial de 11 juegos de pesas.
  - Consecutivo independiente de informes (`P2935`+, `ENT-P0001`+ en entrenamiento).
  - Precarga automática desde una Orden de Servicio de Ajuste existente.
  - Revisión y estampado automático de la firma guardada del revisor (Admin / Logística / Recepción).
  - Generación de PDF de 2 páginas (`informe_ajuste_pdf.py`) y envío por correo con CC a recepción.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import re
import smtplib
import ssl
from datetime import date, datetime
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Any, Dict, List, Optional, Tuple

from nom010_engine import clasificar_instrumento_nom010, evaluar_mediciones_nom010, normalizar_clase_exactitud
from informe_ajuste_pdf import generar_pdf_informe_ajuste

logger = logging.getLogger("informe_ajuste_service")

RECEPCION_EMAIL = "recepcion@basculaspesa.com.mx"
DEFAULT_TRAZABILIDAD = (
    "Trazabilidad metrológica al CENAM mediante certificados de calibración vigentes conforme a NMX-CH-7550 / NOM-EM-020-SE-2020."
)


def _normalizar_rol_texto(rol_o_user: Any) -> str:
    if isinstance(rol_o_user, dict):
        raw = rol_o_user.get("rol") or rol_o_user.get("role") or rol_o_user.get("roles") or ""
    else:
        raw = str(rol_o_user or "")
    s = raw.strip().lower()
    for a, b in (("á", "a"), ("é", "e"), ("í", "i"), ("ó", "o"), ("ú", "u")):
        s = s.replace(a, b)
    if "admin" in s or "administrador" in s or "jefe" in s:
        return "admin"
    if "logist" in s:
        return "logistica"
    if "recep" in s:
        return "recepcion"
    if "calibr" in s:
        return "calibrador"
    if "inspect" in s:
        return "inspector"
    if "tec" in s or "serv" in s:
        return "servicio"
    return s


def puede_revisar_informe(rol_o_user: Any) -> bool:
    """Permite revisar/firmar informes únicamente a ADMIN, LOGÍSTICA y RECEPCIÓN."""
    return _normalizar_rol_texto(rol_o_user) in ("admin", "logistica", "recepcion")


def puede_gestionar_patrones(rol_o_user: Any) -> bool:
    """Permite crear/editar/desactivar patrones de referencia a ADMIN y LOGÍSTICA."""
    return _normalizar_rol_texto(rol_o_user) in ("admin", "logistica")


# ══════════════════════════════════════════════════════════════════════════════
# Catálogo Oficial Precargado: 11 Juegos de Pesas Patrón (Básculas PESA)
# ══════════════════════════════════════════════════════════════════════════════
SEED_PATRONES_OFICIALES: List[Dict[str, Any]] = [
    {
        "numero_certificado": "CCA.26.01762",
        "descripcion": "Pesas paralelepipedas de 500kg M1",
        "identificador": "BSD 121 a BSD 140",
        "clase_exactitud": "M1 (NOM-EM-020-SE-2020)",
        "piezas": "20 Piezas",
        "material": "Acero al carbon",
    },
    {
        "numero_certificado": "CCA.26.01246",
        "descripcion": "Pesas paralelepipedas de 1000kg M1",
        "identificador": "BSE 021 a BSE 026",
        "clase_exactitud": "M1 (NOM-EM-020-SE-2020)",
        "piezas": "6 Piezas",
        "material": "Acero al carbón",
    },
    {
        "numero_certificado": "CCA.26.02127",
        "descripcion": "Juego de pesas de 1g a 5kg identificadas como M1 (NOM-EM-020-SE-2020)",
        "identificador": "BS-M1-T18",
        "clase_exactitud": "M1 (NOM-EM-020-SE-2020)",
        "piezas": "16 Piezas",
        "material": "Acero Inoxidable",
    },
    {
        "numero_certificado": "CCA.26.01962",
        "descripcion": "Pesas 10 y 5 kg Cada personal de Inspección",
        "identificador": "BSB 011- BSB 014 BSA 011 -BSA 014",
        "clase_exactitud": "M1 (NOM-EM-020-SE-2020)",
        "piezas": "8 piezas",
        "material": "Fundición gris",
    },
    {
        "numero_certificado": "CCA.26.01960",
        "descripcion": "Pesas paralelepipedas de 20kg, 10kg y 5kg M1 (NOM-EM-020-SE-2020)",
        "identificador": "BSC 201 a BSC 250, BSB 005 y BSA 005",
        "clase_exactitud": "M1 (NOM-EM-020-SE-2020)",
        "piezas": "52 Piezas",
        "material": "Fundición gris",
    },
    {
        "numero_certificado": "CCA.26.00109",
        "descripcion": "Pesa individual de 5kg identificada como F1 (NOM-EM-020-SE-2020)",
        "identificador": "BS-F1-T15",
        "clase_exactitud": "F1 (NOM-EM-020-SE-2020)",
        "piezas": "1 Pieza",
        "material": "Acero Inoxidable",
    },
    {
        "numero_certificado": "CCA.26.00108",
        "descripcion": "Juego de pesas de 1g a 2kg identificada como F1 (NOM-EM-020-SE-2020)",
        "identificador": "BS-F1-T12",
        "clase_exactitud": "F1 (NOM-EM-020-SE-2020)",
        "piezas": "15 Piezas",
        "material": "Acero Inoxidable",
    },
    {
        "numero_certificado": "LMAA260552",
        "descripcion": "Pesa individual de 20kg identificada como F1 (NOM-EM-020-SE-2020)",
        "identificador": "BS-F1-T13",
        "clase_exactitud": "F1 (NOM-EM-020-SE-2020)",
        "piezas": "1 Pieza",
        "material": "Acero Inoxidable",
    },
    {
        "numero_certificado": "LMA260551",
        "descripcion": "Pesa individual de 10kg identificada como F1 (NOM-EM-020-SE-2020)",
        "identificador": "BS-F1-T14",
        "clase_exactitud": "F1 (NOM-EM-020-SE-2020)",
        "piezas": "1 Pieza",
        "material": "Acero Inoxidable",
    },
    {
        "numero_certificado": "CCA.25.00107",
        "descripcion": "Juego de pesas de 1g a 2kg identificada como M1 (NOM-EM-020-SE-2020)",
        "identificador": "BS-M1-T26",
        "clase_exactitud": "M1 (NOM-EM-020-SE-2020)",
        "piezas": "15 Piezas",
        "material": "Acero Inoxidable",
    },
    {
        "numero_certificado": "CCA.26.00106",
        "descripcion": "Juego de pesas de 1g a 2kg identificada como M1 (NOM-EM-020-SE-2020)",
        "identificador": "BS-M1-T25",
        "clase_exactitud": "M1 (NOM-EM-020-SE-2020)",
        "piezas": "15 Piezas",
        "material": "Acero Inoxidable",
    },
]


# ══════════════════════════════════════════════════════════════════════════════
# DDLs PostgreSQL & SQLite (Idempotentes)
# ══════════════════════════════════════════════════════════════════════════════
DDL_INFORMES_PG_STATEMENTS: List[str] = [
    "ALTER TABLE cat_tecnicos ADD COLUMN IF NOT EXISTS firma_digital TEXT;",
    "ALTER TABLE cat_tecnicos ADD COLUMN IF NOT EXISTS firma_base64 TEXT;",
    "ALTER TABLE cat_tecnicos ADD COLUMN IF NOT EXISTS firma_actualizada_at TIMESTAMP;",
    "ALTER TABLE cat_tecnicos ADD COLUMN IF NOT EXISTS firma_recabada_por TEXT;",
    "ALTER TABLE cat_tecnicos ADD COLUMN IF NOT EXISTS puesto_firma TEXT;",
    """UPDATE cat_tecnicos
       SET firma_base64 = firma_digital
       WHERE (firma_base64 IS NULL OR TRIM(firma_base64) = '')
         AND firma_digital IS NOT NULL AND TRIM(firma_digital) <> '';""",
    """CREATE TABLE IF NOT EXISTS patrones_pesas (
        id SERIAL PRIMARY KEY,
        numero_certificado TEXT UNIQUE NOT NULL,
        identificador TEXT NOT NULL,
        descripcion TEXT NOT NULL,
        clase_exactitud TEXT NOT NULL DEFAULT 'M1 (NOM-EM-020-SE-2020)',
        piezas TEXT,
        material TEXT,
        activo BOOLEAN DEFAULT TRUE,
        vigencia DATE,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );""",
    """CREATE TABLE IF NOT EXISTS informes_servicio (
        id SERIAL PRIMARY KEY,
        numero_informe TEXT UNIQUE NOT NULL,
        os_id INTEGER,
        folio_os TEXT NOT NULL,
        equipo_id INTEGER,
        cliente_id INTEGER,
        cliente_nombre TEXT NOT NULL,
        cliente_direccion TEXT,
        fecha_servicio DATE,
        fecha_emision DATE DEFAULT CURRENT_DATE,
        marca TEXT,
        modelo TEXT,
        numero_serie TEXT,
        id_instrumento TEXT,
        ubicacion TEXT,
        tipo_instrumento TEXT,
        capacidad_maxima DOUBLE PRECISION,
        division_e DOUBLE PRECISION,
        unidad_medida TEXT DEFAULT 'kg',
        clase_exactitud TEXT NOT NULL,
        tramos_emt_json TEXT,
        patrones_json TEXT,
        trazabilidad_nota TEXT,
        mediciones_json TEXT,
        observaciones TEXT,
        dictamen TEXT,
        max_error_inicial DOUBLE PRECISION DEFAULT 0,
        max_error_final DOUBLE PRECISION DEFAULT 0,
        tecnico_id INTEGER,
        tecnico_nombre TEXT,
        firma_tecnico_b64 TEXT,
        reviso_usuario_id INTEGER,
        reviso_nombre TEXT,
        reviso_puesto TEXT,
        reviso_firma_b64 TEXT,
        reviso_fecha TIMESTAMP,
        estado TEXT DEFAULT 'Borrador',
        es_entrenamiento BOOLEAN DEFAULT FALSE,
        correo_destino TEXT,
        correo_cc TEXT,
        correo_enviado BOOLEAN DEFAULT FALSE,
        fecha_envio_correo TIMESTAMP,
        pdf_base64 TEXT,
        created_by TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );""",
    "CREATE INDEX IF NOT EXISTS idx_informes_folio_os ON informes_servicio (folio_os);",
    "CREATE INDEX IF NOT EXISTS idx_informes_estado ON informes_servicio (estado);",
    "CREATE INDEX IF NOT EXISTS idx_informes_fecha_desc ON informes_servicio (id DESC);",
    "CREATE INDEX IF NOT EXISTS idx_patrones_activo ON patrones_pesas (activo, id);",
]

DDL_INFORMES_SQLITE: str = """
CREATE TABLE IF NOT EXISTS patrones_pesas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    numero_certificado TEXT UNIQUE NOT NULL,
    identificador TEXT NOT NULL,
    descripcion TEXT NOT NULL,
    clase_exactitud TEXT NOT NULL DEFAULT 'M1 (NOM-EM-020-SE-2020)',
    piezas TEXT,
    material TEXT,
    activo INTEGER DEFAULT 1,
    vigencia TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS informes_servicio (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    numero_informe TEXT UNIQUE NOT NULL,
    os_id INTEGER,
    folio_os TEXT NOT NULL,
    equipo_id INTEGER,
    cliente_id INTEGER,
    cliente_nombre TEXT NOT NULL,
    cliente_direccion TEXT,
    fecha_servicio TEXT,
    fecha_emision TEXT,
    marca TEXT,
    modelo TEXT,
    numero_serie TEXT,
    id_instrumento TEXT,
    ubicacion TEXT,
    tipo_instrumento TEXT,
    capacidad_maxima REAL,
    division_e REAL,
    unidad_medida TEXT DEFAULT 'kg',
    clase_exactitud TEXT NOT NULL,
    tramos_emt_json TEXT,
    patrones_json TEXT,
    trazabilidad_nota TEXT,
    mediciones_json TEXT,
    observaciones TEXT,
    dictamen TEXT,
    max_error_inicial REAL DEFAULT 0,
    max_error_final REAL DEFAULT 0,
    tecnico_id INTEGER,
    tecnico_nombre TEXT,
    firma_tecnico_b64 TEXT,
    reviso_usuario_id INTEGER,
    reviso_nombre TEXT,
    reviso_puesto TEXT,
    reviso_firma_b64 TEXT,
    reviso_fecha TEXT,
    estado TEXT DEFAULT 'Borrador',
    es_entrenamiento INTEGER DEFAULT 0,
    correo_destino TEXT,
    correo_cc TEXT,
    correo_enviado INTEGER DEFAULT 0,
    fecha_envio_correo TEXT,
    pdf_base64 TEXT,
    created_by TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);
"""


async def asegurar_tablas_informes_async(conn) -> None:
    """Ejecuta DDL idempotente en PostgreSQL (asyncpg) y realiza seed de los 11 patrones."""
    for stmt in DDL_INFORMES_PG_STATEMENTS:
        try:
            await conn.execute(stmt)
        except Exception as exc:
            logger.debug("DDL informes async omitido (%s): %s", stmt[:48], exc)

    for p in SEED_PATRONES_OFICIALES:
        try:
            await conn.execute(
                """
                INSERT INTO patrones_pesas (numero_certificado, identificador, descripcion, clase_exactitud, piezas, material, activo)
                VALUES ($1, $2, $3, $4, $5, $6, TRUE)
                ON CONFLICT (numero_certificado) DO NOTHING
                """,
                p["numero_certificado"],
                p["identificador"],
                p["descripcion"],
                p["clase_exactitud"],
                p["piezas"],
                p["material"],
            )
        except Exception as exc:
            logger.debug("Seed patrón async (%s): %s", p["numero_certificado"], exc)


def asegurar_tablas_y_seed_pg_sync(conn) -> None:
    """Ejecuta DDL idempotente en PostgreSQL (psycopg2) y seed oficial de los 11 patrones."""
    with conn.cursor() as cur:
        for stmt in DDL_INFORMES_PG_STATEMENTS:
            try:
                cur.execute(stmt)
            except Exception as exc:
                logger.debug("DDL informes sync omitido: %s", exc)
        for p in SEED_PATRONES_OFICIALES:
            try:
                cur.execute(
                    """
                    INSERT INTO patrones_pesas (numero_certificado, identificador, descripcion, clase_exactitud, piezas, material, activo)
                    VALUES (%s, %s, %s, %s, %s, %s, TRUE)
                    ON CONFLICT (numero_certificado) DO NOTHING
                    """,
                    (
                        p["numero_certificado"],
                        p["identificador"],
                        p["descripcion"],
                        p["clase_exactitud"],
                        p["piezas"],
                        p["material"],
                    ),
                )
            except Exception as exc:
                logger.debug("Seed patrón sync (%s): %s", p["numero_certificado"], exc)


def _siguiente_numero_desde_lista(existentes: List[str], es_entrenamiento: bool = False) -> str:
    if es_entrenamiento:
        max_n = 0
        for num in existentes:
            m = re.match(r"^ENT-P(\d+)$", str(num or "").strip().upper())
            if m:
                max_n = max(max_n, int(m.group(1)))
        return f"ENT-P{max_n + 1:04d}"

    max_n = 2934  # Garantiza arranque en P2935
    for num in existentes:
        m = re.match(r"^P(\d+)$", str(num or "").strip().upper())
        if m:
            max_n = max(max_n, int(m.group(1)))
    return f"P{max_n + 1}"


async def generar_siguiente_numero_informe_async(conn, es_entrenamiento: bool = False) -> str:
    rows = await conn.fetch("SELECT numero_informe FROM informes_servicio")
    existentes = [r["numero_informe"] for r in rows]
    return _siguiente_numero_desde_lista(existentes, es_entrenamiento=es_entrenamiento)


def generar_siguiente_numero_informe_sync(cur, es_entrenamiento: bool = False) -> str:
    cur.execute("SELECT numero_informe FROM informes_servicio")
    rows = cur.fetchall() or []
    existentes = [r[0] if isinstance(r, (tuple, list)) else r.get("numero_informe") for r in rows]
    return _siguiente_numero_desde_lista(existentes, es_entrenamiento=es_entrenamiento)


def _json_loads_safe(raw: Any, default: Any) -> Any:
    if raw is None:
        return default
    if isinstance(raw, (list, dict)):
        return raw
    try:
        return json.loads(str(raw))
    except Exception:
        return default


def _json_dumps_safe(val: Any) -> str:
    try:
        return json.dumps(val, ensure_ascii=False, default=str)
    except Exception:
        return "[]"


def construir_borrador_desde_os(
    os_row: Dict[str, Any],
    det_exactitud: Optional[List[Dict[str, Any]]] = None,
    patrones_default: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Construye el payload inicial de un Informe de Ajuste a partir de una OS existente."""
    folio = str(os_row.get("folio_os") or "").strip()
    es_ent = bool(os_row.get("es_entrenamiento")) or folio.upper().startswith("ENT-")
    unidad = str(os_row.get("unidad_medida") or "kg").strip() or "kg"
    cap = (
        os_row.get("capacidad_maxima")
        or os_row.get("alcance_max")
        or os_row.get("cap_maxima")
        or os_row.get("instrumento_capacidad")
        or 0
    )
    div_e = (
        os_row.get("division_minima")
        or os_row.get("div_verificacion")
        or os_row.get("div_minima")
        or os_row.get("instrumento_division")
        or 1
    )
    clase_forzada = normalizar_clase_exactitud(os_row.get("clase_exactitud"))
    nom = clasificar_instrumento_nom010(
        capacidad_maxima=cap,
        division_e=div_e,
        unidad_capacidad=unidad,
        unidad_division=unidad,
        clase_forzada=clase_forzada,
    )

    puntos: List[Dict[str, Any]] = []
    raw_ex = list(det_exactitud or [])
    usa_sust = bool(os_row.get("usa_sustitucion") or os_row.get("aplica_cargas_sustitucion"))
    dt_json = _json_loads_safe(os_row.get("datos_tecnicos_json"), {})
    if isinstance(dt_json, dict) and (usa_sust or not raw_ex):
        for k_dt in ("exactitud_sustitucion", "cargas_sustitucion", "sustitucion", "exactitud", "linealidad", "puntos_exactitud"):
            cand = dt_json.get(k_dt)
            if isinstance(cand, list) and cand:
                raw_ex = cand
                if "sust" in k_dt:
                    usa_sust = True
                break

    for idx, row in enumerate(raw_ex, start=1):
        carga = (
            row.get("valor_nominal")
            if row.get("valor_nominal") is not None
            else (row.get("carga_kg") if row.get("carga_kg") is not None else row.get("carga_conocida"))
        )
        agua = row.get("agua_kg") if row.get("agua_kg") is not None else row.get("agua")
        pesas = row.get("pesas_kg") if row.get("pesas_kg") is not None else row.get("pesas")
        agua_pesas = row.get("agua_pesas_kg") if row.get("agua_pesas_kg") is not None else row.get("agua_pesas")
        regreso = row.get("regreso_kg") if row.get("regreso_kg") is not None else row.get("regreso")
        if usa_sust and agua_pesas is not None:
            carga_ref = agua_pesas
        else:
            carga_ref = carga if carga is not None else (pesas or 0)
        ind_ini = (
            row.get("lectura_inicial")
            if row.get("lectura_inicial") is not None
            else (row.get("lectura_antes") if row.get("lectura_antes") is not None else row.get("indicacion_inicial"))
        )
        ind_fin = (
            row.get("lectura_final")
            if row.get("lectura_final") is not None
            else (
                row.get("indicacion")
                if row.get("indicacion") is not None
                else (row.get("lectura_despues") if row.get("lectura_despues") is not None else row.get("indicacion_final"))
            )
        )
        err_ini = row.get("error_antes") if row.get("error_antes") is not None else row.get("error_inicial")
        err_fin = (
            row.get("error_fila")
            if row.get("error_fila") is not None
            else (
                row.get("error")
                if row.get("error") is not None
                else (row.get("error_despues") if row.get("error_despues") is not None else row.get("error_final"))
            )
        )
        puntos.append({
            "punto": row.get("punto_id") or row.get("num_punto") or row.get("punto") or idx,
            "carga_conocida": carga_ref,
            "indicacion_inicial": ind_ini,
            "error_inicial": err_ini,
            "indicacion_final": ind_fin,
            "error_final": err_fin,
            "agua": agua,
            "pesas": pesas,
            "agua_pesas": agua_pesas,
            "regreso": regreso,
            "es_sustitucion": bool(usa_sust or (agua is not None and regreso is not None)),
        })

    if not puntos:
        try:
            cap_num = float(cap or 0)
        except Exception:
            cap_num = 0.0
        if cap_num > 0:
            for idx, pct in enumerate((0.1, 0.25, 0.5, 0.75, 1.0), start=1):
                c_val = round(cap_num * pct, 4)
                puntos.append({
                    "punto": idx,
                    "carga_conocida": c_val,
                    "indicacion_inicial": c_val,
                    "indicacion_final": c_val,
                })

    eval_res = evaluar_mediciones_nom010(
        clase=nom["clase"],
        division_e=nom["division_e"],
        puntos=puntos,
        unidad_carga=unidad,
        unidad_division=unidad,
    )

    correo_cliente = str(os_row.get("correo_destino") or os_row.get("correo_cliente") or "").strip()
    direccion = str(os_row.get("cliente_direccion") or os_row.get("sucursal_nombre") or os_row.get("direccion") or "").strip()
    fecha_serv = os_row.get("fecha") or date.today().isoformat()
    if hasattr(fecha_serv, "isoformat"):
        fecha_serv = fecha_serv.isoformat()[:10]

    return {
        "os_id": os_row.get("id"),
        "folio_os": folio,
        "equipo_id": os_row.get("equipo_id"),
        "cliente_id": os_row.get("id_cliente") or os_row.get("cliente_id"),
        "cliente_nombre": str(os_row.get("cliente_nombre") or os_row.get("empresa") or ""),
        "cliente_direccion": direccion,
        "fecha_servicio": str(fecha_serv)[:10],
        "fecha_emision": date.today().isoformat(),
        "marca": str(os_row.get("marca") or ""),
        "modelo": str(os_row.get("modelo") or ""),
        "numero_serie": str(os_row.get("serie") or os_row.get("numero_serie") or ""),
        "id_instrumento": str(os_row.get("id_equipo") or os_row.get("id_instrumento") or ""),
        "ubicacion": str(os_row.get("ubicacion") or ""),
        "tipo_instrumento": str(os_row.get("tipo_instrumento") or os_row.get("bascula_tipo") or "Báscula electrónica"),
        "capacidad_maxima": nom["capacidad_maxima"],
        "division_e": nom["division_e"],
        "unidad_medida": nom["unidad_capacidad"],
        "clase_exactitud": nom["clase"],
        "tramos_emt": nom["tramos"],
        "patrones_utilizados": patrones_default or [],
        "trazabilidad_nota": DEFAULT_TRAZABILIDAD,
        "mediciones": eval_res["puntos"],
        "max_error_inicial": eval_res["max_error_inicial"],
        "max_error_final": eval_res["max_error_final"],
        "dictamen": (
            "CUMPLE CON EMT EN SERVICIO (NOM-010-SCFI-1994)"
            if eval_res["todos_cumplen"] is True
            else ("NO CUMPLE CON EMT EN SERVICIO" if eval_res["todos_cumplen"] is False else "PENDIENTE DE EVALUACIÓN")
        ),
        "observaciones": str(os_row.get("observaciones") or "Se realiza ajuste metrológico dejando el instrumento operando dentro de EMT en servicio conforme a NOM-010-SCFI-1994."),
        "tecnico_id": os_row.get("id_tecnico") or os_row.get("tecnico_id"),
        "tecnico_nombre": str(os_row.get("tecnico_nombre") or ""),
        "firma_tecnico_b64": os_row.get("firma_tecnico_b64") or os_row.get("firma_tecnico_descargada") or os_row.get("firma_digital") or "",
        "estado": "Borrador",
        "es_entrenamiento": es_ent,
        "correo_destino": correo_cliente if "@" in correo_cliente else "",
        "correo_cc": "" if es_ent else RECEPCION_EMAIL,
    }


def _recalcular_y_normalizar_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    data = dict(payload)
    unidad = str(data.get("unidad_medida") or "kg").strip() or "kg"
    nom = clasificar_instrumento_nom010(
        capacidad_maxima=data.get("capacidad_maxima") or 0,
        division_e=data.get("division_e") or data.get("division_minima") or 1,
        unidad_capacidad=unidad,
        unidad_division=unidad,
        clase_forzada=data.get("clase_exactitud"),
    )
    meds = data.get("mediciones")
    if isinstance(meds, str):
        meds = _json_loads_safe(meds, [])
    eval_res = evaluar_mediciones_nom010(
        clase=nom["clase"],
        division_e=nom["division_e"],
        puntos=meds or [],
        unidad_carga=unidad,
        unidad_division=unidad,
    )
    pats = data.get("patrones_utilizados")
    if isinstance(pats, str):
        pats = _json_loads_safe(pats, [])

    data["capacidad_maxima"] = nom["capacidad_maxima"]
    data["division_e"] = nom["division_e"]
    data["unidad_medida"] = nom["unidad_capacidad"]
    data["clase_exactitud"] = nom["clase"]
    data["tramos_emt"] = nom["tramos"]
    data["patrones_utilizados"] = pats or []
    data["mediciones"] = eval_res["puntos"]
    data["max_error_inicial"] = eval_res["max_error_inicial"]
    data["max_error_final"] = eval_res["max_error_final"]
    if not data.get("dictamen"):
        if eval_res["todos_cumplen"] is True:
            data["dictamen"] = "CUMPLE CON EMT EN SERVICIO (NOM-010-SCFI-1994)"
        elif eval_res["todos_cumplen"] is False:
            data["dictamen"] = "NO CUMPLE CON EMT EN SERVICIO"
        else:
            data["dictamen"] = "PENDIENTE DE EVALUACIÓN"
    return data


def _hidrata_row_informe(row: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(row)
    out["tramos_emt"] = _json_loads_safe(out.get("tramos_emt_json"), [])
    out["patrones_utilizados"] = _json_loads_safe(out.get("patrones_json"), [])
    out["mediciones"] = _json_loads_safe(out.get("mediciones_json"), [])
    if not out["tramos_emt"]:
        nom = clasificar_instrumento_nom010(
            out.get("capacidad_maxima") or 0,
            out.get("division_e") or 1,
            unidad_capacidad=out.get("unidad_medida") or "kg",
            clase_forzada=out.get("clase_exactitud"),
        )
        out["tramos_emt"] = nom["tramos"]
    for k in ("fecha_servicio", "fecha_emision", "reviso_fecha", "fecha_envio_correo", "created_at", "updated_at"):
        v = out.get(k)
        if hasattr(v, "isoformat"):
            out[k] = v.isoformat()
    out["es_entrenamiento"] = bool(out.get("es_entrenamiento")) or str(out.get("numero_informe") or "").startswith("ENT-")
    return out


def construir_cuerpo_correo_informe_html(informe: Dict[str, Any]) -> str:
    num = informe.get("numero_informe") or ""
    folio = informe.get("folio_os") or ""
    cliente = informe.get("cliente_nombre") or ""
    equipo = f"{informe.get('marca') or ''} {informe.get('modelo') or ''}".strip() or "Báscula"
    serie = informe.get("numero_serie") or "S/D"
    clase = informe.get("clase_exactitud") or "III"
    dictamen = informe.get("dictamen") or "CUMPLE CON EMT EN SERVICIO"
    revisor = informe.get("reviso_nombre") or "Control de Calidad"
    return f"""
    <html>
    <body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Arial, sans-serif; color:#1D1D1F; background:#FFFFFF; margin:0; padding:24px;">
      <div style="max-width:620px; margin:0 auto; border:1px solid #E5E5EA; border-radius:10px; overflow:hidden;">
        <div style="background:#C8102E; color:#FFFFFF; padding:16px 20px;">
          <div style="font-size:12px; letter-spacing:0.6px; text-transform:uppercase; opacity:0.9;">Básculas PESA S.A. de C.V.</div>
          <div style="font-size:18px; font-weight:700; margin-top:4px;">Informe de Servicio — Ajuste Metrológico {num}</div>
        </div>
        <div style="padding:20px; font-size:14px; line-height:1.5;">
          <p>Estimado cliente <strong>{cliente}</strong>,</p>
          <p>Adjuntamos su <strong>Informe de Servicio de Ajuste Metrológico ({num})</strong> correspondiente a la Orden de Servicio <strong>{folio}</strong>.</p>
          <table style="width:100%; border-collapse:collapse; margin:14px 0; font-size:13px;">
            <tr><td style="padding:6px 8px; border:1px solid #E5E5EA; color:#5C5C62;">Equipo / Serie</td><td style="padding:6px 8px; border:1px solid #E5E5EA; font-weight:600;">{equipo} · S/N {serie}</td></tr>
            <tr><td style="padding:6px 8px; border:1px solid #E5E5EA; color:#5C5C62;">Clase NOM-010-SCFI-1994</td><td style="padding:6px 8px; border:1px solid #E5E5EA;">Clase {clase} (EMT en servicio ±1.0e / ±2.0e / ±3.0e)</td></tr>
            <tr><td style="padding:6px 8px; border:1px solid #E5E5EA; color:#5C5C62;">Dictamen</td><td style="padding:6px 8px; border:1px solid #E5E5EA; font-weight:600;">{dictamen}</td></tr>
            <tr><td style="padding:6px 8px; border:1px solid #E5E5EA; color:#5C5C62;">Revisó / Autorizó</td><td style="padding:6px 8px; border:1px solid #E5E5EA;">{revisor}</td></tr>
          </table>
          <p style="color:#5C5C62; font-size:12px;">Cualquier duda técnica o seguimiento con gusto le atendemos.</p>
        </div>
      </div>
    </body>
    </html>
    """


def enviar_correo_informe_sync(
    informe: Dict[str, Any],
    pdf_bytes: bytes,
    correo_destino: str,
    cc_adicional: str = "",
) -> Tuple[bool, str, str]:
    """Envía por SMTP el PDF de 2 páginas. CC automático a recepcion@basculaspesa.com.mx en producción."""
    dest = str(correo_destino or "").strip()
    if "@" not in dest:
        raise ValueError("El correo electrónico del cliente es obligatorio y debe ser válido.")

    es_ent = bool(informe.get("es_entrenamiento")) or str(informe.get("numero_informe") or "").startswith("ENT-")
    cc_parts: List[str] = []
    if not es_ent:
        cc_parts.append(RECEPCION_EMAIL)
    for raw_c in re.split(r"[;,]", str(cc_adicional or "")):
        c_clean = raw_c.strip()
        if c_clean and "@" in c_clean and c_clean.lower() not in [x.lower() for x in cc_parts]:
            if es_ent and c_clean.lower() == RECEPCION_EMAIL:
                continue
            cc_parts.append(c_clean)
    cc_final = ", ".join(cc_parts)

    host = os.environ.get("PESA_SMTP_HOST") or os.environ.get("SMTP_HOST") or "smtp.gmail.com"
    port = int(os.environ.get("PESA_SMTP_PORT") or os.environ.get("SMTP_PORT") or "587")
    user = os.environ.get("PESA_EMAIL_USER") or os.environ.get("SMTP_USER") or os.environ.get("EMAIL_USER") or ""
    password = os.environ.get("PESA_EMAIL_PASS") or os.environ.get("SMTP_PASSWORD") or os.environ.get("EMAIL_PASS") or ""
    if not user or not password:
        raise RuntimeError("Credenciales SMTP no configuradas en variables de entorno.")

    num = informe.get("numero_informe") or "Informe"
    folio = informe.get("folio_os") or ""
    asunto = f"Informe de Ajuste {num} — OS {folio} — {informe.get('cliente_nombre', '')}".strip(" —")
    if es_ent:
        asunto = f"[ENTRENAMIENTO] {asunto}"

    msg = MIMEMultipart("mixed")
    msg["From"] = f"Básculas PESA Servicio Técnico <{user}>"
    msg["To"] = dest
    if cc_final:
        msg["Cc"] = cc_final
    msg["Subject"] = asunto

    alt = MIMEMultipart("alternative")
    alt.attach(MIMEText(f"Adjuntamos Informe de Ajuste {num} (OS {folio}).", "plain", "utf-8"))
    alt.attach(MIMEText(construir_cuerpo_correo_informe_html(informe), "html", "utf-8"))
    msg.attach(alt)

    adj = MIMEApplication(pdf_bytes, _subtype="pdf")
    adj.add_header("Content-Disposition", "attachment", filename=f"Informe_Ajuste_{num}_{folio}.pdf".replace(" ", "_"))
    msg.attach(adj)

    destinos_smtp = [d.strip() for d in re.split(r"[;,]", dest) if "@" in d] + cc_parts
    if es_ent:
        destinos_smtp = [r for r in destinos_smtp if r.lower() != RECEPCION_EMAIL]

    ctx = ssl.create_default_context()
    with smtplib.SMTP(host, port, timeout=30) as srv:
        srv.ehlo()
        srv.starttls(context=ctx)
        srv.ehlo()
        srv.login(user, password)
        srv.sendmail(user, destinos_smtp, msg.as_string())

    return True, cc_final, f"Correo enviado a {dest}" + (f" (CC: {cc_final})" if cc_final else "")


# ══════════════════════════════════════════════════════════════════════════════
# Repositorio Desktop (PostgreSQL + SQLite fallback)
# ══════════════════════════════════════════════════════════════════════════════
class InformeAjusteDesktopRepo:
    """Capa de acceso a datos para Informes de Ajuste y Patrones en Desktop PyQt6."""

    def __init__(self, db_conn=None) -> None:
        self._db = db_conn
        self._schema_ready = False

    def _get_pg_conn(self):
        if self._db is None:
            from database.connection import db_pool
            self._db = db_pool
        try:
            conn = self._db.get_connection()
            if not self._schema_ready:
                conn.autocommit = True
                asegurar_tablas_y_seed_pg_sync(conn)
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

    # ── Patrones de pesas ────────────────────────────────────────────────────
    def listar_patrones(self, solo_activos: bool = False) -> List[Dict[str, Any]]:
        conn = self._get_pg_conn()
        if conn is not None:
            try:
                with conn.cursor() as cur:
                    where = "WHERE COALESCE(activo, TRUE) = TRUE" if solo_activos else ""
                    cur.execute(
                        f"SELECT id, numero_certificado, identificador, descripcion, clase_exactitud, piezas, material, COALESCE(activo, TRUE), vigencia "
                        f"FROM patrones_pesas {where} ORDER BY id ASC"
                    )
                    cols = ["id", "numero_certificado", "identificador", "descripcion", "clase_exactitud", "piezas", "material", "activo", "vigencia"]
                    return [dict(zip(cols, r)) for r in cur.fetchall()]
            finally:
                self._put_pg_conn(conn)
        return [dict(p, id=i + 1, activo=True, vigencia=None) for i, p in enumerate(SEED_PATRONES_OFICIALES)]

    def guardar_patron(self, datos: Dict[str, Any], patron_id: Optional[int] = None) -> Dict[str, Any]:
        conn = self._get_pg_conn()
        if conn is None:
            raise RuntimeError("Se requiere conexión a PostgreSQL para editar el catálogo de patrones.")
        try:
            with conn.cursor() as cur:
                if patron_id:
                    cur.execute(
                        """
                        UPDATE patrones_pesas
                        SET numero_certificado = %s, identificador = %s, descripcion = %s,
                            clase_exactitud = %s, piezas = %s, material = %s,
                            activo = %s, updated_at = CURRENT_TIMESTAMP
                        WHERE id = %s
                        RETURNING id, numero_certificado, identificador, descripcion, clase_exactitud, piezas, material, activo
                        """,
                        (
                            datos["numero_certificado"],
                            datos["identificador"],
                            datos["descripcion"],
                            datos.get("clase_exactitud") or "M1 (NOM-EM-020-SE-2020)",
                            datos.get("piezas") or "",
                            datos.get("material") or "",
                            bool(datos.get("activo", True)),
                            int(patron_id),
                        ),
                    )
                else:
                    cur.execute(
                        """
                        INSERT INTO patrones_pesas (numero_certificado, identificador, descripcion, clase_exactitud, piezas, material, activo)
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                        RETURNING id, numero_certificado, identificador, descripcion, clase_exactitud, piezas, material, activo
                        """,
                        (
                            datos["numero_certificado"],
                            datos["identificador"],
                            datos["descripcion"],
                            datos.get("clase_exactitud") or "M1 (NOM-EM-020-SE-2020)",
                            datos.get("piezas") or "",
                            datos.get("material") or "",
                            bool(datos.get("activo", True)),
                        ),
                    )
                row = cur.fetchone()
                conn.commit()
                cols = ["id", "numero_certificado", "identificador", "descripcion", "clase_exactitud", "piezas", "material", "activo"]
                return dict(zip(cols, row)) if row else {}
        finally:
            self._put_pg_conn(conn)

    # ── OS -> Borrador e Informes ────────────────────────────────────────────
    def listar_os_ajuste_elegibles(self, incluir_entrenamiento: bool = False, limit: int = 80) -> List[Dict[str, Any]]:
        conn = self._get_pg_conn()
        if conn is None:
            return []
        try:
            with conn.cursor() as cur:
                filtro_ent = "" if incluir_entrenamiento else "AND COALESCE(os.es_entrenamiento, FALSE) = FALSE AND os.folio_os NOT LIKE 'ENT-%%'"
                cur.execute(
                    f"""
                    SELECT os.id, os.folio_os, os.fecha, COALESCE(c.razon_social, os.cliente, ''),
                           COALESCE(t.nombre_completo, os.tecnico, ''), COALESCE(ts.nombre, os.tipo_servicio, 'Ajuste'),
                           COALESCE(os.marca, ''), COALESCE(os.modelo, ''),
                           COALESCE(os.ns, os.indicador_sn, os.indicador_serie, ''),
                           COALESCE(NULLIF(TRIM(os.capacidad_maxima::text), ''), NULLIF(TRIM(os.alcance_max::text), ''), NULLIF(TRIM(os.cap_maxima::text), ''), NULLIF(TRIM(os.instrumento_capacidad::text), ''), ''),
                           COALESCE(NULLIF(TRIM(os.division_minima::text), ''), NULLIF(TRIM(os.div_verificacion::text), ''), NULLIF(TRIM(os.div_minima::text), ''), NULLIF(TRIM(os.instrumento_division::text), ''), ''),
                           COALESCE(os.unidad_medida, 'kg')
                    FROM ordenes_servicio os
                    LEFT JOIN cat_clientes c ON c.id = os.id_cliente
                    LEFT JOIN cat_tecnicos t ON t.id = os.id_tecnico
                    LEFT JOIN cat_tipo_servicio ts ON ts.id = os.id_tipo_servicio
                    WHERE os.folio_os IS NOT NULL
                      AND LOWER(COALESCE(os.estado, '')) <> 'cancelada'
                      {filtro_ent}
                      AND (
                          LOWER(COALESCE(ts.nombre, os.tipo_servicio, '')) LIKE '%%ajuste%%'
                          OR LOWER(COALESCE(ts.nombre, os.tipo_servicio, '')) LIKE '%%calib%%'
                          OR os.folio_os LIKE 'OS-%%'
                          OR os.folio_os LIKE 'ENT-OS-%%'
                      )
                    ORDER BY os.id DESC
                    LIMIT %s
                    """,
                    (limit,),
                )
                cols = [
                    "id", "folio_os", "fecha", "cliente_nombre", "tecnico_nombre", "tipo_servicio",
                    "marca", "modelo", "serie", "capacidad_maxima", "division_minima", "unidad_medida",
                ]
                return [dict(zip(cols, r)) for r in cur.fetchall()]
        finally:
            self._put_pg_conn(conn)

    def preparar_desde_os(self, folio_os: str) -> Dict[str, Any]:
        conn = self._get_pg_conn()
        if conn is None:
            raise RuntimeError("Sin conexión a PostgreSQL.")
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT os.id, os.folio_os, os.fecha, os.id_cliente, os.id_tecnico,
                           COALESCE(c.razon_social, os.cliente, ''),
                           COALESCE(cs.nombre_sucursal, c.direccion, ''),
                           COALESCE(cs.direccion, c.direccion, ''),
                           COALESCE(t.nombre_completo, os.tecnico, ''),
                           COALESCE(os.firma_tecnico_b64, os.firma_tecnico_descargada, t.firma_base64, t.firma_digital, ''),
                           os.marca, os.modelo, COALESCE(os.ns, os.indicador_sn, os.indicador_serie, ''),
                           os.id_equipo, os.ubicacion, os.tipo_instrumento,
                           COALESCE(NULLIF(TRIM(os.capacidad_maxima::text), ''), NULLIF(TRIM(os.alcance_max::text), ''), NULLIF(TRIM(os.cap_maxima::text), ''), NULLIF(TRIM(os.instrumento_capacidad::text), ''), ''),
                           COALESCE(NULLIF(TRIM(os.division_minima::text), ''), NULLIF(TRIM(os.div_verificacion::text), ''), NULLIF(TRIM(os.div_minima::text), ''), NULLIF(TRIM(os.instrumento_division::text), ''), ''),
                           COALESCE(os.unidad_medida, 'kg'),
                           COALESCE(os.observaciones_tecnico, os.observaciones, ''),
                           os.correo_destino, os.correo_cliente,
                           COALESCE(os.usa_sustitucion, FALSE), COALESCE(os.aplica_cargas_sustitucion, FALSE),
                           COALESCE(os.es_entrenamiento, FALSE),
                           os.datos_tecnicos_json
                    FROM ordenes_servicio os
                    LEFT JOIN cat_clientes c ON c.id = os.id_cliente
                    LEFT JOIN cliente_sucursales cs ON cs.id = os.sucursal_id
                    LEFT JOIN cat_tecnicos t ON t.id = os.id_tecnico
                    WHERE UPPER(os.folio_os) = UPPER(%s)
                    LIMIT 1
                    """,
                    (folio_os.strip(),),
                )
                row = cur.fetchone()
                if not row:
                    raise ValueError(f"No se encontró la OS {folio_os}.")
                cols = [
                    "id", "folio_os", "fecha", "id_cliente", "id_tecnico",
                    "cliente_nombre", "sucursal_nombre", "cliente_direccion",
                    "tecnico_nombre", "firma_tecnico_b64",
                    "marca", "modelo", "serie", "id_equipo", "ubicacion", "tipo_instrumento",
                    "capacidad_maxima", "division_minima", "unidad_medida",
                    "observaciones", "correo_destino", "correo_cliente",
                    "usa_sustitucion", "aplica_cargas_sustitucion", "es_entrenamiento",
                    "datos_tecnicos_json",
                ]
                os_dict = dict(zip(cols, row))
                cur.execute(
                    """
                    SELECT punto_id, valor_nominal, lectura_inicial, lectura_final, error_fila
                    FROM det_exactitud
                    WHERE id_os = %s
                    ORDER BY punto_id ASC
                    """,
                    (os_dict["id"],),
                )
                det_rows = [
                    {
                        "punto_id": r[0], "valor_nominal": r[1], "lectura_inicial": r[2],
                        "lectura_final": r[3], "error_fila": r[4],
                    }
                    for r in cur.fetchall()
                ]
                return construir_borrador_desde_os(os_dict, det_exactitud=det_rows)
        finally:
            self._put_pg_conn(conn)

    def listar_informes(self, filtro_texto: str = "", solo_entrenamiento: Optional[bool] = None, limit: int = 120) -> List[Dict[str, Any]]:
        conn = self._get_pg_conn()
        if conn is None:
            return []
        try:
            with conn.cursor() as cur:
                clauses = ["1=1"]
                params: List[Any] = []
                if filtro_texto.strip():
                    like = f"%{filtro_texto.strip()}%"
                    clauses.append("(numero_informe ILIKE %s OR folio_os ILIKE %s OR cliente_nombre ILIKE %s OR COALESCE(numero_serie,'') ILIKE %s)")
                    params.extend([like, like, like, like])
                if solo_entrenamiento is True:
                    clauses.append("(COALESCE(es_entrenamiento, FALSE) = TRUE OR numero_informe LIKE 'ENT-%%')")
                elif solo_entrenamiento is False:
                    clauses.append("(COALESCE(es_entrenamiento, FALSE) = FALSE AND numero_informe NOT LIKE 'ENT-%%')")
                params.append(limit)
                cur.execute(
                    f"""
                    SELECT id, numero_informe, os_id, folio_os, cliente_nombre, cliente_direccion,
                           fecha_servicio, fecha_emision, marca, modelo, numero_serie, id_instrumento,
                           ubicacion, tipo_instrumento, capacidad_maxima, division_e, unidad_medida,
                           clase_exactitud, tramos_emt_json, patrones_json, trazabilidad_nota,
                           mediciones_json, observaciones, dictamen, max_error_inicial, max_error_final,
                           tecnico_id, tecnico_nombre, firma_tecnico_b64,
                           reviso_usuario_id, reviso_nombre, reviso_puesto, reviso_firma_b64, reviso_fecha,
                           estado, es_entrenamiento, correo_destino, correo_cc, correo_enviado, fecha_envio_correo
                    FROM informes_servicio
                    WHERE {' AND '.join(clauses)}
                    ORDER BY id DESC
                    LIMIT %s
                    """,
                    tuple(params),
                )
                cols = [d[0] for d in cur.description]
                return [_hidrata_row_informe(dict(zip(cols, r))) for r in cur.fetchall()]
        finally:
            self._put_pg_conn(conn)

    def obtener_informe(self, informe_id: int) -> Optional[Dict[str, Any]]:
        conn = self._get_pg_conn()
        if conn is None:
            return None
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, numero_informe, os_id, folio_os, cliente_nombre, cliente_direccion,
                           fecha_servicio, fecha_emision, marca, modelo, numero_serie, id_instrumento,
                           ubicacion, tipo_instrumento, capacidad_maxima, division_e, unidad_medida,
                           clase_exactitud, tramos_emt_json, patrones_json, trazabilidad_nota,
                           mediciones_json, observaciones, dictamen, max_error_inicial, max_error_final,
                           tecnico_id, tecnico_nombre, firma_tecnico_b64,
                           reviso_usuario_id, reviso_nombre, reviso_puesto, reviso_firma_b64, reviso_fecha,
                           estado, es_entrenamiento, correo_destino, correo_cc, correo_enviado, fecha_envio_correo
                    FROM informes_servicio
                    WHERE id = %s
                    """,
                    (int(informe_id),),
                )
                row = cur.fetchone()
                if not row:
                    return None
                cols = [d[0] for d in cur.description]
                return _hidrata_row_informe(dict(zip(cols, row)))
        finally:
            self._put_pg_conn(conn)

    def guardar_informe(self, payload: Dict[str, Any], informe_id: Optional[int] = None, usuario_actual: Optional[str] = None) -> Dict[str, Any]:
        norm = _recalcular_y_normalizar_payload(payload)
        conn = self._get_pg_conn()
        if conn is None:
            raise RuntimeError("Se requiere conexión a PostgreSQL.")
        try:
            with conn.cursor() as cur:
                es_ent = bool(norm.get("es_entrenamiento")) or str(norm.get("folio_os") or "").upper().startswith("ENT-")
                if not informe_id:
                    num = norm.get("numero_informe") or generar_siguiente_numero_informe_sync(cur, es_entrenamiento=es_ent)
                    norm["numero_informe"] = num
                    pdf_bytes = generar_pdf_informe_ajuste(norm)
                    pdf_b64 = base64.b64encode(pdf_bytes).decode("ascii")
                    cur.execute(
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
                            %s, %s, %s, %s, %s, %s, %s,
                            %s, %s, %s, %s, %s, %s, %s,
                            %s, %s, %s, %s, %s,
                            %s, %s, %s, %s, %s,
                            %s, %s, %s, %s, %s, %s,
                            %s, %s, %s, %s, %s, %s
                        )
                        RETURNING id
                        """,
                        (
                            num, norm.get("os_id"), norm.get("folio_os") or "", norm.get("equipo_id"), norm.get("cliente_id"),
                            norm.get("cliente_nombre") or "", norm.get("cliente_direccion") or "",
                            norm.get("fecha_servicio") or date.today().isoformat(),
                            norm.get("fecha_emision") or date.today().isoformat(),
                            norm.get("marca") or "", norm.get("modelo") or "", norm.get("numero_serie") or "",
                            norm.get("id_instrumento") or "", norm.get("ubicacion") or "", norm.get("tipo_instrumento") or "",
                            norm["capacidad_maxima"], norm["division_e"], norm["unidad_medida"], norm["clase_exactitud"],
                            _json_dumps_safe(norm["tramos_emt"]), _json_dumps_safe(norm["patrones_utilizados"]),
                            norm.get("trazabilidad_nota") or DEFAULT_TRAZABILIDAD, _json_dumps_safe(norm["mediciones"]),
                            norm.get("observaciones") or "", norm.get("dictamen") or "",
                            norm["max_error_inicial"], norm["max_error_final"],
                            norm.get("tecnico_id"), norm.get("tecnico_nombre") or "", norm.get("firma_tecnico_b64") or "",
                            norm.get("estado") or "Pendiente de Revisión", es_ent,
                            norm.get("correo_destino") or "", norm.get("correo_cc") or ("" if es_ent else RECEPCION_EMAIL),
                            pdf_b64, usuario_actual or "",
                        ),
                    )
                    new_id = cur.fetchone()[0]
                    conn.commit()
                    return self.obtener_informe(new_id) or norm

                actual = self.obtener_informe(informe_id) or {}
                merged = dict(actual, **norm)
                pdf_bytes = generar_pdf_informe_ajuste(merged)
                pdf_b64 = base64.b64encode(pdf_bytes).decode("ascii")
                cur.execute(
                    """
                    UPDATE informes_servicio
                    SET cliente_nombre = %s, cliente_direccion = %s, fecha_servicio = %s,
                        marca = %s, modelo = %s, numero_serie = %s, id_instrumento = %s, ubicacion = %s,
                        tipo_instrumento = %s, capacidad_maxima = %s, division_e = %s, unidad_medida = %s,
                        clase_exactitud = %s, tramos_emt_json = %s, patrones_json = %s, trazabilidad_nota = %s,
                        mediciones_json = %s, observaciones = %s, dictamen = %s,
                        max_error_inicial = %s, max_error_final = %s,
                        tecnico_nombre = %s, firma_tecnico_b64 = %s, correo_destino = %s,
                        pdf_base64 = %s, updated_at = CURRENT_TIMESTAMP
                    WHERE id = %s
                    """,
                    (
                        merged.get("cliente_nombre") or "", merged.get("cliente_direccion") or "",
                        merged.get("fecha_servicio") or date.today().isoformat(),
                        merged.get("marca") or "", merged.get("modelo") or "", merged.get("numero_serie") or "",
                        merged.get("id_instrumento") or "", merged.get("ubicacion") or "", merged.get("tipo_instrumento") or "",
                        merged["capacidad_maxima"], merged["division_e"], merged["unidad_medida"],
                        merged["clase_exactitud"], _json_dumps_safe(merged["tramos_emt"]),
                        _json_dumps_safe(merged["patrones_utilizados"]),
                        merged.get("trazabilidad_nota") or DEFAULT_TRAZABILIDAD,
                        _json_dumps_safe(merged["mediciones"]), merged.get("observaciones") or "",
                        merged.get("dictamen") or "", merged["max_error_inicial"], merged["max_error_final"],
                        merged.get("tecnico_nombre") or "", merged.get("firma_tecnico_b64") or "",
                        merged.get("correo_destino") or "", pdf_b64, int(informe_id),
                    ),
                )
                conn.commit()
                return self.obtener_informe(informe_id) or merged
        finally:
            self._put_pg_conn(conn)

    def revisar_y_firmar_informe(self, informe_id: int, revisor_id: int, revisor_rol: str) -> Dict[str, Any]:
        if not puede_revisar_informe(revisor_rol):
            raise PermissionError("Solo Admin, Logística o Recepción pueden revisar y autorizar informes.")
        conn = self._get_pg_conn()
        if conn is None:
            raise RuntimeError("Sin conexión a PostgreSQL.")
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, nombre_completo, COALESCE(rol, 'Usuario'),
                           COALESCE(NULLIF(TRIM(puesto_firma), ''), COALESCE(rol, 'Control de Calidad')),
                           COALESCE(NULLIF(TRIM(firma_base64), ''), NULLIF(TRIM(firma_digital), ''), '')
                    FROM cat_tecnicos
                    WHERE id = %s
                    """,
                    (int(revisor_id),),
                )
                u = cur.fetchone()
                if not u:
                    raise ValueError("Usuario revisor no encontrado.")
                firma_b64 = u[4] or ""
                if not firma_b64.strip():
                    raise ValueError(
                        "Tu perfil no tiene firma registrada. Registra tu firma en 'Mi Firma' o solicita al Administrador recabarla."
                    )
                inf = self.obtener_informe(informe_id)
                if not inf:
                    raise ValueError("Informe no encontrado.")

                now_dt = datetime.now()
                inf["reviso_usuario_id"] = u[0]
                inf["reviso_nombre"] = u[1]
                inf["reviso_puesto"] = u[3]
                inf["reviso_firma_b64"] = firma_b64
                inf["reviso_fecha"] = now_dt.isoformat()
                inf["estado"] = "Revisado y Firmado"

                pdf_bytes = generar_pdf_informe_ajuste(inf)
                pdf_b64 = base64.b64encode(pdf_bytes).decode("ascii")
                cur.execute(
                    """
                    UPDATE informes_servicio
                    SET reviso_usuario_id = %s, reviso_nombre = %s, reviso_puesto = %s,
                        reviso_firma_b64 = %s, reviso_fecha = %s, estado = 'Revisado y Firmado',
                        pdf_base64 = %s, updated_at = CURRENT_TIMESTAMP
                    WHERE id = %s
                    """,
                    (u[0], u[1], u[3], firma_b64, now_dt, pdf_b64, int(informe_id)),
                )
                conn.commit()
                return self.obtener_informe(informe_id) or inf
        finally:
            self._put_pg_conn(conn)

    def obtener_pdf_bytes(self, informe_id: int) -> Tuple[bytes, str]:
        inf = self.obtener_informe(informe_id)
        if not inf:
            raise ValueError("Informe no encontrado.")
        pdf_bytes = generar_pdf_informe_ajuste(inf)
        fname = f"Informe_Ajuste_{inf['numero_informe']}_{inf['folio_os']}.pdf".replace(" ", "_")
        return pdf_bytes, fname

    def enviar_informe_por_correo(self, informe_id: int, correo_destino: str, cc_adicional: str = "") -> Dict[str, Any]:
        inf = self.obtener_informe(informe_id)
        if not inf:
            raise ValueError("Informe no encontrado.")
        pdf_bytes = generar_pdf_informe_ajuste(inf)
        ok, cc_final, msg = enviar_correo_informe_sync(inf, pdf_bytes, correo_destino, cc_adicional=cc_adicional)
        if not ok:
            raise RuntimeError("No se pudo enviar el correo del informe.")

        conn = self._get_pg_conn()
        if conn is not None:
            try:
                with conn.cursor() as cur:
                    now_dt = datetime.now()
                    cur.execute(
                        """
                        UPDATE informes_servicio
                        SET correo_destino = %s, correo_cc = %s, correo_enviado = TRUE,
                            fecha_envio_correo = %s,
                            estado = CASE WHEN reviso_firma_b64 IS NOT NULL AND TRIM(reviso_firma_b64) <> '' THEN 'Enviado' ELSE estado END,
                            updated_at = CURRENT_TIMESTAMP
                        WHERE id = %s
                        """,
                        (correo_destino.strip(), cc_final, now_dt, int(informe_id)),
                    )
                    conn.commit()
            finally:
                self._put_pg_conn(conn)
        return {"ok": True, "mensaje": msg, "cc": cc_final, "informe": self.obtener_informe(informe_id)}
