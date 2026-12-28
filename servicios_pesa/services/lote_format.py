"""
Helpers compartidos para formato y ordenamiento de Lotes (Homogéneos y Mixtos).
Usado por Backend FastAPI (`pesa_api`) y Cliente Windows (`servicios_pesa`).
"""
from __future__ import annotations

import re
from typing import Any, Iterable, Optional

DOC_PREFIX_ORDER: tuple[str, ...] = (
    "OS",
    "RMA",
    "RE",
    "LP",
    "LV",
    "OSOB",
    "OSOCC",
    "OSOI",
    "OSOCS",
)
_PREFIX_RANK = {pref: idx for idx, pref in enumerate(DOC_PREFIX_ORDER)}

_FOLIO_DUAL_RE = re.compile(
    r"^(ENT-)?(OS)-(\d{2,4})-(\d+)/(\d+)$",
    re.IGNORECASE,
)
_FOLIO_RE = re.compile(
    r"^(ENT-)?([A-Z]+)-(\d{2,4})-(\d+)$",
    re.IGNORECASE,
)


def extraer_componentes_folio(
    folio: str,
) -> tuple[str, bool, Optional[str], Optional[int], Optional[int], bool, str, str]:
    """
    Extrae componentes extendidos de un folio PESA (soporta 2027 dual OS-27-001/01 y clásico):
      (pref, es_ent, anio, lote_num, ind_num, is_dual, base_lote, ind_raw)
    """
    raw = str(folio or "").strip().upper()
    if not raw:
        return ("", False, None, None, None, False, "", "")

    md = _FOLIO_DUAL_RE.match(raw)
    if md:
        es_ent = bool(md.group(1))
        pref = md.group(2).upper()
        anio = md.group(3)
        try:
            lote_num = int(md.group(4))
        except ValueError:
            lote_num = None
        try:
            ind_num = int(md.group(5))
        except ValueError:
            ind_num = None
        prefix_ent = "ENT-" if es_ent else ""
        base_lote = f"{prefix_ent}{pref}-{anio}-{md.group(4)}"
        return (pref, es_ent, anio, lote_num, ind_num, True, base_lote, md.group(5))

    m = _FOLIO_RE.match(raw)
    if m:
        es_ent = bool(m.group(1))
        pref = m.group(2).upper()
        anio = m.group(3)
        try:
            num = int(m.group(4))
        except ValueError:
            num = None
        base = f"{'ENT-' if es_ent else ''}{pref}-{anio}"
        return (pref, es_ent, anio, num, num, False, base, m.group(4))

    es_ent = raw.startswith("ENT-")
    body = raw[4:] if es_ent else raw
    parts = body.split("-")
    pref = parts[0] if parts else ""
    anio = parts[1] if len(parts) >= 2 else None
    num = None
    if len(parts) >= 3:
        m_num = re.search(r"(\d+)$", parts[-1])
        if m_num:
            try:
                num = int(m_num.group(1))
            except ValueError:
                num = None
    base = f"{'ENT-' if es_ent else ''}{pref}-{anio or ''}"
    return (pref, es_ent, anio, num, num, False, base, parts[-1] if len(parts) >= 3 else "")


def extraer_prefijo_folio(folio: str) -> tuple[str, bool, Optional[str], Optional[int]]:
    """
    Extrae componentes de un folio PESA:
      'OS-26-956' -> ('OS', False, '26', 956)
      'OS-27-001/02' -> ('OS', False, '27', 2)
      'ENT-RMA-26-12' -> ('RMA', True, '26', 12)
    Si no coincide con el patrón estándar, devuelve ('', False, None, None).
    """
    pref, es_ent, anio, _lote_num, ind_num, _is_dual, _base, _ind_raw = extraer_componentes_folio(folio)
    return (pref, es_ent, anio, ind_num)


def _rank_prefijo(pref: str) -> int:
    return _PREFIX_RANK.get(str(pref or "").upper(), len(DOC_PREFIX_ORDER))


def _sort_key_folio(folio: str, orden_en_lote: Any = None) -> tuple[int, int, int, str, int, int, str]:
    try:
        ord_int = int(orden_en_lote) if orden_en_lote is not None else 0
    except (TypeError, ValueError):
        ord_int = 0
    has_ord = 0 if ord_int > 0 else 1
    pref, _es_ent, anio, lote_num, ind_num, _is_dual, _base, _ind_raw = extraer_componentes_folio(folio)
    return (
        has_ord,
        ord_int if ord_int > 0 else 999999,
        _rank_prefijo(pref),
        str(anio or ""),
        lote_num if lote_num is not None else 999999,
        ind_num if ind_num is not None else 999999,
        str(folio or "").upper(),
    )


def ordenar_folios_lote(items: Iterable[Any]) -> list[Any]:
    """
    Ordena una lista de folios (str) o registros (dict) respetando `orden_en_lote`
    cuando existe y, como criterio secundario, el orden lógico de tipos de documento
    (`OS, RMA, RE, LP, LV, OSOB, OSOCC, OSOI, OSOCS`) y número consecutivo.
    """
    seq = list(items or [])

    def _key(item: Any):
        if isinstance(item, dict):
            fol = str(
                item.get("folio")
                or item.get("folio_os")
                or item.get("folio_rma")
                or ""
            ).strip()
            ord_l = item.get("orden_en_lote")
            if ord_l is None:
                dt = item.get("datos_tecnicos_json")
                if isinstance(dt, dict):
                    ord_l = dt.get("orden_en_lote")
            return _sort_key_folio(fol, ord_l)
        return _sort_key_folio(str(item or ""), None)

    return sorted(seq, key=_key)


def _es_mismo_lote_dual(folios_list: list[str]) -> Optional[str]:
    """
    Si `folios_list` (>= 2) corresponde a folios duales 2027 compartiendo
    exactamente el mismo `base_lote` (ej. 'OS-27-001/01', 'OS-27-001/02', 'OS-27-001/03'),
    retorna 'OS-27-001/01-03'. Caso contrario retorna None.
    """
    if len(folios_list) < 2:
        return None
    parsed = [extraer_componentes_folio(f) for f in folios_list]
    if not all(p[5] and p[3] is not None and p[4] is not None for p in parsed):
        return None
    bases = {p[6] for p in parsed}
    if len(bases) != 1:
        return None
    base_lote = parsed[0][6]
    ind_ini = parsed[0][7] or f"{int(parsed[0][4]):02d}"
    ind_fin = parsed[-1][7] or f"{int(parsed[-1][4]):02d}"
    return f"{base_lote}/{ind_ini}-{ind_fin}"


def _compactar_mismo_prefijo(folios_pref: list[str]) -> str:
    """Formatea una lista de folios del MISMO prefijo para resumen mixto y 2027 dual."""
    if not folios_pref:
        return ""
    if len(folios_pref) == 1:
        return folios_pref[0]

    dual_range = _es_mismo_lote_dual(folios_pref)
    if dual_range:
        return dual_range

    parsed = [(f, *extraer_prefijo_folio(f)) for f in folios_pref]
    # Agrupar corridas consecutivas si tienen prefijo/ent/año válido y consecutivo numérico
    runs: list[list[tuple[str, str, bool, Optional[str], Optional[int]]]] = []
    for entry in parsed:
        fol, pref, es_ent, anio, num = entry
        comp = extraer_componentes_folio(fol)
        is_dual = comp[5]
        prev_is_dual = bool(runs and extraer_componentes_folio(runs[-1][-1][0])[5])
        same_dual_lote = (
            (not is_dual and not prev_is_dual)
            or (is_dual and prev_is_dual and comp[6] == extraer_componentes_folio(runs[-1][-1][0])[6])
        )
        if (
            runs
            and same_dual_lote
            and num is not None
            and runs[-1][-1][4] is not None
            and runs[-1][-1][1] == pref
            and runs[-1][-1][2] == es_ent
            and runs[-1][-1][3] == anio
            and num == runs[-1][-1][4] + 1
        ):
            runs[-1].append(entry)
        else:
            runs.append([entry])

    partes: list[str] = []
    first_ctx = (parsed[0][1], parsed[0][2], parsed[0][3])
    for idx_r, run in enumerate(runs):
        first_f, pref, es_ent, anio, num_ini = run[0]
        if len(run) == 1:
            if idx_r > 0 and (pref, es_ent, anio) == first_ctx and not extraer_componentes_folio(first_f)[5] and num_ini is not None:
                partes.append(str(num_ini))
            else:
                partes.append(first_f)
        else:
            dual_run = _es_mismo_lote_dual([x[0] for x in run])
            if dual_run:
                partes.append(dual_run)
                continue
            last_num = run[-1][4]
            if idx_r == 0 and last_num is not None:
                partes.append(f"{first_f}..{last_num}")
            elif (pref, es_ent, anio) == first_ctx and num_ini is not None and last_num is not None:
                partes.append(f"{num_ini}..{last_num}")
            elif last_num is not None:
                partes.append(f"{first_f}..{last_num}")
            else:
                partes.append(f"{first_f}..{run[-1][0]}")
    return ", ".join(partes)


def formatear_resumen_lote(
    folios: Iterable[Any],
    servicios: Any = None,
    modalidad: str = "",
) -> dict[str, Any]:
    """
    Construye etiqueta, rango seguro (<=100 chars para VARCHAR(100)), desglose
    por tipo y resumen de servicios para lotes homogéneos y mixtos.

    Acepta lista de folios (str) o lista de dicts con `folio_os`/`folio`/`orden_en_lote`.
    Nunca produce rangos cruzados rotos tipo 'RMA-26-45 a OS-26-890'.
    """
    raw_list = list(folios or [])
    ordered_items = ordenar_folios_lote(raw_list)

    folios_ord: list[str] = []
    seen_folios: set[str] = set()
    servicios_from_items: list[str] = []
    for item in ordered_items:
        if isinstance(item, dict):
            fol = str(
                item.get("folio")
                or item.get("folio_os")
                or item.get("folio_rma")
                or ""
            ).strip()
            srv = str(item.get("tipo_servicio") or item.get("servicio") or "").strip()
            if srv and srv not in servicios_from_items:
                servicios_from_items.append(srv)
        else:
            fol = str(item or "").strip()
        if not fol or fol in seen_folios:
            continue
        seen_folios.add(fol)
        folios_ord.append(fol)

    total = len(folios_ord)
    if total == 0:
        return {
            "es_lote_mixto": False,
            "total": 0,
            "folios_ordenados": [],
            "grupos_por_prefijo": [],
            "folios_resumen": "",
            "etiqueta_lote": "",
            "rango_lote": "",
            "desglose_tipos": "",
            "servicio_resumen": "",
            "modalidad": str(modalidad or "").strip(),
        }

    # Agrupar por tipo_base preservando orden lógico de DOC_PREFIX_ORDER
    groups_map: dict[str, list[str]] = {}
    for fol in folios_ord:
        pref, _es_ent, _anio, _num = extraer_prefijo_folio(fol)
        key = pref or "DOC"
        groups_map.setdefault(key, []).append(fol)

    sorted_prefixes = sorted(groups_map.keys(), key=lambda p: (_rank_prefijo(p), p))
    grupos_por_prefijo: list[dict[str, Any]] = []
    for pref in sorted_prefixes:
        fls = groups_map[pref]
        grupos_por_prefijo.append(
            {
                "tipo": pref,
                "cantidad": len(fls),
                "folios": fls,
                "segmento": _compactar_mismo_prefijo(fls),
            }
        )

    es_lote_mixto = len(grupos_por_prefijo) >= 2
    desglose_tipos = " · ".join(f"{g['cantidad']} {g['tipo']}" for g in grupos_por_prefijo)

    if not es_lote_mixto:
        if total == 1:
            folios_resumen = folios_ord[0]
            etiqueta_lote = folios_ord[0]
            rango_lote = folios_ord[0][:100]
        else:
            dual_res = _es_mismo_lote_dual(folios_ord)
            if dual_res:
                folios_resumen = dual_res
            else:
                folios_resumen = f"{folios_ord[0]} al {folios_ord[-1]}"
            etiqueta_lote = f"LOTE {folios_resumen}"
            rango_lote = folios_resumen[:100]
    else:
        segmentos = [g["segmento"] for g in grupos_por_prefijo if g["segmento"]]
        folios_resumen = " + ".join(segmentos)
        etiqueta_lote = f"LOTE MIXTO · {folios_resumen}"
        cand_rango = f"LOTE MIXTO · {folios_resumen}"
        if len(cand_rango) <= 100:
            rango_lote = cand_rango
        elif len(folios_resumen) <= 100:
            rango_lote = folios_resumen
        else:
            cand_short = f"LOTE MIXTO · {desglose_tipos}"
            rango_lote = cand_short[:100]

    # Resolver servicio_resumen
    srv_list: list[str] = []
    if isinstance(servicios, dict):
        for fol in folios_ord:
            s = str(servicios.get(fol) or "").strip()
            if s and s not in srv_list:
                srv_list.append(s)
    elif isinstance(servicios, (list, tuple, set)):
        for s_raw in servicios:
            s = str(s_raw or "").strip()
            if s and s not in srv_list:
                srv_list.append(s)
    elif isinstance(servicios, str) and servicios.strip():
        srv_list.append(servicios.strip())

    if not srv_list:
        srv_list = servicios_from_items

    if srv_list:
        servicio_resumen = " + ".join(srv_list) if len(srv_list) <= 3 else f"{' + '.join(srv_list[:2])} (+{len(srv_list) - 2})"
    else:
        servicio_resumen = desglose_tipos

    return {
        "es_lote_mixto": es_lote_mixto,
        "total": total,
        "folios_ordenados": folios_ord,
        "grupos_por_prefijo": grupos_por_prefijo,
        "folios_resumen": folios_resumen,
        "etiqueta_lote": etiqueta_lote,
        "rango_lote": rango_lote,
        "desglose_tipos": desglose_tipos,
        "servicio_resumen": servicio_resumen,
        "modalidad": str(modalidad or "").strip(),
    }
