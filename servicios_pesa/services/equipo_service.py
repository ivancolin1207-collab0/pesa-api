# -*- coding: utf-8 -*-
"""
services/equipo_service.py — Motor Autónomo de Base de Datos de Básculas y Celdas por Cliente.

Analiza y sincroniza automáticamente TODOS los formatos digitales reales
(`OS`, `RE`, `OSOB`, `OSOCC`, `LP`, `LV`, `RMA`), reconstruye el catálogo
histórico retroactivamente (`backfill_equipos_desde_historial`) y aplica fusión
estrictamente no destructiva.

REGLAS CRÍTICAS:
- ZERO imports de PyQt6 (100% headless para FastAPI asyncpg + PyQt6 psycopg2 + tests SQLite).
- Aislamiento estricto de Modo Entrenamiento: `es_entrenamiento = TRUE` o folios `ENT-*`
  NUNCA crean, modifican ni tocan `equipos_cliente` ni `equipos_historial`.
- Valores vacíos o genéricos (`""`, `"N/A"`, `"sin SN"`, `"S/N"`, `"-"`, etc.)
  NUNCA sobrescriben valores reales ni colisionan entre básculas distintas.
"""
from __future__ import annotations

import datetime as _dt
import json
import logging
import re
import threading
import unicodedata
from typing import Any, Optional

from nom010_engine import normalizar_intervalos, parse_intervalos_lista

logger = logging.getLogger(__name__)


# ══════════════════════════════════════════════════════════════════════════════
# DDLs Idempotentes (PostgreSQL + SQLite)
# ══════════════════════════════════════════════════════════════════════════════
DDL_EQUIPOS_PG_STATEMENTS: list[str] = [
    """
    CREATE TABLE IF NOT EXISTS equipos_cliente (
        id                        SERIAL PRIMARY KEY,
        cliente_id                INTEGER,
        cliente_nombre            TEXT,
        sucursal_id               INTEGER,
        sucursal_nombre           TEXT,
        id_equipo                 TEXT,
        id_equipo_norm            TEXT,
        numero_serie              TEXT,
        numero_serie_norm         TEXT,
        marca                     TEXT,
        modelo                    TEXT,
        ubicacion                 TEXT,
        tipo_instrumento          TEXT,
        capacidad_max             TEXT,
        division_min              TEXT,
        unidad                    TEXT DEFAULT 'kg',
        funcionamiento            TEXT,
        puntos_apoyo              INTEGER,
        aplica_excentricidad      BOOLEAN,
        motivo_no_excentricidad   TEXT,
        aplica_cargas_sustitucion BOOLEAN,
        es_multi_intervalo        BOOLEAN NOT NULL DEFAULT FALSE,
        intervalos_json           TEXT,
        indicador_marca           TEXT,
        indicador_modelo          TEXT,
        indicador_sn              TEXT,
        celda_marca               TEXT,
        celda_modelo              TEXT,
        celda_capacidad           TEXT,
        celda_cantidad            INTEGER,
        celda_tipo                TEXT,
        caja_sumas_marca          TEXT,
        caja_sumas_modelo         TEXT,
        caja_sumas_canales        INTEGER,
        observaciones_tecnicas    TEXT,
        ultimo_folio              TEXT,
        ultimo_tipo_doc           TEXT,
        ultima_fecha_servicio     DATE,
        ultimo_tecnico_id         INTEGER,
        ultimo_tecnico_nombre     TEXT,
        ultima_revision_folio     TEXT,
        ultima_revision_fecha     DATE,
        ultima_revision_tecnico   TEXT,
        total_servicios           INTEGER DEFAULT 0,
        activo                    BOOLEAN DEFAULT TRUE,
        curado_manual             BOOLEAN DEFAULT FALSE,
        created_at                TIMESTAMP DEFAULT NOW(),
        updated_at                TIMESTAMP DEFAULT NOW()
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_eq_cli_suc ON equipos_cliente (cliente_id, sucursal_id)",
    "CREATE INDEX IF NOT EXISTS idx_eq_cli_sn ON equipos_cliente (cliente_id, numero_serie_norm)",
    "CREATE INDEX IF NOT EXISTS idx_eq_cli_id ON equipos_cliente (cliente_id, id_equipo_norm)",
    "CREATE INDEX IF NOT EXISTS idx_eq_cli_ult_fecha ON equipos_cliente (ultima_fecha_servicio DESC)",
    "CREATE INDEX IF NOT EXISTS idx_eq_cli_updated ON equipos_cliente (updated_at DESC)",
    """
    CREATE TABLE IF NOT EXISTS equipos_historial (
        id                  SERIAL PRIMARY KEY,
        equipo_id           INTEGER NOT NULL REFERENCES equipos_cliente(id) ON DELETE CASCADE,
        folio               TEXT NOT NULL,
        tipo_doc            TEXT NOT NULL,
        fecha               DATE,
        tecnico_id          INTEGER,
        tecnico_nombre      TEXT,
        tipo_servicio       TEXT,
        estado              TEXT,
        resumen_tecnico     TEXT,
        celdas_snapshot     TEXT,
        detalle_celdas_json TEXT,
        pdf_url             TEXT,
        pdf_path            TEXT,
        created_at          TIMESTAMP DEFAULT NOW(),
        CONSTRAINT uq_equipos_historial_equipo_folio UNIQUE (equipo_id, folio)
    )
    """,
    "ALTER TABLE equipos_historial ADD COLUMN IF NOT EXISTS detalle_celdas_json TEXT",
    "ALTER TABLE equipos_cliente ADD COLUMN IF NOT EXISTS es_multi_intervalo BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE equipos_cliente ADD COLUMN IF NOT EXISTS intervalos_json TEXT",
    "CREATE INDEX IF NOT EXISTS idx_eq_hist_equipo_fecha ON equipos_historial (equipo_id, fecha DESC, id DESC)",
]

DDL_EQUIPOS_SQLITE: str = """
CREATE TABLE IF NOT EXISTS equipos_cliente (
    id                        INTEGER PRIMARY KEY AUTOINCREMENT,
    cliente_id                INTEGER,
    cliente_nombre            TEXT,
    sucursal_id               INTEGER,
    sucursal_nombre           TEXT,
    id_equipo                 TEXT,
    id_equipo_norm            TEXT,
    numero_serie              TEXT,
    numero_serie_norm         TEXT,
    marca                     TEXT,
    modelo                    TEXT,
    ubicacion                 TEXT,
    tipo_instrumento          TEXT,
    capacidad_max             TEXT,
    division_min              TEXT,
    unidad                    TEXT DEFAULT 'kg',
    funcionamiento            TEXT,
    puntos_apoyo              INTEGER,
    aplica_excentricidad      INTEGER,
    motivo_no_excentricidad   TEXT,
    aplica_cargas_sustitucion INTEGER,
    es_multi_intervalo        INTEGER NOT NULL DEFAULT 0,
    intervalos_json           TEXT,
    indicador_marca           TEXT,
    indicador_modelo          TEXT,
    indicador_sn              TEXT,
    celda_marca               TEXT,
    celda_modelo              TEXT,
    celda_capacidad           TEXT,
    celda_cantidad            INTEGER,
    celda_tipo                TEXT,
    caja_sumas_marca          TEXT,
    caja_sumas_modelo         TEXT,
    caja_sumas_canales        INTEGER,
    observaciones_tecnicas    TEXT,
    ultimo_folio              TEXT,
    ultimo_tipo_doc           TEXT,
    ultima_fecha_servicio     TEXT,
    ultimo_tecnico_id         INTEGER,
    ultimo_tecnico_nombre     TEXT,
    ultima_revision_folio     TEXT,
    ultima_revision_fecha     TEXT,
    ultima_revision_tecnico   TEXT,
    total_servicios           INTEGER DEFAULT 0,
    activo                    INTEGER DEFAULT 1,
    curado_manual             INTEGER DEFAULT 0,
    created_at                TEXT DEFAULT (datetime('now')),
    updated_at                TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_eq_cli_suc ON equipos_cliente (cliente_id, sucursal_id);
CREATE INDEX IF NOT EXISTS idx_eq_cli_sn ON equipos_cliente (cliente_id, numero_serie_norm);
CREATE INDEX IF NOT EXISTS idx_eq_cli_id ON equipos_cliente (cliente_id, id_equipo_norm);

CREATE TABLE IF NOT EXISTS equipos_historial (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    equipo_id           INTEGER NOT NULL REFERENCES equipos_cliente(id) ON DELETE CASCADE,
    folio               TEXT NOT NULL,
    tipo_doc            TEXT NOT NULL,
    fecha               TEXT,
    tecnico_id          INTEGER,
    tecnico_nombre      TEXT,
    tipo_servicio       TEXT,
    estado              TEXT,
    resumen_tecnico     TEXT,
    celdas_snapshot     TEXT,
    detalle_celdas_json TEXT,
    pdf_url             TEXT,
    pdf_path            TEXT,
    created_at          TEXT DEFAULT (datetime('now')),
    UNIQUE (equipo_id, folio)
);
CREATE INDEX IF NOT EXISTS idx_eq_hist_equipo_fecha ON equipos_historial (equipo_id, fecha DESC, id DESC);
"""


# ══════════════════════════════════════════════════════════════════════════════
# Constantes y Helpers Puros de Normalización & Fusión No Destructiva
# ══════════════════════════════════════════════════════════════════════════════
_GENERIC_PLACEHOLDERS: frozenset[str] = frozenset({
    "", "na", "n/a", "n.a", "n.a.", "nd", "n/d", "sn", "s/n", "s.n", "s/d",
    "sin sn", "sin s/n", "sin serie", "sin numero de serie", "sin no de serie",
    "sin no. de serie", "sin id", "sin modelo", "sin marca", "sin dato",
    "sin datos", "sin especificar", "sin registrar", "no aplica", "no tiene",
    "ninguno", "ninguna", "none", "null", "undefined", "-", "--", "---", "—", "–", "−", "•",
    "0", "0.0", "x", "xx", "xxx", "??", "???", "????", "?", "pendiente", "por definir",
})

_REVISION_TIPOS: frozenset[str] = frozenset({"RE", "OSOB", "OSOCC"})

_TECH_TEXT_FIELDS: tuple[str, ...] = (
    "cliente_nombre", "sucursal_nombre",
    "id_equipo", "numero_serie", "marca", "modelo", "ubicacion", "tipo_instrumento",
    "capacidad_max", "division_min", "unidad", "funcionamiento", "motivo_no_excentricidad",
    "indicador_marca", "indicador_modelo", "indicador_sn",
    "celda_marca", "celda_modelo", "celda_capacidad", "celda_tipo",
    "caja_sumas_marca", "caja_sumas_modelo", "observaciones_tecnicas",
)
_TECH_INT_FIELDS: tuple[str, ...] = (
    "cliente_id", "sucursal_id", "puntos_apoyo", "celda_cantidad", "caja_sumas_canales",
)
_TECH_BOOL_FIELDS: tuple[str, ...] = (
    "aplica_excentricidad", "aplica_cargas_sustitucion",
)


def _strip_accents(texto: str) -> str:
    nfkd = unicodedata.normalize("NFKD", texto or "")
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def limpiar_valor_real(val: Any) -> Optional[str]:
    """Limpia un valor y retorna None si está vacío o es un placeholder genérico."""
    if val is None:
        return None
    if isinstance(val, bool):
        return None
    s = re.sub(r"\s+", " ", str(val)).strip()
    if not s:
        return None
    s_norm = _strip_accents(s).lower().strip(" .,:;")
    if s_norm in _GENERIC_PLACEHOLDERS:
        return None
    return s


def normalizar_identificador(val: Any) -> str:
    """Normaliza IDs o N° de Serie para dedup (sin acentos/guiones/espacios)."""
    real = limpiar_valor_real(val)
    if not real:
        return ""
    s = _strip_accents(real).upper()
    s = re.sub(r"[\s\-_./\\]+", "", s)
    return s


def _normalizar_texto_clave(val: Any) -> str:
    real = limpiar_valor_real(val)
    if not real:
        return ""
    s = _strip_accents(real).lower()
    return re.sub(r"\s+", " ", s).strip()


def _texto_obligatorio_re_valido(val: Any) -> bool:
    """True si `val` es texto real no vacío y distinto de guiones o placeholders."""
    if val is None or isinstance(val, bool):
        return False
    s = re.sub(r"\s+", " ", str(val)).strip()
    if not s:
        return False
    # Rechazar cualquier cadena compuesta solo por guiones / separadores / símbolos vacíos
    if re.fullmatch(r"[-—–−_./•\s?]+", s):
        return False
    return limpiar_valor_real(s) is not None


def _numero_positivo_re_valido(val: Any) -> bool:
    """True si `val` contiene un número real > 0 (ej. '2500 kg', '0.5 g', 5000)."""
    if val is None or isinstance(val, bool):
        return False
    if isinstance(val, (int, float)):
        return val > 0
    s = re.sub(r"\s+", " ", str(val)).strip()
    if not s or re.fullmatch(r"[-—–−_./•\s?]+", s):
        return False
    if re.match(r"^\s*-\s*\d", s):
        return False
    s_norm = re.sub(r"(?<=\d)[,\s](?=\d{3}(?:\D|$))", "", s)
    if "," in s_norm and "." not in s_norm:
        s_norm = s_norm.replace(",", ".")
    m = re.search(r"(\d+(?:\.\d+)?|\.\d+)", s_norm)
    if not m:
        return False
    try:
        return float(m.group(1)) > 0.0
    except Exception:
        return False


def es_documento_re(
    folio: Any = None,
    tipo_documento: Any = None,
    payload: Optional[dict[str, Any]] = None,
) -> bool:
    """Determina si una orden/payload corresponde al formato RE (Revisión de Báscula/Celdas)."""
    t = str(tipo_documento or (payload.get("tipo_documento") if isinstance(payload, dict) else "") or "").strip().upper()
    if t == "RE":
        return True
    f = str(folio or (payload.get("folio_os") if isinstance(payload, dict) else "") or (payload.get("folio") if isinstance(payload, dict) else "") or "").strip().upper()
    return f.startswith("RE-") or f.startswith("ENT-RE-")


def validar_campos_obligatorios_re(
    payload: Optional[dict[str, Any]],
    *,
    existing_row: Optional[dict[str, Any]] = None,
) -> list[str]:
    """Valida los 10 campos obligatorios de Revisión de Báscula y Celdas (`RE`).

    Retorna la lista ordenada de nombres legibles de campos faltantes o inválidos.
    Si el modo es mixto (`celdas_mixtas` / `celdas_grupos`), exige también los campos de celda
    de cada grupo adicional.
    """
    merged: dict[str, Any] = {}
    if isinstance(existing_row, dict):
        ex_dt = _parse_json_dict(existing_row.get("datos_tecnicos_json"))
        for k, v in ex_dt.items():
            if v is not None:
                merged[k] = v
        for k, v in existing_row.items():
            if k == "datos_tecnicos_json":
                continue
            if v is not None and str(v).strip() != "":
                merged[k] = v

    if isinstance(payload, dict):
        pay_dt = _parse_json_dict(payload.get("datos_tecnicos_json"))
        for k, v in pay_dt.items():
            if v is not None:
                merged[k] = v
        for k, v in payload.items():
            if k == "datos_tecnicos_json":
                continue
            if v is not None:
                merged[k] = v

    def _pick_raw(*keys: str) -> Any:
        for k in keys:
            if k in merged and merged[k] is not None:
                v = merged[k]
                if isinstance(v, str) and v.strip() == "":
                    continue
                return v
        return None

    faltantes: list[str] = []

    # Sección 2 — Equipo / Indicador (7 campos)
    if not _texto_obligatorio_re_valido(_pick_raw("indicador_marca", "marca", "instrumento_marca")):
        faltantes.append("Marca Indicador")
    if not _texto_obligatorio_re_valido(_pick_raw("indicador_modelo", "modelo", "instrumento_modelo")):
        faltantes.append("Modelo Indicador")
    if not _texto_obligatorio_re_valido(_pick_raw("indicador_serie", "indicador_sn", "ns", "serie", "numero_serie", "instrumento_serie")):
        faltantes.append("No. de Serie")
    if not _texto_obligatorio_re_valido(_pick_raw("indicador_id", "id_indicador", "id_equipo", "id_indicador_equipo", "instrumento_id")):
        faltantes.append("ID Indicador")
    if not _numero_positivo_re_valido(_pick_raw("cap_maxima", "capacidad_maxima", "alcance_max", "instrumento_capacidad", "capacidad_max", "capacidad")):
        faltantes.append("Capacidad Máx.")
    if not _numero_positivo_re_valido(_pick_raw("div_minima", "division_minima", "instrumento_division", "division_min", "division")):
        faltantes.append("División Mín. (d)")
    if not _texto_obligatorio_re_valido(_pick_raw("ubicacion", "ubicacion_interna")):
        faltantes.append("Ubicación")

    # Sección Celdas de Carga (3 campos Grupo A / Homogéneo + Grupos mixtos si aplica)
    if not _texto_obligatorio_re_valido(_pick_raw("celda_a_marca", "celdas_marca_1", "celda_marca", "marca_celda")):
        faltantes.append("Marca de Celdas")
    if not _texto_obligatorio_re_valido(_pick_raw("celda_a_modelo", "celdas_modelo_1", "celda_modelo", "modelo_celda")):
        faltantes.append("Modelo de Celdas")
    if not _numero_positivo_re_valido(_pick_raw("celda_a_capacidad", "celdas_capacidad_1", "celda_capacidad", "capacidad_celda")):
        faltantes.append("Capacidad Indiv. de Celdas")

    es_mixto = _to_bool(merged.get("celdas_mixtas")) is True
    if es_mixto:
        if not _texto_obligatorio_re_valido(_pick_raw("celda_b_marca", "celdas_marca_2")):
            faltantes.append("Marca de Celdas (Grupo B)")
        if not _texto_obligatorio_re_valido(_pick_raw("celda_b_modelo", "celdas_modelo_2")):
            faltantes.append("Modelo de Celdas (Grupo B)")
        if not _numero_positivo_re_valido(_pick_raw("celda_b_capacidad", "celdas_capacidad_2")):
            faltantes.append("Capacidad Indiv. de Celdas (Grupo B)")

    grupos = merged.get("celdas_grupos")
    if isinstance(grupos, list) and len(grupos) > 0:
        for idx, g in enumerate(grupos, 1):
            if not isinstance(g, dict):
                continue
            if not _texto_obligatorio_re_valido(g.get("marca")):
                faltantes.append(f"Marca de Celdas (Grupo {idx})")
            if not _texto_obligatorio_re_valido(g.get("modelo")):
                faltantes.append(f"Modelo de Celdas (Grupo {idx})")
            if not _numero_positivo_re_valido(g.get("capacidad") or g.get("capacidad_indiv")):
                faltantes.append(f"Capacidad Indiv. de Celdas (Grupo {idx})")

    return faltantes


def es_orden_entrenamiento(orden: dict[str, Any]) -> bool:
    """True si la orden pertenece al sandbox de entrenamiento (jamás entra a activos)."""
    if not isinstance(orden, dict):
        return False
    flag = orden.get("es_entrenamiento")
    if isinstance(flag, bool) and flag:
        return True
    if str(flag or "").strip().lower() in ("true", "1", "t", "yes", "si", "sí"):
        return True
    folio = str(orden.get("folio_os") or orden.get("folio") or "").strip().upper()
    return folio.startswith("ENT-")


def _inferir_tipo_doc(orden: dict[str, Any], folio: str) -> str:
    raw_tipo = str(orden.get("tipo_documento") or "").strip().upper()
    if raw_tipo in ("OS", "RE", "OSOB", "OSOCC", "RMA", "LP", "LV"):
        return raw_tipo
    fu = (folio or "").strip().upper()
    for pref in ("OSOCC", "OSOB", "RMA", "RE", "LP", "LV", "OS"):
        if fu.startswith(pref + "-") or fu == pref:
            return pref
    return raw_tipo or "OS"


def _parse_json_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}
    return {}


def _to_int(val: Any) -> Optional[int]:
    if val is None or isinstance(val, bool):
        return None
    try:
        s = str(val).strip()
        if not s:
            return None
        n = int(float(s))
        return n if n > 0 else None
    except Exception:
        return None


def _to_bool(val: Any) -> Optional[bool]:
    if val is None:
        return None
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(int(val))
    s = str(val).strip().lower()
    if s in ("true", "1", "t", "si", "sí", "yes"):
        return True
    if s in ("false", "0", "f", "no"):
        return False
    return None


def _to_date_obj(val: Any) -> Optional[_dt.date]:
    if val is None:
        return None
    if isinstance(val, _dt.datetime):
        return val.date()
    if isinstance(val, _dt.date):
        return val
    s = str(val).strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%Y/%m/%d", "%d-%m-%Y"):
        try:
            return _dt.datetime.strptime(s[:10], fmt).date()
        except Exception:
            pass
    try:
        return _dt.date.fromisoformat(s[:10])
    except Exception:
        return None


def _to_date_iso(val: Any) -> Optional[str]:
    d = _to_date_obj(val)
    return d.isoformat() if d else None


def _format_num_str(val: Any, unit: Optional[str] = None) -> Optional[str]:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        if float(val) <= 0:
            return None
        txt = str(int(val)) if float(val).is_integer() else f"{float(val):g}"
        return f"{txt} {unit}".strip() if unit else txt
    cleaned = limpiar_valor_real(val)
    if not cleaned:
        return None
    if unit and not re.search(r"[a-zA-Z]", cleaned):
        return f"{cleaned} {unit}".strip()
    return cleaned


def _pick_first(*vals: Any) -> Optional[str]:
    for v in vals:
        c = limpiar_valor_real(v)
        if c:
            return c
    return None


def _hamming_close(a: str, b: str) -> bool:
    """True si dos SN de misma longitud (>=6) difieren en a lo sumo 1 carácter."""
    if not a or not b or len(a) != len(b) or len(a) < 6:
        return False
    diffs = sum(1 for ca, cb in zip(a, b) if ca != cb)
    return diffs <= 1


def formatear_resumen_celdas(eq: dict[str, Any]) -> str:
    """Resumen compacto legible de celdas de carga para UI/banners."""
    marca = limpiar_valor_real(eq.get("celda_marca"))
    modelo = limpiar_valor_real(eq.get("celda_modelo"))
    cap = limpiar_valor_real(eq.get("celda_capacidad"))
    cant = _to_int(eq.get("celda_cantidad"))
    tipo = limpiar_valor_real(eq.get("celda_tipo"))

    partes_base: list[str] = []
    if marca:
        partes_base.append(marca)
    if modelo and (not marca or modelo.lower() != marca.lower()):
        partes_base.append(modelo)
    base = " ".join(partes_base)
    if not base and tipo:
        base = tipo
    detalles: list[str] = []
    if cap and (not base or cap.lower() != base.lower()):
        detalles.append(cap)
    if cant:
        detalles.append(f"×{cant}")
    if base and detalles:
        return f"{base} ({' '.join(detalles)})"
    if base:
        return base
    if detalles:
        return " ".join(detalles)
    return "—"


_ELECT_PARAM_PREFIXES: tuple[tuple[str, str], ...] = (
    ("excitacion exc+ / exc-", "Ohms"),
    ("resistencia sig+ / sig-", "Ohms"),
    ("resistencia exc+ / sig+", "Ohms"),
    ("resistencia exc+ / sig-", "Ohms"),
    ("resistencia exc- / sig+", "Ohms"),
    ("resistencia exc- / sig-", "Ohms"),
    ("resistencia sig- + exc+", "Ohms"),
    ("resistencia sig- + exc-", "Ohms"),
    ("resistencia exc-+ / sig+", "Ohms"),
    ("resistencia exc-+ / sig-", "Ohms"),
    ("señal de salida", "mV"),
)

_MULTIWORD_CELL_BRANDS: frozenset[str] = frozenset({
    "rice lake", "mettler toledo", "avery weigh-tronix", "weigh tronix",
    "ohaus", "hbm", "vishay", "sensortronics", "celtron", "tcs", "zemic", "kelba",
})


def _parse_celdas_pdf_row(line_txt: str) -> dict[str, Any]:
    """Parsea la línea de celdas del PDF RE: `Unico Rice Lake RL20000I-750 750lb 3`."""
    tokens = [t for t in str(line_txt or "").strip().split() if t]
    if len(tokens) < 3:
        return {}
    out: dict[str, Any] = {}
    if tokens[0].lower() in ("unico", "único", "mixto", "homogeneo", "homogéneo"):
        out["celda_tipo"] = "Unico" if tokens[0].lower() in ("unico", "único") else tokens[0]
        tokens = tokens[1:]
    if tokens and re.fullmatch(r"\d{1,2}", tokens[-1]):
        out["celda_cantidad"] = int(tokens[-1])
        tokens = tokens[:-1]
    if len(tokens) >= 2 and tokens[-1].lower() in ("lb", "lbs", "kg", "kgs", "t", "ton", "tons", "g"):
        cap_raw = f"{tokens[-2]} {tokens[-1]}"
        tokens = tokens[:-2]
        out["celda_capacidad"] = limpiar_valor_real(cap_raw)
    elif tokens:
        cap_raw = tokens[-1]
        tokens = tokens[:-1]
        out["celda_capacidad"] = limpiar_valor_real(cap_raw)

    if len(tokens) >= 2 and " ".join(tokens[:2]).lower() in _MULTIWORD_CELL_BRANDS:
        out["celda_marca"] = limpiar_valor_real(" ".join(tokens[:2]))
        out["celda_modelo"] = limpiar_valor_real(" ".join(tokens[2:]))
    elif len(tokens) >= 2:
        out["celda_marca"] = limpiar_valor_real(tokens[0])
        out["celda_modelo"] = limpiar_valor_real(" ".join(tokens[1:]))
    elif len(tokens) == 1:
        out["celda_modelo"] = limpiar_valor_real(tokens[0])
    return out


def extraer_campos_re_desde_pdf_bytes(pdf_bytes: bytes) -> dict[str, Any]:
    """Extrae especificaciones de plataforma, celdas de carga, lecturas Ohms/mV y
    funcionalidad desde un PDF histórico de Revisión RE o OSOCC.
    """
    if not pdf_bytes or not pdf_bytes.startswith(b"%PDF"):
        return {}
    try:
        import io as _io
        from pypdf import PdfReader
        txt = "\n".join((p.extract_text() or "") for p in PdfReader(_io.BytesIO(pdf_bytes)).pages)
    except Exception:
        return {}

    lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
    res: dict[str, Any] = {}
    lecturas: list[dict[str, Any]] = []
    func_ind: dict[str, bool] = {}
    estados_celdas: list[str] = []

    for i, ln in enumerate(lines):
        low = ln.lower()
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        if low.startswith("capacidad max") and nxt and "division" not in nxt.lower():
            res["capacidad_max"] = limpiar_valor_real(nxt)
        elif low.startswith("division min") and nxt and "ubicacion" not in nxt.lower():
            res["division_min"] = limpiar_valor_real(nxt)
        elif low.startswith("tipo marca modelo capacidad") and nxt:
            parsed_row = _parse_celdas_pdf_row(nxt)
            for k, v in parsed_row.items():
                if v is not None:
                    res[k] = v
        elif low.startswith("diagrama de estructura "):
            est_txt = ln[len("DIAGRAMA DE ESTRUCTURA "):].strip()
            if est_txt:
                res["tipo_estructura"] = est_txt
        elif any(low.startswith(pref) for pref, _ in _ELECT_PARAM_PREFIXES):
            m = re.search(r"\b(Ohms|mV)\b\s+(.+)$", ln, re.IGNORECASE)
            if m:
                und = m.group(1)
                vals = m.group(2).split()
                param_name = ln[:m.start()].strip()
                lecturas.append({"param": param_name, "und": und, "valores": vals})
        elif low.startswith("x ") and "celda " not in low and "cables:" not in low:
            func_ind[ln[2:].strip()] = True
        elif low.startswith("celda ") and ":" in ln:
            # Ejemplo: "Celda 1: X OK Falla"
            after = ln.split(":", 1)[1].lower()
            estados_celdas.append("Falla" if "x falla" in after else "OK")
        elif "cables:" in low and "conectores:" in low:
            m_cab = re.search(r"cables:\s*(x\s+ok|x\s+falla)", low)
            m_con = re.search(r"conectores:\s*(x\s+ok|x\s+falla)", low)
            if m_cab:
                res["estado_cables"] = "Falla" if "falla" in m_cab.group(1) else "OK"
            if m_con:
                res["estado_conectores"] = "Falla" if "falla" in m_con.group(1) else "OK"

    if lecturas:
        res["lecturas_ohms_pdf"] = lecturas
    if func_ind:
        res["func_indicador"] = func_ind
    if estados_celdas:
        res["estado_celdas"] = estados_celdas
    return res


def _extraer_texto_desde_b64_pdf_orden(orden: dict[str, Any]) -> dict[str, Any]:
    raw_b64 = orden.get("pdf_b64_re") or orden.get("pdf_base64") or orden.get("pdf_b64")
    if not raw_b64 or len(str(raw_b64)) < 100:
        return {}
    try:
        import base64 as _b64
        s = str(raw_b64).strip()
        if "," in s and s.lower().startswith("data:"):
            s = s.split(",", 1)[1].strip()
        return extraer_campos_re_desde_pdf_bytes(_b64.b64decode(s))
    except Exception:
        return {}


def extraer_datos_equipo_de_orden(orden: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Extrae información estructurada de báscula/celdas/indicador desde cualquier
    formato digital real (`OS`, `RE`, `OSOB`, `OSOCC`, `LP`, `LV`, `RMA`).

    Retorna None si la orden es entrenamiento, cancelada/no utilizada o no contiene
    identidad mínima de báscula/celda.
    """
    if not isinstance(orden, dict):
        return None
    if es_orden_entrenamiento(orden):
        return None

    estado_u = str(orden.get("estado") or "").strip().upper()
    if estado_u in ("CANCELADA", "CANCELADO", "NO_UTILIZADA", "NO UTILIZADA"):
        return None
    if limpiar_valor_real(orden.get("motivo_no_utilizada")):
        return None

    folio = str(orden.get("folio_os") or orden.get("folio") or "").strip()
    if not folio:
        return None
    tipo_doc = _inferir_tipo_doc(orden, folio)

    dt = _parse_json_dict(orden.get("datos_tecnicos_json"))
    eq0: dict[str, Any] = {}
    if isinstance(dt.get("equipos"), list) and dt["equipos"] and isinstance(dt["equipos"][0], dict):
        eq0 = dt["equipos"][0]

    unidad = _pick_first(orden.get("unidad_medida"), dt.get("unidad_medida"), eq0.get("unidad_medida")) or "kg"

    marca = _pick_first(orden.get("indicador_marca"), orden.get("marca"), dt.get("indicador_marca"), dt.get("marca"), eq0.get("marca"))
    modelo = _pick_first(orden.get("indicador_modelo"), orden.get("modelo"), dt.get("indicador_modelo"), dt.get("modelo"), eq0.get("modelo"))
    numero_serie = _pick_first(
        orden.get("indicador_serie"), orden.get("indicador_sn"), orden.get("ns"), orden.get("serie"), orden.get("numero_serie"),
        dt.get("indicador_serie"), dt.get("indicador_sn"), dt.get("ns"), dt.get("serie"), eq0.get("ns"), eq0.get("numero_serie"),
    )
    id_equipo = _pick_first(
        orden.get("indicador_id"), orden.get("id_equipo"), orden.get("id_indicador"),
        dt.get("indicador_id"), dt.get("id_equipo"), dt.get("id_indicador"), eq0.get("id_indicador"), eq0.get("id_equipo"),
    )
    ubicacion = _pick_first(orden.get("ubicacion"), orden.get("ubicacion_interna"), dt.get("ubicacion"), eq0.get("ubicacion"))
    tipo_instrumento = _pick_first(orden.get("tipo_instrumento"), orden.get("tipo_bascula"), dt.get("tipo_instrumento"), eq0.get("tipo_instrumento"))

    capacidad_max = _pick_first(
        orden.get("instrumento_capacidad"),
        orden.get("cap_maxima"),
        dt.get("instrumento_capacidad"),
        dt.get("cap_maxima"),
        dt.get("capacidad_maxima"),
        eq0.get("capacidad_max"),
        _format_num_str(orden.get("alcance_max"), unidad),
    )
    division_min = _pick_first(
        orden.get("instrumento_division"),
        orden.get("div_minima_txt"),
        dt.get("instrumento_division"),
        dt.get("div_minima"),
        dt.get("division_minima"),
        eq0.get("division_min"),
        _format_num_str(orden.get("div_minima"), unidad),
    )
    funcionamiento = _pick_first(orden.get("funcionamiento"), dt.get("funcionamiento"), eq0.get("funcionamiento"))
    puntos_apoyo = _to_int(orden.get("puntos_apoyo")) or _to_int(dt.get("puntos_apoyo")) or _to_int(eq0.get("puntos_apoyo")) or _to_int(orden.get("puntos_excentricidad"))

    aplica_exc = _to_bool(orden.get("aplica_excentricidad"))
    if aplica_exc is None:
        aplica_exc = _to_bool(dt.get("aplica_excentricidad"))
    motivo_no_exc = _pick_first(orden.get("motivo_no_excentricidad"), dt.get("motivo_no_excentricidad"), eq0.get("motivo_no_excentricidad"))

    aplica_sust = _to_bool(orden.get("aplica_cargas_sustitucion"))
    if aplica_sust is None:
        aplica_sust = _to_bool(orden.get("aplica_enlaces_sustitucion"))
    if aplica_sust is None:
        aplica_sust = _to_bool(orden.get("usa_sustitucion"))
    if aplica_sust is None:
        aplica_sust = _to_bool(dt.get("aplica_cargas_sustitucion") or dt.get("aplica_enlaces_sustitucion"))

    raw_iv_ord = (
        orden.get("intervalos")
        if orden.get("intervalos") is not None
        else (orden.get("intervalos_json") or dt.get("intervalos") or dt.get("intervalos_json") or eq0.get("intervalos") or eq0.get("intervalos_json"))
    )
    iv_ord_list = parse_intervalos_lista(raw_iv_ord)
    es_multi_ord = _to_bool(orden.get("es_multi_intervalo"))
    if es_multi_ord is None:
        es_multi_ord = _to_bool(dt.get("es_multi_intervalo"))
    if es_multi_ord is None:
        es_multi_ord = _to_bool(eq0.get("es_multi_intervalo"))
    if len(iv_ord_list) >= 2 and es_multi_ord is not False:
        es_multi_ord = True
    iv_ord_json = json.dumps(iv_ord_list, ensure_ascii=False) if (es_multi_ord and len(iv_ord_list) >= 2) else None

    # Indicador
    ind_marca = _pick_first(orden.get("indicador_marca"), dt.get("indicador_marca"))
    ind_modelo = _pick_first(orden.get("indicador_modelo"), dt.get("indicador_modelo"))
    ind_sn = _pick_first(orden.get("indicador_serie"), orden.get("indicador_sn"), dt.get("indicador_serie"), dt.get("indicador_sn"))
    if tipo_doc == "OSOB" and not ind_modelo:
        ind_mm = _pick_first(dt.get("indicador_marca_modelo"))
        if ind_mm and not ind_marca:
            ind_modelo = ind_mm

    # Celdas de carga y caja de sumas (RE, OSOCC o columnas en OS)
    celda_marca = _pick_first(
        orden.get("celda_a_marca"), orden.get("celdas_marca_1"),
        dt.get("celda_a_marca"), dt.get("celdas_marca_1"), dt.get("celda_marca"), dt.get("marca_celda"),
    )
    celda_modelo = _pick_first(
        orden.get("celda_a_modelo"), orden.get("celdas_modelo_1"),
        dt.get("celda_a_modelo"), dt.get("celdas_modelo_1"), dt.get("celda_modelo"), dt.get("modelo_celda"),
    )
    celda_capacidad = _pick_first(
        orden.get("celda_a_capacidad"), orden.get("celdas_capacidad_1"),
        dt.get("celda_a_capacidad"), dt.get("celdas_capacidad_1"), dt.get("celda_capacidad"), dt.get("capacidad_celda"),
    )
    celda_cantidad = (
        _to_int(orden.get("celda_a_cantidad"))
        or _to_int(orden.get("celdas_cantidad_1"))
        or _to_int(dt.get("celda_a_cantidad"))
        or _to_int(dt.get("celdas_cantidad_1"))
        or _to_int(orden.get("numero_celdas"))
        or _to_int(dt.get("num_celdas"))
        or _to_int(orden.get("num_celdas_camionera"))
        or _to_int(dt.get("celda_cantidad"))
    )
    celda_tipo = _pick_first(dt.get("celda_tipo"), dt.get("tipo_celda"), dt.get("tipo_estructura"))

    if tipo_doc == "OSOCC":
        # En OSOCC soporta 1 o N celdas en un solo folio/PDF sin crashear ni borrar datos de la báscula.
        from services.osocc_utils import normalizar_osocc_payload
        n_celdas_osocc, celdas_osocc = normalizar_osocc_payload({**orden, **dt, "datos_tecnicos_json": dt})
        primera_con_marca = next((c for c in celdas_osocc if c.get("marca") or c.get("modelo") or c.get("capacidad")), celdas_osocc[0] if celdas_osocc else {})
        u_cap = _pick_first(primera_con_marca.get("unidad_capacidad"), dt.get("unidad_capacidad")) or "kg"
        celda_marca = celda_marca or _pick_first(primera_con_marca.get("marca"), dt.get("marca"), marca)
        celda_modelo = celda_modelo or _pick_first(primera_con_marca.get("modelo"), dt.get("modelo"), modelo)
        celda_capacidad = celda_capacidad or _format_num_str(
            primera_con_marca.get("capacidad") or dt.get("capacidad_nominal"), u_cap
        )
        try:
            cant_dt = int(orden.get("cantidad_celdas") or dt.get("cantidad_celdas") or len(celdas_osocc) or 1)
        except Exception:
            cant_dt = len(celdas_osocc) or 1
        celda_cantidad = max(int(celda_cantidad or 1), int(n_celdas_osocc or 1), cant_dt)
        marca = _pick_first(dt.get("equipo_marca"), orden.get("equipo_marca"))
        modelo = _pick_first(dt.get("equipo_modelo"), orden.get("equipo_modelo"))
        numero_serie = _pick_first(dt.get("equipo_ns"), orden.get("equipo_ns"), orden.get("id_equipo_ns"))

    lecturas_ohms = dt.get("lecturas_ohms")
    estado_celdas = dt.get("estado_celdas")
    estado_cables = limpiar_valor_real(dt.get("estado_cables"))
    estado_conectores = limpiar_valor_real(dt.get("estado_conectores"))
    func_indicador = dt.get("func_indicador") if isinstance(dt.get("func_indicador"), dict) else None
    tipo_estructura = _pick_first(dt.get("tipo_estructura"))

    # Fallback para formatos históricos RE / OSOCC cuya tabla completa quedó en el PDF binario
    if tipo_doc in ("RE", "OSOCC") and (not celda_modelo or not lecturas_ohms or not capacidad_max):
        pdf_parsed = _extraer_texto_desde_b64_pdf_orden(orden)
        if pdf_parsed:
            capacidad_max = capacidad_max or pdf_parsed.get("capacidad_max")
            division_min = division_min or pdf_parsed.get("division_min")
            celda_marca = celda_marca or pdf_parsed.get("celda_marca")
            celda_modelo = celda_modelo or pdf_parsed.get("celda_modelo")
            celda_capacidad = celda_capacidad or pdf_parsed.get("celda_capacidad")
            celda_cantidad = celda_cantidad or pdf_parsed.get("celda_cantidad")
            celda_tipo = celda_tipo or pdf_parsed.get("celda_tipo")
            tipo_estructura = tipo_estructura or pdf_parsed.get("tipo_estructura")
            if not lecturas_ohms and pdf_parsed.get("lecturas_ohms_pdf"):
                lecturas_ohms = pdf_parsed["lecturas_ohms_pdf"]
            if not estado_celdas and pdf_parsed.get("estado_celdas"):
                estado_celdas = pdf_parsed["estado_celdas"]
            if not estado_cables and pdf_parsed.get("estado_cables"):
                estado_cables = pdf_parsed["estado_cables"]
            if not estado_conectores and pdf_parsed.get("estado_conectores"):
                estado_conectores = pdf_parsed["estado_conectores"]
            if not func_indicador and pdf_parsed.get("func_indicador"):
                func_indicador = pdf_parsed["func_indicador"]

    caja_marca = _pick_first(dt.get("caja_sumas_marca"), dt.get("caja_union_marca"))
    caja_modelo = _pick_first(dt.get("caja_sumas_modelo"), dt.get("caja_union_modelo"))
    caja_canales = _to_int(dt.get("caja_sumas_canales") or dt.get("num_canales_caja"))
    if not caja_modelo and isinstance(func_indicador, dict) and "Caja Sumadora" in func_indicador:
        caja_modelo = "OK" if func_indicador.get("Caja Sumadora") else "Con falla"

    # En RE también puede venir datos de capacidad / tipo en dt
    if tipo_doc == "RE" and not marca and ind_marca:
        marca = ind_marca
    if tipo_doc == "RE" and not modelo and ind_modelo:
        modelo = ind_modelo
    if tipo_doc == "RE" and not numero_serie and ind_sn:
        numero_serie = ind_sn

    obs_tec = _pick_first(orden.get("observaciones_tecnico"), orden.get("observaciones"), dt.get("observaciones"), dt.get("notas"))

    # Resumen técnico legible para historial
    resumen_parts: list[str] = []
    if tipo_doc == "RE":
        c_res = formatear_resumen_celdas({
            "celda_marca": celda_marca, "celda_modelo": celda_modelo,
            "celda_capacidad": celda_capacidad, "celda_cantidad": celda_cantidad, "celda_tipo": celda_tipo,
        })
        if c_res != "—":
            resumen_parts.append(f"Celdas {c_res}")
        if isinstance(estado_celdas, list) and estado_celdas:
            est_fmt = ", ".join(f"C{idx+1}:{v}" for idx, v in enumerate(estado_celdas[: (celda_cantidad or len(estado_celdas))]) if v)
            if est_fmt:
                resumen_parts.append(f"Estado ({est_fmt})")
        elif limpiar_valor_real(estado_celdas):
            resumen_parts.append(f"Celdas: {limpiar_valor_real(estado_celdas)}")
        if estado_cables:
            resumen_parts.append(f"Cables: {estado_cables}")
        if estado_conectores:
            resumen_parts.append(f"Conectores: {estado_conectores}")
        if isinstance(func_indicador, dict) and "Caja Sumadora" in func_indicador:
            resumen_parts.append(f"Caja Sumadora: {'OK' if func_indicador.get('Caja Sumadora') else 'Falla'}")
    elif tipo_doc == "OSOB":
        v_dict = limpiar_valor_real(dt.get("dictamen_estado"))
        if v_dict:
            resumen_parts.append(f"Dictamen: {v_dict}")
    elif tipo_doc == "OSOCC":
        for lbl, k in (("Dictamen celda", "dictamen_celda"), ("Destino", "destino_celda")):
            v = limpiar_valor_real(dt.get(k))
            if v:
                resumen_parts.append(f"{lbl}: {v}")
    if obs_tec:
        resumen_parts.append(obs_tec[:220])
    resumen_tecnico = " · ".join(resumen_parts) if resumen_parts else None

    detalle_celdas_dict = {
        k: v for k, v in {
            "celda_marca": celda_marca,
            "celda_modelo": celda_modelo,
            "celda_capacidad": celda_capacidad,
            "celda_cantidad": celda_cantidad,
            "celda_tipo": celda_tipo,
            "tipo_estructura": tipo_estructura,
            "indicador_marca": ind_marca or marca,
            "indicador_modelo": ind_modelo or modelo,
            "indicador_sn": ind_sn or numero_serie,
            "caja_sumas_marca": caja_marca,
            "caja_sumas_modelo": caja_modelo,
            "caja_sumas_canales": caja_canales,
            "estado_celdas": estado_celdas,
            "estado_cables": estado_cables,
            "estado_conectores": estado_conectores,
            "func_indicador": func_indicador,
            "lecturas_ohms": lecturas_ohms,
            "observaciones": obs_tec,
        }.items() if v is not None
    }
    celdas_snapshot_dict = {
        k: v for k, v in detalle_celdas_dict.items()
        if k in ("celda_marca", "celda_modelo", "celda_capacidad", "celda_cantidad", "indicador_marca", "indicador_modelo", "indicador_sn", "caja_sumas_marca", "caja_sumas_modelo")
    }

    # Identidad mínima: no crear fichas fantasma sin ningún dato del instrumento/celda
    if not any([numero_serie, id_equipo, marca, modelo, celda_modelo]):
        return None
    # En RMA pura de refacciones sin báscula/SN/ID específico y sin marca+modelo real -> ignorar
    if tipo_doc == "RMA" and not any([numero_serie, id_equipo]) and not (marca and modelo):
        return None

    return {
        "cliente_id": _to_int(orden.get("id_cliente") or orden.get("cliente_id")),
        "cliente_nombre": _pick_first(orden.get("cliente_nombre"), orden.get("cliente")),
        "sucursal_id": _to_int(orden.get("sucursal_id")),
        "sucursal_nombre": _pick_first(orden.get("sucursal_nombre"), orden.get("sucursal")),
        "id_equipo": id_equipo,
        "id_equipo_norm": normalizar_identificador(id_equipo),
        "numero_serie": numero_serie,
        "numero_serie_norm": normalizar_identificador(numero_serie),
        "marca": marca,
        "modelo": modelo,
        "ubicacion": ubicacion,
        "tipo_instrumento": tipo_instrumento,
        "capacidad_max": capacidad_max,
        "division_min": division_min,
        "unidad": unidad,
        "funcionamiento": funcionamiento,
        "puntos_apoyo": puntos_apoyo,
        "aplica_excentricidad": aplica_exc,
        "motivo_no_excentricidad": motivo_no_exc,
        "aplica_cargas_sustitucion": aplica_sust,
        "es_multi_intervalo": es_multi_ord,
        "intervalos_json": iv_ord_json,
        "indicador_marca": ind_marca,
        "indicador_modelo": ind_modelo,
        "indicador_sn": ind_sn,
        "celda_marca": celda_marca,
        "celda_modelo": celda_modelo,
        "celda_capacidad": celda_capacidad,
        "celda_cantidad": celda_cantidad,
        "celda_tipo": celda_tipo,
        "caja_sumas_marca": caja_marca,
        "caja_sumas_modelo": caja_modelo,
        "caja_sumas_canales": caja_canales,
        "observaciones_tecnicas": obs_tec,
        "folio": folio,
        "tipo_doc": tipo_doc,
        "fecha": _to_date_obj(orden.get("fecha") or orden.get("created_at")),
        "fecha_iso": _to_date_iso(orden.get("fecha") or orden.get("created_at")),
        "tecnico_id": _to_int(orden.get("id_tecnico") or orden.get("tecnico_id")),
        "tecnico_nombre": _pick_first(orden.get("tecnico_nombre"), orden.get("tecnico")),
        "tipo_servicio": _pick_first(orden.get("tipo_servicio_nombre"), orden.get("tipo_servicio")),
        "estado": _pick_first(orden.get("estado")) or "PROCESO",
        "resumen_tecnico": resumen_tecnico,
        "celdas_snapshot": json.dumps(celdas_snapshot_dict, ensure_ascii=False) if celdas_snapshot_dict else None,
        "detalle_celdas_json": json.dumps(detalle_celdas_dict, ensure_ascii=False) if detalle_celdas_dict else None,
        "pdf_url": _pick_first(orden.get("pdf_url")),
        "pdf_path": _pick_first(orden.get("pdf_path")),
    }


def _misma_sucursal_o_ubicacion(cand: dict[str, Any], inc: dict[str, Any]) -> bool:
    cs = _to_int(cand.get("sucursal_id"))
    is_ = _to_int(inc.get("sucursal_id"))
    if cs and is_:
        return cs == is_
    cu = _normalizar_texto_clave(cand.get("ubicacion"))
    iu = _normalizar_texto_clave(inc.get("ubicacion"))
    if cu and iu:
        return cu == iu
    return True


def _buscar_equipo_en_lista(candidatos: list[dict[str, Any]], inc: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Deduplicación estricta sin falsos positivos en 'sin SN'."""
    sn_inc = inc.get("numero_serie_norm") or ""
    id_inc = inc.get("id_equipo_norm") or ""
    ub_inc = _normalizar_texto_clave(inc.get("ubicacion"))
    mk_inc = _normalizar_texto_clave(inc.get("marca"))
    md_inc = _normalizar_texto_clave(inc.get("modelo"))
    cp_inc = _normalizar_texto_clave(inc.get("capacidad_max"))

    # Prioridad 1: Coincidencia exacta por N° de Serie real
    if sn_inc:
        for c in candidatos:
            if (c.get("numero_serie_norm") or "") == sn_inc:
                return c

    # Prioridad 2: Coincidencia por ID real + sucursal/ubicación compatible
    if id_inc:
        for c in candidatos:
            c_id = c.get("id_equipo_norm") or ""
            if not c_id or c_id != id_inc:
                continue
            if not _misma_sucursal_o_ubicacion(c, inc):
                continue
            c_sn = c.get("numero_serie_norm") or ""
            if not c_sn or not sn_inc:
                return c
            if _hamming_close(c_sn, sn_inc):
                c_mk = _normalizar_texto_clave(c.get("marca"))
                c_md = _normalizar_texto_clave(c.get("modelo"))
                if (c_md and md_inc and c_md == md_inc) or (c_mk and mk_inc and c_mk == mk_inc):
                    return c

    # Prioridad 3: Sin SN y sin ID real -> solo si sucursal/ubicación + marca + modelo + capacidad coinciden exacto
    if not sn_inc and not id_inc and ub_inc and mk_inc and md_inc:
        for c in candidatos:
            if (c.get("numero_serie_norm") or "") or (c.get("id_equipo_norm") or ""):
                continue
            if not _misma_sucursal_o_ubicacion(c, inc):
                continue
            if (
                _normalizar_texto_clave(c.get("ubicacion")) == ub_inc
                and _normalizar_texto_clave(c.get("marca")) == mk_inc
                and _normalizar_texto_clave(c.get("modelo")) == md_inc
                and (_normalizar_texto_clave(c.get("capacidad_max")) == cp_inc or not cp_inc or not c.get("capacidad_max"))
            ):
                return c

    return None


def merge_campos_no_destructivo(existing: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    """Fusión no destructiva entre ficha existente y nueva extracción.

    - Jamás sobrescribe un dato real con None/vacío/placeholder.
    - Si `curado_manual` es True, conserva campos curados no vacíos y solo rellena huecos.
    - Actualiza cronológicamente `ultimo_*` y `ultima_revision_*`.
    """
    curado = bool(existing.get("curado_manual"))
    merged: dict[str, Any] = dict(existing)

    for k in _TECH_TEXT_FIELDS:
        old_v = limpiar_valor_real(existing.get(k)) if k not in ("cliente_nombre", "sucursal_nombre") else (str(existing.get(k) or "").strip() or None)
        new_v = limpiar_valor_real(incoming.get(k)) if k not in ("cliente_nombre", "sucursal_nombre") else (str(incoming.get(k) or "").strip() or None)
        if not new_v:
            merged[k] = old_v
        elif not old_v:
            merged[k] = new_v
        elif curado:
            merged[k] = old_v
        elif incoming.get("tipo_doc") == "OSOCC" and k.startswith("celda_") and (_to_int(existing.get("celda_cantidad")) or 0) > 1:
            # Una celda individual en banco (OSOCC) no debe reemplazar la especificación multicelda de la báscula
            merged[k] = old_v
        else:
            merged[k] = new_v

    merged["id_equipo_norm"] = normalizar_identificador(merged.get("id_equipo"))
    merged["numero_serie_norm"] = normalizar_identificador(merged.get("numero_serie"))

    for k in _TECH_INT_FIELDS:
        old_i = _to_int(existing.get(k))
        new_i = _to_int(incoming.get(k))
        if new_i is None:
            merged[k] = old_i
        elif old_i is None or not curado:
            merged[k] = new_i
        else:
            merged[k] = old_i

    for k in _TECH_BOOL_FIELDS:
        old_b = _to_bool(existing.get(k))
        new_b = _to_bool(incoming.get(k))
        if new_b is None:
            merged[k] = old_b
        elif old_b is None or not curado:
            merged[k] = new_b
        else:
            merged[k] = old_b

    # Fusión NEVER-WIPE de multi-intervalo
    old_iv = parse_intervalos_lista(existing.get("intervalos_json") or existing.get("intervalos"))
    new_iv = parse_intervalos_lista(incoming.get("intervalos_json") or incoming.get("intervalos"))
    old_mi = bool(_to_bool(existing.get("es_multi_intervalo"))) and len(old_iv) >= 2
    new_mi_raw = _to_bool(incoming.get("es_multi_intervalo"))
    if len(new_iv) >= 2 and new_mi_raw is not False:
        if curado and old_mi:
            merged["es_multi_intervalo"] = True
            merged["intervalos_json"] = json.dumps(old_iv, ensure_ascii=False)
        else:
            merged["es_multi_intervalo"] = True
            merged["intervalos_json"] = json.dumps(new_iv, ensure_ascii=False)
    elif old_mi:
        merged["es_multi_intervalo"] = True
        merged["intervalos_json"] = json.dumps(old_iv, ensure_ascii=False)
    else:
        merged["es_multi_intervalo"] = bool(_to_bool(existing.get("es_multi_intervalo"))) and len(old_iv) >= 2
        merged["intervalos_json"] = json.dumps(old_iv, ensure_ascii=False) if old_iv else None

    # Último servicio cronológico
    old_f = _to_date_obj(existing.get("ultima_fecha_servicio"))
    new_f = _to_date_obj(incoming.get("fecha"))
    should_update_last = (
        old_f is None
        or (new_f is not None and new_f >= old_f)
        or (new_f is None and not existing.get("ultimo_folio"))
    )
    if should_update_last and incoming.get("folio"):
        merged["ultimo_folio"] = incoming["folio"]
        merged["ultimo_tipo_doc"] = incoming.get("tipo_doc")
        merged["ultima_fecha_servicio"] = new_f or old_f
        if incoming.get("tecnico_id"):
            merged["ultimo_tecnico_id"] = incoming["tecnico_id"]
        if incoming.get("tecnico_nombre"):
            merged["ultimo_tecnico_nombre"] = incoming["tecnico_nombre"]

    # Última revisión (RE / OSOB / OSOCC)
    if incoming.get("tipo_doc") in _REVISION_TIPOS and incoming.get("folio"):
        old_rf = _to_date_obj(existing.get("ultima_revision_fecha"))
        if old_rf is None or (new_f is not None and new_f >= old_rf) or not existing.get("ultima_revision_folio"):
            merged["ultima_revision_folio"] = incoming["folio"]
            merged["ultima_revision_fecha"] = new_f or old_rf
            if incoming.get("tecnico_nombre"):
                merged["ultima_revision_tecnico"] = incoming["tecnico_nombre"]

    return merged


# ══════════════════════════════════════════════════════════════════════════════
# Capa PostgreSQL AsyncPG (para FastAPI backend)
# ══════════════════════════════════════════════════════════════════════════════
async def asegurar_tablas_equipos_async(conn) -> None:
    """Crea tablas e índices idempotentes de equipos_cliente y equipos_historial."""
    for stmt in DDL_EQUIPOS_PG_STATEMENTS:
        try:
            await conn.execute(stmt)
        except Exception as exc:
            logger.debug("DDL equipos_cliente omitido (%s): %s", stmt[:40].strip(), exc)


_ORDEN_ENRIQUECIDA_SQL_ASYNC = """
    SELECT
        os.id, os.folio_os, os.folio, os.fecha, os.created_at,
        os.tipo_documento, os.estado, os.estatus, os.es_entrenamiento,
        os.id_cliente, os.sucursal_id, os.id_tecnico,
        os.marca, os.modelo, os.ns, os.id_equipo, os.ubicacion,
        os.alcance_max, os.div_minima, os.cap_maxima,
        os.instrumento_capacidad, os.instrumento_division,
        os.capacidad_maxima, os.division_minima, os.unidad_medida,
        os.aplica_excentricidad, os.motivo_no_excentricidad, os.puntos_excentricidad,
        os.aplica_cargas_sustitucion, os.aplica_enlaces_sustitucion, os.usa_sustitucion,
        os.es_multi_intervalo, os.intervalos_json,
        os.indicador_marca, os.indicador_modelo, os.indicador_sn, os.indicador_id, os.indicador_serie,
        os.celda_a_marca, os.celda_a_modelo, os.celda_a_capacidad, os.celda_a_cantidad,
        os.celdas_marca_1, os.celdas_modelo_1, os.celdas_capacidad_1, os.celdas_cantidad_1,
        os.numero_celdas, os.observaciones, os.observaciones_tecnico,
        os.motivo_no_utilizada, os.datos_tecnicos_json, os.pdf_url, os.pdf_path,
        CASE WHEN UPPER(COALESCE(os.folio_os, '')) LIKE 'RE-%' OR UPPER(COALESCE(os.folio_os, '')) LIKE 'OSOCC-%'
             THEN COALESCE(os.pdf_base64, os.pdf_b64) ELSE NULL END AS pdf_b64_re,
        COALESCE(NULLIF(TRIM(cl.razon_social), ''), os.cliente) AS cliente_nombre,
        COALESCE(NULLIF(TRIM(cs.nombre_sucursal), ''), '') AS sucursal_nombre,
        COALESCE(NULLIF(TRIM(tc.nombre_completo), ''), os.tecnico) AS tecnico_nombre,
        COALESCE(NULLIF(TRIM(os.tipo_instrumento), ''), ti.nombre) AS tipo_instrumento,
        COALESCE(NULLIF(TRIM(os.tipo_servicio), ''), ts.nombre) AS tipo_servicio_nombre
    FROM ordenes_servicio os
    LEFT JOIN (SELECT DISTINCT ON (id) id, razon_social FROM cat_clientes ORDER BY id) cl
           ON cl.id = os.id_cliente
    LEFT JOIN (SELECT DISTINCT ON (id) id, nombre_sucursal FROM cliente_sucursales ORDER BY id) cs
           ON cs.id = os.sucursal_id
    LEFT JOIN (SELECT DISTINCT ON (id) id, nombre_completo FROM cat_tecnicos ORDER BY id) tc
           ON tc.id = os.id_tecnico
    LEFT JOIN (SELECT DISTINCT ON (id) id, nombre FROM cat_tipo_instrumento ORDER BY id) ti
           ON ti.id = os.id_tipo_instrumento
    LEFT JOIN (SELECT DISTINCT ON (id) id, nombre FROM cat_tipo_servicio ORDER BY id) ts
           ON ts.id = os.id_tipo_servicio
"""


async def sincronizar_equipo_desde_orden_async(
    conn,
    orden: dict[str, Any],
    *,
    asegurar_tablas: bool = True,
) -> Optional[int]:
    """Analiza una orden real y crea/fusiona su ficha en equipos_cliente + equipos_historial."""
    inc = extraer_datos_equipo_de_orden(orden)
    if not inc:
        return None

    if asegurar_tablas:
        await asegurar_tablas_equipos_async(conn)

    cid = inc.get("cliente_id")
    cname_norm = _normalizar_texto_clave(inc.get("cliente_nombre"))

    if cid:
        cand_rows = await conn.fetch(
            "SELECT * FROM equipos_cliente WHERE activo IS NOT FALSE AND cliente_id = $1 ORDER BY updated_at DESC, id DESC",
            cid,
        )
    elif cname_norm:
        cand_rows = await conn.fetch(
            "SELECT * FROM equipos_cliente WHERE activo IS NOT FALSE AND LOWER(TRIM(COALESCE(cliente_nombre,''))) = $1 ORDER BY updated_at DESC, id DESC",
            cname_norm,
        )
    else:
        cand_rows = []

    candidatos = [dict(r) for r in cand_rows]
    match = _buscar_equipo_en_lista(candidatos, inc)

    if match is None:
        row_id = await conn.fetchval(
            """
            INSERT INTO equipos_cliente (
                cliente_id, cliente_nombre, sucursal_id, sucursal_nombre,
                id_equipo, id_equipo_norm, numero_serie, numero_serie_norm,
                marca, modelo, ubicacion, tipo_instrumento,
                capacidad_max, division_min, unidad, funcionamiento,
                puntos_apoyo, aplica_excentricidad, motivo_no_excentricidad, aplica_cargas_sustitucion,
                es_multi_intervalo, intervalos_json,
                indicador_marca, indicador_modelo, indicador_sn,
                celda_marca, celda_modelo, celda_capacidad, celda_cantidad, celda_tipo,
                caja_sumas_marca, caja_sumas_modelo, caja_sumas_canales,
                observaciones_tecnicas,
                ultimo_folio, ultimo_tipo_doc, ultima_fecha_servicio, ultimo_tecnico_id, ultimo_tecnico_nombre,
                ultima_revision_folio, ultima_revision_fecha, ultima_revision_tecnico,
                total_servicios, activo, curado_manual, created_at, updated_at
            ) VALUES (
                $1, $2, $3, $4,
                $5, $6, $7, $8,
                $9, $10, $11, $12,
                $13, $14, $15, $16,
                $17, $18, $19, $20,
                $41, $42,
                $21, $22, $23,
                $24, $25, $26, $27, $28,
                $29, $30, $31,
                $32,
                $33, $34, $35, $36, $37,
                $38, $39, $40,
                1, TRUE, FALSE, NOW(), NOW()
            )
            RETURNING id
            """,
            inc.get("cliente_id"), inc.get("cliente_nombre"), inc.get("sucursal_id"), inc.get("sucursal_nombre"),
            inc.get("id_equipo"), inc.get("id_equipo_norm"), inc.get("numero_serie"), inc.get("numero_serie_norm"),
            inc.get("marca"), inc.get("modelo"), inc.get("ubicacion"), inc.get("tipo_instrumento"),
            inc.get("capacidad_max"), inc.get("division_min"), inc.get("unidad"), inc.get("funcionamiento"),
            inc.get("puntos_apoyo"), inc.get("aplica_excentricidad"), inc.get("motivo_no_excentricidad"), inc.get("aplica_cargas_sustitucion"),
            inc.get("indicador_marca"), inc.get("indicador_modelo"), inc.get("indicador_sn"),
            inc.get("celda_marca"), inc.get("celda_modelo"), inc.get("celda_capacidad"), inc.get("celda_cantidad"), inc.get("celda_tipo"),
            inc.get("caja_sumas_marca"), inc.get("caja_sumas_modelo"), inc.get("caja_sumas_canales"),
            inc.get("observaciones_tecnicas"),
            inc.get("folio"), inc.get("tipo_doc"), inc.get("fecha"), inc.get("tecnico_id"), inc.get("tecnico_nombre"),
            inc.get("folio") if inc.get("tipo_doc") in _REVISION_TIPOS else None,
            inc.get("fecha") if inc.get("tipo_doc") in _REVISION_TIPOS else None,
            inc.get("tecnico_nombre") if inc.get("tipo_doc") in _REVISION_TIPOS else None,
            bool(inc.get("es_multi_intervalo")) if inc.get("intervalos_json") else False,
            inc.get("intervalos_json"),
        )
        equipo_id = int(row_id)
    else:
        equipo_id = int(match["id"])
        merged = merge_campos_no_destructivo(match, inc)
        await conn.execute(
            """
            UPDATE equipos_cliente SET
                cliente_id = $1, cliente_nombre = $2, sucursal_id = $3, sucursal_nombre = $4,
                id_equipo = $5, id_equipo_norm = $6, numero_serie = $7, numero_serie_norm = $8,
                marca = $9, modelo = $10, ubicacion = $11, tipo_instrumento = $12,
                capacidad_max = $13, division_min = $14, unidad = $15, funcionamiento = $16,
                puntos_apoyo = $17, aplica_excentricidad = $18, motivo_no_excentricidad = $19, aplica_cargas_sustitucion = $20,
                es_multi_intervalo = $42, intervalos_json = $43,
                indicador_marca = $21, indicador_modelo = $22, indicador_sn = $23,
                celda_marca = $24, celda_modelo = $25, celda_capacidad = $26, celda_cantidad = $27, celda_tipo = $28,
                caja_sumas_marca = $29, caja_sumas_modelo = $30, caja_sumas_canales = $31,
                observaciones_tecnicas = $32,
                ultimo_folio = $33, ultimo_tipo_doc = $34, ultima_fecha_servicio = $35,
                ultimo_tecnico_id = $36, ultimo_tecnico_nombre = $37,
                ultima_revision_folio = $38, ultima_revision_fecha = $39, ultima_revision_tecnico = $40,
                updated_at = NOW()
            WHERE id = $41
            """,
            merged.get("cliente_id"), merged.get("cliente_nombre"), merged.get("sucursal_id"), merged.get("sucursal_nombre"),
            merged.get("id_equipo"), merged.get("id_equipo_norm"), merged.get("numero_serie"), merged.get("numero_serie_norm"),
            merged.get("marca"), merged.get("modelo"), merged.get("ubicacion"), merged.get("tipo_instrumento"),
            merged.get("capacidad_max"), merged.get("division_min"), merged.get("unidad"), merged.get("funcionamiento"),
            merged.get("puntos_apoyo"), merged.get("aplica_excentricidad"), merged.get("motivo_no_excentricidad"), merged.get("aplica_cargas_sustitucion"),
            merged.get("indicador_marca"), merged.get("indicador_modelo"), merged.get("indicador_sn"),
            merged.get("celda_marca"), merged.get("celda_modelo"), merged.get("celda_capacidad"), merged.get("celda_cantidad"), merged.get("celda_tipo"),
            merged.get("caja_sumas_marca"), merged.get("caja_sumas_modelo"), merged.get("caja_sumas_canales"),
            merged.get("observaciones_tecnicas"),
            merged.get("ultimo_folio"), merged.get("ultimo_tipo_doc"), _to_date_obj(merged.get("ultima_fecha_servicio")),
            merged.get("ultimo_tecnico_id"), merged.get("ultimo_tecnico_nombre"),
            merged.get("ultima_revision_folio"), _to_date_obj(merged.get("ultima_revision_fecha")), merged.get("ultima_revision_tecnico"),
            equipo_id,
            bool(merged.get("es_multi_intervalo")),
            merged.get("intervalos_json"),
        )

    await conn.execute(
        """
        INSERT INTO equipos_historial (
            equipo_id, folio, tipo_doc, fecha, tecnico_id, tecnico_nombre,
            tipo_servicio, estado, resumen_tecnico, celdas_snapshot, detalle_celdas_json, pdf_url, pdf_path
        ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13)
        ON CONFLICT (equipo_id, folio) DO UPDATE SET
            tipo_doc            = EXCLUDED.tipo_doc,
            fecha               = COALESCE(EXCLUDED.fecha, equipos_historial.fecha),
            tecnico_id          = COALESCE(EXCLUDED.tecnico_id, equipos_historial.tecnico_id),
            tecnico_nombre      = COALESCE(NULLIF(EXCLUDED.tecnico_nombre, ''), equipos_historial.tecnico_nombre),
            tipo_servicio       = COALESCE(NULLIF(EXCLUDED.tipo_servicio, ''), equipos_historial.tipo_servicio),
            estado              = COALESCE(NULLIF(EXCLUDED.estado, ''), equipos_historial.estado),
            resumen_tecnico     = COALESCE(NULLIF(EXCLUDED.resumen_tecnico, ''), equipos_historial.resumen_tecnico),
            celdas_snapshot     = COALESCE(NULLIF(EXCLUDED.celdas_snapshot, ''), equipos_historial.celdas_snapshot),
            detalle_celdas_json = COALESCE(NULLIF(EXCLUDED.detalle_celdas_json, ''), equipos_historial.detalle_celdas_json),
            pdf_url             = COALESCE(NULLIF(EXCLUDED.pdf_url, ''), equipos_historial.pdf_url),
            pdf_path            = COALESCE(NULLIF(EXCLUDED.pdf_path, ''), equipos_historial.pdf_path)
        """,
        equipo_id, inc["folio"], inc["tipo_doc"], inc.get("fecha"), inc.get("tecnico_id"), inc.get("tecnico_nombre"),
        inc.get("tipo_servicio"), inc.get("estado"), inc.get("resumen_tecnico"), inc.get("celdas_snapshot"),
        inc.get("detalle_celdas_json"), inc.get("pdf_url"), inc.get("pdf_path"),
    )

    await conn.execute(
        "UPDATE equipos_cliente SET total_servicios = (SELECT COUNT(*) FROM equipos_historial WHERE equipo_id = $1) WHERE id = $1",
        equipo_id,
    )
    return equipo_id


async def sincronizar_equipo_por_folio_async(conn, folio: str) -> Optional[int]:
    """Busca una orden por folio en PostgreSQL y la sincroniza en equipos_cliente."""
    folio_clean = str(folio or "").strip()
    if not folio_clean or folio_clean.upper().startswith("ENT-"):
        return None
    row = await conn.fetchrow(
        _ORDEN_ENRIQUECIDA_SQL_ASYNC + " WHERE os.folio_os = $1 LIMIT 1",
        folio_clean,
    )
    if not row:
        return None
    return await sincronizar_equipo_desde_orden_async(conn, dict(row))


async def backfill_equipos_desde_historial(conn) -> dict[str, int]:
    """Reconstruye retroactivamente equipos_cliente + equipos_historial desde TODAS
    las órdenes reales históricas (excluyendo entrenamiento y canceladas) y absorbe
    equipos heredados sin historial duplicado.
    """
    await asegurar_tablas_equipos_async(conn)

    rows = await conn.fetch(
        _ORDEN_ENRIQUECIDA_SQL_ASYNC
        + """
        WHERE COALESCE(os.es_entrenamiento, FALSE) = FALSE
          AND UPPER(TRIM(COALESCE(os.folio_os, ''))) NOT LIKE 'ENT-%'
          AND UPPER(TRIM(COALESCE(os.estado, ''))) NOT IN ('CANCELADA', 'CANCELADO', 'NO_UTILIZADA')
        ORDER BY os.fecha ASC NULLS FIRST, os.id ASC
        """
    )

    analizadas = 0
    procesadas = 0
    for r in rows:
        analizadas += 1
        eq_id = await sincronizar_equipo_desde_orden_async(conn, dict(r), asegurar_tablas=False)
        if eq_id:
            procesadas += 1

    # Absorber registros huérfanos heredados de cliente_equipos / cliente_instrumentos (sin inventar historial)
    legacy_absorbidos = 0
    for legacy_sql in (
        """
        SELECT cs.cliente_id, cl.razon_social AS cliente_nombre, ce.sucursal_id, cs.nombre_sucursal AS sucursal_nombre,
               ce.id_indicador_equipo AS id_equipo, ce.numero_serie, ce.marca, ce.modelo,
               ce.ubicacion_interna AS ubicacion, ce.tipo_instrumento, ce.capacidad_maxima AS capacidad_max,
               ce.division_minima AS division_min
        FROM cliente_equipos ce
        LEFT JOIN cliente_sucursales cs ON cs.id = ce.sucursal_id
        LEFT JOIN (SELECT DISTINCT ON (id) id, razon_social FROM cat_clientes ORDER BY id) cl ON cl.id = cs.cliente_id
        WHERE ce.activo IS NOT FALSE
        """,
        """
        SELECT ci.cliente_id, cl.razon_social AS cliente_nombre, NULL::integer AS sucursal_id, NULL::text AS sucursal_nombre,
               ci.id_indicador AS id_equipo, ci.numero_serie, ci.marca, ci.modelo,
               ci.ubicacion, NULL::text AS tipo_instrumento, ci.capacidad_max, ci.division_min
        FROM cliente_instrumentos ci
        LEFT JOIN (SELECT DISTINCT ON (id) id, razon_social FROM cat_clientes ORDER BY id) cl ON cl.id = ci.cliente_id
        """,
    ):
        try:
            leg_rows = await conn.fetch(legacy_sql)
        except Exception:
            leg_rows = []
        for lr in leg_rows:
            d = dict(lr)
            id_eq = limpiar_valor_real(d.get("id_equipo"))
            ns = limpiar_valor_real(d.get("numero_serie"))
            mk = limpiar_valor_real(d.get("marca"))
            md = limpiar_valor_real(d.get("modelo"))
            if not any([id_eq, ns, mk, md]):
                continue
            inc = {
                "cliente_id": _to_int(d.get("cliente_id")),
                "cliente_nombre": _pick_first(d.get("cliente_nombre")),
                "sucursal_id": _to_int(d.get("sucursal_id")),
                "sucursal_nombre": _pick_first(d.get("sucursal_nombre")),
                "id_equipo": id_eq,
                "id_equipo_norm": normalizar_identificador(id_eq),
                "numero_serie": ns,
                "numero_serie_norm": normalizar_identificador(ns),
                "marca": mk,
                "modelo": md,
                "ubicacion": limpiar_valor_real(d.get("ubicacion")),
                "tipo_instrumento": limpiar_valor_real(d.get("tipo_instrumento")),
                "capacidad_max": limpiar_valor_real(d.get("capacidad_max")),
                "division_min": limpiar_valor_real(d.get("division_min")),
                "unidad": "kg",
            }
            cid = inc.get("cliente_id")
            if cid:
                cands = [dict(x) for x in await conn.fetch("SELECT * FROM equipos_cliente WHERE activo IS NOT FALSE AND cliente_id = $1", cid)]
            else:
                cname_n = _normalizar_texto_clave(inc.get("cliente_nombre"))
                cands = [dict(x) for x in await conn.fetch("SELECT * FROM equipos_cliente WHERE activo IS NOT FALSE AND LOWER(TRIM(COALESCE(cliente_nombre,''))) = $1", cname_n)] if cname_n else []
            if _buscar_equipo_en_lista(cands, inc) is None:
                await conn.execute(
                    """
                    INSERT INTO equipos_cliente (
                        cliente_id, cliente_nombre, sucursal_id, sucursal_nombre,
                        id_equipo, id_equipo_norm, numero_serie, numero_serie_norm,
                        marca, modelo, ubicacion, tipo_instrumento, capacidad_max, division_min,
                        total_servicios, activo, curado_manual, created_at, updated_at
                    ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, 0, TRUE, FALSE, NOW(), NOW())
                    """,
                    inc["cliente_id"], inc["cliente_nombre"], inc["sucursal_id"], inc["sucursal_nombre"],
                    inc["id_equipo"], inc["id_equipo_norm"], inc["numero_serie"], inc["numero_serie_norm"],
                    inc["marca"], inc["modelo"], inc["ubicacion"], inc["tipo_instrumento"], inc["capacidad_max"], inc["division_min"],
                )
                legacy_absorbidos += 1

    total_eq = int(await conn.fetchval("SELECT COUNT(*) FROM equipos_cliente WHERE activo IS NOT FALSE") or 0)
    total_con_celdas = int(await conn.fetchval(
        "SELECT COUNT(*) FROM equipos_cliente WHERE activo IS NOT FALSE AND (COALESCE(TRIM(celda_modelo),'') <> '' OR COALESCE(TRIM(celda_marca),'') <> '')"
    ) or 0)
    total_hist = int(await conn.fetchval("SELECT COUNT(*) FROM equipos_historial") or 0)

    return {
        "ordenes_analizadas": analizadas,
        "ordenes_sincronizadas": procesadas,
        "equipos_registrados": total_eq,
        "equipos_con_celdas": total_con_celdas,
        "historial_eventos": total_hist,
        "legacy_absorbidos": legacy_absorbidos,
    }


# ══════════════════════════════════════════════════════════════════════════════
# Capa SQLite Sync (Tests unitarios deterministas & fallback local)
# ══════════════════════════════════════════════════════════════════════════════
def asegurar_tablas_equipos_sqlite(conn) -> None:
    conn.executescript(DDL_EQUIPOS_SQLITE)
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(equipos_historial)").fetchall()}
        if "detalle_celdas_json" not in cols:
            conn.execute("ALTER TABLE equipos_historial ADD COLUMN detalle_celdas_json TEXT")
        cols_ec = {r[1] for r in conn.execute("PRAGMA table_info(equipos_cliente)").fetchall()}
        if "es_multi_intervalo" not in cols_ec:
            conn.execute("ALTER TABLE equipos_cliente ADD COLUMN es_multi_intervalo INTEGER NOT NULL DEFAULT 0")
        if "intervalos_json" not in cols_ec:
            conn.execute("ALTER TABLE equipos_cliente ADD COLUMN intervalos_json TEXT")
    except Exception:
        pass


def sincronizar_equipo_desde_orden_sqlite(conn, orden: dict[str, Any]) -> Optional[int]:
    """Versión SQLite de sincronización autónoma para tests y soporte offline."""
    inc = extraer_datos_equipo_de_orden(orden)
    if not inc:
        return None
    asegurar_tablas_equipos_sqlite(conn)
    conn.row_factory = _sqlite_dict_factory

    cid = inc.get("cliente_id")
    cname_norm = _normalizar_texto_clave(inc.get("cliente_nombre"))
    if cid:
        cands = conn.execute(
            "SELECT * FROM equipos_cliente WHERE COALESCE(activo, 1) = 1 AND cliente_id = ? ORDER BY updated_at DESC, id DESC",
            (cid,),
        ).fetchall()
    elif cname_norm:
        cands = conn.execute(
            "SELECT * FROM equipos_cliente WHERE COALESCE(activo, 1) = 1 AND LOWER(TRIM(COALESCE(cliente_nombre,''))) = ? ORDER BY updated_at DESC, id DESC",
            (cname_norm,),
        ).fetchall()
    else:
        cands = []

    match = _buscar_equipo_en_lista(cands, inc)
    if match is None:
        cur = conn.execute(
            """
            INSERT INTO equipos_cliente (
                cliente_id, cliente_nombre, sucursal_id, sucursal_nombre,
                id_equipo, id_equipo_norm, numero_serie, numero_serie_norm,
                marca, modelo, ubicacion, tipo_instrumento,
                capacidad_max, division_min, unidad, funcionamiento,
                puntos_apoyo, aplica_excentricidad, motivo_no_excentricidad, aplica_cargas_sustitucion,
                es_multi_intervalo, intervalos_json,
                indicador_marca, indicador_modelo, indicador_sn,
                celda_marca, celda_modelo, celda_capacidad, celda_cantidad, celda_tipo,
                caja_sumas_marca, caja_sumas_modelo, caja_sumas_canales,
                observaciones_tecnicas,
                ultimo_folio, ultimo_tipo_doc, ultima_fecha_servicio, ultimo_tecnico_id, ultimo_tecnico_nombre,
                ultima_revision_folio, ultima_revision_fecha, ultima_revision_tecnico,
                total_servicios, activo, curado_manual
            ) VALUES (
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?, ?, ?, ?, 1, 1, 0
            )
            """,
            (
                inc.get("cliente_id"), inc.get("cliente_nombre"), inc.get("sucursal_id"), inc.get("sucursal_nombre"),
                inc.get("id_equipo"), inc.get("id_equipo_norm"), inc.get("numero_serie"), inc.get("numero_serie_norm"),
                inc.get("marca"), inc.get("modelo"), inc.get("ubicacion"), inc.get("tipo_instrumento"),
                inc.get("capacidad_max"), inc.get("division_min"), inc.get("unidad"), inc.get("funcionamiento"),
                inc.get("puntos_apoyo"),
                None if inc.get("aplica_excentricidad") is None else int(bool(inc.get("aplica_excentricidad"))),
                inc.get("motivo_no_excentricidad"),
                None if inc.get("aplica_cargas_sustitucion") is None else int(bool(inc.get("aplica_cargas_sustitucion"))),
                1 if (inc.get("es_multi_intervalo") and inc.get("intervalos_json")) else 0,
                inc.get("intervalos_json"),
                inc.get("indicador_marca"), inc.get("indicador_modelo"), inc.get("indicador_sn"),
                inc.get("celda_marca"), inc.get("celda_modelo"), inc.get("celda_capacidad"), inc.get("celda_cantidad"), inc.get("celda_tipo"),
                inc.get("caja_sumas_marca"), inc.get("caja_sumas_modelo"), inc.get("caja_sumas_canales"),
                inc.get("observaciones_tecnicas"),
                inc.get("folio"), inc.get("tipo_doc"), inc.get("fecha_iso"), inc.get("tecnico_id"), inc.get("tecnico_nombre"),
                inc.get("folio") if inc.get("tipo_doc") in _REVISION_TIPOS else None,
                inc.get("fecha_iso") if inc.get("tipo_doc") in _REVISION_TIPOS else None,
                inc.get("tecnico_nombre") if inc.get("tipo_doc") in _REVISION_TIPOS else None,
            ),
        )
        equipo_id = int(cur.lastrowid)
    else:
        equipo_id = int(match["id"])
        merged = merge_campos_no_destructivo(match, inc)
        conn.execute(
            """
            UPDATE equipos_cliente SET
                cliente_id = ?, cliente_nombre = ?, sucursal_id = ?, sucursal_nombre = ?,
                id_equipo = ?, id_equipo_norm = ?, numero_serie = ?, numero_serie_norm = ?,
                marca = ?, modelo = ?, ubicacion = ?, tipo_instrumento = ?,
                capacidad_max = ?, division_min = ?, unidad = ?, funcionamiento = ?,
                puntos_apoyo = ?, aplica_excentricidad = ?, motivo_no_excentricidad = ?, aplica_cargas_sustitucion = ?,
                es_multi_intervalo = ?, intervalos_json = ?,
                indicador_marca = ?, indicador_modelo = ?, indicador_sn = ?,
                celda_marca = ?, celda_modelo = ?, celda_capacidad = ?, celda_cantidad = ?, celda_tipo = ?,
                caja_sumas_marca = ?, caja_sumas_modelo = ?, caja_sumas_canales = ?,
                observaciones_tecnicas = ?,
                ultimo_folio = ?, ultimo_tipo_doc = ?, ultima_fecha_servicio = ?,
                ultimo_tecnico_id = ?, ultimo_tecnico_nombre = ?,
                ultima_revision_folio = ?, ultima_revision_fecha = ?, ultima_revision_tecnico = ?,
                updated_at = datetime('now')
            WHERE id = ?
            """,
            (
                merged.get("cliente_id"), merged.get("cliente_nombre"), merged.get("sucursal_id"), merged.get("sucursal_nombre"),
                merged.get("id_equipo"), merged.get("id_equipo_norm"), merged.get("numero_serie"), merged.get("numero_serie_norm"),
                merged.get("marca"), merged.get("modelo"), merged.get("ubicacion"), merged.get("tipo_instrumento"),
                merged.get("capacidad_max"), merged.get("division_min"), merged.get("unidad"), merged.get("funcionamiento"),
                merged.get("puntos_apoyo"),
                None if merged.get("aplica_excentricidad") is None else int(bool(merged.get("aplica_excentricidad"))),
                merged.get("motivo_no_excentricidad"),
                None if merged.get("aplica_cargas_sustitucion") is None else int(bool(merged.get("aplica_cargas_sustitucion"))),
                1 if merged.get("es_multi_intervalo") else 0,
                merged.get("intervalos_json"),
                merged.get("indicador_marca"), merged.get("indicador_modelo"), merged.get("indicador_sn"),
                merged.get("celda_marca"), merged.get("celda_modelo"), merged.get("celda_capacidad"), merged.get("celda_cantidad"), merged.get("celda_tipo"),
                merged.get("caja_sumas_marca"), merged.get("caja_sumas_modelo"), merged.get("caja_sumas_canales"),
                merged.get("observaciones_tecnicas"),
                merged.get("ultimo_folio"), merged.get("ultimo_tipo_doc"), _to_date_iso(merged.get("ultima_fecha_servicio")),
                merged.get("ultimo_tecnico_id"), merged.get("ultimo_tecnico_nombre"),
                merged.get("ultima_revision_folio"), _to_date_iso(merged.get("ultima_revision_fecha")), merged.get("ultima_revision_tecnico"),
                equipo_id,
            ),
        )

    conn.execute(
        """
        INSERT INTO equipos_historial (
            equipo_id, folio, tipo_doc, fecha, tecnico_id, tecnico_nombre,
            tipo_servicio, estado, resumen_tecnico, celdas_snapshot, detalle_celdas_json, pdf_url, pdf_path
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(equipo_id, folio) DO UPDATE SET
            tipo_doc = excluded.tipo_doc,
            fecha = COALESCE(excluded.fecha, equipos_historial.fecha),
            tecnico_id = COALESCE(excluded.tecnico_id, equipos_historial.tecnico_id),
            tecnico_nombre = COALESCE(NULLIF(excluded.tecnico_nombre, ''), equipos_historial.tecnico_nombre),
            tipo_servicio = COALESCE(NULLIF(excluded.tipo_servicio, ''), equipos_historial.tipo_servicio),
            estado = COALESCE(NULLIF(excluded.estado, ''), equipos_historial.estado),
            resumen_tecnico = COALESCE(NULLIF(excluded.resumen_tecnico, ''), equipos_historial.resumen_tecnico),
            celdas_snapshot = COALESCE(NULLIF(excluded.celdas_snapshot, ''), equipos_historial.celdas_snapshot),
            detalle_celdas_json = COALESCE(NULLIF(excluded.detalle_celdas_json, ''), equipos_historial.detalle_celdas_json),
            pdf_url = COALESCE(NULLIF(excluded.pdf_url, ''), equipos_historial.pdf_url),
            pdf_path = COALESCE(NULLIF(excluded.pdf_path, ''), equipos_historial.pdf_path)
        """,
        (
            equipo_id, inc["folio"], inc["tipo_doc"], inc.get("fecha_iso"), inc.get("tecnico_id"), inc.get("tecnico_nombre"),
            inc.get("tipo_servicio"), inc.get("estado"), inc.get("resumen_tecnico"), inc.get("celdas_snapshot"),
            inc.get("detalle_celdas_json"), inc.get("pdf_url"), inc.get("pdf_path"),
        ),
    )
    conn.execute(
        "UPDATE equipos_cliente SET total_servicios = (SELECT COUNT(*) FROM equipos_historial WHERE equipo_id = ?) WHERE id = ?",
        (equipo_id, equipo_id),
    )
    return equipo_id


def backfill_equipos_sqlite(conn) -> dict[str, int]:
    """Reconstruye retroactivamente equipos_cliente en SQLite (para pruebas unitarias)."""
    asegurar_tablas_equipos_sqlite(conn)
    conn.row_factory = _sqlite_dict_factory
    rows = conn.execute(
        """
        SELECT * FROM ordenes_servicio
        WHERE COALESCE(es_entrenamiento, 0) = 0
          AND UPPER(TRIM(COALESCE(folio_os, ''))) NOT LIKE 'ENT-%'
          AND UPPER(TRIM(COALESCE(estado, ''))) NOT IN ('CANCELADA', 'CANCELADO', 'NO_UTILIZADA')
        ORDER BY fecha ASC, id ASC
        """
    ).fetchall()
    analizadas = 0
    procesadas = 0
    for r in rows:
        analizadas += 1
        if sincronizar_equipo_desde_orden_sqlite(conn, r):
            procesadas += 1
    total_eq = conn.execute("SELECT COUNT(*) AS c FROM equipos_cliente WHERE COALESCE(activo,1)=1").fetchone()["c"]
    total_hist = conn.execute("SELECT COUNT(*) AS c FROM equipos_historial").fetchone()["c"]
    conn.commit()
    return {
        "ordenes_analizadas": analizadas,
        "ordenes_sincronizadas": procesadas,
        "equipos_registrados": int(total_eq),
        "historial_eventos": int(total_hist),
    }


def _sqlite_dict_factory(cursor, row) -> dict[str, Any]:
    return {col[0]: row[idx] for idx, col in enumerate(cursor.description)}


# ══════════════════════════════════════════════════════════════════════════════
# Capa Psycopg2 Sync (para Escritorio Windows PyQt6)
# ══════════════════════════════════════════════════════════════════════════════
_ORDEN_ENRIQUECIDA_SQL_PG = _ORDEN_ENRIQUECIDA_SQL_ASYNC.replace("%", "%%")


def _cur_fetchall_dicts(cur) -> list[dict[str, Any]]:
    cols = [d[0] for d in (cur.description or [])]
    return [dict(zip(cols, row)) for row in cur.fetchall()]


def _cur_fetchone_dict(cur) -> Optional[dict[str, Any]]:
    row = cur.fetchone()
    if row is None:
        return None
    cols = [d[0] for d in (cur.description or [])]
    return dict(zip(cols, row))


class EquipoDesktopRepo:
    """Repositorio síncrono psycopg2 thread-safe para Escritorio PyQt6."""

    _schema_ready: bool = False

    @staticmethod
    def _get_pool():
        from database.connection import db_pool
        return db_pool

    @classmethod
    def asegurar_tablas_conn(cls, conn, *, force: bool = False) -> None:
        if cls._schema_ready and not force:
            return
        with conn.cursor() as cur:
            for stmt in DDL_EQUIPOS_PG_STATEMENTS:
                cur.execute(stmt)
        cls._schema_ready = True

    @classmethod
    def asegurar_tablas(cls) -> None:
        pool = cls._get_pool()
        conn = pool.get_connection()
        try:
            cls.asegurar_tablas_conn(conn)
            conn.commit()
        finally:
            pool.release_connection(conn)

    @classmethod
    def sincronizar_orden_conn(
        cls,
        conn,
        orden: dict[str, Any],
        *,
        asegurar_tablas: bool = True,
    ) -> Optional[int]:
        inc = extraer_datos_equipo_de_orden(orden)
        if not inc:
            return None
        if asegurar_tablas:
            cls.asegurar_tablas_conn(conn)
        cid = inc.get("cliente_id")
        cname_norm = _normalizar_texto_clave(inc.get("cliente_nombre"))

        with conn.cursor() as cur:
            if cid:
                cur.execute(
                    "SELECT * FROM equipos_cliente WHERE activo IS NOT FALSE AND cliente_id = %s ORDER BY updated_at DESC, id DESC",
                    (cid,),
                )
                cands = _cur_fetchall_dicts(cur)
            elif cname_norm:
                cur.execute(
                    "SELECT * FROM equipos_cliente WHERE activo IS NOT FALSE AND LOWER(TRIM(COALESCE(cliente_nombre,''))) = %s ORDER BY updated_at DESC, id DESC",
                    (cname_norm,),
                )
                cands = _cur_fetchall_dicts(cur)
            else:
                cands = []

            match = _buscar_equipo_en_lista(cands, inc)
            if match is None:
                cur.execute(
                    """
                    INSERT INTO equipos_cliente (
                        cliente_id, cliente_nombre, sucursal_id, sucursal_nombre,
                        id_equipo, id_equipo_norm, numero_serie, numero_serie_norm,
                        marca, modelo, ubicacion, tipo_instrumento,
                        capacidad_max, division_min, unidad, funcionamiento,
                        puntos_apoyo, aplica_excentricidad, motivo_no_excentricidad, aplica_cargas_sustitucion,
                        es_multi_intervalo, intervalos_json,
                        indicador_marca, indicador_modelo, indicador_sn,
                        celda_marca, celda_modelo, celda_capacidad, celda_cantidad, celda_tipo,
                        caja_sumas_marca, caja_sumas_modelo, caja_sumas_canales,
                        observaciones_tecnicas,
                        ultimo_folio, ultimo_tipo_doc, ultima_fecha_servicio, ultimo_tecnico_id, ultimo_tecnico_nombre,
                        ultima_revision_folio, ultima_revision_fecha, ultima_revision_tecnico,
                        total_servicios, activo, curado_manual, created_at, updated_at
                    ) VALUES (
                        %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s, %s, %s, %s, %s,
                        1, TRUE, FALSE, NOW(), NOW()
                    )
                    RETURNING id
                    """,
                    (
                        inc.get("cliente_id"), inc.get("cliente_nombre"), inc.get("sucursal_id"), inc.get("sucursal_nombre"),
                        inc.get("id_equipo"), inc.get("id_equipo_norm"), inc.get("numero_serie"), inc.get("numero_serie_norm"),
                        inc.get("marca"), inc.get("modelo"), inc.get("ubicacion"), inc.get("tipo_instrumento"),
                        inc.get("capacidad_max"), inc.get("division_min"), inc.get("unidad"), inc.get("funcionamiento"),
                        inc.get("puntos_apoyo"), inc.get("aplica_excentricidad"), inc.get("motivo_no_excentricidad"), inc.get("aplica_cargas_sustitucion"),
                        bool(inc.get("es_multi_intervalo")) if inc.get("intervalos_json") else False, inc.get("intervalos_json"),
                        inc.get("indicador_marca"), inc.get("indicador_modelo"), inc.get("indicador_sn"),
                        inc.get("celda_marca"), inc.get("celda_modelo"), inc.get("celda_capacidad"), inc.get("celda_cantidad"), inc.get("celda_tipo"),
                        inc.get("caja_sumas_marca"), inc.get("caja_sumas_modelo"), inc.get("caja_sumas_canales"),
                        inc.get("observaciones_tecnicas"),
                        inc.get("folio"), inc.get("tipo_doc"), inc.get("fecha"), inc.get("tecnico_id"), inc.get("tecnico_nombre"),
                        inc.get("folio") if inc.get("tipo_doc") in _REVISION_TIPOS else None,
                        inc.get("fecha") if inc.get("tipo_doc") in _REVISION_TIPOS else None,
                        inc.get("tecnico_nombre") if inc.get("tipo_doc") in _REVISION_TIPOS else None,
                    ),
                )
                equipo_id = int(cur.fetchone()[0])
            else:
                equipo_id = int(match["id"])
                merged = merge_campos_no_destructivo(match, inc)
                cur.execute(
                    """
                    UPDATE equipos_cliente SET
                        cliente_id = %s, cliente_nombre = %s, sucursal_id = %s, sucursal_nombre = %s,
                        id_equipo = %s, id_equipo_norm = %s, numero_serie = %s, numero_serie_norm = %s,
                        marca = %s, modelo = %s, ubicacion = %s, tipo_instrumento = %s,
                        capacidad_max = %s, division_min = %s, unidad = %s, funcionamiento = %s,
                        puntos_apoyo = %s, aplica_excentricidad = %s, motivo_no_excentricidad = %s, aplica_cargas_sustitucion = %s,
                        es_multi_intervalo = %s, intervalos_json = %s,
                        indicador_marca = %s, indicador_modelo = %s, indicador_sn = %s,
                        celda_marca = %s, celda_modelo = %s, celda_capacidad = %s, celda_cantidad = %s, celda_tipo = %s,
                        caja_sumas_marca = %s, caja_sumas_modelo = %s, caja_sumas_canales = %s,
                        observaciones_tecnicas = %s,
                        ultimo_folio = %s, ultimo_tipo_doc = %s, ultima_fecha_servicio = %s,
                        ultimo_tecnico_id = %s, ultimo_tecnico_nombre = %s,
                        ultima_revision_folio = %s, ultima_revision_fecha = %s, ultima_revision_tecnico = %s,
                        updated_at = NOW()
                    WHERE id = %s
                    """,
                    (
                        merged.get("cliente_id"), merged.get("cliente_nombre"), merged.get("sucursal_id"), merged.get("sucursal_nombre"),
                        merged.get("id_equipo"), merged.get("id_equipo_norm"), merged.get("numero_serie"), merged.get("numero_serie_norm"),
                        merged.get("marca"), merged.get("modelo"), merged.get("ubicacion"), merged.get("tipo_instrumento"),
                        merged.get("capacidad_max"), merged.get("division_min"), merged.get("unidad"), merged.get("funcionamiento"),
                        merged.get("puntos_apoyo"), merged.get("aplica_excentricidad"), merged.get("motivo_no_excentricidad"), merged.get("aplica_cargas_sustitucion"),
                        bool(merged.get("es_multi_intervalo")), merged.get("intervalos_json"),
                        merged.get("indicador_marca"), merged.get("indicador_modelo"), merged.get("indicador_sn"),
                        merged.get("celda_marca"), merged.get("celda_modelo"), merged.get("celda_capacidad"), merged.get("celda_cantidad"), merged.get("celda_tipo"),
                        merged.get("caja_sumas_marca"), merged.get("caja_sumas_modelo"), merged.get("caja_sumas_canales"),
                        merged.get("observaciones_tecnicas"),
                        merged.get("ultimo_folio"), merged.get("ultimo_tipo_doc"), _to_date_obj(merged.get("ultima_fecha_servicio")),
                        merged.get("ultimo_tecnico_id"), merged.get("ultimo_tecnico_nombre"),
                        merged.get("ultima_revision_folio"), _to_date_obj(merged.get("ultima_revision_fecha")), merged.get("ultima_revision_tecnico"),
                        equipo_id,
                    ),
                )

            cur.execute(
                """
                INSERT INTO equipos_historial (
                    equipo_id, folio, tipo_doc, fecha, tecnico_id, tecnico_nombre,
                    tipo_servicio, estado, resumen_tecnico, celdas_snapshot, detalle_celdas_json, pdf_url, pdf_path
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (equipo_id, folio) DO UPDATE SET
                    tipo_doc            = EXCLUDED.tipo_doc,
                    fecha               = COALESCE(EXCLUDED.fecha, equipos_historial.fecha),
                    tecnico_id          = COALESCE(EXCLUDED.tecnico_id, equipos_historial.tecnico_id),
                    tecnico_nombre      = COALESCE(NULLIF(EXCLUDED.tecnico_nombre, ''), equipos_historial.tecnico_nombre),
                    tipo_servicio       = COALESCE(NULLIF(EXCLUDED.tipo_servicio, ''), equipos_historial.tipo_servicio),
                    estado              = COALESCE(NULLIF(EXCLUDED.estado, ''), equipos_historial.estado),
                    resumen_tecnico     = COALESCE(NULLIF(EXCLUDED.resumen_tecnico, ''), equipos_historial.resumen_tecnico),
                    celdas_snapshot     = COALESCE(NULLIF(EXCLUDED.celdas_snapshot, ''), equipos_historial.celdas_snapshot),
                    detalle_celdas_json = COALESCE(NULLIF(EXCLUDED.detalle_celdas_json, ''), equipos_historial.detalle_celdas_json),
                    pdf_url             = COALESCE(NULLIF(EXCLUDED.pdf_url, ''), equipos_historial.pdf_url),
                    pdf_path            = COALESCE(NULLIF(EXCLUDED.pdf_path, ''), equipos_historial.pdf_path)
                """,
                (
                    equipo_id, inc["folio"], inc["tipo_doc"], inc.get("fecha"), inc.get("tecnico_id"), inc.get("tecnico_nombre"),
                    inc.get("tipo_servicio"), inc.get("estado"), inc.get("resumen_tecnico"), inc.get("celdas_snapshot"),
                    inc.get("detalle_celdas_json"), inc.get("pdf_url"), inc.get("pdf_path"),
                ),
            )
            cur.execute(
                "UPDATE equipos_cliente SET total_servicios = (SELECT COUNT(*) FROM equipos_historial WHERE equipo_id = %s) WHERE id = %s",
                (equipo_id, equipo_id),
            )
        return equipo_id

    @classmethod
    def sincronizar_folio_sync(cls, folio: str) -> Optional[int]:
        folio_clean = str(folio or "").strip()
        if not folio_clean or folio_clean.upper().startswith("ENT-"):
            return None
        pool = cls._get_pool()
        conn = pool.get_connection()
        try:
            with conn.cursor() as cur:
                cur.execute(_ORDEN_ENRIQUECIDA_SQL_PG + " WHERE os.folio_os = %s LIMIT 1", (folio_clean,))
                row = _cur_fetchone_dict(cur)
            if not row:
                return None
            eq_id = cls.sincronizar_orden_conn(conn, row)
            conn.commit()
            return eq_id
        except Exception as exc:
            try:
                conn.rollback()
            except Exception:
                pass
            logger.warning("sincronizar_folio_sync(%s) error: %s", folio_clean, exc)
            return None
        finally:
            pool.release_connection(conn)

    @classmethod
    def sincronizar_folio_bg(cls, folio: str) -> None:
        folio_clean = str(folio or "").strip()
        if not folio_clean or folio_clean.upper().startswith("ENT-"):
            return
        threading.Thread(
            target=cls.sincronizar_folio_sync,
            args=(folio_clean,),
            daemon=True,
            name=f"equipo-sync-{folio_clean}",
        ).start()

    @classmethod
    def backfill_sync(cls) -> dict[str, int]:
        pool = cls._get_pool()
        conn = pool.get_connection()
        try:
            cls.asegurar_tablas_conn(conn, force=True)
            conn.commit()
            with conn.cursor() as cur:
                cur.execute(
                    _ORDEN_ENRIQUECIDA_SQL_PG
                    + """
                    WHERE COALESCE(os.es_entrenamiento, FALSE) = FALSE
                      AND UPPER(TRIM(COALESCE(os.folio_os, ''))) NOT LIKE 'ENT-%%'
                      AND UPPER(TRIM(COALESCE(os.estado, ''))) NOT IN ('CANCELADA', 'CANCELADO', 'NO_UTILIZADA')
                    ORDER BY os.fecha ASC NULLS FIRST, os.id ASC
                    """,
                    (),
                )
                rows = _cur_fetchall_dicts(cur)
            conn.commit()

            analizadas = 0
            sincronizadas = 0
            for row in rows:
                analizadas += 1
                if cls.sincronizar_orden_conn(conn, row, asegurar_tablas=False):
                    sincronizadas += 1

            # Absorber equipos heredados de cliente_equipos / cliente_instrumentos sin crear historial falso
            legacy_absorbidos = 0
            for leg_sql in (
                """
                SELECT cs.cliente_id, cl.razon_social AS cliente_nombre, ce.sucursal_id, cs.nombre_sucursal AS sucursal_nombre,
                       ce.id_indicador_equipo AS id_equipo, ce.numero_serie, ce.marca, ce.modelo,
                       ce.ubicacion_interna AS ubicacion, ce.tipo_instrumento, ce.capacidad_maxima AS capacidad_max,
                       ce.division_minima AS division_min
                FROM cliente_equipos ce
                LEFT JOIN cliente_sucursales cs ON cs.id = ce.sucursal_id
                LEFT JOIN (SELECT DISTINCT ON (id) id, razon_social FROM cat_clientes ORDER BY id) cl ON cl.id = cs.cliente_id
                WHERE ce.activo IS NOT FALSE
                """,
                """
                SELECT ci.cliente_id, cl.razon_social AS cliente_nombre, NULL::integer AS sucursal_id, NULL::text AS sucursal_nombre,
                       ci.id_indicador AS id_equipo, ci.numero_serie, ci.marca, ci.modelo,
                       ci.ubicacion, NULL::text AS tipo_instrumento, ci.capacidad_max, ci.division_min
                FROM cliente_instrumentos ci
                LEFT JOIN (SELECT DISTINCT ON (id) id, razon_social FROM cat_clientes ORDER BY id) cl ON cl.id = ci.cliente_id
                """,
            ):
                try:
                    with conn.cursor() as cur:
                        cur.execute(leg_sql)
                        leg_rows = _cur_fetchall_dicts(cur)
                except Exception:
                    leg_rows = []
                for d in leg_rows:
                    id_eq = limpiar_valor_real(d.get("id_equipo"))
                    ns = limpiar_valor_real(d.get("numero_serie"))
                    mk = limpiar_valor_real(d.get("marca"))
                    md = limpiar_valor_real(d.get("modelo"))
                    if not any([id_eq, ns, mk, md]):
                        continue
                    inc = {
                        "cliente_id": _to_int(d.get("cliente_id")),
                        "cliente_nombre": _pick_first(d.get("cliente_nombre")),
                        "sucursal_id": _to_int(d.get("sucursal_id")),
                        "sucursal_nombre": _pick_first(d.get("sucursal_nombre")),
                        "id_equipo": id_eq,
                        "id_equipo_norm": normalizar_identificador(id_eq),
                        "numero_serie": ns,
                        "numero_serie_norm": normalizar_identificador(ns),
                        "marca": mk,
                        "modelo": md,
                        "ubicacion": limpiar_valor_real(d.get("ubicacion")),
                        "tipo_instrumento": limpiar_valor_real(d.get("tipo_instrumento")),
                        "capacidad_max": limpiar_valor_real(d.get("capacidad_max")),
                        "division_min": limpiar_valor_real(d.get("division_min")),
                        "unidad": "kg",
                    }
                    with conn.cursor() as cur:
                        if inc.get("cliente_id"):
                            cur.execute("SELECT * FROM equipos_cliente WHERE activo IS NOT FALSE AND cliente_id = %s", (inc["cliente_id"],))
                            cands = _cur_fetchall_dicts(cur)
                        else:
                            cn = _normalizar_texto_clave(inc.get("cliente_nombre"))
                            if cn:
                                cur.execute("SELECT * FROM equipos_cliente WHERE activo IS NOT FALSE AND LOWER(TRIM(COALESCE(cliente_nombre,''))) = %s", (cn,))
                                cands = _cur_fetchall_dicts(cur)
                            else:
                                cands = []
                        if _buscar_equipo_en_lista(cands, inc) is None:
                            cur.execute(
                                """
                                INSERT INTO equipos_cliente (
                                    cliente_id, cliente_nombre, sucursal_id, sucursal_nombre,
                                    id_equipo, id_equipo_norm, numero_serie, numero_serie_norm,
                                    marca, modelo, ubicacion, tipo_instrumento, capacidad_max, division_min,
                                    total_servicios, activo, curado_manual, created_at, updated_at
                                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 0, TRUE, FALSE, NOW(), NOW())
                                """,
                                (
                                    inc["cliente_id"], inc["cliente_nombre"], inc["sucursal_id"], inc["sucursal_nombre"],
                                    inc["id_equipo"], inc["id_equipo_norm"], inc["numero_serie"], inc["numero_serie_norm"],
                                    inc["marca"], inc["modelo"], inc["ubicacion"], inc["tipo_instrumento"], inc["capacidad_max"], inc["division_min"],
                                ),
                            )
                            legacy_absorbidos += 1

            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM equipos_cliente WHERE activo IS NOT FALSE")
                total_eq = int(cur.fetchone()[0] or 0)
                cur.execute(
                    "SELECT COUNT(*) FROM equipos_cliente WHERE activo IS NOT FALSE AND (COALESCE(TRIM(celda_modelo),'') <> '' OR COALESCE(TRIM(celda_marca),'') <> '')"
                )
                total_celdas = int(cur.fetchone()[0] or 0)
                cur.execute("SELECT COUNT(*) FROM equipos_historial")
                total_hist = int(cur.fetchone()[0] or 0)
                cur.execute(
                    "SELECT COUNT(*) FROM equipos_historial WHERE UPPER(tipo_doc) IN ('RE', 'OSOCC')"
                )
                total_rev_celdas = int(cur.fetchone()[0] or 0)
            conn.commit()
            return {
                "ordenes_analizadas": analizadas,
                "ordenes_sincronizadas": sincronizadas,
                "equipos_registrados": total_eq,
                "equipos_con_celdas": total_celdas,
                "historial_eventos": total_hist,
                "revisiones_celdas_re_osocc": total_rev_celdas,
                "legacy_absorbidos": legacy_absorbidos,
            }
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            raise
        finally:
            pool.release_connection(conn)

    @classmethod
    def backfill_desde_historial(cls) -> dict[str, int]:
        from services.api_client import api_client
        if api_client.should_use_api():
            resp = api_client.post("/api/admin/equipos/reconstruir", timeout=(10.0, 90.0))
            if getattr(resp, "status_code", 0) != 200:
                detail = ""
                try:
                    detail = str((resp.json() or {}).get("detail") or "")
                except Exception:
                    detail = str(getattr(resp, "text", "") or "")[:200]
                if getattr(resp, "status_code", 0) == 403:
                    raise PermissionError(detail or "Acceso denegado.")
                raise RuntimeError(detail or f"Error reconstruyendo equipos (HTTP {getattr(resp, 'status_code', 0)})")
            return resp.json() or {}
        return cls.backfill_sync()

    @classmethod
    def listar_equipos(
        cls,
        cliente_id: Optional[int] = None,
        sucursal_id: Optional[int] = None,
        q: str = "",
        solo_con_revision: bool = False,
        solo_con_celdas: bool = False,
        limit: int = 200,
        offset: int = 0,
    ) -> dict[str, Any]:
        from services.api_client import api_client
        if api_client.should_use_api():
            params: dict[str, Any] = {
                "solo_con_revision": bool(solo_con_revision),
                "solo_con_celdas": bool(solo_con_celdas),
                "limit": int(limit),
                "offset": int(offset),
            }
            if cliente_id:
                params["cliente_id"] = int(cliente_id)
            if sucursal_id:
                params["sucursal_id"] = int(sucursal_id)
            if (q or "").strip():
                params["q"] = str(q).strip()
            resp = api_client.get("/api/equipos", params=params, timeout=(10.0, 35.0))
            if getattr(resp, "status_code", 0) != 200:
                raise RuntimeError(f"Error cargando básculas (HTTP {getattr(resp, 'status_code', 0)})")
            data = resp.json() or {}
            return {
                "total": int(data.get("total", len(data.get("equipos") or [])) or 0),
                "equipos": list(data.get("equipos") or []),
            }

        pool = cls._get_pool()
        conn = pool.get_connection()
        try:
            cls.asegurar_tablas_conn(conn)
            where = ["ec.activo IS NOT FALSE"]
            params: list[Any] = []
            if cliente_id:
                where.append("ec.cliente_id = %s")
                params.append(int(cliente_id))
            if sucursal_id:
                where.append("ec.sucursal_id = %s")
                params.append(int(sucursal_id))
            if solo_con_revision or solo_con_celdas:
                where.append(
                    "(ec.ultima_revision_folio IS NOT NULL OR COALESCE(TRIM(ec.celda_modelo),'') <> '' "
                    "OR COALESCE(TRIM(ec.celda_marca),'') <> '' OR ec.celda_cantidad IS NOT NULL)"
                )
            q_clean = (q or "").strip()
            if q_clean:
                like = f"%{q_clean}%"
                where.append(
                    "(COALESCE(ec.id_equipo,'') ILIKE %s OR COALESCE(ec.numero_serie,'') ILIKE %s "
                    "OR COALESCE(ec.marca,'') ILIKE %s OR COALESCE(ec.modelo,'') ILIKE %s "
                    "OR COALESCE(ec.ubicacion,'') ILIKE %s OR COALESCE(ec.celda_modelo,'') ILIKE %s "
                    "OR COALESCE(ec.celda_marca,'') ILIKE %s OR COALESCE(ec.cliente_nombre,'') ILIKE %s "
                    "OR COALESCE(ec.ultima_revision_folio,'') ILIKE %s "
                    "OR EXISTS (SELECT 1 FROM equipos_historial ehq WHERE ehq.equipo_id = ec.id AND ehq.folio ILIKE %s))"
                )
                params.extend([like] * 10)

            where_sql = " AND ".join(where)
            with conn.cursor() as cur:
                cur.execute(f"SELECT COUNT(*) FROM equipos_cliente ec WHERE {where_sql}", tuple(params))
                total = int(cur.fetchone()[0] or 0)
                cur.execute(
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
                    LIMIT %s OFFSET %s
                    """,
                    tuple(params) + (int(limit), int(offset)),
                )
                rows = _cur_fetchall_dicts(cur)

            for r in rows:
                r["cliente_nombre"] = r.pop("cliente_nombre_resuelto", None) or r.get("cliente_nombre") or ""
                r["sucursal_nombre"] = r.pop("sucursal_nombre_resuelto", None) or r.get("sucursal_nombre") or ""
                r["id_indicador"] = r.get("id_equipo") or ""
                r["resumen_celdas"] = formatear_resumen_celdas(r)
                r["ultima_fecha_revision"] = r.get("ultima_revision_fecha")
                r["ultimo_tecnico_revision"] = r.get("ultima_revision_tecnico")
                r["ultimo_folio_revision"] = r.get("ultima_revision_folio")
                r["ultima_fecha_os"] = r.get("ultima_fecha_servicio")
                for df in ("ultima_fecha_servicio", "ultima_revision_fecha", "ultima_fecha_revision", "ultima_fecha_os", "created_at", "updated_at"):
                    if isinstance(r.get(df), (_dt.date, _dt.datetime)):
                        r[df] = r[df].isoformat()[:10] if isinstance(r[df], _dt.date) and not isinstance(r[df], _dt.datetime) else r[df].isoformat()
            return {"total": total, "equipos": rows}
        finally:
            pool.release_connection(conn)

    @classmethod
    def obtener_equipo_detalle(cls, equipo_id: int) -> Optional[dict[str, Any]]:
        from services.api_client import api_client
        if api_client.should_use_api():
            resp = api_client.get(f"/api/equipos/{int(equipo_id)}", timeout=(10.0, 35.0))
            if getattr(resp, "status_code", 0) == 404:
                return None
            if getattr(resp, "status_code", 0) != 200:
                raise RuntimeError(f"Error consultando equipo (HTTP {getattr(resp, 'status_code', 0)})")
            return resp.json() or None

        pool = cls._get_pool()
        conn = pool.get_connection()
        try:
            cls.asegurar_tablas_conn(conn)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        ec.*,
                        COALESCE(NULLIF(TRIM(ec.cliente_nombre), ''), cl.razon_social, '') AS cliente_nombre_resuelto,
                        COALESCE(NULLIF(TRIM(ec.sucursal_nombre), ''), cs.nombre_sucursal, '') AS sucursal_nombre_resuelto
                    FROM equipos_cliente ec
                    LEFT JOIN (SELECT DISTINCT ON (id) id, razon_social FROM cat_clientes ORDER BY id) cl ON cl.id = ec.cliente_id
                    LEFT JOIN (SELECT DISTINCT ON (id) id, nombre_sucursal FROM cliente_sucursales ORDER BY id) cs ON cs.id = ec.sucursal_id
                    WHERE ec.id = %s
                    """,
                    (int(equipo_id),),
                )
                eq = _cur_fetchone_dict(cur)
                if not eq:
                    return None
                eq["cliente_nombre"] = eq.pop("cliente_nombre_resuelto", None) or eq.get("cliente_nombre") or ""
                eq["sucursal_nombre"] = eq.pop("sucursal_nombre_resuelto", None) or eq.get("sucursal_nombre") or ""
                eq["resumen_celdas"] = formatear_resumen_celdas(eq)
                _iv_det = parse_intervalos_lista(eq.get("intervalos_json") or eq.get("intervalos"))
                _mi_det = bool(eq.get("es_multi_intervalo")) and len(_iv_det) >= 2
                eq["es_multi_intervalo"] = _mi_det
                eq["intervalos"] = _iv_det if _mi_det else []
                eq["intervalos_json"] = json.dumps(_iv_det, ensure_ascii=False) if _mi_det else "[]"

                cur.execute(
                    """
                    SELECT eh.*, os.id AS os_id, os.pdf_url AS os_pdf_url, os.pdf_path AS os_pdf_path,
                           (COALESCE(LENGTH(os.pdf_base64), 0) > 100 OR COALESCE(LENGTH(os.pdf_b64), 0) > 100) AS has_pdf
                    FROM equipos_historial eh
                    LEFT JOIN ordenes_servicio os ON os.folio_os = eh.folio
                    WHERE eh.equipo_id = %s
                    ORDER BY eh.fecha DESC NULLS LAST, eh.id DESC
                    """,
                    (int(equipo_id),),
                )
                hist = _cur_fetchall_dicts(cur)
                rev_celdas: list[dict[str, Any]] = []
                ord_serv: list[dict[str, Any]] = []
                for h in hist:
                    h["pdf_url"] = h.get("pdf_url") or h.pop("os_pdf_url", None)
                    h["pdf_path"] = h.get("pdf_path") or h.pop("os_pdf_path", None)
                    raw_det = h.get("detalle_celdas_json") or h.get("celdas_snapshot")
                    det_parsed = _parse_json_dict(raw_det) if raw_det else {}
                    h["detalle_celdas"] = det_parsed
                    for df in ("fecha", "created_at"):
                        if isinstance(h.get(df), (_dt.date, _dt.datetime)):
                            h[df] = h[df].isoformat()[:10] if isinstance(h[df], _dt.date) and not isinstance(h[df], _dt.datetime) else h[df].isoformat()
                    if str(h.get("tipo_doc") or "").upper() in ("RE", "OSOCC", "OSOB"):
                        rev_celdas.append(h)
                    else:
                        ord_serv.append(h)
                for df in ("ultima_fecha_servicio", "ultima_revision_fecha", "created_at", "updated_at"):
                    if isinstance(eq.get(df), (_dt.date, _dt.datetime)):
                        eq[df] = eq[df].isoformat()[:10] if isinstance(eq[df], _dt.date) and not isinstance(eq[df], _dt.datetime) else eq[df].isoformat()
                eq["historial"] = hist
                eq["revisiones_celdas"] = rev_celdas
                eq["ordenes_servicio"] = ord_serv
                eq["total_revisiones"] = len(rev_celdas)
                return eq
        finally:
            pool.release_connection(conn)

    @classmethod
    def obtener_pdf_folio_bytes(cls, folio: str) -> Optional[bytes]:
        """Recupera los bytes PDF reales almacenados en PostgreSQL para cualquier folio histórico."""
        from services.api_client import api_client
        if api_client.should_use_api():
            from urllib.parse import quote
            clean_f = str(folio or "").strip()
            if not clean_f:
                return None
            try:
                resp = api_client.get(f"/api/v1/ordenes/{quote(clean_f, safe='')}/pdf", timeout=(10.0, 35.0))
                content = resp.content or b""
                if getattr(resp, "status_code", 0) == 200 and len(content) > 200 and content.startswith(b"%PDF"):
                    return content
            except Exception as exc_api:
                logger.debug("obtener_pdf_folio_bytes API(%s): %s", clean_f, exc_api)
            return None

        pool = cls._get_pool()
        conn = pool.get_connection()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT COALESCE(NULLIF(pdf_base64, ''), NULLIF(pdf_b64, '')) FROM ordenes_servicio WHERE folio_os = %s LIMIT 1",
                    (str(folio or "").strip(),),
                )
                row = cur.fetchone()
                if row and row[0]:
                    import base64 as _b64
                    s = str(row[0]).strip()
                    if "," in s and s.lower().startswith("data:"):
                        s = s.split(",", 1)[1].strip()
                    return _b64.b64decode(s)
        except Exception as exc:
            logger.debug("obtener_pdf_folio_bytes(%s): %s", folio, exc)
        finally:
            pool.release_connection(conn)
        return None

    @classmethod
    def guardar_equipo_manual(cls, equipo_id: Optional[int], data: dict[str, Any]) -> dict[str, Any]:
        from services.api_client import api_client
        if api_client.should_use_api():
            payload = dict(data or {})
            for num_k in ("puntos_apoyo", "celda_cantidad", "caja_sumas_canales", "cliente_id", "sucursal_id"):
                if num_k in payload:
                    payload[num_k] = _to_int(payload[num_k])
            if equipo_id:
                resp = api_client.patch(f"/api/equipos/{int(equipo_id)}", json_body=payload, timeout=(10.0, 30.0))
            else:
                resp = api_client.post("/api/equipos", json_body=payload, timeout=(10.0, 30.0))
            if getattr(resp, "status_code", 0) not in (200, 201):
                detail = ""
                try:
                    detail = str((resp.json() or {}).get("detail") or "")
                except Exception:
                    detail = str(getattr(resp, "text", "") or "")[:200]
                if getattr(resp, "status_code", 0) == 403:
                    raise PermissionError(detail or "Acceso denegado.")
                raise RuntimeError(detail or f"Error guardando báscula (HTTP {getattr(resp, 'status_code', 0)})")
            return resp.json() or {}

        pool = cls._get_pool()
        conn = pool.get_connection()
        try:
            cls.asegurar_tablas_conn(conn)
            id_eq = limpiar_valor_real(data.get("id_equipo"))
            ns = limpiar_valor_real(data.get("numero_serie"))
            iv_raw_man = data.get("intervalos") if data.get("intervalos") is not None else data.get("intervalos_json")
            iv_norm_man = normalizar_intervalos(
                bool(data.get("es_multi_intervalo")),
                iv_raw_man,
                capacidad_max=data.get("capacidad_max"),
                division_min=data.get("division_min"),
            )
            es_mi_man = bool(iv_norm_man.get("es_multi_intervalo"))
            ivs_man = list(iv_norm_man.get("intervalos") or [])
            iv_json_man = json.dumps(ivs_man, ensure_ascii=False) if es_mi_man else "[]"
            cap_man_txt = str(iv_norm_man["capacidad_max"]) if es_mi_man else limpiar_valor_real(data.get("capacidad_max"))
            div_man_txt = str(iv_norm_man["division_min"]) if es_mi_man else limpiar_valor_real(data.get("division_min"))
            with conn.cursor() as cur:
                if equipo_id:
                    cur.execute(
                        """
                        UPDATE equipos_cliente SET
                            id_equipo = %s, id_equipo_norm = %s,
                            numero_serie = %s, numero_serie_norm = %s,
                            marca = %s, modelo = %s, ubicacion = %s, tipo_instrumento = %s,
                            capacidad_max = %s, division_min = %s, unidad = %s, funcionamiento = %s,
                            puntos_apoyo = %s,
                            es_multi_intervalo = %s, intervalos_json = %s,
                            indicador_marca = %s, indicador_modelo = %s, indicador_sn = %s,
                            celda_marca = %s, celda_modelo = %s, celda_capacidad = %s, celda_cantidad = %s, celda_tipo = %s,
                            caja_sumas_marca = %s, caja_sumas_modelo = %s, caja_sumas_canales = %s,
                            observaciones_tecnicas = %s,
                            curado_manual = TRUE, updated_at = NOW()
                        WHERE id = %s
                        RETURNING id
                        """,
                        (
                            id_eq, normalizar_identificador(id_eq),
                            ns, normalizar_identificador(ns),
                            limpiar_valor_real(data.get("marca")), limpiar_valor_real(data.get("modelo")),
                            limpiar_valor_real(data.get("ubicacion")), limpiar_valor_real(data.get("tipo_instrumento")),
                            cap_man_txt, div_man_txt,
                            limpiar_valor_real(data.get("unidad")) or "kg", limpiar_valor_real(data.get("funcionamiento")),
                            _to_int(data.get("puntos_apoyo")),
                            es_mi_man, iv_json_man,
                            limpiar_valor_real(data.get("indicador_marca")), limpiar_valor_real(data.get("indicador_modelo")), limpiar_valor_real(data.get("indicador_sn")),
                            limpiar_valor_real(data.get("celda_marca")), limpiar_valor_real(data.get("celda_modelo")),
                            limpiar_valor_real(data.get("celda_capacidad")), _to_int(data.get("celda_cantidad")), limpiar_valor_real(data.get("celda_tipo")),
                            limpiar_valor_real(data.get("caja_sumas_marca")), limpiar_valor_real(data.get("caja_sumas_modelo")), _to_int(data.get("caja_sumas_canales")),
                            limpiar_valor_real(data.get("observaciones_tecnicas")),
                            int(equipo_id),
                        ),
                    )
                    saved_id = int(cur.fetchone()[0])
                else:
                    cur.execute(
                        """
                        INSERT INTO equipos_cliente (
                            cliente_id, cliente_nombre, sucursal_id, sucursal_nombre,
                            id_equipo, id_equipo_norm, numero_serie, numero_serie_norm,
                            marca, modelo, ubicacion, tipo_instrumento,
                            capacidad_max, division_min, unidad, funcionamiento, puntos_apoyo,
                            es_multi_intervalo, intervalos_json,
                            indicador_marca, indicador_modelo, indicador_sn,
                            celda_marca, celda_modelo, celda_capacidad, celda_cantidad, celda_tipo,
                            caja_sumas_marca, caja_sumas_modelo, caja_sumas_canales,
                            observaciones_tecnicas, curado_manual, activo, created_at, updated_at
                        ) VALUES (
                            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                            %s, %s, %s, %s, TRUE, TRUE, NOW(), NOW()
                        ) RETURNING id
                        """,
                        (
                            _to_int(data.get("cliente_id")), _pick_first(data.get("cliente_nombre")),
                            _to_int(data.get("sucursal_id")), _pick_first(data.get("sucursal_nombre")),
                            id_eq, normalizar_identificador(id_eq),
                            ns, normalizar_identificador(ns),
                            limpiar_valor_real(data.get("marca")), limpiar_valor_real(data.get("modelo")),
                            limpiar_valor_real(data.get("ubicacion")), limpiar_valor_real(data.get("tipo_instrumento")),
                            cap_man_txt, div_man_txt,
                            limpiar_valor_real(data.get("unidad")) or "kg", limpiar_valor_real(data.get("funcionamiento")),
                            _to_int(data.get("puntos_apoyo")),
                            es_mi_man, iv_json_man,
                            limpiar_valor_real(data.get("indicador_marca")), limpiar_valor_real(data.get("indicador_modelo")), limpiar_valor_real(data.get("indicador_sn")),
                            limpiar_valor_real(data.get("celda_marca")), limpiar_valor_real(data.get("celda_modelo")),
                            limpiar_valor_real(data.get("celda_capacidad")), _to_int(data.get("celda_cantidad")), limpiar_valor_real(data.get("celda_tipo")),
                            limpiar_valor_real(data.get("caja_sumas_marca")), limpiar_valor_real(data.get("caja_sumas_modelo")), _to_int(data.get("caja_sumas_canales")),
                            limpiar_valor_real(data.get("observaciones_tecnicas")),
                        ),
                    )
                    saved_id = int(cur.fetchone()[0])
            conn.commit()
            return cls.obtener_equipo_detalle(saved_id) or {"id": saved_id}
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            raise
        finally:
            pool.release_connection(conn)
