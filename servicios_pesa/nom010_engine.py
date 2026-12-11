# -*- coding: utf-8 -*-
"""Motor metrológico NOM-010-SCFI-1994 para Informes de Servicio (Ajuste).

Calcula la Clase de Exactitud (I, II, III, IIII) a partir de la capacidad
máxima y la división de verificación `e`, así como los Errores Máximos
Tolerados (EMT) EN SERVICIO (doble de la verificación inicial de la Tabla 4
de la NOM-010-SCFI-1994: ±1.0 e, ±2.0 e y ±3.0 e) y la evaluación en vivo
de cumplimiento por punto de medición.
"""
from __future__ import annotations

import math
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Dict, List, Optional, Tuple

try:
    from services.metrology import calcular_error_sustitucion
except Exception:  # pragma: no cover - fallback si se importa aislado
    calcular_error_sustitucion = None


_UNIT_TO_GRAMS: Dict[str, float] = {
    "mg": 0.001,
    "g": 1.0,
    "gr": 1.0,
    "grs": 1.0,
    "kg": 1000.0,
    "kgs": 1000.0,
    "t": 1_000_000.0,
    "ton": 1_000_000.0,
    "tons": 1_000_000.0,
    "tonelada": 1_000_000.0,
    "toneladas": 1_000_000.0,
    "lb": 453.59237,
    "lbs": 453.59237,
    "oz": 28.349523125,
}

# Tabla 4 de NOM-010-SCFI-1994 (tramos superiores en múltiplos de e).
# En servicio, los EMT son exactamente el DOBLE de la verificación inicial:
# Tramo 1: ±0.5 e * 2 = ±1.0 e
# Tramo 2: ±1.0 e * 2 = ±2.0 e
# Tramo 3: ±1.5 e * 2 = ±3.0 e
_TRAMOS_NOM010: Dict[str, List[Tuple[Optional[float], float, str]]] = {
    "I": [
        (50_000.0, 1.0, "0 a 50 000 e"),
        (200_000.0, 2.0, "50 000 e a 200 000 e"),
        (None, 3.0, "Más de 200 000 e"),
    ],
    "II": [
        (5_000.0, 1.0, "0 a 5 000 e"),
        (20_000.0, 2.0, "5 000 e a 20 000 e"),
        (100_000.0, 3.0, "20 000 e a 100 000 e"),
    ],
    "III": [
        (500.0, 1.0, "0 a 500 e"),
        (2_000.0, 2.0, "500 e a 2 000 e"),
        (10_000.0, 3.0, "2 000 e a 10 000 e"),
    ],
    "IIII": [
        (50.0, 1.0, "0 a 50 e"),
        (200.0, 2.0, "50 e a 200 e"),
        (1_000.0, 3.0, "200 e a 1 000 e"),
    ],
}

_CLASE_ETIQUETAS: Dict[str, str] = {
    "I": "Especial (I)",
    "II": "Fina (II)",
    "III": "Media (III)",
    "IIII": "Ordinaria (IIII)",
}


def parse_valor_y_unidad(raw: Any, default_unit: str = "kg") -> Tuple[float, str]:
    """Extrae `(valor_numerico, unidad)` de una cadena como '500 kg', '0.5 g' o 1000."""
    if raw is None:
        return 0.0, default_unit
    if isinstance(raw, (int, float)):
        val = float(raw)
        return (0.0 if math.isnan(val) else val), default_unit

    txt = str(raw).strip()
    if not txt:
        return 0.0, default_unit

    txt_clean = txt.replace(",", "")
    m = re.search(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", txt_clean)
    if not m:
        return 0.0, default_unit
    try:
        val = float(m.group(0))
    except ValueError:
        val = 0.0

    rest = (txt_clean[m.end():] or "").strip().lower()
    unidad = default_unit.lower()
    if rest:
        tok = re.split(r"[\s/;()]+", rest)[0]
        if tok in _UNIT_TO_GRAMS:
            unidad = tok
    return val, unidad


def convertir_a_gramos(valor: Any, unidad: Optional[str] = None, default_unit: str = "kg") -> float:
    """Convierte un valor en mg/g/kg/t/lb/oz a gramos."""
    val_num, parsed_unit = parse_valor_y_unidad(valor, default_unit=unidad or default_unit)
    u = (unidad or parsed_unit or default_unit).strip().lower()
    factor = _UNIT_TO_GRAMS.get(u, _UNIT_TO_GRAMS.get(parsed_unit, 1000.0))
    return val_num * factor


def normalizar_clase_exactitud(clase: Optional[str]) -> Optional[str]:
    """Normaliza cadenas como 'III', 'Clase III', 'Media (III)', '4', 'IIII'."""
    if not clase:
        return None
    s = str(clase).strip().upper()
    s = re.sub(r"CLASE\s*", "", s)
    for token in ("IIII", "IV", "III", "II", "I"):
        if token in s:
            return "IIII" if token == "IV" else token
    if "ESPECIAL" in s:
        return "I"
    if "FINA" in s:
        return "II"
    if "MEDIA" in s:
        return "III"
    if "ORDINARIA" in s:
        return "IIII"
    if s in ("1", "2", "3", "4"):
        return {"1": "I", "2": "II", "3": "III", "4": "IIII"}[s]
    return None


def _to_decimal(val: Any, default: Optional[Decimal] = None) -> Optional[Decimal]:
    if val is None or val == "":
        return default
    if isinstance(val, Decimal):
        return val if val.is_finite() else default
    if isinstance(val, int):
        return Decimal(val)
    if isinstance(val, float):
        if math.isnan(val) or math.isinf(val):
            return default
        return Decimal(str(val))
    s = str(val).strip().replace(",", "").replace(" ", "")
    if not s:
        return default
    try:
        d = Decimal(s)
        return d if d.is_finite() else default
    except (InvalidOperation, ValueError):
        return default


def _fmt_dec(val: Decimal, sep_miles: bool = True) -> str:
    """Formatea un Decimal sin notación científica ni ruido de flotante (ej. 50.1, 2 000)."""
    q = val.normalize()
    s = format(q, "f")
    if "." in s:
        ent, dec = s.split(".", 1)
        dec = dec.rstrip("0")
    else:
        ent, dec = s, ""
    neg = ent.startswith("-")
    ent_abs = ent[1:] if neg else ent
    if sep_miles and len(ent_abs) >= 4:
        ent_fmt = f"{int(ent_abs):,}".replace(",", " ")
    else:
        ent_fmt = ent_abs or "0"
    if neg and (ent_fmt != "0" or dec):
        ent_fmt = f"-{ent_fmt}"
    return f"{ent_fmt}.{dec}" if dec else ent_fmt


def _fmt_num(val: float) -> str:
    d = _to_decimal(val)
    if d is None:
        return "0"
    return _fmt_dec(d.quantize(Decimal("0.000001")).normalize(), sep_miles=False)


def _to_decimal_flexible(val: Any) -> Optional[Decimal]:
    """Convierte número o cadena tipo '60.2 kg' a Decimal; retorna None si no es numérico."""
    d = _to_decimal(val)
    if d is not None:
        return d
    if isinstance(val, str):
        s = val.strip().replace(",", "")
        m = re.match(r"^([-+]?\d+(?:\.\d+)?)\s*(?:[a-zA-Z/°]+)?$", s)
        if m:
            return _to_decimal(m.group(1))
    return None


def decimales_de_d(d: Any) -> int:
    """Calcula la cantidad exacta de decimales significativos de la división `d`."""
    dec = _to_decimal_flexible(d)
    if dec is None or dec <= 0:
        return 0
    norm = dec.normalize()
    exp = norm.as_tuple().exponent
    if not isinstance(exp, int):
        return 0
    return max(0, -exp)


def formatear_lectura_d(
    valor: Any,
    d: Any,
    unidad: str = "",
    sep_miles: bool = False,
) -> str:
    """Formatea `valor` conservando siempre los decimales exactos de `d` (con ceros finales)."""
    if valor is None:
        return ""
    if isinstance(valor, str) and valor.strip() in ("", "-", "—", "/"):
        return ""
    v_dec = _to_decimal_flexible(valor)
    if v_dec is None:
        return str(valor).strip()

    n_dec = decimales_de_d(d)
    step = Decimal(1).scaleb(-n_dec) if n_dec > 0 else Decimal(1)
    q = v_dec.quantize(step, rounding=ROUND_HALF_UP)
    if q == 0:
        q = Decimal(0).quantize(step)

    raw = format(q, "f")
    neg = raw.startswith("-")
    raw_abs = raw[1:] if neg else raw
    if "." in raw_abs:
        ent, dec = raw_abs.split(".", 1)
    else:
        ent, dec = raw_abs, ""

    if sep_miles and len(ent) >= 4:
        ent_fmt = f"{int(ent):,}".replace(",", " ")
    else:
        ent_fmt = ent or "0"
    if neg:
        ent_fmt = f"-{ent_fmt}"

    txt = f"{ent_fmt}.{dec}" if n_dec > 0 else ent_fmt
    u_clean = str(unidad or "").strip()
    return f"{txt} {u_clean}" if u_clean else txt


def es_multiplo_de_d(valor: Any, d: Any) -> bool:
    """Verifica con Decimal si `abs(Decimal(valor)) % Decimal(d) == 0` (permite vacío)."""
    if valor is None:
        return True
    if isinstance(valor, str) and valor.strip() in ("", "-", "—", "/"):
        return True
    v_dec = _to_decimal_flexible(valor)
    if v_dec is None:
        return False
    d_dec = _to_decimal_flexible(d)
    if d_dec is None or d_dec <= 0:
        return True
    return (abs(v_dec) % d_dec) == Decimal("0")


def clasificar_instrumento_nom010(
    capacidad_maxima: Any,
    division_e: Any,
    unidad_capacidad: Optional[str] = None,
    unidad_division: Optional[str] = None,
    clase_forzada: Optional[str] = None,
) -> Dict[str, Any]:
    """Clasifica el instrumento conforme a la Tabla 3 de NOM-010-SCFI-1994."""
    cap_val, cap_unit = parse_valor_y_unidad(capacidad_maxima, default_unit=unidad_capacidad or "kg")
    div_val, div_unit = parse_valor_y_unidad(division_e, default_unit=unidad_division or cap_unit or "kg")

    if unidad_capacidad:
        cap_unit = unidad_capacidad.strip().lower()
    if unidad_division:
        div_unit = unidad_division.strip().lower()

    cap_g = convertir_a_gramos(cap_val, cap_unit)
    e_g = convertir_a_gramos(div_val, div_unit)

    factor_e_en_cap = _UNIT_TO_GRAMS.get(div_unit, 1000.0) / max(_UNIT_TO_GRAMS.get(cap_unit, 1000.0), 1e-12)
    e_en_unidad_carga = div_val * factor_e_en_cap

    n = (cap_g / e_g) if e_g > 0 else 0.0
    forzada = normalizar_clase_exactitud(clase_forzada)

    if forzada:
        clase = forzada
        origen = "manual"
    else:
        origen = "automatico"
        if n <= 0:
            clase = "III"
        elif n > 100_000 or (n >= 50_000 and e_g <= 0.001 + 1e-12):
            clase = "I"
        elif (0.001 <= e_g <= 0.05 and 100 <= n <= 100_000) or (e_g >= 0.1 and 5_000 <= n <= 100_000):
            clase = "II"
        elif e_g >= 5.0 and n < 500:
            clase = "IIII"
        elif (0.1 <= e_g <= 2.0 and 100 <= n <= 10_000) or (e_g >= 5.0 and 500 <= n <= 10_000):
            clase = "III"
        elif n >= 50_000:
            clase = "I"
        elif n >= 10_000:
            clase = "II"
        elif n >= 500:
            clase = "III"
        else:
            clase = "IIII"

    return {
        "clase": clase,
        "clase_etiqueta": _CLASE_ETIQUETAS[clase],
        "origen": origen,
        "capacidad_maxima": cap_val,
        "unidad_capacidad": cap_unit,
        "division_e": div_val,
        "unidad_division": div_unit,
        "e_en_unidad_carga": e_en_unidad_carga,
        "capacidad_g": cap_g,
        "e_g": e_g,
        "n_divisiones": round(n, 2),
        "n_escalones": round(n, 2),
        "tramos": resumen_tramos_emt(clase, div_val, div_unit, cap_val, e_en_unidad_carga, cap_unit),
    }


def calcular_emt_servicio(
    clase: str,
    carga: Any,
    division_e: Any,
    unidad_carga: Optional[str] = None,
    unidad_division: Optional[str] = None,
) -> Dict[str, Any]:
    """Calcula el EMT en servicio (2 × Tabla 4 NOM-010-SCFI-1994) para una carga dada.

    Devuelve diccionario con `multiplo_e` (1.0, 2.0 o 3.0), `emt_valor` (en la misma
    unidad que `unidad_carga` o la unidad de la carga), `emt_en_unidad_division` y `tramo`.
    """
    clase_norm = normalizar_clase_exactitud(clase) or "III"
    carga_val, c_unit = parse_valor_y_unidad(carga, default_unit=unidad_carga or "kg")
    div_val, d_unit = parse_valor_y_unidad(division_e, default_unit=unidad_division or c_unit or "kg")

    if unidad_carga:
        c_unit = unidad_carga.strip().lower()
    if unidad_division:
        d_unit = unidad_division.strip().lower()

    if div_val <= 0:
        return {
            "clase": clase_norm,
            "carga": carga_val,
            "multiplo_e": 0.0,
            "emt_valor": 0.0,
            "emt_unidad_division": 0.0,
            "tramo": "Sin división e",
            "n_carga": 0.0,
        }

    carga_g = abs(convertir_a_gramos(carga_val, c_unit))
    e_g = convertir_a_gramos(div_val, d_unit)
    n_carga = (carga_g / e_g) if e_g > 0 else 0.0

    tramos = _TRAMOS_NOM010[clase_norm]
    multiplo = tramos[-1][1]
    tramo_desc = tramos[-1][2]
    for max_e, mult, desc in tramos:
        if max_e is None or n_carga <= max_e + 1e-9:
            multiplo = mult
            tramo_desc = desc
            break

    # Convert e to the load unit so EMT is directly comparable with error = lectura - carga
    c_factor = _UNIT_TO_GRAMS.get(c_unit, 1000.0)
    e_in_load_unit = e_g / max(c_factor, 1e-12)
    emt_en_unidad_carga = round(multiplo * e_in_load_unit, 6)
    emt_en_unidad_div = round(multiplo * div_val, 6)

    return {
        "clase": clase_norm,
        "carga": carga_val,
        "unidad_carga": c_unit,
        "multiplo_e": multiplo,
        "emt_valor": emt_en_unidad_carga,
        "emt_unidad_division": emt_en_unidad_div,
        "unidad_division": d_unit,
        "tramo": tramo_desc,
        "n_carga": round(n_carga, 2),
    }


def resumen_tramos_emt(
    clase: str,
    division_e: Any,
    unidad_division: Any = "kg",
    capacidad_maxima: Optional[Any] = None,
    e_en_unidad_carga: Optional[Any] = None,
    unidad_capacidad: Optional[str] = None,
    *,
    unidad: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Genera los tramos continuos de EMT en servicio (±1 e, ±2 e, ±3 e) sin traslapes usando Decimal.

    Soporta ambas firmas de llamada:
      1) resumen_tramos_emt(clase, division_e, capacidad_maxima, unidad="kg")
      2) resumen_tramos_emt(clase, division_e, unidad_division, capacidad_maxima, e_en_unidad_carga, unidad_capacidad)
    """
    clase_norm = normalizar_clase_exactitud(clase) or "III"

    # Detectar firma abreviada (clase, e, capacidad_maxima, unidad)
    cap_arg = capacidad_maxima
    u_div_arg = unidad_division
    if isinstance(unidad_division, (int, float, Decimal)) and not isinstance(unidad_division, bool):
        cap_arg = unidad_division
        if isinstance(capacidad_maxima, str) and capacidad_maxima.strip():
            u_div_arg = capacidad_maxima.strip()
        else:
            u_div_arg = unidad or "kg"
    elif isinstance(unidad_division, str) and _to_decimal(unidad_division) is not None and (
        capacidad_maxima is None or isinstance(capacidad_maxima, str)
    ):
        cap_arg = _to_decimal(unidad_division)
        if isinstance(capacidad_maxima, str) and capacidad_maxima.strip():
            u_div_arg = capacidad_maxima.strip()
        else:
            u_div_arg = unidad or "kg"
    elif unidad:
        u_div_arg = unidad

    u_div = str(u_div_arg or "kg").strip() or "kg"
    u_cap = str(unidad_capacidad or u_div).strip() or u_div

    div_dec = _to_decimal(division_e, Decimal("1")) or Decimal("1")
    if div_dec <= 0:
        div_dec = Decimal("1")
    e_carga_dec = _to_decimal(e_en_unidad_carga, None)
    if e_carga_dec is None or e_carga_dec <= 0:
        e_carga_dec = div_dec
    d_step = e_carga_dec
    cap_dec = _to_decimal(cap_arg, None)
    if cap_dec is not None and cap_dec <= 0:
        cap_dec = None

    tramos = _TRAMOS_NOM010[clase_norm]
    rows: List[Dict[str, Any]] = []
    prev_lim: Optional[Decimal] = None

    for idx, (max_e, mult, desc) in enumerate(tramos):
        c_min = Decimal("0") if prev_lim is None else (prev_lim + d_step)
        if cap_dec is not None and prev_lim is not None and c_min > cap_dec:
            break

        lim_tramo = (Decimal(str(max_e)) * e_carga_dec) if max_e is not None else None
        if lim_tramo is not None:
            c_max: Optional[Decimal] = min(lim_tramo, cap_dec) if cap_dec is not None else lim_tramo
        else:
            c_max = cap_dec

        mult_dec = Decimal(str(mult))
        emt_div_dec = mult_dec * div_dec
        emt_carga_dec = mult_dec * e_carga_dec
        emt_eq_txt = f"±{formatear_lectura_d(emt_div_dec, div_dec, sep_miles=True)} {u_div}"

        if c_max is not None:
            rango_carga = f"{_fmt_dec(c_min)} a {_fmt_dec(c_max)} {u_cap}"
        elif prev_lim is not None:
            rango_carga = f"Desde {_fmt_dec(c_min)} {u_cap}"
        else:
            rango_carga = f"> {_fmt_dec(c_min)} {u_cap}"

        rows.append({
            "tramo": idx + 1,
            "rango_e": desc,
            "rango_carga": rango_carga,
            "multiplo_e": float(mult),
            "emt_label": f"±{_fmt_dec(mult_dec, sep_miles=False)} e",
            "emt_valor": float(emt_div_dec),
            "emt_unidad": u_div,
            "emt_en_carga": float(emt_carga_dec),
            "emt_texto": emt_eq_txt,
            "emt_equivalente": emt_eq_txt,
        })
        if lim_tramo is None:
            break
        prev_lim = lim_tramo
        if cap_dec is not None and lim_tramo >= cap_dec:
            break
    return rows


def _to_float(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)):
        v = float(val)
        return None if math.isnan(v) else v
    s = str(val).strip().replace(",", "")
    if not s or s == "-":
        return None
    try:
        return float(s)
    except ValueError:
        num, _ = parse_valor_y_unidad(s)
        return num


def evaluar_mediciones_nom010(
    clase: str,
    division_e: Any,
    puntos: List[Dict[str, Any]],
    unidad_carga: Optional[str] = None,
    unidad_division: Optional[str] = None,
) -> Dict[str, Any]:
    """Evalúa errores antes/después, EMT en servicio y cumplimiento por punto.

    Soporta tanto puntos normales (`carga_conocida`, `indicacion_inicial`, `indicacion_final`)
    como puntos por cargas de sustitución (`es_sustitucion=True` o presencia de `regreso`,
    `agua` / `agua_pesas` para que evalúe máximo error de indicación y regreso).
    """
    u_carga = (unidad_carga or "kg").strip().lower()
    div_val, div_unit = parse_valor_y_unidad(division_e, default_unit=unidad_division or u_carga)
    if unidad_division:
        div_unit = unidad_division.strip().lower()

    evaluados: List[Dict[str, Any]] = []
    max_err_inicial = 0.0
    max_err_final = 0.0
    todos_cumplen = True
    hay_eval = False

    for idx, p in enumerate(puntos or [], start=1):
        row = dict(p)
        carga = _to_float(row.get("carga_conocida"))
        if carga is None:
            carga = _to_float(row.get("pesas") if row.get("pesas") is not None else row.get("pesas_kg")) or 0.0
        agua = _to_float(
            row.get("agua")
            if row.get("agua") is not None
            else (
                row.get("agua_kg")
                if row.get("agua_kg") is not None
                else (
                    row.get("carga_sustitucion")
                    if row.get("carga_sustitucion") is not None
                    else row.get("peso_sustitucion")
                )
            )
        )
        agua_pesas = _to_float(row.get("agua_pesas") if row.get("agua_pesas") is not None else row.get("agua_pesas_kg"))
        regreso = _to_float(row.get("regreso") if row.get("regreso") is not None else row.get("regreso_kg"))
        es_sust = bool(row.get("es_sustitucion")) or (agua is not None) or (agua_pesas is not None) or (regreso is not None)

        carga_ref = (agua_pesas if (es_sust and agua_pesas is not None) else carga) or 0.0
        ind_ini = _to_float(row.get("indicacion_inicial"))
        ind_fin = _to_float(row.get("indicacion_final"))
        if ind_ini is None:
            ind_ini = _to_float(row.get("l_inicial"))
        if ind_fin is None:
            ind_fin = _to_float(row.get("l_final"))
        if ind_fin is None and es_sust:
            ind_fin = _to_float(row.get("indicacion") if row.get("indicacion") is not None else row.get("lectura_final"))

        err_ini = _to_float(row.get("error_inicial"))
        if err_ini is None and ind_ini is not None:
            d_ini = _to_decimal(row.get("indicacion_inicial")) or _to_decimal(ind_ini)
            d_cref = _to_decimal(carga_ref)
            if d_ini is not None and d_cref is not None:
                err_ini = float((d_ini - d_cref).quantize(Decimal("0.000001")))
            else:
                err_ini = round(ind_ini - carga_ref, 6)

        err_fin = _to_float(row.get("error_final"))
        if err_fin is None and ind_fin is not None:
            if es_sust and calcular_error_sustitucion is not None:
                pesas_v = _to_float(row.get("pesas") if row.get("pesas") is not None else row.get("pesas_kg"))
                if pesas_v is None:
                    pesas_v = carga
                err_fin = calcular_error_sustitucion(
                    pesas_v,
                    agua,
                    ind_fin,
                    regreso,
                    agua_mas_pesas_override=agua_pesas,
                )
            elif es_sust and regreso is not None and agua is not None:
                err_carga = round(ind_fin - carga_ref, 6)
                err_reg = round(regreso - agua, 6)
                err_fin = err_reg if abs(err_reg) > abs(err_carga) else err_carga
            else:
                d_fin = _to_decimal(row.get("indicacion_final")) or _to_decimal(ind_fin)
                d_cref = _to_decimal(carga_ref)
                if d_fin is not None and d_cref is not None:
                    err_fin = float((d_fin - d_cref).quantize(Decimal("0.000001")))
                else:
                    err_fin = round(ind_fin - carga_ref, 6)
        if err_fin is None:
            err_fin = _to_float(row.get("error"))

        emt_info = calcular_emt_servicio(
            clase=clase,
            carga=carga_ref,
            division_e=div_val,
            unidad_carga=u_carga,
            unidad_division=div_unit,
        )
        emt_val = emt_info["emt_valor"]
        emt_en_div = emt_info["emt_unidad_division"]

        # Error may be captured in load unit; compare against emt_valor in load unit
        if err_fin is not None and div_val > 0:
            cumple = abs(err_fin) <= emt_val + 1e-9
            hay_eval = True
            if not cumple:
                todos_cumplen = False
        elif err_fin is not None:
            cumple = True
            hay_eval = True
        else:
            cumple = None

        if err_ini is not None:
            max_err_inicial = max(max_err_inicial, abs(err_ini))
        if err_fin is not None:
            max_err_final = max(max_err_final, abs(err_fin))

        row["punto"] = row.get("punto") or idx
        row["carga_conocida"] = carga_ref
        row["indicacion_inicial"] = ind_ini
        row["error_inicial"] = err_ini
        row["indicacion_final"] = ind_fin
        row["error_final"] = err_fin
        row["emt_multiplo_e"] = emt_info["multiplo_e"]
        row["emt_valor"] = emt_val
        row["emt_unidad_division"] = emt_en_div
        row["emt_texto"] = f"±{_fmt_num(emt_val)} {u_carga} (±{_fmt_num(emt_info['multiplo_e'])} e)"
        row["cumple"] = cumple
        row["es_sustitucion"] = es_sust
        evaluados.append(row)

    return {
        "puntos": evaluados,
        "max_error_inicial": round(max_err_inicial, 6),
        "max_error_final": round(max_err_final, 6),
        "todos_cumplen": todos_cumplen if hay_eval else None,
        "total_puntos": len(evaluados),
        "puntos_no_cumplen": sum(1 for r in evaluados if r.get("cumple") is False),
    }


# =============================================================================
# Cargas objetivo NOM-010 y leyenda automática editable de carga reducida (Max')
# =============================================================================

LEYENDA_MAX_PRIMA_RE = re.compile(
    r"Se\s+realiza\s+prueba\s+de\s+[^\r\n]*?\s+en\s+com[uú]n\s+acuerdo\s+con\s+el\s+cliente\.?",
    re.IGNORECASE,
)


def _paso_practico_carga(capacidad_maxima: float, division_d: Optional[float] = None) -> float:
    """Determina un escalón práctico de pesas patrón según la capacidad máxima y d."""
    if capacidad_maxima >= 200.0:
        base_step = 10.0
    elif capacidad_maxima >= 50.0:
        base_step = 5.0
    elif capacidad_maxima >= 10.0:
        base_step = 1.0
    elif division_d is not None and division_d > 0:
        base_step = float(division_d)
    else:
        base_step = 0.1
    if division_d is not None and division_d > base_step:
        return float(division_d)
    return float(base_step)


def _ceil_to_step(raw_val: float, step: float, cap_max: float) -> float:
    if step <= 0:
        return min(round(raw_val, 6), cap_max)
    q = math.ceil((raw_val / step) - 1e-9)
    res = round(q * step, 6)
    if res > cap_max:
        return round(cap_max, 6)
    return res


def sugerir_carga_repetibilidad(capacidad_maxima: Any, d: Any = None) -> Optional[float]:
    """Sugiere la carga práctica mínima (>= 50% Máx) para prueba de Repetibilidad."""
    cap = _to_float(capacidad_maxima)
    if cap is None or cap <= 0:
        return None
    d_val = _to_float(d)
    if d_val is not None and d_val <= 0:
        d_val = None
    step = _paso_practico_carga(cap, d_val)
    return _ceil_to_step(cap * 0.5, step, cap)


def sugerir_carga_excentricidad(capacidad_maxima: Any, d: Any = None) -> Optional[float]:
    """Sugiere la carga práctica redondeada hacia arriba (>= 1/3 Máx) para Excentricidad."""
    cap = _to_float(capacidad_maxima)
    if cap is None or cap <= 0:
        return None
    d_val = _to_float(d)
    if d_val is not None and d_val <= 0:
        d_val = None
    step = _paso_practico_carga(cap, d_val)
    return _ceil_to_step(cap / 3.0, step, cap)


def formatear_carga_leyenda(valor: Any, unidad: str = "kg") -> str:
    """Formatea un valor de carga para leyendas sin ceros decimales innecesarios."""
    v = _to_float(valor)
    if v is None:
        return ""
    u = (unidad or "kg").strip() or "kg"
    if abs(v - round(v)) < 1e-6:
        num_txt = str(int(round(v)))
    else:
        num_txt = f"{v:.6f}".rstrip("0").rstrip(".")
        if num_txt == "-0":
            num_txt = "0"
    return f"{num_txt} {u}".strip()


def sugerir_cargas_objetivo(
    capacidad_maxima: Any,
    d: Any = None,
    unidad: str = "kg",
    aplica_excentricidad: bool = True,
) -> Dict[str, Any]:
    """Retorna las cargas objetivo sugeridas (50% Rep., 1/3 Exc., 100% Lin.)."""
    cap = _to_float(capacidad_maxima)
    u = (unidad or "kg").strip() or "kg"
    if cap is None or cap <= 0:
        return {
            "repetibilidad": None,
            "excentricidad": None,
            "linealidad": None,
            "repetibilidad_texto": "-",
            "excentricidad_texto": "N/A" if not aplica_excentricidad else "-",
            "linealidad_texto": "-",
        }
    rep = sugerir_carga_repetibilidad(cap, d)
    exc = sugerir_carga_excentricidad(cap, d) if aplica_excentricidad else None
    lin = round(cap, 6)
    return {
        "repetibilidad": rep,
        "excentricidad": exc,
        "linealidad": lin,
        "repetibilidad_texto": formatear_carga_leyenda(rep, u) if rep is not None else "-",
        "excentricidad_texto": formatear_carga_leyenda(exc, u) if exc is not None else ("N/A" if not aplica_excentricidad else "-"),
        "linealidad_texto": formatear_carga_leyenda(lin, u),
    }


def _extraer_carga_subprueba(filas: Optional[List[Dict[str, Any]]]) -> Optional[float]:
    if not isinstance(filas, list):
        return None
    cargas: List[float] = []
    for row in filas:
        if not isinstance(row, dict):
            continue
        for k in ("carga", "carga_conocida", "valor", "valor_kg", "carga_kg"):
            val = _to_float(row.get(k))
            if val is not None and val > 0:
                cargas.append(val)
                break
    return max(cargas) if cargas else None


def _extraer_carga_max_linealidad(
    filas: Optional[List[Dict[str, Any]]],
    aplica_cargas_sustitucion: bool = False,
) -> Optional[float]:
    if not isinstance(filas, list):
        return None
    cargas: List[float] = []
    for row in filas:
        if not isinstance(row, dict):
            continue
        es_sust = bool(aplica_cargas_sustitucion or row.get("es_sustitucion"))
        val: Optional[float] = None
        if es_sust or row.get("agua_pesas") is not None or (row.get("agua") is not None and row.get("pesas") is not None):
            ap = _to_float(row.get("agua_pesas"))
            if ap is not None and ap > 0:
                val = ap
            else:
                agua = _to_float(row.get("agua"))
                pesas = _to_float(row.get("pesas"))
                if agua is not None and pesas is not None and (agua + pesas) > 0:
                    val = round(agua + pesas, 6)
        if val is None:
            for k in ("carga_conocida", "valor_nominal", "carga", "valor", "nominal", "pesas"):
                cand = _to_float(row.get(k))
                if cand is not None and cand > 0:
                    val = cand
                    break
        if val is not None and val > 0:
            cargas.append(val)
    return max(cargas) if cargas else None


def generar_leyenda_max_prima(
    capacidad_maxima: Any,
    *,
    unidad: str = "kg",
    d: Any = None,
    repetibilidad: Optional[List[Dict[str, Any]]] = None,
    excentricidad: Optional[List[Dict[str, Any]]] = None,
    linealidad: Optional[List[Dict[str, Any]]] = None,
    carga_repetibilidad: Any = None,
    carga_excentricidad: Any = None,
    carga_max_linealidad: Any = None,
    aplica_excentricidad: bool = True,
    aplica_cargas_sustitucion: bool = False,
) -> str:
    """Genera la leyenda automática editable de carga reducida (Max') con apóstrofo ASCII.

    Evalúa en orden: Repetibilidad (< 50% Máx), Excentricidad si aplica (< 1/3 Máx)
    y Linealidad (< 100% Máx). Retorna cadena vacía cuando todas alcanzan su objetivo
    o cuando no hay carga capturada (> 0) por debajo del umbral.
    """
    cap = _to_float(capacidad_maxima)
    if cap is None or cap <= 0:
        return ""
    _ = _to_float(d)
    u = (unidad or "kg").strip() or "kg"

    c_rep = _to_float(carga_repetibilidad)
    if c_rep is None:
        c_rep = _extraer_carga_subprueba(repetibilidad)

    c_exc: Optional[float] = None
    if aplica_excentricidad:
        c_exc = _to_float(carga_excentricidad)
        if c_exc is None:
            c_exc = _extraer_carga_subprueba(excentricidad)

    c_lin = _to_float(carga_max_linealidad)
    if c_lin is None:
        c_lin = _extraer_carga_max_linealidad(
            linealidad,
            aplica_cargas_sustitucion=aplica_cargas_sustitucion,
        )

    reducidas: List[Tuple[str, float, str]] = []
    if c_rep is not None and c_rep > 0 and c_rep < (cap * 0.5) - 1e-6:
        reducidas.append(("Repetibilidad", c_rep, formatear_carga_leyenda(c_rep, u)))
    if aplica_excentricidad and c_exc is not None and c_exc > 0 and c_exc < (cap / 3.0) - 1e-6:
        reducidas.append(("Excentricidad", c_exc, formatear_carga_leyenda(c_exc, u)))
    if c_lin is not None and c_lin > 0 and c_lin < cap - 1e-6:
        reducidas.append(("Linealidad", c_lin, formatear_carga_leyenda(c_lin, u)))

    if not reducidas:
        return ""

    if len(reducidas) == 1:
        nombre, _, val_txt = reducidas[0]
        return f"Se realiza prueba de {nombre} con Max' = {val_txt} en común acuerdo con el cliente."

    mismo_valor = all(abs(r[1] - reducidas[0][1]) <= 1e-6 for r in reducidas[1:])
    if mismo_valor:
        nombres = [r[0] for r in reducidas]
        if len(nombres) == 2:
            lista_pruebas = f"{nombres[0]} y {nombres[1]}"
        else:
            lista_pruebas = f"{', '.join(nombres[:-1])} y {nombres[-1]}"
        return f"Se realiza prueba de {lista_pruebas} con Max' = {reducidas[0][2]} en común acuerdo con el cliente."

    partes = [f"{nombre} con Max' = {val_txt}" for nombre, _, val_txt in reducidas]
    if len(partes) == 2:
        cuerpo = f"{partes[0]} y {partes[1]}"
    else:
        cuerpo = f"{', '.join(partes[:-1])} y {partes[-1]}"
    return f"Se realiza prueba de {cuerpo} en común acuerdo con el cliente."


def actualizar_observaciones_con_max_prima(
    texto_actual: str,
    leyenda_anterior: str,
    leyenda_nueva: str,
    editado_manualmente: bool = False,
) -> str:
    """Fusiona o actualiza la leyenda Max' en Observaciones sin borrar notas manuales ni duplicarla."""
    actual = str(texto_actual or "").replace("\r\n", "\n")
    if editado_manualmente:
        return actual

    prev = str(leyenda_anterior or "").strip()
    nueva = str(leyenda_nueva or "").strip()

    # Conservar únicamente líneas no-leyenda y marcar dónde reemplazar la primera leyenda detectada
    lineas_orig = actual.split("\n") if actual else []
    nuevas_lineas: List[str] = []
    reemplazo_hecho = False

    for linea in lineas_orig:
        linea_norm = linea
        es_prev = bool(prev and prev in linea_norm)
        es_regex = bool(LEYENDA_MAX_PRIMA_RE.search(linea_norm))
        if es_prev or es_regex:
            # Limpiar cualquier leyenda previa dentro de esa línea preservando texto adicional si lo hubiera
            limpia = linea_norm
            if prev and prev in limpia:
                limpia = limpia.replace(prev, "")
            limpia = LEYENDA_MAX_PRIMA_RE.sub("", limpia).strip()
            if limpia:
                nuevas_lineas.append(limpia)
            if not reemplazo_hecho:
                if nueva:
                    nuevas_lineas.append(nueva)
                reemplazo_hecho = True
        else:
            nuevas_lineas.append(linea_norm)

    if not reemplazo_hecho and nueva:
        while nuevas_lineas and not nuevas_lineas[-1].strip():
            nuevas_lineas.pop()
        nuevas_lineas.append(nueva)

    while nuevas_lineas and not nuevas_lineas[-1].strip():
        nuevas_lineas.pop()
    while nuevas_lineas and not nuevas_lineas[0].strip():
        nuevas_lineas.pop(0)

    return "\n".join(nuevas_lineas)

