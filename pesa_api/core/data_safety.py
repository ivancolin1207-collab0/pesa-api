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
import sys
import tempfile
from pathlib import Path
from typing import Any, Optional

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
        for k, v in inc_parsed.items():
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
        for key in (
            "partidas",
            "celdas",
            "motivo_no_excentricidad",
            "excentricidad_icono",
            "excentricidad_otro_especificacion",
            "observaciones",
            "dictamen",
            "numero_cca",
            "numero_dve",
            "hologramas",
            "unidad_medida",
            "unidad",
            "capacidad_maxima",
            "division_minima",
            "tipo_instrumento",
            "marca",
            "modelo",
            "ns",
            "ubicacion",
            "id_equipo",
            "alcance_medicion",
            "modelo_indicador",
            "ns_indicador",
            "marca_indicador",
        ):
            if not clean_non_empty_str(merged.get(key)) and dtj.get(key) not in (None, "", []):
                merged[key] = dtj[key]
        if isinstance(dtj.get("repetibilidad"), list):
            rep = list(dtj["repetibilidad"])
        if isinstance(dtj.get("excentricidad"), list):
            exc = list(dtj["excentricidad"])
        if isinstance(dtj.get("exactitud"), list) or isinstance(dtj.get("linealidad"), list):
            exac = list(dtj.get("exactitud") or dtj.get("linealidad") or [])
        if not clean_non_empty_b64(merged.get("firma_cliente")) and clean_non_empty_b64(dtj.get("firma_cliente_b64") or dtj.get("firma_cliente")):
            fc = clean_non_empty_b64(dtj.get("firma_cliente_b64") or dtj.get("firma_cliente"))
            merged["firma_cliente"] = fc
            merged["firma_cliente_b64"] = fc
        if not clean_non_empty_b64(merged.get("firma_tecnico")) and clean_non_empty_b64(dtj.get("firma_tecnico_b64") or dtj.get("firma_tecnico")):
            ft = clean_non_empty_b64(dtj.get("firma_tecnico_b64") or dtj.get("firma_tecnico"))
            merged["firma_tecnico"] = ft
            merged["firma_tecnico_b64"] = ft

    if not clean_non_empty_str(merged.get("cliente")) and clean_non_empty_str(merged.get("cliente_razon")):
        merged["cliente"] = merged["cliente_razon"]
    if not clean_non_empty_str(merged.get("direccion")) and clean_non_empty_str(merged.get("sucursal_direccion")):
        merged["direccion"] = merged["sucursal_direccion"]
    if merged.get("div_minima") in (None, "") and merged.get("division_minima") not in (None, ""):
        merged["div_minima"] = merged["division_minima"]
    if merged.get("alcance_max") in (None, "") and merged.get("capacidad_maxima") not in (None, ""):
        merged["alcance_max"] = merged["capacidad_maxima"]

    return merged, rep, exc, exac


def regenerar_pdf_en_memoria_solo_lectura(
    os_row: dict[str, Any],
    *,
    rep: Optional[list[Any]] = None,
    exc: Optional[list[Any]] = None,
    exac: Optional[list[Any]] = None,
    vault_backup: Optional[dict[str, Any]] = None,
) -> Optional[bytes]:
    """
    Reconstruye los bytes de un PDF en un directorio temporal en memoria SIN ejecutar
    ningún UPDATE/INSERT en la BD. Prioriza `pdf_b64` (fila o bóveda) y, si falta,
    regenera con los generadores oficiales de ReportLab usando los datos + firmas.
    """
    if not isinstance(os_row, dict):
        return None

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
    exc_use = list(exc) if exc else dt_exc
    exac_use = list(exac) if exac else dt_exac

    folio = clean_non_empty_str(merged.get("folio_os") or merged.get("folio")) or "OS-SIN-FOLIO"
    folio_up = folio.upper()
    tipo_doc = str(merged.get("tipo_documento") or "").strip().upper()
    tiene_firmas = bool(
        clean_non_empty_b64(merged.get("firma_cliente") or merged.get("firma_cliente_b64"))
        or clean_non_empty_b64(merged.get("firma_tecnico") or merged.get("firma_tecnico_b64"))
        or es_estado_cerrado_o_firmado(merged.get("estado"), merged.get("estatus"), None, merged.get("firmado_at"))
    )

    with tempfile.TemporaryDirectory(prefix="pesa_ro_pdf_") as tmpdir:
        out_path = os.path.join(tmpdir, f"{folio}.pdf")
        try:
            gen_path: Optional[str] = None
            if folio_up.startswith("LP-"):
                from services.lp_pdf_generator import LPPdfGenerator
                gen_path = LPPdfGenerator().generate(os_data=merged, output_path=out_path, force=True)
            elif folio_up.startswith("RMA-"):
                from services.rma_pdf_generator import RmaPdfGenerator
                gen_path = RmaPdfGenerator().generate(os_data=merged, output_path=out_path, force=True)
            elif folio_up.startswith("RE-"):
                from services.re_pdf_generator import RePdfGenerator
                gen_path = RePdfGenerator().generate(os_data=merged, output_path=out_path, force=True, digital=tiene_firmas)
            elif folio_up.startswith("LV-"):
                from services.lv_pdf_generator import LvPdfGenerator
                gen_path = LvPdfGenerator().generate(os_data=merged, output_path=out_path, force=True)
            elif folio_up.startswith("OSOCC-") or tipo_doc == "OSOCC":
                from services.os_pdf_generator import osocc_pdf_generator
                gen_path = osocc_pdf_generator.generate(os_data=merged, output_path=out_path, force=True)
            elif folio_up.startswith("OSOB-") or tipo_doc == "OSOB":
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
