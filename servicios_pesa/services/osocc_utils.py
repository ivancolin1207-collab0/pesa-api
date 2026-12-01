"""
osocc_utils.py — Helpers canónicos para el formato multi-celda OSOCC (1..50 celdas en 1 folio/PDF).

Mantiene 100% de retrocompatibilidad con registros unitarios previos (N = 1 sin lista ``celdas``).
Comparte la definición exacta de los 12 parámetros eléctricos con Flutter (`osocc_helper.dart`).
"""
from __future__ import annotations

import copy
import json
from typing import Any

MAX_CELDAS_OSOCC = 50
MIN_CELDAS_OSOCC = 1

OSOCC_PARAMETROS_ELECTRICOS: list[dict[str, str]] = [
    {"num": "1", "key_py": "exc_pos_exc_neg", "key_dart": "exc_pos_exc_neg", "label": "Excitación Exc+ / Exc-", "unidad": "Ohms"},
    {"num": "2", "key_py": "sig_pos_sig_neg", "key_dart": "sig_pos_sig_neg", "label": "Resistencia Sig+ / Sig-", "unidad": "Ohms"},
    {"num": "3", "key_py": "exc_pos_sig_pos", "key_dart": "exc_pos_sig_pos", "label": "Resistencia Exc+ / Sig+", "unidad": "Ohms"},
    {"num": "4", "key_py": "exc_pos_sig_neg", "key_dart": "exc_pos_sig_neg", "label": "Resistencia Exc+ / Sig-", "unidad": "Ohms"},
    {"num": "5", "key_py": "exc_neg_sig_pos", "key_dart": "exc_neg_sig_pos", "label": "Resistencia Exc- / Sig+", "unidad": "Ohms"},
    {"num": "6", "key_py": "exc_neg_sig_neg", "key_dart": "exc_neg_sig_neg", "label": "Resistencia Exc- / Sig-", "unidad": "Ohms"},
    {"num": "7", "key_py": "sig_neg_exc_pos", "key_dart": "sig_neg_mas_exc_pos", "label": "Resistencia Sig- + Exc+", "unidad": "Ohms"},
    {"num": "8", "key_py": "sig_neg_exc_neg", "key_dart": "sig_neg_mas_exc_neg", "label": "Resistencia Sig- + Exc-", "unidad": "Ohms"},
    {"num": "9", "key_py": "exc_ambos_sig_pos", "key_dart": "exc_neg_pos_sig_pos", "label": "Resistencia Exc-+ / Sig+", "unidad": "Ohms"},
    {"num": "10", "key_py": "exc_ambos_sig_neg", "key_dart": "exc_neg_pos_sig_neg", "label": "Resistencia Exc-+ / Sig-", "unidad": "Ohms"},
    {"num": "11", "key_py": "senal_salida_mv", "key_dart": "senal_salida_mv", "label": "Señal de Salida (Milivoltaje)", "unidad": "mV"},
    {"num": "12", "key_py": "aislamiento_mohm", "key_dart": "resistencia_aislamiento", "label": "Resistencia de Aislamiento", "unidad": "MOhm"},
]


def clamp_cantidad_celdas(val: Any) -> int:
    """Restringe cantidad_celdas al rango válido 1..50 (default 1)."""
    if val is None or isinstance(val, bool):
        return 1
    try:
        n = int(float(str(val).strip()))
    except Exception:
        return 1
    return max(MIN_CELDAS_OSOCC, min(MAX_CELDAS_OSOCC, n))


def _parse_dict_safe(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
    return {}


def _parse_list_safe(raw: Any) -> list[Any]:
    if isinstance(raw, list):
        return list(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return parsed
        except Exception:
            pass
    return []


def extraer_lectura_param(lecturas_dict: Any, param: dict[str, str]) -> str:
    """Obtiene el valor textual de una lectura eléctrica aceptando llaves Python, Dart y numéricas."""
    if not isinstance(lecturas_dict, dict):
        return ""
    for candidate in (param["key_py"], param["key_dart"], param["num"]):
        if candidate in lecturas_dict and lecturas_dict[candidate] is not None:
            v = str(lecturas_dict[candidate]).strip()
            if v and v.lower() not in ("none", "null"):
                return v
    try:
        num_int = int(param["num"])
        if num_int in lecturas_dict and lecturas_dict[num_int] is not None:
            v = str(lecturas_dict[num_int]).strip()
            if v and v.lower() not in ("none", "null"):
                return v
    except Exception:
        pass
    return ""


def _normalizar_lecturas_dict(raw_lecturas: Any) -> dict[str, str]:
    src = _parse_dict_safe(raw_lecturas)
    out: dict[str, str] = {}
    for p in OSOCC_PARAMETROS_ELECTRICOS:
        val = extraer_lectura_param(src, p)
        out[p["key_py"]] = val
    return out


def _normalizar_estado_celda(raw_estado: Any) -> str:
    s = str(raw_estado or "").strip().lower()
    if any(k in s for k in ("falla", "fail", "mal", "defec", "error", "no ok")):
        return "Falla"
    return "OK"


def crear_celda_osocc(
    numero: int,
    marca: str = "",
    modelo: str = "",
    capacidad: str = "",
    unidad_capacidad: str = "kg",
    numero_serie: str = "",
    tipo: str = "",
    estado: str = "OK",
    observacion: str = "",
    lecturas: Any = None,
) -> dict[str, Any]:
    """Construye el diccionario normalizado de una celda individual dentro de OSOCC."""
    uni = str(unidad_capacidad or "kg").strip() or "kg"
    if uni not in ("kg", "lb", "t"):
        uni = "kg"
    return {
        "numero": max(1, int(numero)),
        "marca": str(marca or "").strip(),
        "modelo": str(modelo or "").strip(),
        "capacidad": str(capacidad or "").strip(),
        "unidad_capacidad": uni,
        "numero_serie": str(numero_serie or "").strip(),
        "tipo": str(tipo or "").strip(),
        "lecturas": _normalizar_lecturas_dict(lecturas),
        "estado": _normalizar_estado_celda(estado),
        "observacion": str(observacion or "").strip(),
    }


def normalizar_osocc_payload(
    data: Any,
    cantidad_celdas_hint: int | None = None,
    base_marca: str = "",
    base_modelo: str = "",
    base_capacidad: str = "",
    base_unidad: str = "kg",
) -> tuple[int, list[dict[str, Any]]]:
    """
    Normaliza un payload OSOCC hacia ``(cantidad_celdas, lista_celdas)``.

    - Retrocompatibilidad 100%: si ``data`` corresponde a un registro unitario legado
      (sin lista ``celdas``), genera automáticamente una lista de 1 elemento a partir
      de los campos planos (``marca``, ``modelo``, ``serie``/``ns``, ``capacidad_nominal``,
      ``pruebas_electricas``).
    - Si ``cantidad_celdas_hint`` (o ``data['cantidad_celdas']``) es mayor que la longitud
      actual, completa hasta ``target_n`` celdas con los valores base opcionales.
    """
    d = _parse_dict_safe(data)
    dt = _parse_dict_safe(d.get("datos_tecnicos_json"))
    merged = {**dt, **d} if dt else d

    raw_celdas = _parse_list_safe(merged.get("celdas"))
    if not raw_celdas:
        raw_celdas = _parse_list_safe(merged.get("celdas_json"))

    b_marca = str(
        base_marca
        or merged.get("celda_marca")
        or merged.get("celda_a_marca")
        or merged.get("marca")
        or ""
    ).strip()
    b_modelo = str(
        base_modelo
        or merged.get("celda_modelo")
        or merged.get("celda_a_modelo")
        or merged.get("modelo")
        or ""
    ).strip()
    b_cap = str(
        base_capacidad
        or merged.get("celda_capacidad")
        or merged.get("celda_a_capacidad")
        or merged.get("capacidad_nominal")
        or merged.get("capacidad_maxima")
        or merged.get("capacidad_max")
        or ""
    ).strip()
    b_uni = str(
        base_unidad
        or merged.get("celda_unidad_capacidad")
        or merged.get("unidad_capacidad")
        or "kg"
    ).strip() or "kg"

    hint_raw = (
        cantidad_celdas_hint
        if cantidad_celdas_hint is not None
        else merged.get("cantidad_celdas")
    )
    target_n = clamp_cantidad_celdas(hint_raw if hint_raw is not None else (len(raw_celdas) or 1))
    if raw_celdas and len(raw_celdas) > target_n and cantidad_celdas_hint is None:
        target_n = min(MAX_CELDAS_OSOCC, len(raw_celdas))

    celdas_norm: list[dict[str, Any]] = []
    if raw_celdas:
        for idx, item in enumerate(raw_celdas[:MAX_CELDAS_OSOCC]):
            cdict = _parse_dict_safe(item)
            celdas_norm.append(
                crear_celda_osocc(
                    numero=idx + 1,
                    marca=cdict.get("marca") or b_marca,
                    modelo=cdict.get("modelo") or b_modelo,
                    capacidad=cdict.get("capacidad") or cdict.get("capacidad_nominal") or b_cap,
                    unidad_capacidad=cdict.get("unidad_capacidad") or b_uni,
                    numero_serie=cdict.get("numero_serie") or cdict.get("serie") or cdict.get("ns") or "",
                    tipo=cdict.get("tipo") or "",
                    estado=cdict.get("estado") or "OK",
                    observacion=cdict.get("observacion") or cdict.get("observaciones") or "",
                    lecturas=cdict.get("lecturas") or cdict.get("pruebas_electricas"),
                )
            )
    else:
        # Registro unitario legado (sin lista celdas)
        serie_flat = str(
            merged.get("numero_serie")
            or merged.get("serie")
            or merged.get("ns")
            or ""
        ).strip()
        cap_flat = str(
            merged.get("capacidad")
            or merged.get("capacidad_nominal")
            or merged.get("capacidad_maxima")
            or merged.get("capacidad_max")
            or merged.get("alcance_max")
            or b_cap
        ).strip()
        lect_flat = merged.get("lecturas") or merged.get("pruebas_electricas") or {}
        obs_flat = str(merged.get("observacion") or merged.get("observaciones_tecnicas") or "").strip()
        estado_flat = merged.get("estado_celda") or merged.get("dictamen_celda") or "OK"
        celdas_norm.append(
            crear_celda_osocc(
                numero=1,
                marca=b_marca,
                modelo=b_modelo,
                capacidad=cap_flat,
                unidad_capacidad=b_uni,
                numero_serie=serie_flat,
                tipo=merged.get("tipo") or "",
                estado=estado_flat,
                observacion=obs_flat,
                lecturas=copy.deepcopy(lect_flat),
            )
        )

    while len(celdas_norm) < target_n:
        idx = len(celdas_norm) + 1
        celdas_norm.append(
            crear_celda_osocc(
                numero=idx,
                marca=b_marca,
                modelo=b_modelo,
                capacidad=b_cap,
                unidad_capacidad=b_uni,
            )
        )

    for i, cel in enumerate(celdas_norm):
        cel["numero"] = i + 1

    return len(celdas_norm), celdas_norm


def aplicar_datos_base_celdas(
    celdas: list[dict[str, Any]],
    marca: str = "",
    modelo: str = "",
    capacidad: str = "",
    unidad_capacidad: str = "kg",
) -> list[dict[str, Any]]:
    """
    Copia marca, modelo, capacidad y unidad a todas las celdas SIN borrar
    el número de serie ni las lecturas eléctricas ya capturadas.
    """
    m = str(marca or "").strip()
    mod = str(modelo or "").strip()
    cap = str(capacidad or "").strip()
    uni = str(unidad_capacidad or "kg").strip() or "kg"
    for idx, cel in enumerate(celdas):
        cel["numero"] = idx + 1
        if m:
            cel["marca"] = m
        if mod:
            cel["modelo"] = mod
        if cap:
            cel["capacidad"] = cap
        cel["unidad_capacidad"] = uni
    return celdas
