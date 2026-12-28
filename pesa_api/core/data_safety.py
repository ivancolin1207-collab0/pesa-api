"""
pesa_api/core/data_safety.py
──────────────────────────────
Capa centralizada de seguridad anti-pérdida de datos, firmas y PDFs (v4.3.14).

Principios garantizados:
  1. Bóveda inmutable INSERT-ONLY (`ordenes_respaldo_firmas`): cada firma,
     medición o PDF recibido queda respaldado de forma aditiva e inmutable.
  2. Regla estricta NEVER-WIPE: valores vacíos (`""`, `"null"`, `"{}"`, `"[]"`)
     jamás sobrescriben firmas, lecturas ni PDFs existentes.
  3. Protección anti-downgrade de estados cerrados/firmados: una orden
     `FIRMADA`, `COMPLETADA` o `COMPLETADA_DIGITAL` no puede regresar a estado
     abierto por sincronizaciones tardías ni lecturas de PDF.
  4. Regeneración 100% de solo lectura en memoria: si el archivo efímero en disco
     desaparece, reconstruye el PDF desde PostgreSQL + bóveda sin mutar la BD.
"""
from __future__ import annotations

import base64
import copy
import json
import logging
import os
import re
import sys
import tempfile
import unicodedata
import zlib
from datetime import date, datetime
from pathlib import Path
from typing import Any, Optional

try:
    from zoneinfo import ZoneInfo
    _TZ_MX_DS = ZoneInfo("America/Mexico_City")
except Exception:
    _TZ_MX_DS = None

logger = logging.getLogger("pesa_api.data_safety")

# Asegurar acceso a servicios_pesa/services desde Render o tests aislados
_SERVICIOS_PESA_DIR = Path(__file__).resolve().parents[2] / "servicios_pesa"
if _SERVICIOS_PESA_DIR.is_dir() and str(_SERVICIOS_PESA_DIR) not in sys.path:
    sys.path.insert(0, str(_SERVICIOS_PESA_DIR))


ORDENES_RESPALDO_FIRMAS_DDL = (
    """
    CREATE TABLE IF NOT EXISTS ordenes_respaldo_firmas (
        id                    SERIAL PRIMARY KEY,
        id_os                 INTEGER,
        folio_os              TEXT NOT NULL,
        estado_en_respaldo    TEXT,
        firma_cliente_b64     TEXT,
        firma_tecnico_b64     TEXT,
        nombre_cliente_firma  TEXT,
        puesto_cliente_firma  TEXT,
        datos_tecnicos_json   TEXT,
        pdf_b64               TEXT,
        origen                TEXT NOT NULL,
        device_id             TEXT,
        creado_por            TEXT,
        creado_at             TIMESTAMP NOT NULL DEFAULT NOW()
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_respaldo_firmas_folio ON ordenes_respaldo_firmas (folio_os, creado_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_respaldo_firmas_os ON ordenes_respaldo_firmas (id_os, creado_at DESC)",
)

_EMPTY_SENTINELS = {"", "null", "none", "undefined", "nan", "n/a"}

_OPEN_ESTADOS = {
    "ASIGNADA",
    "BORRADOR",
    "BORRADOR_LOCAL",
    "EN_CAMPO",
    "EN_PROCESO",
    "PROCESO",
    "REABIERTA",
    "SYNC_PENDIENTE",
}

_CLOSED_KEYWORDS = (
    "FIRMADA",
    "FIRMADO",
    "COMPLETADA",
    "COMPLETADO",
    "CERRADA",
    "CERRADO",
    "ENVIADA",
    "ENVIADO",
    "AUDITADA",
    "ESCANEADA",
)


async def ensure_ordenes_respaldo_firmas(conn: Any) -> None:
    """Crea la tabla inmutable de respaldo de firmas y sus índices (idempotente)."""
    for ddl in ORDENES_RESPALDO_FIRMAS_DDL:
        await conn.execute(ddl)


def clean_non_empty_str(val: Any) -> Optional[str]:
    """Devuelve cadena limpia o None si viene nula, vacía o centinela vacío."""
    if val is None:
        return None
    s = str(val).strip()
    if s.lower() in _EMPTY_SENTINELS:
        return None
    return s


def clean_non_empty_b64(val: Any) -> Optional[str]:
    """Devuelve firma/PDF base64 válido o None si viene vacío/centinela (NEVER-WIPE)."""
    s = clean_non_empty_str(val)
    if not s or s in ("{}", "[]"):
        return None
    return s


def _has_meaningful_content(obj: Any) -> bool:
    if obj is None:
        return False
    if isinstance(obj, bool) or isinstance(obj, (int, float)):
        return True
    if isinstance(obj, str):
        return clean_non_empty_str(obj) is not None and obj.strip() not in ("{}", "[]")
    if isinstance(obj, list):
        return any(_has_meaningful_content(item) for item in obj)
    if isinstance(obj, dict):
        return any(_has_meaningful_content(v) for v in obj.values())
    return bool(obj)


def _try_parse_json(raw: Any) -> Any:
    if raw is None:
        return None
    if isinstance(raw, (dict, list)):
        return raw
    s = clean_non_empty_str(raw)
    if not s:
        return None
    try:
        return json.loads(s)
    except Exception:
        return None


def clean_non_empty_json_text(val: Any) -> Optional[str]:
    """Devuelve JSON serializado solo si contiene información real; None si viene {} / []."""
    if val is None:
        return None
    if isinstance(val, (dict, list)):
        if not _has_meaningful_content(val):
            return None
        return json.dumps(val, ensure_ascii=False)
    s = clean_non_empty_str(val)
    if not s or s in ("{}", "[]"):
        return None
    parsed = _try_parse_json(s)
    if parsed is not None:
        if not _has_meaningful_content(parsed):
            return None
        return s
    return s


def parse_fecha_iso_date(raw: Any) -> Optional[date]:
    """Convierte date, datetime o texto ISO ('YYYY-MM-DD...') en datetime.date."""
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    s = str(raw).strip()
    if not s:
        return None
    s = s.split("T")[0].split(" ")[0].strip()
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", s)
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def _hoy_mx_date() -> date:
    if _TZ_MX_DS is not None:
        return datetime.now(_TZ_MX_DS).date()
    return date.today()


def resolver_fecha_servicio_protegida(
    actual_fecha_servicio: Any,
    actual_origen: Any,
    incoming_fecha_servicio: Any,
    *,
    es_firma_o_cierre: bool = False,
    origen_entrante: Optional[str] = None,
    fallback_hoy_si_vacio: bool = False,
) -> tuple[Optional[date], Optional[str]]:
    """
    Regla inquebrantable de protección de `fecha_servicio`:
      1. Si `actual_origen == 'AJUSTE_ADMIN'` y ya hay `actual_fecha_servicio`, NUNCA sobrescribir.
      2. Si `es_firma_o_cierre` es True y ya existe `actual_fecha_servicio` congelada,
         JÁMAS reemplazarla por la fecha en que firma el cliente.
      3. Si no había `actual_fecha_servicio` (o aún está abierta y el técnico corrige
         manualmente antes de firmar), acepta `incoming_fecha_servicio` (o hoy MX si aplica).
    """
    cur_dt = parse_fecha_iso_date(actual_fecha_servicio)
    cur_orig = str(actual_origen or "").strip().upper() or None
    inc_dt = parse_fecha_iso_date(incoming_fecha_servicio)
    inc_orig = str(origen_entrante or "").strip().upper() or None

    if cur_orig == "AJUSTE_ADMIN" and cur_dt is not None:
        return cur_dt, "AJUSTE_ADMIN"

    if es_firma_o_cierre and cur_dt is not None:
        return cur_dt, (cur_orig if cur_orig and cur_orig != "AUTO" else "CAPTURA_TECNICO")

    if cur_dt is not None:
        if inc_dt is not None and inc_orig == "MANUAL_TECNICO" and not es_firma_o_cierre:
            return inc_dt, "MANUAL_TECNICO"
        return cur_dt, (cur_orig or "CAPTURA_TECNICO")

    if inc_dt is not None:
        return inc_dt, (inc_orig or "CAPTURA_TECNICO")

    if fallback_hoy_si_vacio:
        return _hoy_mx_date(), (inc_orig or "CAPTURA_TECNICO")

    return None, cur_orig


def merge_datos_json_never_wipe(existing_raw: Any, incoming_raw: Any) -> Optional[str]:
    """
    Combina `incoming_raw` sobre `existing_raw` aplicando la regla estricta NEVER-WIPE:
      - Un `"{}"`, `"[]"`, `""` o `None` entrante jamás borra lo existente.
      - Dentro de dicts, campos vacíos o listas vacías `[]` no pisan datos ya capturados.
      - Firmas dentro del JSON (`firma_cliente*`, `firma_tecnico*`) nunca se borran por vacío.
    """
    inc_parsed = _try_parse_json(incoming_raw)
    ex_parsed = _try_parse_json(existing_raw)

    inc_meaningful = _has_meaningful_content(inc_parsed) if inc_parsed is not None else bool(clean_non_empty_json_text(incoming_raw))
    ex_meaningful = _has_meaningful_content(ex_parsed) if ex_parsed is not None else bool(clean_non_empty_json_text(existing_raw))

    if not inc_meaningful:
        return clean_non_empty_json_text(existing_raw)

    if not ex_meaningful:
        return clean_non_empty_json_text(incoming_raw)

    if isinstance(ex_parsed, dict) and isinstance(inc_parsed, dict):
        merged = copy.deepcopy(ex_parsed)
        ex_orig = str(ex_parsed.get("fecha_servicio_origen") or "").strip().upper()
        inc_orig = str(inc_parsed.get("fecha_servicio_origen") or "").strip().upper()
        ex_fs = clean_non_empty_str(ex_parsed.get("fecha_servicio"))
        ex_est_cerr = es_estado_cerrado_o_firmado(
            ex_parsed.get("estado"),
            ex_parsed.get("estatus"),
            ex_parsed.get("firma_cliente") or ex_parsed.get("firma_cliente_b64"),
            ex_parsed.get("fecha_conclusion") or ex_parsed.get("firmado_at"),
        )
        lock_fecha_serv = bool(ex_fs) and (
            (ex_orig == "AJUSTE_ADMIN" and inc_orig != "AJUSTE_ADMIN")
            or (ex_est_cerr and inc_orig not in ("AJUSTE_ADMIN", "MANUAL_TECNICO"))
        )
        for k, v in inc_parsed.items():
            if lock_fecha_serv and k in (
                "fecha_servicio",
                "fecha",
                "fecha_servicio_origen",
                "fecha_servicio_ajustada_por",
                "fecha_servicio_ajustada_at",
                "fecha_servicio_motivo_ajuste",
            ):
                continue
            if v is None:
                continue
            if isinstance(v, str) and not clean_non_empty_str(v):
                continue
            if isinstance(v, (list, dict)) and not _has_meaningful_content(v):
                continue
            if isinstance(v, dict) and isinstance(merged.get(k), dict):
                sub_str = merge_datos_json_never_wipe(merged[k], v)
                sub_obj = _try_parse_json(sub_str)
                if sub_obj is not None:
                    merged[k] = sub_obj
            else:
                merged[k] = v
        if lock_fecha_serv and ex_fs:
            merged["fecha_servicio"] = ex_fs
        if clean_non_empty_str(ex_parsed.get("fecha_conclusion")) and not clean_non_empty_str(merged.get("fecha_conclusion")):
            merged["fecha_conclusion"] = ex_parsed["fecha_conclusion"]
        if clean_non_empty_str(ex_parsed.get("firmado_at")) and not clean_non_empty_str(merged.get("firmado_at")):
            merged["firmado_at"] = ex_parsed["firmado_at"]
        if inc_parsed.get("es_multi_intervalo") is False and inc_parsed.get("es_multi_intervalo_clear") is True:
            merged["es_multi_intervalo"] = False
            merged["intervalos"] = []
            merged["intervalos_json"] = "[]"
        elif (
            merged.get("es_multi_intervalo") is False
            and isinstance(ex_parsed.get("intervalos"), list)
            and len(ex_parsed.get("intervalos") or []) >= 2
            and bool(ex_parsed.get("es_multi_intervalo"))
        ):
            merged["es_multi_intervalo"] = True
        return json.dumps(merged, ensure_ascii=False)

    return clean_non_empty_json_text(incoming_raw)


def _rank_estado(estado: Any, estatus: Any = None, firma_cliente: Any = None, firmado_at: Any = None) -> int:
    if clean_non_empty_b64(firma_cliente) is not None or firmado_at is not None:
        return 3
    tokens = f"{estado or ''} {estatus or ''}".strip().upper()
    if not tokens:
        return 0
    for kw in _CLOSED_KEYWORDS:
        if kw in tokens:
            return 3
    if "PENDIENTE_FIRMA" in tokens or "PENDIENTE DE FIRMA" in tokens:
        return 2
    if any(op in tokens for op in _OPEN_ESTADOS):
        return 1
    return 1


def es_estado_cerrado_o_firmado(
    estado: Any = None,
    estatus: Any = None,
    firma_cliente: Any = None,
    firmado_at: Any = None,
) -> bool:
    """True si la orden ya está firmada, cerrada, completada, escaneada o enviada."""
    return _rank_estado(estado, estatus, firma_cliente, firmado_at) >= 3


def proteger_estado_no_downgrade(
    actual_estado: Any,
    actual_estatus: Any,
    entrante_estado: Any,
    entrante_estatus: Any = None,
    *,
    actual_firma: Any = None,
    actual_firmado_at: Any = None,
    permitir_reapertura_explicita: bool = False,
) -> tuple[str, Optional[str]]:
    """
    Evita que una sincronización tardía o payload incompleto degrade un estado
    FIRMADA/COMPLETADA/CERRADA a ASIGNADA/EN_PROCESO/PENDIENTE_FIRMA.
    """
    ent_est = clean_non_empty_str(entrante_estado) or clean_non_empty_str(actual_estado) or "ASIGNADA"
    ent_sta = clean_non_empty_str(entrante_estatus) or clean_non_empty_str(actual_estatus)
    if permitir_reapertura_explicita:
        return ent_est, ent_sta

    actual_rank = _rank_estado(actual_estado, actual_estatus, actual_firma, actual_firmado_at)
    entrante_rank = _rank_estado(ent_est, ent_sta)
    if actual_rank >= 3 and entrante_rank < 3:
        kept_estado = clean_non_empty_str(actual_estado) or "FIRMADA"
        kept_estatus = clean_non_empty_str(actual_estatus) or "Cerrado"
        logger.warning(
            "[NEVER-WIPE] Bloqueado downgrade de estado '%s/%s' -> '%s/%s'",
            actual_estado,
            actual_estatus,
            ent_est,
            ent_sta,
        )
        return kept_estado, kept_estatus
    if actual_rank == 2 and entrante_rank == 1:
        kept_estado = clean_non_empty_str(actual_estado) or "PENDIENTE_FIRMA"
        return kept_estado, clean_non_empty_str(actual_estatus) or ent_sta
    return ent_est, ent_sta


def es_downgrade_estado_prohibido(row_actual: dict[str, Any], nuevo_estado: str) -> bool:
    """True si PATCH /{folio}/estado intenta degradar una orden firmada/cerrada a estado abierto."""
    target_up = str(nuevo_estado or "").strip().upper()
    if target_up == "CANCELADA":
        return False
    actual_rank = _rank_estado(
        row_actual.get("estado"),
        row_actual.get("estatus"),
        row_actual.get("firma_cliente") or row_actual.get("firma_cliente_b64"),
        row_actual.get("firmado_at"),
    )
    target_rank = _rank_estado(target_up, target_up)
    return actual_rank >= 3 and target_rank < 3


async def guardar_respaldo_firma_inmutable(
    db: Any,
    *,
    id_os: Optional[int],
    folio_os: str,
    estado: Optional[str] = None,
    firma_cliente_b64: Any = None,
    firma_tecnico_b64: Any = None,
    nombre_cliente_firma: Optional[str] = None,
    puesto_cliente_firma: Optional[str] = None,
    datos_tecnicos_json: Any = None,
    pdf_b64: Any = None,
    origen: str = "sync_push",
    device_id: Optional[str] = None,
    creado_por: Optional[str] = None,
) -> Optional[int]:
    """
    Inserta una copia aditiva e inmutable en `ordenes_respaldo_firmas` siempre que
    exista al menos una firma, medición JSON o PDF válido. Jamás actualiza ni borra filas previas.
    """
    folio_clean = clean_non_empty_str(folio_os)
    if not folio_clean:
        return None
    f_cli = clean_non_empty_b64(firma_cliente_b64)
    f_tec = clean_non_empty_b64(firma_tecnico_b64)
    datos_txt = clean_non_empty_json_text(datos_tecnicos_json)
    pdf_clean = clean_non_empty_b64(pdf_b64)

    if not any((f_cli, f_tec, datos_txt, pdf_clean)):
        return None

    nom_cli = clean_non_empty_str(nombre_cliente_firma)
    pto_cli = clean_non_empty_str(puesto_cliente_firma)
    est_clean = clean_non_empty_str(estado)
    dev_clean = clean_non_empty_str(device_id)
    usr_clean = clean_non_empty_str(creado_por)

    try:
        return await db.fetchval(
            """
            INSERT INTO ordenes_respaldo_firmas (
                id_os, folio_os, estado_en_respaldo,
                firma_cliente_b64, firma_tecnico_b64,
                nombre_cliente_firma, puesto_cliente_firma,
                datos_tecnicos_json, pdf_b64,
                origen, device_id, creado_por, creado_at
            ) VALUES (
                $1, $2, $3,
                $4, $5,
                $6, $7,
                $8, $9,
                $10, $11, $12, NOW()
            )
            RETURNING id
            """,
            id_os,
            folio_clean,
            est_clean,
            f_cli,
            f_tec,
            nom_cli,
            pto_cli,
            datos_txt,
            pdf_clean,
            clean_non_empty_str(origen) or "sync_push",
            dev_clean,
            usr_clean,
        )
    except Exception as exc:
        logger.warning("[BOVEDA] No se pudo insertar respaldo inmutable para %s: %s", folio_clean, exc)
        return None


async def recuperar_respaldo_desde_boveda(
    db: Any,
    folio_os: str,
    id_os: Optional[int] = None,
) -> Optional[dict[str, Any]]:
    """
    Recupera los artefactos más recientes desde `ordenes_respaldo_firmas`
    (combinando filas si firma, mediciones y PDF llegaron en eventos distintos).
    """
    folio_clean = clean_non_empty_str(folio_os)
    if not folio_clean and id_os is None:
        return None
    try:
        if folio_clean and id_os is not None:
            rows = await db.fetch(
                """
                SELECT * FROM ordenes_respaldo_firmas
                WHERE folio_os = $1 OR id_os = $2
                ORDER BY id DESC
                LIMIT 20
                """,
                folio_clean,
                id_os,
            )
        elif folio_clean:
            rows = await db.fetch(
                """
                SELECT * FROM ordenes_respaldo_firmas
                WHERE folio_os = $1
                ORDER BY id DESC
                LIMIT 20
                """,
                folio_clean,
            )
        else:
            rows = await db.fetch(
                """
                SELECT * FROM ordenes_respaldo_firmas
                WHERE id_os = $1
                ORDER BY id DESC
                LIMIT 20
                """,
                id_os,
            )
    except Exception as exc:
        logger.debug("[BOVEDA] Error consultando ordenes_respaldo_firmas para %s: %s", folio_clean, exc)
        return None

    if not rows:
        return None

    out: dict[str, Any] = {
        "estado_en_respaldo": None,
        "firma_cliente_b64": None,
        "firma_tecnico_b64": None,
        "nombre_cliente_firma": None,
        "puesto_cliente_firma": None,
        "datos_tecnicos_json": None,
        "pdf_b64": None,
    }
    for r in rows:
        rd = dict(r)
        if not out["estado_en_respaldo"] and clean_non_empty_str(rd.get("estado_en_respaldo")):
            out["estado_en_respaldo"] = clean_non_empty_str(rd.get("estado_en_respaldo"))
        if not out["firma_cliente_b64"]:
            out["firma_cliente_b64"] = clean_non_empty_b64(rd.get("firma_cliente_b64"))
        if not out["firma_tecnico_b64"]:
            out["firma_tecnico_b64"] = clean_non_empty_b64(rd.get("firma_tecnico_b64"))
        if not out["nombre_cliente_firma"]:
            out["nombre_cliente_firma"] = clean_non_empty_str(rd.get("nombre_cliente_firma"))
        if not out["puesto_cliente_firma"]:
            out["puesto_cliente_firma"] = clean_non_empty_str(rd.get("puesto_cliente_firma"))
        if not out["datos_tecnicos_json"]:
            out["datos_tecnicos_json"] = clean_non_empty_json_text(rd.get("datos_tecnicos_json"))
        if not out["pdf_b64"]:
            out["pdf_b64"] = clean_non_empty_b64(rd.get("pdf_b64"))
    return out if any(out.values()) else None


def _decode_pdf_b64(raw_b64: Any) -> Optional[bytes]:
    s = clean_non_empty_b64(raw_b64)
    if not s:
        return None
    if "," in s and s.lower().startswith("data:"):
        s = s.split(",", 1)[1].strip()
    try:
        raw = base64.b64decode(s)
        if raw.startswith(b"%PDF") and len(raw) > 100:
            return raw
    except Exception:
        return None
    return None


def es_orden_fisica_escaneada(row_dict: Optional[dict[str, Any]], *, desde_adjunto: bool = False) -> bool:
    """
    True si la orden corresponde a un formato físico / impreso / escaneado.
    Los escaneos físicos jamás deben regenerarse ni alterarse en descarga.
    """
    if desde_adjunto:
        return True
    if not isinstance(row_dict, dict):
        return False
    dtj = _try_parse_json(row_dict.get("datos_tecnicos_json")) or {}
    for src in (row_dict, dtj):
        if not isinstance(src, dict):
            continue
        for k in ("es_fisica", "es_formato_fisico", "es_impresion_en_blanco"):
            val = src.get(k)
            if val is True or val == 1 or str(val).strip().lower() in ("1", "true", "si", "sí"):
                return True
        mod_raw = str(src.get("modalidad") or "").strip()
        if mod_raw:
            mod_norm = unicodedata.normalize("NFKD", mod_raw).encode("ascii", "ignore").decode().strip().lower()
            if mod_norm in ("fisico", "impresion", "blanco", "calca", "escaneado", "escaneo", "papel") or mod_norm.startswith("fisic") or mod_norm.startswith("escan"):
                return True
    return False


def _extract_pdf_text_lightweight(pdf_bytes: bytes) -> str:
    """Extrae texto legible de bytes PDF (PyMuPDF si disponible, fallback zlib)."""
    try:
        import fitz  # type: ignore
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        try:
            return "\n".join(page.get_text("text") or "" for page in doc)
        finally:
            doc.close()
    except Exception:
        pass

    chunks: list[str] = []
    for m in re.finditer(rb"stream\r?\n([\s\S]*?)\r?\nendstream", pdf_bytes):
        raw_chunk = m.group(1)
        try:
            text_chunk = zlib.decompress(raw_chunk).decode("latin-1", errors="ignore")
        except Exception:
            text_chunk = raw_chunk.decode("latin-1", errors="ignore")
        for lit in re.finditer(r"\(([^()\\]*(?:\\.[^()\\]*)*)\)", text_chunk):
            chunks.append(lit.group(1))
    return " ".join(chunks)


def pdf_tiene_pie_sustitucion_obsoleto(pdf_bytes: Optional[bytes]) -> bool:
    """
    Detecta PDFs digitales de sustitución generados con plantillas viejas donde
    la tabla `AGUA + PESAS` todavía imprimía `ERROR MÁX. INICIAL` / `ERROR MÁX. FINAL`
    en lugar de únicamente `ERROR MÁXIMO ENCONTRADO:`.
    """
    if not pdf_bytes or not isinstance(pdf_bytes, (bytes, bytearray)):
        return False
    raw = bytes(pdf_bytes)
    if not raw.startswith(b"%PDF"):
        return False

    txt = _extract_pdf_text_lightweight(raw)
    if not txt:
        return False
    txt_up = re.sub(r"\s+", " ", txt).upper()

    if "AGUA + PESAS" not in txt_up and "AGUA+PESAS" not in txt_up:
        return False

    has_single = ("ERROR MÁXIMO ENCONTRADO" in txt_up) or ("ERROR MAXIMO ENCONTRADO" in txt_up)
    n_ini = txt_up.count("ERROR MÁX. INICIAL") + txt_up.count("ERROR MAX. INICIAL")
    return (not has_single) or (n_ini >= 2)


def _build_os_data_for_regen(
    os_row: dict[str, Any],
    vault_backup: Optional[dict[str, Any]] = None,
) -> tuple[dict[str, Any], list[Any], list[Any], list[Any]]:
    merged = dict(os_row or {})
    if vault_backup:
        if not clean_non_empty_b64(merged.get("firma_cliente")) and not clean_non_empty_b64(merged.get("firma_cliente_b64")):
            if vault_backup.get("firma_cliente_b64"):
                merged["firma_cliente"] = vault_backup["firma_cliente_b64"]
                merged["firma_cliente_b64"] = vault_backup["firma_cliente_b64"]
        if not clean_non_empty_b64(merged.get("firma_tecnico")) and not clean_non_empty_b64(merged.get("firma_tecnico_b64")):
            if vault_backup.get("firma_tecnico_b64"):
                merged["firma_tecnico"] = vault_backup["firma_tecnico_b64"]
                merged["firma_tecnico_b64"] = vault_backup["firma_tecnico_b64"]
        if not clean_non_empty_str(merged.get("nombre_ing")) and vault_backup.get("nombre_cliente_firma"):
            merged["nombre_ing"] = vault_backup["nombre_cliente_firma"]
            merged["firma_cliente_nombre"] = vault_backup["nombre_cliente_firma"]
        if not clean_non_empty_str(merged.get("puesto_ing")) and vault_backup.get("puesto_cliente_firma"):
            merged["puesto_ing"] = vault_backup["puesto_cliente_firma"]
        merged["datos_tecnicos_json"] = merge_datos_json_never_wipe(
            merged.get("datos_tecnicos_json"),
            vault_backup.get("datos_tecnicos_json"),
        )

    rep: list[Any] = []
    exc: list[Any] = []
    exac: list[Any] = []
    dtj = _try_parse_json(merged.get("datos_tecnicos_json"))
    if isinstance(dtj, dict):
        for bool_k in (
            "aplica_cargas_sustitucion",
            "aplica_enlaces_sustitucion",
            "aplica_sustitucion",
            "usa_sustitucion",
            "es_sustitucion",
            "modo_sustitucion",
            "enlaces_sustitucion",
            "cargas_sustitucion",
            "es_enlace_sustitucion",
            "aplica_excentricidad",
            "es_multi_intervalo",
            "aplica_sustituto",
            "usa_sustituto",
            "tiene_sustituto",
            "servicio_j",
            "servicio_i",
            "servicio_a",
            "j_inicial",
            "i_inspeccion",
            "a_ajuste",
        ):
            if merged.get(bool_k) is None and dtj.get(bool_k) is not None:
                merged[bool_k] = dtj[bool_k]

        for key in (
            "partidas",
            "refacciones",
            "items",
            "celdas",
            "motivo_no_excentricidad",
            "excentricidad_icono",
            "excentricidad_otro_especificacion",
            "observaciones",
            "observaciones_tecnico",
            "observaciones_generales",
            "notas",
            "notas_remision",
            "comentarios",
            "texto_remision",
            "nombre_receptor",
            "puesto_receptor",
            "folio_rma",
            "dictamen",
            "numero_cca",
            "numero_dve",
            "hologramas",
            "unidad_medida",
            "unidad",
            "capacidad_maxima",
            "division_minima",
            "intervalos",
            "intervalos_json",
            "tipo_instrumento",
            "tipo_instrumento_otro",
            "marca",
            "modelo",
            "ns",
            "ubicacion",
            "id_equipo",
            "alcance_medicion",
            "modelo_indicador",
            "ns_indicador",
            "marca_indicador",
            "num_enlaces_sustitucion",
            "num_enlaces",
            "sustitutos",
            "elementos_sustitucion",
            "peso_sustituto",
            "geometria_plataforma",
            "geometria_excentricidad",
            "geometria_puntos",
            "excentricidad_secciones",
            "num_secciones",
            "secciones_camionera",
            "clase_exactitud",
            "tipo_servicio",
            "tipo_servicio_nombre",
            "valor_repetibilidad",
            "carga_excentricidad",
            "funcionamiento",
            "puntos_apoyo",
            "modalidad",
            "fecha_servicio",
            "fecha_conclusion",
            "firmado_at",
            "fecha_servicio_origen",
            "fecha_servicio_ajustada_por",
            "fecha_servicio_ajustada_at",
            "fecha_servicio_motivo_ajuste",
            "fecha",
            "nombre_ing",
            "puesto_ing",
            "nombre_cliente_firma",
            "puesto_cliente_firma",
            "firma_cliente_nombre",
            "tecnico_nombre",
            "tipo_linealidad",
            "tipo_exactitud",
            "formato_linealidad",
            "modo_linealidad",
            "osoi_digital",
            "osocs_digital",
            "osocc_digital",
            "indicadores",
            "cajas_sumadoras",
            "cantidad_indicadores",
            "cantidad_cajas",
            "origen",
            "observaciones_generales",
            "observaciones_diagnostico",
            "referencia",
            "orden_referencia",
            "cliente_destino",
            "destino_celda",
            "celdas",
            "celdas_json",
            "cantidad_celdas",
            "firma_tecnico_base64",
            "firma_cliente_base64",
        ):
            if merged.get(key) in (None, "", []) and dtj.get(key) not in (None, "", []):
                merged[key] = dtj[key]
        if isinstance(dtj.get("repetibilidad"), list):
            rep = list(dtj["repetibilidad"])
        for exc_k in ("excentricidad", "exc_rows"):
            cand_exc = dtj.get(exc_k)
            if isinstance(cand_exc, list) and cand_exc:
                exc = list(cand_exc)
                break
        for ex_k in (
            "exactitud_sustitucion",
            "cargas_sustitucion",
            "sustitucion",
            "enlaces_sustitucion",
            "exactitud",
            "linealidad",
            "puntos_exactitud",
        ):
            cand_ex = dtj.get(ex_k)
            if isinstance(cand_ex, list) and cand_ex:
                exac = list(cand_ex)
                break
        if not clean_non_empty_b64(merged.get("firma_cliente")) and clean_non_empty_b64(dtj.get("firma_cliente_b64") or dtj.get("firma_cliente")):
            fc = clean_non_empty_b64(dtj.get("firma_cliente_b64") or dtj.get("firma_cliente"))
            merged["firma_cliente"] = fc
            merged["firma_cliente_b64"] = fc
        if not clean_non_empty_b64(merged.get("firma_tecnico")) and clean_non_empty_b64(dtj.get("firma_tecnico_b64") or dtj.get("firma_tecnico")):
            ft = clean_non_empty_b64(dtj.get("firma_tecnico_b64") or dtj.get("firma_tecnico"))
            merged["firma_tecnico"] = ft
            merged["firma_tecnico_b64"] = ft

    if not clean_non_empty_b64(merged.get("firma_tecnico")) and not clean_non_empty_b64(merged.get("firma_tecnico_b64")):
        ft_cat = clean_non_empty_b64(merged.get("tecnico_firma_catalogo"))
        if ft_cat:
            merged["firma_tecnico"] = ft_cat
            merged["firma_tecnico_b64"] = ft_cat

    if not clean_non_empty_str(merged.get("cliente")) and clean_non_empty_str(merged.get("cliente_razon")):
        merged["cliente"] = merged["cliente_razon"]
    if not clean_non_empty_str(merged.get("direccion")) and clean_non_empty_str(merged.get("sucursal_direccion")):
        merged["direccion"] = merged["sucursal_direccion"]
    if not clean_non_empty_str(merged.get("sucursal")) and clean_non_empty_str(merged.get("sucursal_direccion")):
        merged["sucursal"] = merged["sucursal_direccion"]
    if not clean_non_empty_str(merged.get("tipo_servicio")) and clean_non_empty_str(merged.get("tipo_servicio_nombre")):
        merged["tipo_servicio"] = merged["tipo_servicio_nombre"]
    if not clean_non_empty_str(merged.get("tipo_instrumento")) and clean_non_empty_str(merged.get("tipo_instrumento_nombre")):
        merged["tipo_instrumento"] = merged["tipo_instrumento_nombre"]
    if not clean_non_empty_str(merged.get("nombre_ing")) and clean_non_empty_str(merged.get("nombre_cliente_firma") or merged.get("firma_cliente_nombre") or merged.get("nombre_receptor")):
        nom_c = clean_non_empty_str(merged.get("nombre_cliente_firma") or merged.get("firma_cliente_nombre") or merged.get("nombre_receptor"))
        merged["nombre_ing"] = nom_c
        merged["firma_cliente_nombre"] = nom_c
    if not clean_non_empty_str(merged.get("puesto_ing")) and clean_non_empty_str(merged.get("puesto_cliente_firma") or merged.get("puesto_receptor")):
        merged["puesto_ing"] = merged.get("puesto_cliente_firma") or merged.get("puesto_receptor")
    if merged.get("div_minima") in (None, "") and merged.get("division_minima") not in (None, ""):
        merged["div_minima"] = merged["division_minima"]
    if merged.get("alcance_max") in (None, "") and merged.get("capacidad_maxima") not in (None, ""):
        merged["alcance_max"] = merged["capacidad_maxima"]

    _fol_chk = clean_non_empty_str(merged.get("folio_os") or merged.get("folio") or merged.get("folio_rma")).upper()
    if _fol_chk.startswith(("RMA-", "ENT-RMA-")) or str(merged.get("tipo_documento") or "").strip().upper() == "RMA":
        try:
            from services.rma_utils import normalizar_datos_rma
            _rma_norm = normalizar_datos_rma(merged)
            if _rma_norm.get("observaciones"):
                merged["observaciones"] = _rma_norm["observaciones"]
            if _rma_norm.get("partidas"):
                merged["partidas"] = _rma_norm["partidas"]
                merged["refacciones"] = _rma_norm["refacciones"]
                merged["items"] = _rma_norm["items"]
            if _rma_norm.get("nombre_receptor") and not clean_non_empty_str(merged.get("nombre_receptor")):
                merged["nombre_receptor"] = _rma_norm["nombre_receptor"]
            if _rma_norm.get("puesto_receptor") and not clean_non_empty_str(merged.get("puesto_receptor")):
                merged["puesto_receptor"] = _rma_norm["puesto_receptor"]
            merged["folio_rma"] = clean_non_empty_str(merged.get("folio_rma") or merged.get("folio_os") or merged.get("folio"))
        except Exception:
            pass

    return merged, rep, exc, exac


def regenerar_pdf_en_memoria_solo_lectura(
    os_row: dict[str, Any],
    *,
    rep: Optional[list[Any]] = None,
    exc: Optional[list[Any]] = None,
    exac: Optional[list[Any]] = None,
    vault_backup: Optional[dict[str, Any]] = None,
    ignorar_pdf_cacheado: bool = False,
) -> Optional[bytes]:
    """
    Reconstruye los bytes de un PDF en un directorio temporal en memoria SIN ejecutar
    ningún UPDATE/INSERT en la BD. Prioriza `pdf_b64` (fila o bóveda) salvo que
    `ignorar_pdf_cacheado=True` y regenera con los generadores oficiales de ReportLab
    conservando las firmas intactas.
    """
    if not isinstance(os_row, dict):
        return None

    if not ignorar_pdf_cacheado:
        for candidate_b64 in (
            os_row.get("pdf_b64"),
            os_row.get("pdf_base64"),
            (vault_backup or {}).get("pdf_b64"),
        ):
            raw = _decode_pdf_b64(candidate_b64)
            if raw:
                return raw

    merged, dt_rep, dt_exc, dt_exac = _build_os_data_for_regen(os_row, vault_backup=vault_backup)
    rep_use = list(rep) if rep else dt_rep
    _geo_r = str(merged.get("geometria_excentricidad") or merged.get("geometria_plataforma") or merged.get("geometria_puntos") or "").lower()
    _ti_r = str(merged.get("tipo_instrumento") or "").lower()
    _is_cam_r = any(k in _geo_r or k in _ti_r for k in ("camion", "ferro", "puente"))
    _n_sec_r = None
    for _sk in ("excentricidad_secciones", "num_secciones", "secciones_camionera"):
        try:
            _sv = int(merged.get(_sk) or 0)
            if _sv >= 2:
                _n_sec_r = _sv
                break
        except (TypeError, ValueError):
            pass
    if dt_exc and _is_cam_r and _n_sec_r and len(dt_exc) == _n_sec_r:
        exc_use = list(dt_exc)
    else:
        exc_use = list(exc) if exc else dt_exc
    if _is_cam_r and _n_sec_r and len(exc_use) > _n_sec_r:
        exc_use = exc_use[:_n_sec_r]
    try:
        from services.os_pdf_generator import _fila_tiene_sustitucion
    except Exception:
        def _fila_tiene_sustitucion(rows): return False  # type: ignore

    if dt_exac and (_fila_tiene_sustitucion(dt_exac) and not _fila_tiene_sustitucion(exac)):
        exac_use = list(dt_exac)
    else:
        exac_use = list(exac) if exac else dt_exac

    folio = clean_non_empty_str(merged.get("folio_os") or merged.get("folio")) or "OS-SIN-FOLIO"
    folio_up = folio.upper()
    folio_base = folio_up[4:] if folio_up.startswith("ENT-") else folio_up
    tipo_doc = str(merged.get("tipo_documento") or "").strip().upper()
    tiene_firmas = bool(
        clean_non_empty_b64(merged.get("firma_cliente") or merged.get("firma_cliente_b64") or merged.get("firma_cliente_base64"))
        or clean_non_empty_b64(merged.get("firma_tecnico") or merged.get("firma_tecnico_b64") or merged.get("firma_tecnico_base64"))
        or es_estado_cerrado_o_firmado(merged.get("estado"), merged.get("estatus"), None, merged.get("firmado_at"))
    )

    if not merged.get("modalidad") and tiene_firmas and not es_orden_fisica_escaneada(merged):
        merged["modalidad"] = "Digital"

    with tempfile.TemporaryDirectory(prefix="pesa_ro_pdf_") as tmpdir:
        from services.folio_2027_service import sanitizar_folio_archivo
        out_path = os.path.join(tmpdir, f"{sanitizar_folio_archivo(folio) or 'OS-SIN-FOLIO'}.pdf")
        try:
            gen_path: Optional[str] = None
            if folio_base.startswith("LP-"):
                from services.lp_pdf_generator import LPPdfGenerator
                gen_path = LPPdfGenerator().generate(os_data=merged, output_path=out_path, force=True)
            elif folio_base.startswith("RMA-"):
                from services.rma_pdf_generator import RmaPdfGenerator
                gen_path = RmaPdfGenerator().generate(rma_data=merged, output_path=out_path, force=True)
            elif folio_base.startswith("RE-"):
                from services.re_pdf_generator import RePdfGenerator
                gen_path = RePdfGenerator().generate(os_data=merged, output_path=out_path, force=True, digital=tiene_firmas)
            elif folio_base.startswith("LV-"):
                from services.lv_pdf_generator import LvPdfGenerator
                gen_path = LvPdfGenerator().generate(os_data=merged, output_path=out_path, force=True)
            elif folio_base.startswith("OSOI-") or tipo_doc == "OSOI":
                from services.osoi_pdf_generator import osoi_pdf_generator
                gen_path = osoi_pdf_generator.generate(os_data=merged, output_path=out_path, force=True, digital=tiene_firmas if tiene_firmas else None)
            elif folio_base.startswith("OSOCS-") or tipo_doc == "OSOCS":
                from services.osocs_pdf_generator import osocs_pdf_generator
                gen_path = osocs_pdf_generator.generate(os_data=merged, output_path=out_path, force=True, digital=tiene_firmas if tiene_firmas else None)
            elif folio_base.startswith("OSOCC-") or tipo_doc == "OSOCC":
                from services.os_pdf_generator import osocc_pdf_generator
                gen_path = osocc_pdf_generator.generate(os_data=merged, output_path=out_path, force=True)
            elif folio_base.startswith("OSOB-") or tipo_doc == "OSOB":
                from services.os_pdf_generator import osob_pdf_generator
                gen_path = osob_pdf_generator.generate(os_data=merged, output_path=out_path, force=True, digital=tiene_firmas)
            else:
                from services.os_pdf_generator import os_pdf_generator
                gen_path = os_pdf_generator.generate_os_pdf(
                    os_data=merged,
                    repetibilidad=rep_use,
                    excentricidad=exc_use,
                    exactitud=exac_use,
                    output_path=out_path,
                    tecnico_nombre=clean_non_empty_str(merged.get("tecnico_nombre") or merged.get("tecnico")),
                    firma_tecnico_b64=clean_non_empty_b64(merged.get("firma_tecnico") or merged.get("firma_tecnico_b64")),
                    digital=tiene_firmas,
                    force=True,
                )

            p = Path(gen_path or out_path)
            if p.exists() and p.is_file():
                data = p.read_bytes()
                if data.startswith(b"%PDF") and len(data) > 100:
                    return data
        except Exception as exc_gen:
            logger.warning("[PDF READONLY] Error regenerando %s en memoria: %s", folio, exc_gen, exc_info=True)
    return None


async def resolver_pdf_os_digital_vigente(
    db: Any,
    row_dict: dict[str, Any],
    pdf_bytes_actual: Optional[bytes],
    *,
    actual_folio: Optional[str] = None,
    vault_backup: Optional[dict[str, Any]] = None,
    desde_adjunto: bool = False,
    force_regenerate: bool = False,
) -> tuple[Optional[bytes], str]:
    """
    Devuelve los bytes vigentes del PDF en 100% SOLO LECTURA (sin escribir en PostgreSQL):
      - Si es orden física / escaneada: devuelve `pdf_bytes_actual` intacto (`physical-original`).
      - Si es orden OS digital cuyo PDF guardado corresponde a plantilla vieja de sustitución
        (con `ERROR MÁX. INICIAL` / `ERROR MÁX. FINAL` debajo de `AGUA + PESAS`), regenera en
        memoria con la plantilla vigente (`ERROR MÁXIMO ENCONTRADO:`) conservando 100% las firmas
        del técnico y del cliente desde PostgreSQL + bóveda + catálogo de técnicos.
    """
    folio = clean_non_empty_str(actual_folio or row_dict.get("folio_os") or row_dict.get("folio")) or ""
    if es_orden_fisica_escaneada(row_dict, desde_adjunto=desde_adjunto):
        return pdf_bytes_actual, "physical-original"

    folio_up = folio.upper()
    folio_base = folio_up[4:] if folio_up.startswith("ENT-") else folio_up
    if not folio_base.startswith("OS-") or folio_base.startswith(("OSOCC-", "OSOB-", "OSOI-", "OSOCS-")):
        if not force_regenerate:
            return pdf_bytes_actual, "cached"

    try:
        from services.os_pdf_generator import es_linealidad_sustitucion
    except Exception:
        def es_linealidad_sustitucion(_d, exactitud_rows=None): return False  # type: ignore

    is_standard_os = folio_base.startswith("OS-") and not folio_base.startswith(("OSOCC-", "OSOB-", "OSOI-", "OSOCS-"))
    obs_sust = pdf_tiene_pie_sustitucion_obsoleto(pdf_bytes_actual) if is_standard_os else False
    es_sust_row = es_linealidad_sustitucion(row_dict) if is_standard_os else False
    has_single_ok = False
    if pdf_bytes_actual and es_sust_row and not obs_sust:
        txt_chk = re.sub(r"\s+", " ", _extract_pdf_text_lightweight(bytes(pdf_bytes_actual))).upper()
        has_single_ok = ("ERROR MÁXIMO ENCONTRADO" in txt_chk) or ("ERROR MAXIMO ENCONTRADO" in txt_chk)

    necesita_regen = bool(
        force_regenerate
        or pdf_bytes_actual is None
        or obs_sust
        or (es_sust_row and not has_single_ok)
    )
    if not necesita_regen:
        return pdf_bytes_actual, "cached"

    full_dict = dict(row_dict or {})
    os_id = full_dict.get("id")
    if db is not None and (os_id is not None or folio):
        full_row = None
        try:
            if os_id is not None:
                full_row = await db.fetchrow(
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
                    WHERE o.id = $1
                    """,
                    os_id,
                )
            elif folio:
                full_row = await db.fetchrow(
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
                    LIMIT 1
                    """,
                    folio,
                )
        except Exception:
            try:
                if os_id is not None:
                    full_row = await db.fetchrow("SELECT * FROM ordenes_servicio WHERE id = $1", os_id)
                elif folio:
                    full_row = await db.fetchrow(
                        "SELECT * FROM ordenes_servicio WHERE UPPER(TRIM(folio_os)) = UPPER(TRIM($1)) LIMIT 1",
                        folio,
                    )
            except Exception:
                full_row = None

        if full_row is not None:
            for k, v in dict(full_row).items():
                if v not in (None, ""):
                    full_dict[k] = v
                elif k not in full_dict:
                    full_dict[k] = v
            os_id = full_dict.get("id") or os_id

    if es_orden_fisica_escaneada(full_dict, desde_adjunto=desde_adjunto):
        return pdf_bytes_actual, "physical-original"

    vb = vault_backup
    if vb is None and db is not None and (os_id is not None or folio):
        vb = await recuperar_respaldo_desde_boveda(db, folio, os_id)

    rep_ro, exc_ro, exac_ro = [], [], []
    if db is not None and os_id is not None:
        try:
            rep_ro = [dict(x) for x in await db.fetch("SELECT * FROM det_repetibilidad WHERE id_os = $1 ORDER BY posicion_id", os_id)]
            exc_ro = [dict(x) for x in await db.fetch("SELECT * FROM det_excentricidad WHERE id_os = $1 ORDER BY posicion_id", os_id)]
            exac_ro = [dict(x) for x in await db.fetch("SELECT * FROM det_exactitud WHERE id_os = $1 ORDER BY punto_id", os_id)]
        except Exception:
            pass

    merged_chk, dt_rep_chk, _dt_exc_chk, dt_exac_chk = _build_os_data_for_regen(full_dict, vault_backup=vb)
    tiene_mediciones = bool(rep_ro or exac_ro or dt_rep_chk or dt_exac_chk)
    if pdf_bytes_actual and not force_regenerate and not tiene_mediciones:
        return pdf_bytes_actual, "cached-no-structured-rows"

    if pdf_bytes_actual and not force_regenerate:
        # Confirmar que realmente es sustitución antes de reemplazar PDF digital existente
        if not (obs_sust or es_linealidad_sustitucion(merged_chk, dt_exac_chk or exac_ro)):
            return pdf_bytes_actual, "cached"

    regen_bytes = regenerar_pdf_en_memoria_solo_lectura(
        full_dict,
        rep=rep_ro,
        exc=exc_ro,
        exac=exac_ro,
        vault_backup=vb,
        ignorar_pdf_cacheado=True,
    )
    if regen_bytes and regen_bytes.startswith(b"%PDF") and len(regen_bytes) > 1000:
        logger.info("[PDF READONLY] PDF digital %s regenerado en memoria con plantilla vigente (%d bytes)", folio, len(regen_bytes))
        return regen_bytes, "regenerated-readonly-template"
    return pdf_bytes_actual, "cached-fallback"
