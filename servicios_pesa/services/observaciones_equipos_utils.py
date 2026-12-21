"""
observaciones_equipos_utils.py — Helpers canónicos para OSOI (Revisión de Indicador(es))
y OSOCS (Revisión de Caja Sumadora(s)), soportando 1..N equipos por folio/PDF.

Comparte 100% de llaves, catálogos y normalización con Android Flutter
(`osoi_helper.dart` y `osocs_helper.dart`).
"""
from __future__ import annotations

import copy
import json
from typing import Any, Optional

MAX_EQUIPOS_OBS = 50
MIN_EQUIPOS_OBS = 1

# ── Catálogos canónicos OSOI (Indicadores) ────────────────────────────────────
OSOI_GABINETES: tuple[str, ...] = ("Inoxidable", "ABS", "Aluminio", "Panel")
OSOI_ESTADOS_FISICOS: tuple[str, ...] = ("OK", "Daño / Falla", "N/A")
OSOI_INSPECCION_FISICA_ITEMS: list[tuple[str, str]] = [
    ("carcasa", "Carcasa / Gabinete"),
    ("display_pantalla", "Display / Pantalla"),
    ("teclado_membrana", "Teclado / Membrana"),
    ("conectores_prensaestopas", "Conectores y prensaestopas"),
    ("cable_alimentacion", "Cable de alimentación"),
    ("sellado_humedad", "Sellado / Humedad"),
]
OSOI_ESTADO_BATERIA_OPTS: tuple[str, ...] = ("OK", "Baja", "Dañada", "N/A")
OSOI_SIMULADOR_OPTS: tuple[str, ...] = ("Estable", "Inestable / Deriva", "Sin respuesta", "N/A")
OSOI_PCB_OPTS: tuple[str, ...] = ("Limpia / OK", "Humedad / Sulfatación", "Componente dañado", "N/A")
OSOI_PUERTOS_OPTS: tuple[str, ...] = ("OK", "Falla", "N/A")
OSOI_DICTAMENES: tuple[str, ...] = (
    "APTO / OPERATIVO",
    "REPARABLE / REFACCIÓN",
    "DAÑADO / REEMPLAZO",
)

# ── Catálogos canónicos OSOCS (Cajas Sumadoras) ────────────────────────────────
OSOCS_CANALES_OPTS: tuple[str, ...] = ("4", "6", "8", "10", "Otro")
OSOCS_TIPO_AJUSTE_OPTS: tuple[str, ...] = ("Señal", "Excitación", "Digital / Inteligente")
OSOCS_GABINETES: tuple[str, ...] = ("Acero Inox", "Fibra FRP", "ABS / Policarbonato", "Aluminio")
OSOCS_ESTADOS_FISICOS: tuple[str, ...] = ("OK", "Daño / Falla", "N/A")
OSOCS_INSPECCION_FISICA_ITEMS: list[tuple[str, str]] = [
    ("gabinete_tapa", "Gabinete y tapa"),
    ("empaque_sello", "Empaque / Sello hermético"),
    ("prensaestopas", "Prensaestopas"),
    ("humedad_corrosion", "Humedad / Corrosión interna"),
    ("clemas_bornes_soldadura", "Clemas, bornes y soldadura"),
    ("proteccion_tierra_varistores", "Protección a tierra / Varistores"),
]
OSOCS_AISLAMIENTO_OPTS: tuple[str, ...] = ("OK", "Corto / Fuga", "N/A")
OSOCS_POTENCIOMETROS_OPTS: tuple[str, ...] = ("OK", "Desajustados", "Dañados", "N/A")
OSOCS_CANAL_ESTADOS: tuple[str, ...] = ("OK", "Falla", "Sin uso")
OSOCS_MANTENIMIENTO_TAGS: tuple[str, ...] = (
    "Limpieza",
    "Secado",
    "Resoldado",
    "Ajuste de esquinas",
)
OSOCS_DICTAMENES: tuple[str, ...] = (
    "APTA / OPERATIVA",
    "MANTENIMIENTO / AJUSTE",
    "DAÑADA / REEMPLAZO",
)


def strip_ent_prefix(val: Any) -> str:
    s = str(val or "").strip().upper()
    if s.startswith("ENT-"):
        return s[4:]
    return s


def es_folio_tipo(folio: Any, tipo: str) -> bool:
    t = str(tipo or "").strip().upper()
    f = strip_ent_prefix(folio)
    return bool(t and f.startswith(f"{t}-"))


def clamp_cantidad_equipos(val: Any) -> int:
    if val is None or isinstance(val, bool):
        return 1
    try:
        n = int(float(str(val).strip()))
    except Exception:
        return 1
    return max(MIN_EQUIPOS_OBS, min(MAX_EQUIPOS_OBS, n))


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


def _norm_estado_fisico(val: Any) -> str:
    s = str(val or "").strip().lower()
    if not s or s == "ok" or "buen" in s:
        return "OK"
    if "n/a" in s or s == "na" or "no aplica" in s:
        return "N/A"
    if any(k in s for k in ("dañ", "dan", "falla", "mal", "roto", "defect")):
        return "Daño / Falla"
    return "OK"


def _norm_dictamen_osoi(val: Any) -> str:
    s = str(val or "").strip().upper()
    if not s:
        return "APTO / OPERATIVO"
    if any(k in s for k in ("DAÑAD", "DANAD", "REEMPLAZ", "FUERA")):
        return "DAÑADO / REEMPLAZO"
    if any(k in s for k in ("REPAR", "REFACC", "MANTEN", "AJUST")):
        return "REPARABLE / REFACCIÓN"
    return "APTO / OPERATIVO"


def _norm_dictamen_osocs(val: Any) -> str:
    s = str(val or "").strip().upper()
    if not s:
        return "APTA / OPERATIVA"
    if any(k in s for k in ("DAÑAD", "DANAD", "REEMPLAZ", "FUERA")):
        return "DAÑADA / REEMPLAZO"
    if any(k in s for k in ("MANTEN", "AJUST", "REPAR", "REFACC")):
        return "MANTENIMIENTO / AJUSTE"
    return "APTA / OPERATIVA"


def crear_indicador_osoi(numero: int = 1, base: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    b = _parse_dict_safe(base)
    raw_insp = _parse_dict_safe(b.get("inspeccion_fisica"))
    insp = {
        k: _norm_estado_fisico(raw_insp.get(k, b.get(k, "OK")))
        for k, _ in OSOI_INSPECCION_FISICA_ITEMS
    }
    gab = str(b.get("gabinete") or "Inoxidable").strip() or "Inoxidable"
    if gab not in OSOI_GABINETES:
        low_g = gab.lower()
        if "abs" in low_g or "plast" in low_g:
            gab = "ABS"
        elif "alum" in low_g:
            gab = "Aluminio"
        elif "panel" in low_g:
            gab = "Panel"
        else:
            gab = "Inoxidable"

    est_bat = str(b.get("estado_bateria") or "N/A").strip() or "N/A"
    if est_bat not in OSOI_ESTADO_BATERIA_OPTS:
        low_b = est_bat.lower()
        if "ok" in low_b or "buen" in low_b:
            est_bat = "OK"
        elif "baja" in low_b:
            est_bat = "Baja"
        elif "dañ" in low_b or "dan" in low_b or "mal" in low_b:
            est_bat = "Dañada"
        else:
            est_bat = "N/A"

    sim_mv = str(b.get("prueba_simulador_mv") or "Estable").strip() or "Estable"
    if sim_mv not in OSOI_SIMULADOR_OPTS:
        low_s = sim_mv.lower()
        if "inest" in low_s or "deriv" in low_s:
            sim_mv = "Inestable / Deriva"
        elif "sin" in low_s or "no " in low_s:
            sim_mv = "Sin respuesta"
        elif "n/a" in low_s:
            sim_mv = "N/A"
        else:
            sim_mv = "Estable"

    pcb = str(b.get("revision_pcb") or "Limpia / OK").strip() or "Limpia / OK"
    if pcb not in OSOI_PCB_OPTS:
        low_p = pcb.lower()
        if "humed" in low_p or "sulfat" in low_p:
            pcb = "Humedad / Sulfatación"
        elif "dañ" in low_p or "dan" in low_p or "quem" in low_p:
            pcb = "Componente dañado"
        elif "n/a" in low_p:
            pcb = "N/A"
        else:
            pcb = "Limpia / OK"

    puertos = str(b.get("comunicacion_puertos") or "N/A").strip() or "N/A"
    if puertos not in OSOI_PUERTOS_OPTS:
        low_pt = puertos.lower()
        if "fall" in low_pt or "mal" in low_pt or "dañ" in low_pt:
            puertos = "Falla"
        elif "ok" in low_pt or "bien" in low_pt:
            puertos = "OK"
        else:
            puertos = "N/A"

    return {
        "numero": max(1, int(numero)),
        "marca": str(b.get("marca") or "").strip(),
        "modelo": str(b.get("modelo") or "").strip(),
        "serie": str(b.get("serie") or b.get("numero_serie") or b.get("ns") or "").strip(),
        "tag_bascula": str(b.get("tag_bascula") or b.get("id_indicador") or b.get("id_equipo") or b.get("tag") or "").strip(),
        "gabinete": gab,
        "inspeccion_fisica": insp,
        "alimentacion_medida": str(b.get("alimentacion_medida") or "").strip(),
        "estado_bateria": est_bat,
        "voltaje_excitacion": str(b.get("voltaje_excitacion") or "").strip(),
        "prueba_simulador_mv": sim_mv,
        "revision_pcb": pcb,
        "comunicacion_puertos": puertos,
        "puertos_detalle": str(b.get("puertos_detalle") or "RS-232 / RS-485 / Ethernet / 4-20 mA").strip(),
        "estado_dictamen": _norm_dictamen_osoi(b.get("estado_dictamen") or b.get("dictamen")),
        "falla_observacion": str(b.get("falla_observacion") or b.get("observacion") or "").strip(),
        "refacciones_requeridas": str(b.get("refacciones_requeridas") or "").strip(),
    }


def normalizar_osoi_payload(
    data: Any,
    cantidad_hint: Optional[int] = None,
    base_marca: str = "",
    base_modelo: str = "",
) -> tuple[int, list[dict[str, Any]]]:
    d = _parse_dict_safe(data)
    dt = _parse_dict_safe(d.get("datos_tecnicos_json"))
    partidas = _parse_list_safe(d.get("partidas_json"))
    merged = {**dt, **d} if dt else d

    raw_list = _parse_list_safe(merged.get("indicadores"))
    if not raw_list and partidas:
        raw_list = partidas
    if not raw_list:
        raw_list = _parse_list_safe(merged.get("partidas_json"))

    b_marca = str(base_marca or merged.get("base_marca") or merged.get("marca") or "").strip()
    b_modelo = str(base_modelo or merged.get("base_modelo") or merged.get("modelo") or "").strip()

    hint_raw = (
        cantidad_hint
        if cantidad_hint is not None
        else (merged.get("cantidad_indicadores") or merged.get("cantidad_equipos"))
    )
    target_n = clamp_cantidad_equipos(hint_raw if hint_raw is not None else (len(raw_list) or 1))
    if raw_list and len(raw_list) > target_n and cantidad_hint is None:
        target_n = min(MAX_EQUIPOS_OBS, len(raw_list))

    out: list[dict[str, Any]] = []
    if raw_list:
        for idx, item in enumerate(raw_list[:MAX_EQUIPOS_OBS]):
            it = _parse_dict_safe(item)
            if not it.get("marca") and b_marca:
                it["marca"] = b_marca
            if not it.get("modelo") and b_modelo:
                it["modelo"] = b_modelo
            out.append(crear_indicador_osoi(idx + 1, it))
    else:
        single_seed = {
            "marca": b_marca,
            "modelo": b_modelo,
            "serie": merged.get("serie") or merged.get("numero_serie") or merged.get("ns") or "",
            "tag_bascula": merged.get("tag_bascula") or merged.get("id_indicador") or merged.get("id_equipo") or "",
            "falla_observacion": merged.get("falla_observacion") or "",
        }
        out.append(crear_indicador_osoi(1, single_seed))

    while len(out) < target_n:
        out.append(crear_indicador_osoi(len(out) + 1, {"marca": b_marca, "modelo": b_modelo}))

    for idx, item in enumerate(out):
        item["numero"] = idx + 1

    return len(out), out


def parse_num_canales_osocs(canales_val: Any, explicit_num: Any = None) -> tuple[str, int]:
    if explicit_num is not None:
        try:
            en = int(float(str(explicit_num).strip()))
            if 1 <= en <= 16:
                label = str(en) if str(en) in ("4", "6", "8", "10") else "Otro"
                return label, en
        except Exception:
            pass
    raw = str(canales_val or "4").strip()
    if raw in ("4", "6", "8", "10"):
        return raw, int(raw)
    try:
        parsed = int("".join(ch for ch in raw if ch.isdigit()) or "4")
        parsed = max(1, min(16, parsed))
        lbl = str(parsed) if str(parsed) in ("4", "6", "8", "10") else "Otro"
        return lbl, parsed
    except Exception:
        return "4", 4


def normalizar_revision_canales(raw_canales: Any, num_canales: int = 4) -> list[dict[str, Any]]:
    n = max(1, min(16, int(num_canales or 4)))
    src = _parse_list_safe(raw_canales)
    out: list[dict[str, Any]] = []
    for i in range(n):
        row = _parse_dict_safe(src[i]) if i < len(src) else {}
        est_raw = str(row.get("estado") or "OK").strip().lower()
        if "fall" in est_raw or "mal" in est_raw:
            est = "Falla"
        elif "sin" in est_raw or "libre" in est_raw or "n/a" in est_raw:
            est = "Sin uso"
        else:
            est = "OK"
        out.append({
            "canal": i + 1,
            "estado": est,
            "lectura_nota": str(row.get("lectura_nota") or row.get("nota") or row.get("lectura") or "").strip(),
        })
    return out


def crear_caja_osocs(numero: int = 1, base: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    b = _parse_dict_safe(base)
    canales_lbl, num_canales = parse_num_canales_osocs(b.get("canales"), b.get("num_canales"))

    raw_insp = _parse_dict_safe(b.get("inspeccion_fisica"))
    insp = {
        k: _norm_estado_fisico(raw_insp.get(k, b.get(k, "OK")))
        for k, _ in OSOCS_INSPECCION_FISICA_ITEMS
    }

    t_aj = str(b.get("tipo_ajuste") or "Señal").strip() or "Señal"
    if t_aj not in OSOCS_TIPO_AJUSTE_OPTS:
        low_aj = t_aj.lower()
        if "excit" in low_aj:
            t_aj = "Excitación"
        elif "digit" in low_aj or "intel" in low_aj:
            t_aj = "Digital / Inteligente"
        else:
            t_aj = "Señal"

    gab = str(b.get("gabinete") or "Acero Inox").strip() or "Acero Inox"
    if gab not in OSOCS_GABINETES:
        low_g = gab.lower()
        if "frp" in low_g or "fibra" in low_g:
            gab = "Fibra FRP"
        elif "abs" in low_g or "poli" in low_g:
            gab = "ABS / Policarbonato"
        elif "alum" in low_g:
            gab = "Aluminio"
        else:
            gab = "Acero Inox"

    ais = str(b.get("aislamiento_blindaje") or "OK").strip() or "OK"
    if ais not in OSOCS_AISLAMIENTO_OPTS:
        low_a = ais.lower()
        if "corto" in low_a or "fuga" in low_a or "fall" in low_a:
            ais = "Corto / Fuga"
        elif "n/a" in low_a:
            ais = "N/A"
        else:
            ais = "OK"

    pots = str(b.get("estado_potenciometros") or "OK").strip() or "OK"
    if pots not in OSOCS_POTENCIOMETROS_OPTS:
        low_pt = pots.lower()
        if "desaj" in low_pt:
            pots = "Desajustados"
        elif "dañ" in low_pt or "dan" in low_pt or "fall" in low_pt:
            pots = "Dañados"
        elif "n/a" in low_pt:
            pots = "N/A"
        else:
            pots = "OK"

    mant_raw = b.get("mantenimiento_realizado")
    if isinstance(mant_raw, list):
        mant_str = ", ".join(str(x).strip() for x in mant_raw if str(x).strip())
    else:
        mant_str = str(mant_raw or "").strip()

    return {
        "numero": max(1, int(numero)),
        "marca": str(b.get("marca") or "").strip(),
        "modelo": str(b.get("modelo") or "").strip(),
        "serie_id": str(b.get("serie_id") or b.get("serie") or b.get("numero_serie") or b.get("ns") or b.get("id_equipo") or "").strip(),
        "canales": canales_lbl,
        "num_canales": num_canales,
        "tipo_ajuste": t_aj,
        "gabinete": gab,
        "inspeccion_fisica": insp,
        "voltaje_excitacion_entrada": str(b.get("voltaje_excitacion_entrada") or b.get("voltaje_excitacion") or "").strip(),
        "aislamiento_blindaje": ais,
        "estado_potenciometros": pots,
        "revision_canales": normalizar_revision_canales(b.get("revision_canales"), num_canales),
        "mantenimiento_realizado": mant_str,
        "estado_dictamen": _norm_dictamen_osocs(b.get("estado_dictamen") or b.get("dictamen")),
        "falla_observacion": str(b.get("falla_observacion") or b.get("observacion") or "").strip(),
        "refacciones_requeridas": str(b.get("refacciones_requeridas") or "").strip(),
    }


def normalizar_osocs_payload(
    data: Any,
    cantidad_hint: Optional[int] = None,
    base_marca: str = "",
    base_modelo: str = "",
    base_canales: Any = None,
) -> tuple[int, list[dict[str, Any]]]:
    d = _parse_dict_safe(data)
    dt = _parse_dict_safe(d.get("datos_tecnicos_json"))
    partidas = _parse_list_safe(d.get("partidas_json"))
    merged = {**dt, **d} if dt else d

    raw_list = _parse_list_safe(merged.get("cajas_sumadoras"))
    if not raw_list and partidas:
        raw_list = partidas
    if not raw_list:
        raw_list = _parse_list_safe(merged.get("partidas_json"))

    b_marca = str(base_marca or merged.get("base_marca") or merged.get("marca") or "").strip()
    b_modelo = str(base_modelo or merged.get("base_modelo") or merged.get("modelo") or "").strip()
    b_canales = base_canales if base_canales is not None else merged.get("canales")

    hint_raw = (
        cantidad_hint
        if cantidad_hint is not None
        else (merged.get("cantidad_cajas") or merged.get("cantidad_equipos"))
    )
    target_n = clamp_cantidad_equipos(hint_raw if hint_raw is not None else (len(raw_list) or 1))
    if raw_list and len(raw_list) > target_n and cantidad_hint is None:
        target_n = min(MAX_EQUIPOS_OBS, len(raw_list))

    out: list[dict[str, Any]] = []
    if raw_list:
        for idx, item in enumerate(raw_list[:MAX_EQUIPOS_OBS]):
            it = _parse_dict_safe(item)
            if not it.get("marca") and b_marca:
                it["marca"] = b_marca
            if not it.get("modelo") and b_modelo:
                it["modelo"] = b_modelo
            if not it.get("canales") and b_canales:
                it["canales"] = b_canales
            out.append(crear_caja_osocs(idx + 1, it))
    else:
        single_seed = {
            "marca": b_marca,
            "modelo": b_modelo,
            "serie_id": merged.get("serie_id") or merged.get("ns") or merged.get("id_equipo") or "",
            "canales": b_canales or "4",
        }
        out.append(crear_caja_osocs(1, single_seed))

    while len(out) < target_n:
        out.append(crear_caja_osocs(len(out) + 1, {"marca": b_marca, "modelo": b_modelo, "canales": b_canales or "4"}))

    for idx, item in enumerate(out):
        item["numero"] = idx + 1

    return len(out), out


def resolver_origen_texto(data: dict[str, Any]) -> tuple[str, str]:
    """Retorna ('STOCK' | 'CLIENTE', nombre_destino_limpio)."""
    origen_raw = str(
        data.get("origen")
        or data.get("destino_celda")
        or data.get("destino")
        or ""
    ).strip().upper()
    cli = str(
        data.get("cliente_destino")
        or data.get("cliente")
        or data.get("razon_social")
        or ""
    ).strip()
    if "STOCK" in origen_raw or "LAB" in origen_raw or "TALLER" in origen_raw:
        return "STOCK", (cli or "Stock / Laboratorio Interno Básculas PESA")
    if not origen_raw:
        low_cli = cli.lower()
        if not cli or any(k in low_cli for k in ("stock", "laboratorio", "taller")):
            return "STOCK", (cli or "Stock / Laboratorio Interno Básculas PESA")
    return "CLIENTE", (cli or "—")
