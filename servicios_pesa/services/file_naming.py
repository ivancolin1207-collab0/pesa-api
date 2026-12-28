"""
file_naming.py — Helper centralizado para nomenclatura de PDFs y ZIPs en PESA.

Unifica en Backend (FastAPI / Render) y Desktop (Windows PyQt6) el estándar:
  PDF individual:
    {FOLIO}-{EMPRESA}-{ID_INSTRUMENTO}-{TIPO_SERVICIO}[-{CCA_ANOTADO}].pdf
  Lote comprimido (.zip):
    {FOLIO_INI}_a_{FOLIO_FIN}-{EMPRESA}-{TIPO_SERVICIO}[-{CCA_UNICO}].zip
"""
from __future__ import annotations

import json
import re
import unicodedata
from typing import Any, Iterable, Mapping, Optional, Sequence
from urllib.parse import quote

from services.folio_2027_service import sanitizar_folio_archivo

MAX_FILENAME_LEN = 155

_ILLEGAL_WIN_RE = re.compile(r'[\\/:*?"<>|\r\n\t]+')
_MULTI_SPACE_RE = re.compile(r"\s+")
_MULTI_DASH_RE = re.compile(r"-{2,}")
_CORP_SUFFIX_RE = re.compile(
    r"(?i)[,\s]+("
    r"S\.?\s*A\.?\s*P\.?\s*I\.?\s*(?:DE\s*C\.?\s*V\.?)?|"
    r"S\.?\s*A\.?\s*(?:DE\s*C\.?\s*V\.?)?|"
    r"S\.?\s*DE\s*R\.?\s*L\.?\s*(?:DE\s*C\.?\s*V\.?)?|"
    r"S\.?\s*C\.?|"
    r"A\.?\s*C\.?|"
    r"INC\.?|LLC\.?|LTDA\.?"
    r")\.?$"
)

_ID_PLACEHOLDERS = frozenset({
    "",
    "none",
    "null",
    "sin id",
    "sin_id",
    "sinid",
    "s/id",
    "s-id",
    "sid",
    "s/n",
    "sn",
    "n/a",
    "na",
    "no aplica",
    "sin asignar",
    "-",
    "--",
    "---",
    "pendiente",
    "tipo",
    "marca",
    "modelo",
    "serie",
    "alcance",
})

_CCA_INVALID_NORM = frozenset({
    "",
    "none",
    "null",
    "pendiente",
    "n/a",
    "na",
    "no aplica",
    "sin asignar",
    "listo",
    "si",
    "no",
    "entregado",
    "entregada",
    "completado",
    "completa",
    "completo",
    "ok",
    "-",
    "--",
    "---",
})


def _strip_accents(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", str(text or ""))
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def sanitizar_segmento_archivo(
    texto: Any,
    *,
    max_len: Optional[int] = None,
    conservar_puntos: bool = True,
    quitar_sufijo_social: bool = False,
) -> str:
    """Normaliza y sanitiza un segmento para nombres de archivo seguros en Windows y ZIP."""
    if texto is None:
        return ""
    raw = str(texto).strip()
    if not raw:
        return ""

    s = _strip_accents(raw)
    if s.strip().lower() in ("none", "null", "--"):
        return ""

    if quitar_sufijo_social:
        # Iterar por si hay punto o coma final tras el sufijo
        for _ in range(2):
            cleaned = _CORP_SUFFIX_RE.sub("", s).strip(" ,")
            if cleaned == s:
                break
            s = cleaned

    s = _ILLEGAL_WIN_RE.sub(" ", s)
    s = s.replace("'", "").replace('"', "")
    if not conservar_puntos:
        s = s.replace(".", "")

    s = _MULTI_SPACE_RE.sub(" ", s)
    # Normalizar guiones rodeados de demasiados espacios o repetidos
    s = re.sub(r"\s*-\s*", "-", s)
    s = _MULTI_DASH_RE.sub("-", s)
    s = s.strip(" -.")

    if max_len and len(s) > max_len:
        s = s[:max_len].strip(" -.")
    return s


def limpiar_cca_real(valor: Any) -> Optional[str]:
    """
    Retorna el folio CCA real sanitizado (ej. 'CCA.26.01960') o None si es un estado
    genérico ('Pendiente', 'N/A', 'Entregado', vacío, sin dígitos, etc.).
    """
    if valor is None:
        return None
    raw = str(valor).strip()
    if not raw:
        return None
    norm_low = _strip_accents(raw).lower().strip()
    norm_low = _MULTI_SPACE_RE.sub(" ", norm_low)
    if norm_low in _CCA_INVALID_NORM:
        return None

    sanitized = sanitizar_segmento_archivo(raw, max_len=36, conservar_puntos=True)
    if not sanitized:
        return None
    if not any(ch.isdigit() for ch in sanitized):
        return None
    return sanitized


def _parse_dt_json(raw_dt: Any) -> dict[str, Any]:
    if isinstance(raw_dt, Mapping):
        return dict(raw_dt)
    if isinstance(raw_dt, str) and raw_dt.strip():
        try:
            parsed = json.loads(raw_dt)
            if isinstance(parsed, Mapping):
                return dict(parsed)
        except Exception:
            pass
    return {}


def _is_placeholder_id(val: Any) -> bool:
    s = _strip_accents(str(val or "")).strip().lower()
    s = _MULTI_SPACE_RE.sub(" ", s)
    return s in _ID_PLACEHOLDERS


def extraer_id_instrumento(orden: Mapping[str, Any]) -> str:
    """
    Extrae el ID / Tag del instrumento con fallback seguro a modelo.
    Si el valor está vacío o es un placeholder ('Sin id', 'S/N', '-', etc.), retorna ''.
    """
    if not isinstance(orden, Mapping):
        return ""

    dt = _parse_dt_json(orden.get("datos_tecnicos_json"))
    sub_dicts: list[Mapping[str, Any]] = [orden, dt]
    for sub_k in ("datos_instrumento", "datos_metrologicos", "equipo"):
        sub = dt.get(sub_k)
        if isinstance(sub, Mapping):
            sub_dicts.append(sub)
    for arr_k in ("indicadores", "cajas_sumadoras"):
        arr_v = dt.get(arr_k)
        if isinstance(arr_v, list) and arr_v and isinstance(arr_v[0], Mapping):
            sub_dicts.append(arr_v[0])

    keys_prioridad = (
        "id_instrumento",
        "id_equipo",
        "id_indicador",
        "id_indicador_equipo",
        "tag_bascula",
        "serie_id",
        "identificacion",
        "tag",
        "equipo_id",
        "numero_economico",
    )
    for d in sub_dicts:
        for k in keys_prioridad:
            cand = d.get(k)
            if not _is_placeholder_id(cand):
                clean = sanitizar_segmento_archivo(cand, max_len=32, conservar_puntos=True)
                if clean and not _is_placeholder_id(clean):
                    return clean

    for d in sub_dicts:
        cand_mod = d.get("modelo")
        if not _is_placeholder_id(cand_mod):
            clean = sanitizar_segmento_archivo(cand_mod, max_len=28, conservar_puntos=True)
            if clean and not _is_placeholder_id(clean):
                return clean

    return ""


def extraer_cca_anotado(
    orden: Mapping[str, Any],
    recepcion_meta: Optional[Mapping[str, Any]] = None,
    *,
    es_lote: bool = False,
) -> Optional[str]:
    """
    Extrae el folio CCA real capturado para una orden o grupo de Control de Recepción.
    Ignora 'Pendiente', 'N/A', 'Entregado', vacíos o textos sin folio numérico.
    """
    dt = _parse_dt_json(orden.get("datos_tecnicos_json")) if isinstance(orden, Mapping) else {}
    sub_dicts: list[Mapping[str, Any]] = [orden, dt] if isinstance(orden, Mapping) else []
    for sub_k in ("datos_instrumento", "datos_metrologicos", "equipo"):
        sub = dt.get(sub_k)
        if isinstance(sub, Mapping):
            sub_dicts.append(sub)

    cca_orden: Optional[str] = None
    for d in sub_dicts:
        for k in ("cca_anotado", "numero_cca", "folio_cca", "certificado_cca", "cca", "num_cca", "no_cca"):
            val = limpiar_cca_real(d.get(k))
            if val:
                cca_orden = val
                break
        if cca_orden:
            break

    cca_rec: Optional[str] = None
    if isinstance(recepcion_meta, Mapping):
        for k in ("cert_bs", "certificado_bs", "folio_cca", "numero_cca", "certificado_cca", "cca"):
            val = limpiar_cca_real(recepcion_meta.get(k))
            if val:
                cca_rec = val
                break

    if es_lote:
        return cca_orden or cca_rec
    return cca_rec or cca_orden


def _normalizar_servicio_archivo(servicio: Any, folio: str) -> str:
    folio_up = str(folio or "").strip().upper()
    if folio_up.startswith("ENT-"):
        folio_up = folio_up[4:]
    raw = str(servicio or "").strip()
    raw_low = _strip_accents(raw).lower()

    if folio_up.startswith("OSOI-"):
        if not raw_low or raw_low in (
            "servicio", "none", "null", "osoi",
            "revision indicadores", "observaciones indicadores",
            "formato de revision de indicador(es)",
            "revision de indicador(es)",
        ):
            return "Revision Indicadores"
    elif folio_up.startswith("OSOCS-"):
        if not raw_low or raw_low in (
            "servicio", "none", "null", "osocs",
            "revision caja sumadora", "observaciones caja sumadora",
            "formato de revision de caja sumadora(s)",
            "revision de caja sumadora(s)",
        ):
            return "Revision Caja Sumadora"
    elif folio_up.startswith("OSOCC-"):
        if not raw_low or raw_low in (
            "servicio", "none", "null", "observaciones celda",
            "formato de diagnostico y revision de celda de carga",
            "diagnostico y revision de celda de carga (osocc)",
        ):
            return "Revision Celdas"
    elif folio_up.startswith("OSOB-"):
        if not raw_low or raw_low in (
            "servicio", "none", "null",
            "formato de inspeccion y revision de basculas",
            "inspeccion y revision de basculas (osob)",
        ):
            return "Observaciones"

    clean = sanitizar_segmento_archivo(raw, max_len=42, conservar_puntos=False)
    if not clean or clean.lower() in ("servicio", "none", "null"):
        if folio_up.startswith("RMA-"):
            return "Remision Refacciones"
        if folio_up.startswith("RE-"):
            return "Revision"
        return "Ajuste" if "ajuste" in raw_low else "Calibracion"
    return clean


def _resolver_empresa_archivo(
    empresa_raw: Any,
    folio: str,
    *,
    quitar_sufijo_social: bool = False,
    max_len: int = 55,
) -> str:
    folio_up = str(folio or "").strip().upper()
    if folio_up.startswith("ENT-"):
        folio_up = folio_up[4:]
    s = sanitizar_segmento_archivo(
        empresa_raw,
        max_len=max_len,
        conservar_puntos=True,
        quitar_sufijo_social=quitar_sufijo_social,
    )
    low = s.lower()
    if not s or low in ("cliente", "none", "null", "empresa", "sin cliente"):
        if folio_up.startswith(("OSOCC-", "OSOI-", "OSOCS-")):
            return "Basculas PESA"
        if "pilgrim" in str(empresa_raw or "").lower():
            return "Pilgrims Pride"
        return "Empresa"
    return s


def _ensamblar_con_limite(
    prefix: str,
    empresa_raw: Any,
    folio_ref: str,
    extra_parts: list[str],
    ext: str,
    max_total: int = MAX_FILENAME_LEN,
) -> str:
    def _join(emp: str) -> str:
        partes = [p for p in [prefix, emp, *extra_parts] if p]
        joined = _MULTI_DASH_RE.sub("-", "-".join(partes)).strip(" -.")
        return f"{joined}{ext}"

    emp_full = _resolver_empresa_archivo(
        empresa_raw, folio_ref, quitar_sufijo_social=False, max_len=55
    )
    cand = _join(emp_full)
    if len(cand) <= max_total:
        return cand

    emp_sin_soc = _resolver_empresa_archivo(
        empresa_raw, folio_ref, quitar_sufijo_social=True, max_len=55
    )
    cand2 = _join(emp_sin_soc)
    if len(cand2) <= max_total:
        return cand2

    fixed_len = len(_join("")) + 1  # '-' adicional antes de empresa
    avail_emp = max(12, max_total - fixed_len)
    emp_cut = emp_sin_soc[:avail_emp].strip(" -.") or "Empresa"
    res = _join(emp_cut)
    if len(res) > max_total:
        # Si incluso con empresa corta excede (ej. servicio largo), recortar servicio ligeramente
        stem = res[:-len(ext)]
        res = f"{stem[:max_total - len(ext)].strip(' -.')}{ext}"
    return res


def construir_nombre_archivo_pdf(
    orden: Mapping[str, Any],
    recepcion_meta: Optional[Mapping[str, Any]] = None,
    *,
    es_lote: bool = False,
) -> str:
    """
    Construye el nombre estandarizado del PDF:
      {FOLIO}-{EMPRESA}-{ID_INSTRUMENTO}-{TIPO_SERVICIO}[-{CCA_ANOTADO}].pdf
    Conserva los puntos internos del CCA anotado y garantiza longitud <= 155 chars.
    """
    o = orden if isinstance(orden, Mapping) else {}
    dt = _parse_dt_json(o.get("datos_tecnicos_json"))

    folio_raw = o.get("folio_os") or o.get("folio") or dt.get("folio_os") or "OS-26"
    folio_fs = sanitizar_folio_archivo(folio_raw) or "OS-26"
    folio = sanitizar_segmento_archivo(folio_fs, max_len=36, conservar_puntos=True) or "OS-26"

    empresa_raw = (
        o.get("empresa")
        or o.get("cliente_nombre")
        or o.get("cliente")
        or o.get("razon_social")
        or dt.get("empresa")
        or dt.get("cliente")
        or ""
    )
    id_inst = extraer_id_instrumento(o)
    srv_raw = o.get("tipo_servicio") or o.get("servicio") or dt.get("tipo_servicio") or ""
    servicio = _normalizar_servicio_archivo(srv_raw, folio)
    cca = extraer_cca_anotado(o, recepcion_meta, es_lote=es_lote)

    extra = [p for p in (id_inst, servicio, cca or "") if p]
    return _ensamblar_con_limite(folio, empresa_raw, folio, extra, ".pdf")


def construir_nombre_archivo_lote_zip(
    folios: Sequence[str],
    empresa: Any,
    servicio: Any,
    ccas: Optional[Iterable[Any]] = None,
) -> str:
    """
    Construye el nombre estandarizado del archivo comprimido .zip para lotes:
      {FOLIO_INI}_a_{FOLIO_FIN}-{EMPRESA}-{TIPO_SERVICIO}[-{CCA_UNICO}].zip
      o para OS dual 2027: {OS-27-001_01-03}-{EMPRESA}-{TIPO_SERVICIO}[-{CCA_UNICO}].zip
    """
    from services.lote_format import _es_mismo_lote_dual, formatear_resumen_lote, ordenar_folios_lote

    clean_folios = ordenar_folios_lote([
        str(f or "").strip()
        for f in (folios or [])
        if str(f or "").strip()
    ])
    res_lote = formatear_resumen_lote(clean_folios)
    if not clean_folios:
        prefix = "Lote_PESA"
        folio_ref = ""
    elif len(clean_folios) == 1 or clean_folios[0] == clean_folios[-1]:
        prefix = sanitizar_folio_archivo(clean_folios[0])
        folio_ref = clean_folios[0]
    elif res_lote.get("es_lote_mixto"):
        seg_mix = res_lote.get("folios_resumen", "").replace(" + ", "_").replace("..", "-").replace("/", "_")
        prefix = sanitizar_segmento_archivo(f"LOTE_MIXTO_{seg_mix}", max_len=58, conservar_puntos=True) or f"LOTE_MIXTO_{sanitizar_folio_archivo(clean_folios[0])}"
        folio_ref = clean_folios[0]
    else:
        dual_res = _es_mismo_lote_dual(clean_folios)
        if dual_res:
            prefix = sanitizar_folio_archivo(dual_res)
        else:
            prefix = f"{sanitizar_folio_archivo(clean_folios[0])}_a_{sanitizar_folio_archivo(clean_folios[-1])}"
        folio_ref = clean_folios[0]

    srv_clean = _normalizar_servicio_archivo(servicio, folio_ref)

    cca_unico = ""
    if ccas is not None:
        cca_list = list(ccas)
        valid_ccas = [limpiar_cca_real(c) for c in cca_list]
        non_empty = {c for c in valid_ccas if c}
        # Solo incluir si hay exactamente 1 CCA real compartido y ningún elemento faltante
        if len(non_empty) == 1 and all(bool(c) for c in valid_ccas):
            cca_unico = next(iter(non_empty))

    extra = [p for p in (srv_clean, cca_unico) if p]
    # Para ZIP preferimos empresa sin sufijo societario si no cabe, o limpia
    return _ensamblar_con_limite(prefix, empresa, folio_ref, extra, ".zip")


def desambiguar_nombre_en_zip(nombre_pdf: str, usados: dict[str, int]) -> str:
    """Evita colisiones dentro de un ZIP añadiendo _2, _3 antes de la extensión."""
    clean = str(nombre_pdf or "documento.pdf").strip() or "documento.pdf"
    key = clean.lower()
    count = int(usados.get(key, 0)) + 1
    usados[key] = count
    if count == 1:
        return clean
    if "." in clean:
        stem, ext = clean.rsplit(".", 1)
        return f"{stem}_{count}.{ext}"
    return f"{clean}_{count}"


def construir_content_disposition(filename: str) -> str:
    """Genera header Content-Disposition seguro con filename ASCII y filename* UTF-8."""
    fs_safe = sanitizar_folio_archivo(filename) or "documento"
    clean = sanitizar_segmento_archivo(fs_safe, conservar_puntos=True) or "documento"
    ascii_safe = clean.replace('"', "").replace("'", "")
    return f'attachment; filename="{ascii_safe}"; filename*=UTF-8\'\'{quote(clean)}'
