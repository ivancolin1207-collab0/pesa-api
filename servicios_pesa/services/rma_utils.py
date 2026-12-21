"""
Normalización canónica y blindaje anti-borrado (NEVER-WIPE) para Remisiones de Material (RMA).
Usado por Backend FastAPI (`pesa_api`), Desktop Windows (`servicios_pesa`) y generadores PDF.
"""
from __future__ import annotations

import json
from typing import Any, Optional

OBSERVACION_KEYS: tuple[str, ...] = (
    "observaciones",
    "observaciones_tecnico",
    "observaciones_generales",
    "notas",
    "notas_remision",
    "comentarios",
    "texto_remision",
    "obs",
)

PARTIDA_CONTAINER_KEYS: tuple[str, ...] = (
    "partidas",
    "partidas_json",
    "materiales",
    "refacciones",
    "items",
)

_RECEPTOR_NOMBRE_KEYS: tuple[str, ...] = (
    "nombre_receptor",
    "firma_cliente_nombre",
    "nombre_cliente_firma",
    "nombre_ing",
)

_RECEPTOR_PUESTO_KEYS: tuple[str, ...] = (
    "puesto_receptor",
    "puesto_cliente",
)


def parse_datos_json_dict(raw: Any) -> dict[str, Any]:
    """Convierte datos_tecnicos_json / datos_json (dict, str o None) a dict seguro."""
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str):
        txt = raw.strip()
        if not txt:
            return {}
        try:
            parsed = json.loads(txt)
            if isinstance(parsed, dict):
                return dict(parsed)
        except Exception:
            return {}
    return {}


def normalizar_partidas_rma(raw: Any) -> list[dict[str, str]]:
    """
    Normaliza partidas de RMA aceptando list, JSON string o dict con alias
    (`partidas`, `partidas_json`, `materiales`, `refacciones`, `items`).

    Conserva toda fila que tenga al menos UN dato útil (`descripcion`,
    `no_parte`/`parte`/`numero_parte` o `serie`/`num_serie`/`no_serie`) para
    evitar descartar materiales capturados solo con número de serie.
    """
    seq: Any = raw
    if isinstance(seq, str):
        txt = seq.strip()
        if not txt:
            return []
        try:
            seq = json.loads(txt)
        except Exception:
            return []

    if isinstance(seq, dict):
        extracted = None
        for k in PARTIDA_CONTAINER_KEYS:
            v = seq.get(k)
            if v:
                extracted = v
                break
        if extracted is not None:
            return normalizar_partidas_rma(extracted)
        seq = [seq]

    if not isinstance(seq, list):
        return []

    out: list[dict[str, str]] = []
    for item in seq:
        if not isinstance(item, dict):
            continue
        desc = str(
            item.get("descripcion")
            or item.get("desc")
            or item.get("nombre")
            or item.get("concepto")
            or ""
        ).strip()
        parte = str(
            item.get("no_parte")
            or item.get("numero_parte")
            or item.get("parte")
            or item.get("num_parte")
            or item.get("codigo")
            or ""
        ).strip()
        serie = str(
            item.get("serie")
            or item.get("num_serie")
            or item.get("no_serie")
            or item.get("numero_serie")
            or item.get("series")
            or ""
        ).strip()

        # Ignorar filas de plantilla sin capturar y limpiar placeholders
        if desc.lower() in ("descripción del material", "descripcion del material") and (
            not parte or parte.lower() == "rl-000"
        ) and not serie:
            continue
        if serie.lower() in ("n° serie (opcional)", "no_serie"):
            serie = ""

        # Conservar si al menos uno de desc, no_parte o serie tiene contenido real
        if not (desc or parte or serie):
            continue

        cant = str(
            item.get("cantidad")
            or item.get("qty")
            or item.get("cant")
            or "1"
        ).strip() or "1"
        unidad = str(
            item.get("unidad")
            or item.get("um")
            or item.get("unit")
            or "PZA"
        ).strip() or "PZA"

        out.append(
            {
                "cantidad": cant,
                "unidad": unidad,
                "no_parte": parte,
                "parte": parte,
                "numero_parte": parte,
                "descripcion": desc,
                "serie": serie,
                "num_serie": serie,
                "no_serie": serie,
            }
        )
    return out


def _clean_text(val: Any) -> str:
    if val is None:
        return ""
    s = str(val).strip()
    if s.lower() in ("none", "null"):
        return ""
    return s


def resolver_observaciones_rma(*fuentes: Any) -> str:
    """
    Resuelve observaciones de RMA inspeccionando claves alias en raíz y dentro
    de `datos_tecnicos_json` / `datos_json` en cada fuente en orden de prioridad.
    Preserva saltos de línea internos.
    """
    for src in fuentes:
        if not isinstance(src, dict):
            continue
        for k in OBSERVACION_KEYS:
            txt = _clean_text(src.get(k))
            if txt:
                return txt
        for dt_key in ("datos_tecnicos_json", "datos_json", "datos_captura"):
            dt = parse_datos_json_dict(src.get(dt_key))
            if dt:
                for k in OBSERVACION_KEYS:
                    txt = _clean_text(dt.get(k))
                    if txt:
                        return txt
    return ""


def extraer_partidas_rma(*fuentes: Any) -> list[dict[str, str]]:
    """
    Extrae el primer conjunto no vacío de partidas normalizadas desde raíz o
    desde `datos_tecnicos_json` / `datos_json` en las fuentes indicadas.
    """
    for src in fuentes:
        if not isinstance(src, dict):
            continue
        for k in PARTIDA_CONTAINER_KEYS:
            if k in src and src.get(k) not in (None, "", []):
                parsed = normalizar_partidas_rma(src.get(k))
                if parsed:
                    return parsed
        for dt_key in ("datos_tecnicos_json", "datos_json", "datos_captura"):
            dt = parse_datos_json_dict(src.get(dt_key))
            if dt:
                for k in PARTIDA_CONTAINER_KEYS:
                    if k in dt and dt.get(k) not in (None, "", []):
                        parsed = normalizar_partidas_rma(dt.get(k))
                        if parsed:
                            return parsed
    return []


def _resolver_campo_texto(claves: tuple[str, ...], *fuentes: Any) -> str:
    for src in fuentes:
        if not isinstance(src, dict):
            continue
        for k in claves:
            txt = _clean_text(src.get(k))
            if txt:
                return txt
        for dt_key in ("datos_tecnicos_json", "datos_json", "datos_captura"):
            dt = parse_datos_json_dict(src.get(dt_key))
            if dt:
                for k in claves:
                    txt = _clean_text(dt.get(k))
                    if txt:
                        return txt
    return ""


def normalizar_datos_rma(
    payload: Optional[dict[str, Any]],
    existente: Optional[dict[str, Any]] = None,
    permitir_limpiar_partidas: bool = False,
    permitir_limpiar_observaciones: bool = False,
) -> dict[str, Any]:
    """
    Consolida todos los alias de RMA (`observaciones`, `partidas`/`refacciones`/`items`,
    `datos_tecnicos_json`, `nombre_receptor`, `puesto_receptor`) y aplica blindaje
    NEVER-WIPE sobre `existente` para que valores vacíos nunca borren datos previos.
    """
    p_dict = dict(payload or {})
    e_dict = dict(existente or {})

    obs_new = resolver_observaciones_rma(p_dict)
    obs_old = resolver_observaciones_rma(e_dict)
    if obs_new:
        obs_final = obs_new
    elif permitir_limpiar_observaciones and any(k in p_dict for k in OBSERVACION_KEYS):
        obs_final = ""
    else:
        obs_final = obs_old

    partidas_new = extraer_partidas_rma(p_dict)
    partidas_old = extraer_partidas_rma(e_dict)
    if partidas_new:
        partidas_final = partidas_new
    elif permitir_limpiar_partidas and any(k in p_dict for k in PARTIDA_CONTAINER_KEYS):
        partidas_final = []
    else:
        partidas_final = partidas_old

    nombre_rec = _resolver_campo_texto(_RECEPTOR_NOMBRE_KEYS, p_dict, e_dict)
    puesto_rec = _resolver_campo_texto(_RECEPTOR_PUESTO_KEYS, p_dict, e_dict)

    dt_old = parse_datos_json_dict(
        e_dict.get("datos_tecnicos_json") or e_dict.get("datos_json")
    )
    dt_new = parse_datos_json_dict(
        p_dict.get("datos_tecnicos_json") or p_dict.get("datos_json")
    )
    dt_merged: dict[str, Any] = dict(dt_old)
    for k, v in dt_new.items():
        if v is None:
            continue
        if isinstance(v, str) and not v.strip() and k in dt_old and str(dt_old[k] or "").strip():
            continue
        if isinstance(v, list) and not v and k in dt_old and dt_old[k]:
            continue
        dt_merged[k] = v

    # Espejo canónico en datos_tecnicos_json
    if obs_final or permitir_limpiar_observaciones:
        dt_merged["observaciones"] = obs_final
        if obs_final:
            dt_merged["observaciones_tecnico"] = obs_final
        else:
            dt_merged.pop("observaciones_tecnico", None)

    dt_merged["partidas"] = list(partidas_final)
    dt_merged["refacciones"] = list(partidas_final)
    dt_merged["items"] = list(partidas_final)
    if nombre_rec:
        dt_merged["nombre_receptor"] = nombre_rec
    if puesto_rec:
        dt_merged["puesto_receptor"] = puesto_rec

    return {
        "observaciones": obs_final,
        "partidas": list(partidas_final),
        "refacciones": list(partidas_final),
        "items": list(partidas_final),
        "datos_tecnicos_json": dt_merged,
        "nombre_receptor": nombre_rec,
        "puesto_receptor": puesto_rec,
    }
