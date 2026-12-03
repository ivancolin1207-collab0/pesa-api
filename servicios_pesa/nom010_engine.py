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
            carga = _to_float(row.get("pesas")) or 0.0
        agua = _to_float(row.get("agua"))
        agua_pesas = _to_float(row.get("agua_pesas"))
        regreso = _to_float(row.get("regreso"))
        es_sust = bool(row.get("es_sustitucion")) or (agua is not None and regreso is not None)

        carga_ref = (agua_pesas if (es_sust and agua_pesas is not None) else carga) or 0.0
        ind_ini = _to_float(row.get("indicacion_inicial"))
        ind_fin = _to_float(row.get("indicacion_final"))
        if ind_ini is None:
            ind_ini = _to_float(row.get("l_inicial"))
        if ind_fin is None:
            ind_fin = _to_float(row.get("l_final"))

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
                pesas_v = _to_float(row.get("pesas"))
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
