# -*- coding: utf-8 -*-
"""Generador de Informe de Servicio (Ajuste Metrológico) de 2 páginas en ReportLab.

Genera el documento PDF corporativo de Pesaje Sistemas y Automatización con fondo blanco
puro (#FFFFFF), tipografía Helvetica, acento PESA Red (#C8102E) y dos hojas
estructuradas con encabezado limpio, numeración "Pág. 1 de 2" / "Pág. 2 de 2" y
marca de agua en Modo Entrenamiento o Pendiente de Aprobación.
"""
from __future__ import annotations

import base64
import io
import os
import sys
import threading
from datetime import datetime
import math
from typing import Any, Dict, List, Optional, Tuple
from xml.sax.saxutils import escape as _xml_escape

from reportlab.graphics import renderPDF
from reportlab.graphics.shapes import Circle, Drawing, Line, PolyLine, Polygon, Rect, String
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfgen import canvas
from reportlab.platypus import Paragraph

from nom010_engine import (
    _TRAMOS_NOM010,
    clasificar_instrumento_nom010,
    evaluar_mediciones_nom010,
    formatear_lectura_d,
    formatear_resumen_intervalos,
    obtener_d_para_carga,
    parse_intervalos_lista,
)
try:
    from services.os_pdf_generator import es_linealidad_sustitucion
except Exception:  # pragma: no cover - fallback aislado
    def es_linealidad_sustitucion(os_data: Optional[Dict[str, Any]], exactitud_rows: Optional[List[Dict[str, Any]]] = None) -> bool:
        d = os_data or {}
        if any(bool(d.get(k)) for k in (
            "aplica_cargas_sustitucion", "aplica_enlaces_sustitucion", "aplica_sustitucion",
            "usa_sustitucion", "es_sustitucion", "modo_sustitucion", "enlaces_sustitucion",
            "cargas_sustitucion", "es_enlace_sustitucion",
        )):
            return True
        return any(
            isinstance(r, dict) and any(
                r.get(k) not in (None, "", "-")
                for k in ("agua", "agua_kg", "agua_pesas", "agua_pesas_kg", "carga_sustitucion", "peso_sustitucion", "regreso", "regreso_kg")
            )
            for r in (exactitud_rows or [])
        )

# Colores corporativos estrictamente claros (blindado contra Dark Mode)
PESA_RED = colors.HexColor("#C8102E")
TEXT_DARK = colors.HexColor("#1D1D1F")
TEXT_MUTED = colors.HexColor("#5C5C62")
TEXT_LABEL = colors.HexColor("#6B7280")
TEXT_SUMMARY_LBL = colors.HexColor("#4B5563")
TEXT_LIGHT_HINT = colors.HexColor("#86868B")
BORDER_GRAY = colors.HexColor("#D2D2D7")
SUMMARY_BORDER = colors.HexColor("#E5E7EB")
LINE_GRAY = colors.HexColor("#E5E5EA")
BG_SUBTLE = colors.HexColor("#F5F5F7")
BG_CARD = colors.HexColor("#FAFAFC")
SUMMARY_BG = colors.HexColor("#F8F9FA")
BG_TINT_RED = colors.HexColor("#FDF2F4")
GREEN_OK = colors.HexColor("#15803D")
RED_FAIL = colors.HexColor("#B91C1C")
WATERMARK_COLOR = colors.Color(0.78, 0.06, 0.18, alpha=0.14)
REVIEW_WATERMARK_COLOR = colors.Color(0.42, 0.08, 0.14, alpha=0.10)

HEX_TEXT_DARK = "#1D1D1F"
HEX_SUMMARY_LBL = "#4B5563"

# Escala tipográfica única y centralizada (Helvetica / Helvetica-Bold)
FONT_REGULAR = "Helvetica"
FONT_BOLD = "Helvetica-Bold"
FONT_OBLIQUE = "Helvetica-Oblique"
FONT_SECTION_TITLE = (FONT_BOLD, 9.0, TEXT_DARK)
FONT_FIELD_LABEL = (FONT_BOLD, 6.8, TEXT_LABEL)
FONT_FIELD_VALUE = (FONT_REGULAR, 8.5, TEXT_DARK, 11.0)
FONT_TABLE_HEADER = (FONT_BOLD, 7.5, TEXT_DARK)
FONT_TABLE_CELL = (FONT_REGULAR, 7.8, TEXT_DARK)
FONT_SUMMARY_LABEL = (FONT_REGULAR, 7.5, TEXT_SUMMARY_LBL)
FONT_SUMMARY_VALUE = (FONT_BOLD, 7.8, TEXT_DARK)
FONT_NOTE_SMALL = (FONT_REGULAR, 7.5, TEXT_SUMMARY_LBL, 10.5)
FONT_FOOTER = (FONT_REGULAR, 7.5, TEXT_LABEL)
FONT_FOOTER_PAGE = (FONT_BOLD, 7.5, TEXT_DARK)


def _clean_pdf_txt(val: Any, fallback: str = "-") -> str:
    """Normaliza texto para fuentes estándar Helvetica evitando glifos rotos."""
    if val is None:
        return fallback
    s = str(val)
    for bad, rep in (
        ("\u2014", "-"),
        ("\u2013", "-"),
        ("\u2022", "-"),
        ("\u25a0", "-"),
        ("\u25aa", "-"),
        ("\u25cf", "-"),
        ("\u2032", "'"),
        ("\u2019", "'"),
        ("\u2018", "'"),
        ("\u00b4", "'"),
        ("\u00a0", " "),
        ("\r", " "),
    ):
        s = s.replace(bad, rep)
    s = s.strip()
    return s if s else fallback


def _resolver_recurso_img(nombre: str) -> Optional[str]:
    """Localiza imágenes corporativas en desarrollo o paquete PyInstaller."""
    base_dir = os.path.dirname(os.path.abspath(__file__))
    candidates = [
        os.path.join(base_dir, "Img", nombre),
        os.path.join(base_dir, "..", "Img", nombre),
        os.path.join(os.getcwd(), "Img", nombre),
        os.path.join(os.getcwd(), "servicios_pesa", "Img", nombre),
    ]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.insert(0, os.path.join(meipass, "Img", nombre))
        candidates.insert(1, os.path.join(meipass, nombre))
    for path in candidates:
        if path and os.path.exists(path):
            return path
    return None


def _decode_b64_image(raw_b64: Optional[str]) -> Optional[ImageReader]:
    if not raw_b64:
        return None
    s = str(raw_b64).strip()
    if not s:
        return None
    if "," in s and s.lower().startswith("data:"):
        s = s.split(",", 1)[1].strip()
    try:
        data = base64.b64decode(s)
        if not data:
            return None
        try:
            from PIL import Image

            im = Image.open(io.BytesIO(data))
            if im.mode in ("RGBA", "LA", "P"):
                rgba = im.convert("RGBA")
                bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
                flat = Image.alpha_composite(bg, rgba).convert("RGB")
                buf = io.BytesIO()
                flat.save(buf, format="PNG")
                buf.seek(0)
                return ImageReader(buf)
        except Exception:
            pass
        return ImageReader(io.BytesIO(data))
    except Exception:
        return None


def _fmt_num(val: Any, unit: str = "", sep_miles: bool = True) -> str:
    if val is None or val == "":
        return "-"
    try:
        f = float(val)
        if abs(f) < 1e-12:
            f = 0.0
        if abs(f - round(f)) < 1e-9:
            iv = int(round(f))
            txt = f"{iv:,}".replace(",", " ") if (sep_miles and abs(iv) >= 1000) else str(iv)
        else:
            raw = f"{f:.4f}".rstrip("0").rstrip(".")
            if sep_miles and "." in raw:
                ent, dec = raw.split(".", 1)
                sign = "-" if ent.startswith("-") else ""
                e_abs = ent.lstrip("-")
                if len(e_abs) >= 4:
                    ent = f"{sign}{int(e_abs):,}".replace(",", " ")
                txt = f"{ent}.{dec}"
            else:
                txt = raw
    except Exception:
        txt = _clean_pdf_txt(val)
    u_clean = _clean_pdf_txt(unit, "")
    return f"{txt} {u_clean}".strip() if u_clean else txt


def _fmt_d(val: Any, div_e: Any, unit: str = "", sep_miles: bool = True) -> str:
    """Formatea lecturas y errores preservando exactamente los decimales de `d`."""
    if val is None or val == "":
        return "-"
    txt = formatear_lectura_d(val, div_e, unidad=_clean_pdf_txt(unit, ""), sep_miles=sep_miles)
    return _clean_pdf_txt(txt, "-") if txt else "-"


def _fmt_fecha(val: Any) -> str:
    if not val:
        return datetime.now().strftime("%d/%m/%Y")
    if hasattr(val, "strftime"):
        try:
            return val.strftime("%d/%m/%Y")
        except Exception:
            pass
    s = _clean_pdf_txt(val, "")
    for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(s[:len(fmt)], fmt).strftime("%d/%m/%Y")
        except Exception:
            pass
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        return f"{s[8:10]}/{s[5:7]}/{s[0:4]}"
    return s or datetime.now().strftime("%d/%m/%Y")


def _parse_bool(val: Any, default: bool = True) -> bool:
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    s = str(val).strip().upper()
    if not s:
        return default
    return s not in ("NO", "N", "0", "FALSE", "F")


def _int_opt(val: Any) -> Optional[int]:
    if val is None or isinstance(val, bool):
        return None
    try:
        n = int(float(str(val).strip()))
        return n if n > 0 else None
    except Exception:
        return None


def _draw_paragraph_box(
    c: canvas.Canvas,
    text: str,
    x: float,
    y: float,
    w: float,
    h: float,
    *,
    font_name: str = "Helvetica",
    font_size: float = 7.8,
    leading: Optional[float] = None,
    color=TEXT_DARK,
    align: int = TA_LEFT,
    valign: str = "middle",
) -> None:
    """Dibuja texto con salto de línea automático usando ReportLab Paragraph sin recortes."""
    clean = _clean_pdf_txt(text, "-")
    lead = leading or (font_size + 1.8)
    style = ParagraphStyle(
        name="_cell_p",
        fontName=font_name,
        fontSize=font_size,
        leading=lead,
        textColor=color,
        alignment=align,
    )
    p = Paragraph(_xml_escape(clean).replace("\n", "<br/>"), style)
    pw, ph = p.wrapOn(c, max(8.0, w), max(8.0, h))
    if valign == "top":
        dy = y + h - ph
    elif valign == "bottom":
        dy = y
    else:
        dy = y + max(0.0, (h - ph) / 2.0)
    p.drawOn(c, x, dy)


def _draw_training_watermark(c: canvas.Canvas, w: float, h: float) -> None:
    c.saveState()
    c.translate(w / 2.0, h / 2.0)
    c.rotate(34)
    c.setFillColor(WATERMARK_COLOR)
    c.setFont("Helvetica-Bold", 26)
    c.drawCentredString(0, 18, "MODO ENTRENAMIENTO")
    c.setFont("Helvetica-Bold", 18)
    c.drawCentredString(0, -10, "SIN VALIDEZ OFICIAL")
    c.restoreState()


def _draw_review_watermark(c: canvas.Canvas, w: float, h: float) -> None:
    c.saveState()
    c.translate(w / 2.0, h / 2.0)
    c.rotate(34)
    c.setFillColor(REVIEW_WATERMARK_COLOR)
    c.setFont("Helvetica-Bold", 22)
    c.drawCentredString(0, 14, "EN REVISIÓN")
    c.setFont("Helvetica-Bold", 14)
    c.drawCentredString(0, -8, "PENDIENTE DE APROBACIÓN")
    c.restoreState()


def _draw_header(c: canvas.Canvas, w: float, h: float, margin: float, data: Dict[str, Any]) -> float:
    """Dibuja el encabezado corporativo PESA limpio sin recorte con la caja de folio."""
    top_y = h - 14 * mm
    logo_path = _resolver_recurso_img("logo_pesa.png")
    if logo_path:
        try:
            c.drawImage(
                logo_path,
                margin,
                top_y - 12 * mm,
                width=42 * mm,
                height=13 * mm,
                preserveAspectRatio=True,
                mask="auto",
            )
        except Exception:
            pass

    title_x = margin + 45 * mm
    c.setFillColor(TEXT_DARK)
    c.setFont("Helvetica-Bold", 10.8)
    c.drawString(title_x, top_y - 3.5 * mm, "PESAJE SISTEMAS Y AUTOMATIZACIÓN")
    c.setFillColor(PESA_RED)
    c.setFont("Helvetica-Bold", 9.4)
    c.drawString(title_x, top_y - 9.0 * mm, "INFORME DE SERVICIO - AJUSTE METROLÓGICO")

    # Caja derecha con número de informe y folio OS
    box_w = 54 * mm
    box_h = 15.5 * mm
    box_x = w - margin - box_w
    box_y = top_y - box_h + 1 * mm
    c.setStrokeColor(PESA_RED)
    c.setLineWidth(1.0)
    c.setFillColor(BG_TINT_RED)
    c.roundRect(box_x, box_y, box_w, box_h, 2 * mm, stroke=1, fill=1)

    raw_num_inf = str(data.get("numero_informe") or "").strip()
    es_pendiente_folio = not raw_num_inf
    num_inf = _clean_pdf_txt(raw_num_inf) if raw_num_inf else "PENDIENTE DE FOLIO"
    folio_os = _clean_pdf_txt(data.get("folio_os") or "-")
    fecha_emision = _fmt_fecha(data.get("fecha_emision") or data.get("fecha_servicio"))

    c.setFillColor(PESA_RED)
    c.setFont("Helvetica-Bold", 6.8)
    c.drawCentredString(box_x + box_w / 2.0, box_y + box_h - 3.9 * mm, "NÚMERO DE INFORME")
    c.setFillColor(TEXT_MUTED if es_pendiente_folio else TEXT_DARK)
    c.setFont("Helvetica-Bold", 8.6 if es_pendiente_folio else 11)
    c.drawCentredString(box_x + box_w / 2.0, box_y + box_h - 8.6 * mm, num_inf)
    c.setFillColor(TEXT_MUTED)
    c.setFont("Helvetica", 6.9)
    c.drawCentredString(box_x + box_w / 2.0, box_y + 2.1 * mm, f"OS: {folio_os}  |  {fecha_emision}")

    line_y = box_y - 3.0 * mm
    c.setStrokeColor(PESA_RED)
    c.setLineWidth(1.2)
    c.line(margin, line_y, w - margin, line_y)
    return line_y - 3.8 * mm


def _draw_footer(c: canvas.Canvas, w: float, margin: float, page_num: int, total_pages: int = 2) -> None:
    fy = 12.5 * mm
    c.setStrokeColor(BORDER_GRAY)
    c.setLineWidth(0.7)
    c.line(margin, fy + 3.8 * mm, w - margin, fy + 3.8 * mm)
    c.setFillColor(FONT_FOOTER[2])
    c.setFont(FONT_FOOTER[0], FONT_FOOTER[1])
    c.drawString(
        margin,
        fy,
        "Pesaje Sistemas y Automatización - Servicio Técnico y Metrología | Informe de Ajuste conforme a NOM-010-SCFI-1994",
    )
    c.setFont(FONT_FOOTER_PAGE[0], FONT_FOOTER_PAGE[1])
    c.setFillColor(FONT_FOOTER_PAGE[2])
    c.drawRightString(w - margin, fy, f"Pág. {page_num} de {total_pages}")


def _draw_section_bar(
    c: canvas.Canvas,
    x: float,
    y: float,
    width: float,
    title: str,
    bar_h: float = 16.0,
    after_gap: float = 4.0,
) -> float:
    c.setFillColor(BG_SUBTLE)
    c.setStrokeColor(BORDER_GRAY)
    c.setLineWidth(0.55)
    c.rect(x, y - bar_h, width, bar_h, stroke=1, fill=1)
    c.setFillColor(PESA_RED)
    c.rect(x, y - bar_h, 2.0 * mm, bar_h, stroke=0, fill=1)
    c.setFillColor(FONT_SECTION_TITLE[2])
    c.setFont(FONT_SECTION_TITLE[0], FONT_SECTION_TITLE[1])
    text_y = y - bar_h + (bar_h - FONT_SECTION_TITLE[1]) * 0.42 + 1.0
    c.drawString(x + 4.0 * mm, text_y, _clean_pdf_txt(title))
    return y - bar_h - after_gap


def _draw_kv_grid_wrapped(
    c: canvas.Canvas,
    x: float,
    y: float,
    width: float,
    rows: List[List[Tuple[str, str, Optional[float]]]],
    min_row_h: float = 27.5,
    v_pad_pt: float = 4.5,
    after_gap_pt: float = 10.0,
    val_leading: Optional[float] = None,
) -> float:
    """Cuadrícula KV con envoltura de texto real (cero truncamientos '...') y escala tipográfica fija."""
    curr_y = y
    c.setLineWidth(0.5)
    eff_leading = val_leading if val_leading is not None else FONT_FIELD_VALUE[3]
    lbl_font, lbl_size, lbl_color = FONT_FIELD_LABEL
    val_font, val_size, val_color, _ = FONT_FIELD_VALUE
    for row in rows:
        col_widths: List[float] = []
        specified = [r[2] for r in row if r[2] is not None]
        rem_w = width - sum(w_f * width for w_f in specified)
        unspecified_cnt = sum(1 for r in row if r[2] is None)
        for _, _, frac in row:
            if frac is not None:
                col_widths.append(width * frac)
            else:
                col_widths.append(rem_w / max(1, unspecified_cnt))

        # Calcular alto requerido por la fila según líneas envueltas
        rendered_cells = []
        max_h = min_row_h
        for (label, val, _), cw in zip(row, col_widths):
            clean_val = _clean_pdf_txt(val, "-")
            style = ParagraphStyle(
                name="_kv_v",
                fontName=val_font,
                fontSize=val_size,
                leading=eff_leading,
                textColor=val_color,
                alignment=TA_LEFT,
            )
            p = Paragraph(_xml_escape(clean_val), style)
            _, ph = p.wrapOn(c, max(12.0, cw - 11.0), 80 * mm)
            needed_h = max(min_row_h, v_pad_pt + lbl_size + 1.8 + ph + v_pad_pt - 1.2)
            if needed_h > max_h:
                max_h = needed_h
            rendered_cells.append((label, p, cw))

        cx = x
        for label, p, cw in rendered_cells:
            c.setStrokeColor(BORDER_GRAY)
            c.setFillColor(colors.white)
            c.rect(cx, curr_y - max_h, cw, max_h, stroke=1, fill=1)
            c.setFillColor(lbl_color)
            c.setFont(lbl_font, lbl_size)
            lbl_baseline_y = curr_y - v_pad_pt - 5.2
            c.drawString(cx + 5.5, lbl_baseline_y, _clean_pdf_txt(label).upper())
            _, ph = p.wrapOn(c, max(12.0, cw - 11.0), max_h)
            p_top = lbl_baseline_y - 2.2
            p.drawOn(c, cx + 5.5, p_top - ph)
            cx += cw
        curr_y -= max_h
    return curr_y - after_gap_pt


# -----------------------------------------------------------------------------
# Helpers de inferencia y gráficos vectoriales para Hoja 2 (Excentricidad)
# -----------------------------------------------------------------------------
LEYENDA_NO_EXC_OTRO = "Instrumento no apto para realizar prueba de excentricidad debido a su figura geométrica."

_NO_APLICA_META: Dict[str, Tuple[str, str]] = {
    "tolva": ("Tolva", "Tolva - pesaje de carga estática"),
    "tanque": ("Tanque", "Tanque - pesaje de carga estática"),
    "silo": ("Silo", "Silo - pesaje de carga estática"),
    "grua": ("Grúa / Colgante", "Grúa / Colgante - pesaje de carga suspendida"),
    "patin": ("Patín / Transpaleta", "Patín / Transpaleta - pesaje móvil de carga"),
    "otro": ("Otro", LEYENDA_NO_EXC_OTRO),
}


def _resolver_tipo_instrumento_limpio(datos: Dict[str, Any], default: str = "Báscula electrónica") -> str:
    """Retorna el tipo de instrumento real, resolviendo 'Otro' a su especificación."""
    raw = str(datos.get("tipo_instrumento") or datos.get("tipo_equipo") or "").strip()
    if raw.lower() in ("otro", "otro (especificar)"):
        espec = str(
            datos.get("tipo_instrumento_otro")
            or datos.get("excentricidad_otro_especificacion")
            or ""
        ).strip()
        if espec and espec.lower() not in ("otro", "otro (especificar)"):
            return espec
        return default
    return raw or default


def _inferir_tipo_no_aplica_informe(datos: Dict[str, Any]) -> Tuple[str, str, str]:
    """Determina `(clave, etiqueta, descripcion)` cuando no aplica excentricidad."""
    ico = str(datos.get("excentricidad_icono") or "").strip().upper()
    if ico == "OTRO":
        etiq, desc = _NO_APLICA_META["otro"]
        return ("otro", etiq, desc)
    if ico in ("GRUA", "PATIN", "TANQUE", "TOLVA", "SILO"):
        key_ico = ico.lower()
        etiq, desc = _NO_APLICA_META[key_ico]
        return (key_ico, etiq, desc)

    motivo_exp = str(
        datos.get("motivo_no_excentricidad")
        or datos.get("tipo_no_apto")
        or datos.get("motivo_no_aplica")
        or datos.get("tipo_no_aplica_exc")
        or ""
    ).strip()
    if motivo_exp.lower() in (
        "otro",
        "otro (especificar)",
        "otro (sin ícono — especificar)",
        "otro (sin icono — especificar)",
    ):
        etiq, desc = _NO_APLICA_META["otro"]
        return ("otro", etiq, desc)

    candidates = [
        motivo_exp,
        str(datos.get("tipo_instrumento") or ""),
        str(datos.get("tipo_equipo") or ""),
    ]
    for src in candidates:
        s = src.strip().lower()
        if not s:
            continue
        if any(k in s for k in ("grua", "grúa", "gancho", "colgante")):
            etiq, desc = _NO_APLICA_META["grua"]
            return ("grua", etiq, desc)
        if any(k in s for k in ("patin", "patín", "transpaleta", "patines")):
            etiq, desc = _NO_APLICA_META["patin"]
            return ("patin", etiq, desc)
        if "silo" in s and "tanque" not in s:
            etiq, desc = _NO_APLICA_META["silo"]
            return ("silo", etiq, desc)
        if "tanque" in s:
            etiq, desc = _NO_APLICA_META["tanque"]
            return ("tanque", etiq, desc)
        if "tolva" in s:
            etiq, desc = _NO_APLICA_META["tolva"]
            return ("tolva", etiq, desc)

    if str(datos.get("excentricidad_otro_especificacion") or "").strip() or motivo_exp:
        etiq, desc = _NO_APLICA_META["otro"]
        return ("otro", etiq, desc)

    etiq, desc = _NO_APLICA_META["tolva"]
    return ("tolva", etiq, desc)


def _es_instrumento_sin_excentricidad_explicito(datos: Dict[str, Any]) -> bool:
    """True si el tipo/motivo explícito indica que no aplica excentricidad."""
    ico = str(datos.get("excentricidad_icono") or "").strip().upper()
    if ico in ("OTRO", "TOLVA", "TANQUE", "SILO", "GRUA", "PATIN"):
        return True
    motivo_low = str(datos.get("motivo_no_excentricidad") or "").strip().lower()
    if motivo_low in ("otro", "otro (especificar)") or bool(str(datos.get("excentricidad_otro_especificacion") or "").strip()):
        return True
    txt = f"{motivo_low} {datos.get('tipo_instrumento') or ''}".lower()
    return any(k in txt for k in ("tolva", "tanque", "silo", "grua", "grúa", "gancho", "colgante", "patin", "patín", "transpaleta"))


def _inferir_forma_excentricidad(datos: Dict[str, Any], exc_rows: List[Dict[str, Any]]) -> Tuple[str, str]:
    """Devuelve `(forma_key, etiqueta)` en ('rectangular', 'circular', 'camionera')."""
    raw = " ".join([
        str(datos.get("forma_excentricidad") or ""),
        str(datos.get("geometria_excentricidad") or ""),
        str(datos.get("geometria_plataforma") or ""),
        str(datos.get("geometria_puntos") or ""),
        str(datos.get("tipo_instrumento") or ""),
    ]).lower()
    if any(k in raw for k in ("camion", "ferro", "puente", "secci")):
        return ("camionera", "Báscula Camionera")
    if "circular" in raw or "redond" in raw or "cilindr" in raw:
        return ("circular", "Plataforma Circular")
    # Inferir por nombres de posiciones en filas si no viene explícito
    pos_txt = " ".join(str(r.get("posicion") or r.get("punto") or "") for r in exc_rows).lower()
    if "seccion" in pos_txt or "sección" in pos_txt:
        return ("camionera", "Báscula Camionera")
    return ("rectangular", "Plataforma Rectangular")


def _draw_no_aplica_instrument_icon(c: canvas.Canvas, cx: float, cy: float, tipo_key: str) -> None:
    """Dibuja gráfico vectorial minimalista para Tolva, Tanque, Silo, Grúa o Patín."""
    stroke_col = TEXT_DARK
    accent_col = PESA_RED
    fill_col = colors.HexColor("#F2E8EA")
    c.saveState()
    c.setStrokeColor(stroke_col)
    c.setFillColor(fill_col)

    if tipo_key == "grua":
        c.translate(cx, cy)
        c.scale(0.88, 0.88)
        # Argolla superior
        c.setLineWidth(1.5)
        c.circle(0, 17, 4.5, fill=0, stroke=1)
        c.line(0, 12.5, 0, 9.5)
        # Cuerpo dinamómetro
        c.setFillColor(fill_col)
        c.roundRect(-10, -4, 20, 14, radius=2.5, fill=1, stroke=1)
        c.setFillColor(colors.white)
        c.rect(-6.5, 1.5, 13, 5.5, fill=1, stroke=1)
        c.setStrokeColor(accent_col)
        c.setLineWidth(1.8)
        c.line(0, -4, 0, -9)
        p = c.beginPath()
        p.moveTo(0, -9)
        p.curveTo(8.5, -10.5, 8.5, -20.5, 0, -20.5)
        p.curveTo(-5.5, -20.5, -6.5, -15, -2, -14)
        c.drawPath(p, stroke=1, fill=0)

    elif tipo_key == "patin":
        c.translate(cx, cy)
        c.scale(0.85, 0.85)
        c.setLineWidth(1.5)
        # Timón
        c.line(-12, 4, -19, 19)
        c.line(-23.5, 19, -14.5, 19)
        # Columna hidráulica + horquillas
        c.setFillColor(fill_col)
        c.rect(-14, -6, 8, 10.5, fill=1, stroke=1)
        c.rect(-6, -6, 26, 5.2, fill=1, stroke=1)
        # Ruedas con detalle rojo
        c.setStrokeColor(accent_col)
        c.circle(-11, -11, 4.0, fill=1, stroke=1)
        c.circle(15, -10, 3.2, fill=1, stroke=1)

    elif tipo_key == "tanque":
        c.translate(cx, cy)
        c.scale(0.76, 0.76)
        c.setLineWidth(1.5)
        # Cilindro horizontal/vertical con tapas elípticas
        c.setFillColor(fill_col)
        c.rect(-16, -9, 32, 20, fill=1, stroke=1)
        c.ellipse(-16, 7, 16, 15, stroke=1, fill=1)
        c.setLineWidth(1.1)
        c.ellipse(-16, -13, 16, -5, stroke=1, fill=0)
        # Soportes y celdas
        c.setStrokeColor(accent_col)
        c.setLineWidth(1.7)
        for dx in (-13, 0, 13):
            c.line(dx, -11, dx - 2.5, -20)
            c.line(dx, -11, dx + 2.5, -20)
            c.line(dx - 4.5, -20, dx + 4.5, -20)
        c.setStrokeColor(stroke_col)
        c.line(0, 15, 0, 21)
        c.line(-5, 21, 5, 21)

    elif tipo_key == "silo":
        c.translate(cx, cy)
        c.scale(0.78, 0.78)
        c.setLineWidth(1.4)
        c.setFillColor(fill_col)
        p_t = c.beginPath()
        p_t.moveTo(-11, 11)
        p_t.lineTo(0, 19.5)
        p_t.lineTo(11, 11)
        p_t.close()
        c.drawPath(p_t, stroke=1, fill=1)
        c.rect(-11, -6, 22, 17, fill=1, stroke=1)
        c.setLineWidth(0.9)
        c.line(-11, 5, 11, 5)
        c.line(-11, -0.5, 11, -0.5)
        c.setLineWidth(1.4)
        p_c = c.beginPath()
        p_c.moveTo(-11, -6)
        p_c.lineTo(-3, -14)
        p_c.lineTo(3, -14)
        p_c.lineTo(11, -6)
        p_c.close()
        c.drawPath(p_c, stroke=1, fill=1)
        c.setStrokeColor(accent_col)
        c.line(-9, -8, -11, -18)
        c.line(9, -8, 11, -18)

    else:  # tolva
        c.translate(cx, cy)
        c.scale(0.86, 0.86)
        c.setLineWidth(1.4)
        c.setFillColor(fill_col)
        c.rect(-14, 3, 28, 10.5, fill=1, stroke=1)
        p_v = c.beginPath()
        p_v.moveTo(-14, 3)
        p_v.lineTo(-4.5, -10)
        p_v.lineTo(4.5, -10)
        p_v.lineTo(14, 3)
        p_v.close()
        c.drawPath(p_v, stroke=1, fill=1)
        c.rect(-3.5, -14.5, 7, 4.5, fill=1, stroke=1)
        c.setStrokeColor(accent_col)
        c.setLineWidth(1.5)
        c.line(-18, 5, -14, 5)
        c.line(-14, 3, -14, -14.5)
        c.line(14, 5, 18, 5)
        c.line(14, 3, 14, -14.5)

    c.restoreState()


def _draw_numbered_dot(c: canvas.Canvas, px: float, py: float, label: str, dx: float, dy: float) -> None:
    c.setFillColor(PESA_RED)
    c.setStrokeColor(colors.white)
    c.setLineWidth(0.7)
    c.circle(px, py, 3.0, stroke=1, fill=1)
    c.setFillColor(TEXT_DARK)
    c.setFont("Helvetica-Bold", 6.5)
    c.drawString(px + dx, py + dy, label)


def _draw_receptor_diagram(
    c: canvas.Canvas,
    x: float,
    y: float,
    w: float,
    h: float,
    forma: str,
    etiqueta: str,
    num_pos: int = 5,
) -> None:
    """Dibuja el diagrama vectorial de posiciones de excentricidad dentro del recuadro derecho."""
    c.saveState()
    c.setFillColor(BG_CARD)
    c.setStrokeColor(BORDER_GRAY)
    c.setLineWidth(0.6)
    c.roundRect(x, y, w, h, 2.0 * mm, stroke=1, fill=1)

    # Título arriba y etiqueta abajo
    c.setFillColor(FONT_FIELD_LABEL[2])
    c.setFont(FONT_FIELD_LABEL[0], FONT_FIELD_LABEL[1])
    c.drawCentredString(x + w / 2.0, y + h - 3.6 * mm, "DIAGRAMA DE CARGA")

    draw_cx = x + w / 2.0
    draw_cy = y + h * 0.52

    if forma == "camionera":
        n_sec = max(3, min(6, num_pos or 4))
        tot_w = w * 0.78
        cell_w = tot_w / n_sec
        cell_h = min(14 * mm, h * 0.36)
        start_x = draw_cx - tot_w / 2.0
        bot_y = draw_cy - cell_h / 2.0
        for i in range(n_sec):
            cx_cell = start_x + i * cell_w
            c.setFillColor(colors.white)
            c.setStrokeColor(TEXT_DARK)
            c.setLineWidth(0.7)
            c.rect(cx_cell, bot_y, cell_w, cell_h, stroke=1, fill=1)
            c.setFillColor(PESA_RED)
            c.setFont("Helvetica-Bold", 7.0)
            c.drawCentredString(cx_cell + cell_w / 2.0, bot_y + cell_h / 2.0 - 2.3, str(i + 1))

    elif forma == "circular":
        rx = min(w * 0.30, 15 * mm)
        ry = min(h * 0.25, 10.5 * mm)
        c.saveState()
        c.translate(draw_cx, draw_cy)
        c.scale(rx / max(ry, 1.0), 1.0)
        c.setFillColor(colors.white)
        c.setStrokeColor(TEXT_DARK)
        c.setLineWidth(0.85)
        c.circle(0, 0, ry, stroke=1, fill=1)
        c.restoreState()
        c.setStrokeColor(LINE_GRAY)
        c.setLineWidth(0.5)
        c.line(draw_cx - rx, draw_cy, draw_cx + rx, draw_cy)
        c.line(draw_cx, draw_cy - ry, draw_cx, draw_cy + ry)
        pts = [
            (draw_cx, draw_cy, "1", 3.5, -2.5),
            (draw_cx, draw_cy + ry, "2", 3.5, 1.0),
            (draw_cx + rx, draw_cy, "3", 3.5, -2.5),
            (draw_cx, draw_cy - ry, "4", 3.5, -7.0),
            (draw_cx - rx, draw_cy, "5", -8.0, -2.5),
        ]
        for px, py, lbl, dx, dy in pts:
            _draw_numbered_dot(c, px, py, lbl, dx, dy)

    else:  # rectangular / plataforma
        rw = min(w * 0.62, 30 * mm)
        rh = min(h * 0.44, 17 * mm)
        rx0 = draw_cx - rw / 2.0
        ry0 = draw_cy - rh / 2.0
        c.setFillColor(colors.white)
        c.setStrokeColor(TEXT_DARK)
        c.setLineWidth(0.85)
        c.rect(rx0, ry0, rw, rh, stroke=1, fill=1)
        c.setStrokeColor(LINE_GRAY)
        c.setLineWidth(0.45)
        c.line(rx0, ry0, rx0 + rw, ry0 + rh)
        c.line(rx0, ry0 + rh, rx0 + rw, ry0)
        pts = [
            (draw_cx, draw_cy, "1", 3.5, -2.2),
            (rx0, ry0 + rh, "2", -7.5, 2.0),
            (rx0 + rw, ry0 + rh, "3", 3.8, 2.0),
            (rx0 + rw, ry0, "4", 3.8, -6.5),
            (rx0, ry0, "5", -7.5, -6.5),
        ]
        for px, py, lbl, dx, dy in pts:
            _draw_numbered_dot(c, px, py, lbl, dx, dy)

    _draw_paragraph_box(
        c,
        f"Posiciones evaluadas ({etiqueta})",
        x + 2 * mm,
        y + 1.2 * mm,
        w - 4 * mm,
        6.5 * mm,
        font_name=FONT_REGULAR,
        font_size=6.8,
        leading=8.0,
        color=TEXT_LABEL,
        align=TA_CENTER,
        valign="bottom",
    )
    c.restoreState()


def _evaluar_lista_subprueba(
    rows: List[Dict[str, Any]],
    clase: str,
    div_e: Any,
    unidad: str,
    *,
    es_repetibilidad: bool = False,
    es_multi_intervalo: bool = False,
    intervalos: Any = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Normaliza filas de Repetibilidad o Excentricidad y calcula métricas resumen."""
    if not rows:
        return [], {"max_err_inicial": 0.0, "max_err_final": 0.0, "max_diff": 0.0, "cumple": None}
    eval_out = evaluar_mediciones_nom010(
        clase=clase,
        division_e=div_e,
        puntos=rows,
        unidad_carga=unidad,
        unidad_division=unidad,
        es_multi_intervalo=es_multi_intervalo,
        intervalos=intervalos,
    )
    pts = eval_out["puntos"]
    lects_fin: List[float] = []
    lects_ini: List[float] = []
    for p in pts:
        if p.get("indicacion_final") is not None:
            try:
                lects_fin.append(float(p["indicacion_final"]))
            except Exception:
                pass
        if p.get("indicacion_inicial") is not None:
            try:
                lects_ini.append(float(p["indicacion_inicial"]))
            except Exception:
                pass
    vals_span = lects_fin if len(lects_fin) >= 2 else lects_ini
    max_diff = round(max(vals_span) - min(vals_span), 6) if len(vals_span) >= 2 else 0.0

    # Para repetibilidad: además de cada punto dentro de EMT, la dispersión max-min <= EMT
    cumple_res = eval_out["todos_cumplen"]
    if es_repetibilidad and cumple_res is True and len(vals_span) >= 2:
        emt_ref = next((p.get("emt_valor") for p in pts if p.get("emt_valor") is not None), None)
        if emt_ref is not None and max_diff > float(emt_ref) + 1e-9:
            cumple_res = False

    return pts, {
        "max_err_inicial": eval_out["max_error_inicial"],
        "max_err_final": eval_out["max_error_final"],
        "max_diff": max_diff,
        "cumple": cumple_res,
    }


def _draw_table_block(
    c: canvas.Canvas,
    x: float,
    y: float,
    col_widths: List[float],
    headers: List[str],
    rows_data: List[List[Tuple[str, Any, str]]],
    *,
    hdr_h: float = 15.5,
    row_h: float = 16.0,
    hdr_font_size: float = FONT_TABLE_HEADER[1],
    cell_font_size: float = FONT_TABLE_CELL[1],
) -> float:
    """Dibuja una tabla estructurada minimalista y devuelve el cursor Y resultante."""
    cx = x
    for cw, htxt in zip(col_widths, headers):
        c.setFillColor(BG_SUBTLE)
        c.setStrokeColor(BORDER_GRAY)
        c.setLineWidth(0.5)
        c.rect(cx, y - hdr_h, cw, hdr_h, stroke=1, fill=1)
        c.setFillColor(FONT_TABLE_HEADER[2])
        c.setFont(FONT_TABLE_HEADER[0], hdr_font_size)
        c.drawCentredString(cx + cw / 2.0, y - hdr_h + (hdr_h - hdr_font_size) * 0.44 + 0.4, _clean_pdf_txt(htxt))
        cx += cw
    curr_y = y - hdr_h

    for idx_r, row_cells in enumerate(rows_data):
        fill_c = BG_SUBTLE if idx_r % 2 == 1 else colors.white
        cx = x
        for cw, (vtxt, txt_col, f_name) in zip(col_widths, row_cells):
            c.setFillColor(fill_c)
            c.setStrokeColor(BORDER_GRAY)
            c.setLineWidth(0.45)
            c.rect(cx, curr_y - row_h, cw, row_h, stroke=1, fill=1)
            c.setFillColor(txt_col)
            c.setFont(f_name, cell_font_size)
            c.drawCentredString(cx + cw / 2.0, curr_y - row_h + (row_h - cell_font_size) * 0.42 + 0.3, _clean_pdf_txt(vtxt))
            cx += cw
        curr_y -= row_h
    return curr_y


def _draw_summary_bar(
    c: canvas.Canvas,
    x: float,
    y: float,
    width: float,
    items: List[Tuple[str, str]],
    *,
    pad_v: float = 5.0,
    pad_h: float = 8.0,
    after_gap: float = 6.5,
) -> float:
    """Dibuja la barra resumen homogénea de las secciones 6, 7 y 8 sin partir frases por línea."""
    lbl_font, lbl_size, lbl_col = FONT_SUMMARY_LABEL
    val_font, val_size, _ = FONT_SUMMARY_VALUE
    chunks = [
        (
            f'<font name="{lbl_font}" size="{lbl_size:.1f}" color="{HEX_SUMMARY_LBL}">'
            f'{_xml_escape(_clean_pdf_txt(lbl))}: </font>'
            f'<font name="{val_font}" size="{val_size:.1f}" color="{HEX_TEXT_DARK}">'
            f'{_xml_escape(_clean_pdf_txt(val))}</font>'
        )
        for lbl, val in items
    ]
    sep = f'<font name="{lbl_font}" size="{lbl_size:.1f}" color="#9CA3AF">  |  </font>'
    lead = 10.4
    style = ParagraphStyle(
        name="_sum_bar",
        fontName=lbl_font,
        fontSize=lbl_size,
        leading=lead,
        textColor=lbl_col,
        alignment=TA_LEFT,
    )
    inner_w = max(16.0, width - 2.0 * pad_h)

    # Agrupar bloques completos por línea para no partir ningún par etiqueta-valor entre líneas
    lines: List[str] = []
    curr_line = ""
    for ch in chunks:
        cand = f"{curr_line}{sep}{ch}" if curr_line else ch
        _, cand_h = Paragraph(cand, style).wrapOn(c, inner_w, 80.0)
        if curr_line and cand_h > lead * 1.35:
            lines.append(curr_line)
            curr_line = ch
        else:
            curr_line = cand
    if curr_line:
        lines.append(curr_line)

    par = Paragraph("<br/>".join(lines), style)
    _, ph = par.wrapOn(c, inner_w, 80.0)
    box_h = ph + 2.0 * pad_v

    c.setFillColor(SUMMARY_BG)
    c.setStrokeColor(SUMMARY_BORDER)
    c.setLineWidth(0.55)
    c.rect(x, y - box_h, width, box_h, stroke=1, fill=1)
    par.drawOn(c, x + pad_h, y - box_h + pad_v)
    return y - box_h - after_gap


def _parse_real_num(val: Any) -> Optional[float]:
    """Convierte valores numéricos válidos de tabla; retorna None para '', None, '-', '—', etc."""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        v = float(val)
        return None if (math.isnan(v) or math.isinf(v)) else v
    s = str(val).strip()
    if not s or s.lower() in ("-", "—", "–", "/", "null", "none", "nan", "n/a"):
        return None
    s_clean = s.replace(",", "").replace(" ", "")
    try:
        v = float(s_clean)
        return None if (math.isnan(v) or math.isinf(v)) else v
    except ValueError:
        import re as _re
        m = _re.match(r"^([-+]?\d+(?:\.\d+)?)\s*(?:[a-zA-Z°/]+)?$", s.replace(",", "").strip())
        if m:
            try:
                v = float(m.group(1))
                return None if (math.isnan(v) or math.isinf(v)) else v
            except ValueError:
                return None
    return None


def filtrar_puntos_linealidad_medidos(puntos: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Conserva únicamente puntos de Linealidad reales medidos y los renumera 1..N."""
    filtrados: List[Dict[str, Any]] = []
    for raw in puntos or []:
        if not isinstance(raw, dict):
            continue
        p = dict(raw)
        carga = _parse_real_num(p.get("carga_conocida") if p.get("carga_conocida") is not None else p.get("carga"))
        pesas = _parse_real_num(p.get("pesas") if p.get("pesas") is not None else p.get("pesas_kg"))
        agua = _parse_real_num(
            p.get("agua")
            if p.get("agua") is not None
            else (
                p.get("agua_kg")
                if p.get("agua_kg") is not None
                else (p.get("carga_sustitucion") if p.get("carga_sustitucion") is not None else p.get("peso_sustitucion"))
            )
        )
        agua_pesas = _parse_real_num(p.get("agua_pesas") if p.get("agua_pesas") is not None else p.get("agua_pesas_kg"))
        regreso = _parse_real_num(p.get("regreso") if p.get("regreso") is not None else p.get("regreso_kg"))
        err_sust = _parse_real_num(p.get("error"))
        ind_ini = _parse_real_num(
            p.get("indicacion_inicial")
            if p.get("indicacion_inicial") is not None
            else (p.get("l_inicial") if p.get("l_inicial") is not None else p.get("lectura_inicial"))
        )
        ind_fin = _parse_real_num(
            p.get("indicacion_final")
            if p.get("indicacion_final") is not None
            else (
                p.get("l_final")
                if p.get("l_final") is not None
                else (p.get("lectura_final") if p.get("lectura_final") is not None else p.get("indicacion"))
            )
        )

        es_sust = bool(p.get("es_sustitucion")) or (
            agua is not None or agua_pesas is not None or regreso is not None
        )
        if es_sust:
            if p.get("agua") is None and agua is not None:
                p["agua"] = agua
            if p.get("pesas") is None and pesas is not None:
                p["pesas"] = pesas
            if p.get("agua_pesas") is None and agua_pesas is not None:
                p["agua_pesas"] = agua_pesas
            if p.get("regreso") is None and regreso is not None:
                p["regreso"] = regreso
            if p.get("indicacion_final") is None and ind_fin is not None:
                p["indicacion_final"] = ind_fin
            valido = (
                any(v is not None and v > 0 for v in (pesas, agua, agua_pesas, carga))
                or ind_fin is not None
                or regreso is not None
                or err_sust is not None
            )
        else:
            valido = (carga is not None and carga > 0) or (ind_ini is not None) or (ind_fin is not None)

        if not valido:
            continue
        p["punto"] = len(filtrados) + 1
        filtrados.append(p)
    return filtrados


def _build_emt_step_segments(
    clase: str,
    e_load: float,
    x_max: float,
    tramos_emt: Optional[List[Dict[str, Any]]] = None,
) -> List[Tuple[float, float, float]]:
    """Devuelve lista de segmentos `(x_ini, x_fin, emt_abs)` escalonados NOM-010 en servicio."""
    e_val = max(float(e_load or 1.0), 1e-9)
    lim_x = max(float(x_max or 1.0), e_val)
    if tramos_emt:
        segs_custom: List[Tuple[float, float, float]] = []
        for tr in tramos_emt:
            emt_v = _parse_real_num(tr.get("emt_valor"))
            if emt_v is None:
                continue
            d_v = _parse_real_num(tr.get("desde_carga"))
            h_v = _parse_real_num(tr.get("hasta_carga"))
            x0 = max(0.0, float(d_v if d_v is not None else 0.0))
            x1 = min(lim_x, float(h_v if h_v is not None else lim_x))
            if segs_custom and x0 < segs_custom[-1][1]:
                x0 = segs_custom[-1][1]
            if x1 > x0 + 1e-12:
                segs_custom.append((x0, x1, float(emt_v)))
            if x1 >= lim_x - 1e-12:
                break
        if segs_custom:
            if segs_custom[-1][1] < lim_x - 1e-12:
                last_y = segs_custom[-1][2]
                segs_custom.append((segs_custom[-1][1], lim_x, last_y))
            return segs_custom

    tramos_def = _TRAMOS_NOM010.get(str(clase or "III").upper()) or _TRAMOS_NOM010["III"]
    segs: List[Tuple[float, float, float]] = []
    prev_x = 0.0
    for max_e, mult, _desc in tramos_def:
        seg_end = (float(max_e) * e_val) if max_e is not None else lim_x
        seg_end = min(lim_x, seg_end)
        emt_y = float(mult) * e_val
        if seg_end > prev_x + 1e-12:
            segs.append((prev_x, seg_end, emt_y))
            prev_x = seg_end
        elif not segs:
            segs.append((0.0, lim_x, emt_y))
            prev_x = lim_x
        if prev_x >= lim_x - 1e-12:
            break
    if prev_x < lim_x - 1e-12 and segs:
        last_mult = float(tramos_def[-1][1])
        segs.append((prev_x, lim_x, last_mult * e_val))
    return segs


def calcular_escala_y_por_division(
    d: float,
    emt_max: float,
    err_inicial_vals: Any,
    err_final_vals: Any,
) -> Dict[str, Any]:
    """Calcula escala simétrica del eje Y en múltiplos enteros exactos de la división `d`.

    Cuando el Error Inicial excede `max(6*EMT_max, 6*d)` y el Error Final está contenido dentro
    de ese umbral, ancla la escala a `max(EMT_max, err_fin_max)` y activa `modo_pico_acotado`
    para proteger la lectura de la envolvente ±EMT y del Error Final.
    """
    d_val = max(float(d or 1.0), 1e-9)
    emt_val = max(float(emt_max or d_val), d_val)
    err_ini_max = max((abs(float(v)) for v in (err_inicial_vals or []) if v is not None), default=0.0)
    err_fin_max = max((abs(float(v)) for v in (err_final_vals or []) if v is not None), default=0.0)

    umbral_pico = max(6.0 * emt_val, 6.0 * d_val)
    modo_pico_acotado = (err_ini_max > umbral_pico + 1e-12) and (err_fin_max <= umbral_pico + 1e-12)
    valor_referencia = max(emt_val, err_fin_max) if modo_pico_acotado else max(emt_val, err_fin_max, err_ini_max)

    ratio_d = round(valor_referencia / d_val, 9)
    target_d = max(4, math.ceil(ratio_d) + 1)

    candidates = [m * (10 ** k) for k in range(13) for m in (1, 2, 5)]
    step_d = candidates[-1]
    n_pasos = math.ceil(target_d / step_d)
    for cand in candidates:
        np_cand = math.ceil(target_d / cand)
        if 3 <= np_cand <= 5:
            step_d = cand
            n_pasos = np_cand
            break
    else:
        for cand in candidates:
            np_cand = math.ceil(target_d / cand)
            if np_cand <= 5:
                step_d = cand
                n_pasos = max(1, np_cand)
                break

    step_y = step_d * d_val
    y_max = n_pasos * step_y
    ticks = [0.0 if k == 0 else round(k * step_y, 10) for k in range(-n_pasos, n_pasos + 1)]
    return {
        "d": d_val,
        "step_d": step_d,
        "step_y": step_y,
        "n_pasos": n_pasos,
        "y_max": y_max,
        "ticks": ticks,
        "modo_pico_acotado": modo_pico_acotado,
        "umbral_pico": umbral_pico,
    }


def _fmt_tick_y(val: float, div_e: Any, *, signed: bool = True) -> str:
    """Formatea un valor del eje Y con los decimales exactos de `d` y signo explícito."""
    if abs(float(val or 0.0)) < 1e-12:
        return _fmt_d(0.0, div_e, sep_miles=True)
    mag = _fmt_d(abs(float(val)), div_e, sep_miles=True)
    if val > 0:
        return f"+{mag}" if signed else mag
    return f"-{mag}"


def _add_vector_triangle(
    d: Drawing,
    cx: float,
    tip_y: float,
    *,
    up: bool,
    half_w: float = 3.2,
    height: float = 4.8,
    fill_color=None,
    stroke_color=None,
    stroke_width: float = 0.45,
) -> None:
    """Dibuja un triángulo vectorial limpio (evita glifos Unicode rotos en Type1 Helvetica)."""
    base_y = (tip_y - height) if up else (tip_y + height)
    coords = [
        cx, tip_y,
        cx - half_w, base_y,
        cx + half_w, base_y,
    ]
    d.add(Polygon(coords, fillColor=fill_color, strokeColor=stroke_color, strokeWidth=stroke_width))


def _draw_grafica_error_linealidad(
    c: canvas.Canvas,
    x: float,
    y: float,
    width: float,
    box_h: float,
    *,
    puntos: List[Dict[str, Any]],
    clase: str,
    div_e: Any,
    e_en_unidad_carga: float,
    unidad_med: str,
    usa_sustitucion: bool = False,
    tramos_emt: Optional[List[Dict[str, Any]]] = None,
    es_multi_intervalo: bool = False,
) -> float:
    """Dibuja gráfica vectorial nativa (reportlab.graphics.shapes) de Error de Linealidad vs ±EMT."""
    box_h = max(56.0, float(box_h))
    d = Drawing(width, box_h)

    col_border = SUMMARY_BORDER
    col_hdr_bg = SUMMARY_BG
    col_red = PESA_RED
    col_dark = TEXT_DARK
    col_lbl = TEXT_SUMMARY_LBL
    col_grid = colors.HexColor("#F1F5F9")
    col_axis = colors.HexColor("#CBD5E1")
    col_zero = colors.HexColor("#9CA3AF")
    col_emt_fill = colors.HexColor("#F8FAFC")
    col_emt_line = colors.HexColor("#94A3B8")
    col_lect_ini = PESA_RED
    col_lect_fin = colors.HexColor("#16A34A")

    # Contenedor blanco sobrio + banda de cabecera con acento lateral rojo
    d.add(Rect(0, 0, width, box_h, fillColor=colors.white, strokeColor=col_border, strokeWidth=0.6))
    hdr_h = 15.5
    hdr_y = box_h - hdr_h
    d.add(Rect(0, hdr_y, width, hdr_h, fillColor=col_hdr_bg, strokeColor=col_border, strokeWidth=0.55))
    d.add(Rect(0, hdr_y, 2.0 * mm, hdr_h, fillColor=col_red, strokeColor=None, strokeWidth=0))
    titulo_graf = "GRÁFICA DE PRUEBA DE LINEALIDAD"
    titulo_fs = 7.8 if width >= 460 else 7.1
    d.add(
        String(
            4.0 * mm,
            hdr_y + 4.8,
            titulo_graf,
            fontName=FONT_BOLD,
            fontSize=titulo_fs,
            fillColor=col_dark,
        )
    )

    # Leyenda horizontal compacta integrada arriba a la derecha (7.0 pt, sin solapamiento)
    leg_fs = 7.0
    leg_y = hdr_y + 7.7
    lbl_emt = "±EMT en servicio (NOM-010)"
    title_end_x = 4.0 * mm + pdfmetrics.stringWidth(titulo_graf, FONT_BOLD, titulo_fs) + 10.0

    if usa_sustitucion:
        lbl_sust = "Error encontrado"
        w_sust = pdfmetrics.stringWidth(lbl_sust, FONT_REGULAR, leg_fs)
        x_it2 = width - 8.0 - w_sust - 17.5
        d.add(Line(x_it2, leg_y, x_it2 + 14.0, leg_y, strokeColor=col_red, strokeWidth=1.7))
        d.add(Circle(x_it2 + 7.0, leg_y, 2.3, fillColor=col_red, strokeColor=colors.white, strokeWidth=0.4))
        d.add(String(x_it2 + 17.5, hdr_y + 5.0, lbl_sust, fontName=FONT_REGULAR, fontSize=leg_fs, fillColor=col_lbl))

        w_emt = pdfmetrics.stringWidth(lbl_emt, FONT_REGULAR, leg_fs)
        x_it1 = x_it2 - 12.0 - w_emt - 17.5
        if x_it1 >= title_end_x:
            d.add(Line(x_it1, leg_y, x_it1 + 14.0, leg_y, strokeColor=col_emt_line, strokeWidth=0.9, strokeDashArray=[3, 2]))
            d.add(String(x_it1 + 17.5, hdr_y + 5.0, lbl_emt, fontName=FONT_REGULAR, fontSize=leg_fs, fillColor=col_lbl))
    else:
        lbl_fin = "Lectura final"
        lbl_ini = "Lectura inicial"

        w_fin = pdfmetrics.stringWidth(lbl_fin, FONT_REGULAR, leg_fs)
        x_it3 = width - 8.0 - w_fin - 17.5
        d.add(Line(x_it3, leg_y, x_it3 + 14.0, leg_y, strokeColor=col_lect_fin, strokeWidth=1.7))
        d.add(Circle(x_it3 + 7.0, leg_y, 2.3, fillColor=col_lect_fin, strokeColor=colors.white, strokeWidth=0.4))
        d.add(String(x_it3 + 17.5, hdr_y + 5.0, lbl_fin, fontName=FONT_REGULAR, fontSize=leg_fs, fillColor=col_lbl))

        w_ini = pdfmetrics.stringWidth(lbl_ini, FONT_REGULAR, leg_fs)
        x_it2 = x_it3 - 12.0 - w_ini - 17.5
        d.add(Line(x_it2, leg_y, x_it2 + 14.0, leg_y, strokeColor=col_lect_ini, strokeWidth=1.3, strokeDashArray=[4, 2]))
        d.add(Rect(x_it2 + 4.8, leg_y - 2.2, 4.4, 4.4, fillColor=colors.white, strokeColor=col_lect_ini, strokeWidth=0.95))
        d.add(String(x_it2 + 17.5, hdr_y + 5.0, lbl_ini, fontName=FONT_REGULAR, fontSize=leg_fs, fillColor=col_lbl))

        w_emt = pdfmetrics.stringWidth(lbl_emt, FONT_REGULAR, leg_fs)
        x_it1 = x_it2 - 12.0 - w_emt - 17.5
        if x_it1 >= title_end_x:
            d.add(Line(x_it1, leg_y, x_it1 + 14.0, leg_y, strokeColor=col_emt_line, strokeWidth=0.9, strokeDashArray=[3, 2]))
            d.add(String(x_it1 + 17.5, hdr_y + 5.0, lbl_emt, fontName=FONT_REGULAR, fontSize=leg_fs, fillColor=col_lbl))

    u_lbl = _clean_pdf_txt(unidad_med or "kg", "kg")
    e_load = float(e_en_unidad_carga or _parse_real_num(div_e) or 1.0)
    d_fmt = _fmt_d(e_load, div_e, sep_miles=True)
    y_axis_title = (
        f"Error ({u_lbl}) \u00b7 Multi-intervalo (d min = {d_fmt} {u_lbl})"
        if es_multi_intervalo
        else f"Error ({u_lbl}) \u00b7 d = {d_fmt} {u_lbl}"
    )

    pts_valid = [pt for pt in (puntos or []) if _parse_real_num(pt.get("carga_conocida")) is not None]
    xs_all = [float(_parse_real_num(pt.get("carga_conocida")) or 0.0) for pt in pts_valid]
    x_max = max(xs_all) if xs_all else 0.0

    if not pts_valid or x_max <= 0.0:
        # Plano cartesiano vacío limpio para borradores sin capturas
        px0 = 50.0
        px1 = max(px0 + 40.0, width - 16.0)
        py0 = 22.0
        py1 = max(py0 + 20.0, hdr_y - 18.0)
        pw = px1 - px0
        ph = py1 - py0
        mid_y = (py0 + py1) / 2.0
        d.add(String(8.0, py1 + 7.5, y_axis_title, fontName=FONT_BOLD, fontSize=6.6, fillColor=col_lbl, textAnchor="start"))
        d.add(String(px0 + pw / 2.0, 4.5, f"Carga aplicada ({u_lbl})", fontName=FONT_BOLD, fontSize=6.7, fillColor=col_lbl, textAnchor="middle"))
        d.add(Rect(px0, py0, pw, ph, fillColor=colors.white, strokeColor=col_axis, strokeWidth=0.6))
        d.add(Line(px0, mid_y, px1, mid_y, strokeColor=col_zero, strokeWidth=0.7, strokeDashArray=[3, 2]))
        d.add(String(px0 - 5.0, mid_y - 2.3, _fmt_d(0.0, div_e, sep_miles=False), fontName=FONT_REGULAR, fontSize=6.8, fillColor=col_lbl, textAnchor="end"))
        empty_msg = (
            "Capture puntos de cargas de sustitución para visualizar la gráfica de prueba de linealidad."
            if usa_sustitucion
            else "Capture puntos de linealidad para visualizar la gráfica de prueba de linealidad."
        )
        d.add(
            String(
                px0 + pw / 2.0,
                mid_y + 4.5,
                empty_msg,
                fontName=FONT_REGULAR,
                fontSize=7.5,
                fillColor=TEXT_LABEL,
                textAnchor="middle",
            )
        )
        renderPDF.draw(d, c, x, y - box_h)
        return y - box_h

    # Extraer series (sustitución única vs Antes/Después) ordenadas por carga
    ordered = sorted(pts_valid, key=lambda r: float(_parse_real_num(r.get("carga_conocida")) or 0.0))
    pts_ini: List[Tuple[float, float]] = []
    pts_fin: List[Tuple[float, float]] = []
    pts_sust: List[Tuple[float, float]] = []
    for pt in ordered:
        xv = float(_parse_real_num(pt.get("carga_conocida")) or 0.0)
        ei = _parse_real_num(pt.get("error_inicial"))
        ef = _parse_real_num(pt.get("error_final"))
        es_raw = ef if ef is not None else (ei if ei is not None else _parse_real_num(pt.get("error")))
        if usa_sustitucion:
            if es_raw is not None:
                pts_sust.append((xv, es_raw))
        else:
            if ei is not None:
                pts_ini.append((xv, ei))
            if ef is not None:
                pts_fin.append((xv, ef))

    emt_segs = _build_emt_step_segments(clase, e_load, x_max, tramos_emt=tramos_emt)
    max_emt = max((seg[2] for seg in emt_segs), default=e_load)
    if usa_sustitucion:
        escala = calcular_escala_y_por_division(
            e_load,
            max_emt,
            [],
            [v for _, v in pts_sust],
        )
    else:
        escala = calcular_escala_y_por_division(
            e_load,
            max_emt,
            [v for _, v in pts_ini],
            [v for _, v in pts_fin],
        )
    y_max = float(escala["y_max"])
    ticks = list(escala["ticks"])
    n_pasos = int(escala["n_pasos"])
    modo_pico_acotado = bool(escala["modo_pico_acotado"])

    # Área del plano cartesiano con margen izquierdo adaptable al ancho de ticks
    max_tick_w = max(
        (pdfmetrics.stringWidth(_fmt_tick_y(yt, div_e), FONT_REGULAR, 6.4) for yt in ticks),
        default=24.0,
    )
    pad_l = max(50.0, max_tick_w + 14.0)
    pad_r = 16.0
    pad_b = 29.0 if modo_pico_acotado else 22.0
    pad_t = 18.0
    px0 = pad_l
    px1 = max(px0 + 40.0, width - pad_r)
    py0 = pad_b
    py1 = max(py0 + 20.0, hdr_y - pad_t)
    pw = px1 - px0
    ph = py1 - py0

    # Título de eje Y alineado a la izquierda (despejado) y título eje X centrado abajo
    d.add(
        String(
            8.0,
            py1 + 7.5,
            y_axis_title,
            fontName=FONT_BOLD,
            fontSize=6.6,
            fillColor=col_lbl,
            textAnchor="start",
        )
    )
    d.add(
        String(
            px0 + pw / 2.0,
            11.5 if modo_pico_acotado else 4.5,
            f"Carga aplicada ({u_lbl})",
            fontName=FONT_BOLD,
            fontSize=6.7,
            fillColor=col_lbl,
            textAnchor="middle",
        )
    )

    def _mx(xv: float) -> float:
        return px0 + (max(0.0, min(x_max, xv)) / x_max) * pw

    def _my(yv: float) -> float:
        clamped = max(-y_max, min(y_max, yv))
        return py0 + ((clamped + y_max) / (2.0 * y_max)) * ph

    # 1. Envolvente ±EMT escalonada real (relleno #F8FAFC)
    upper_pts: List[Tuple[float, float]] = []
    lower_pts: List[Tuple[float, float]] = []
    for sx0, sx1, emt_y in emt_segs:
        x_a = _mx(sx0)
        x_b = _mx(sx1)
        y_up = _my(emt_y)
        y_dn = _my(-emt_y)
        upper_pts.extend([(x_a, y_up), (x_b, y_up)])
        lower_pts.extend([(x_a, y_dn), (x_b, y_dn)])

    if upper_pts and lower_pts:
        poly_coords: List[float] = []
        for cx_p, cy_p in upper_pts:
            poly_coords.extend([cx_p, cy_p])
        for cx_p, cy_p in reversed(lower_pts):
            poly_coords.extend([cx_p, cy_p])
        d.add(Polygon(poly_coords, fillColor=col_emt_fill, strokeColor=None, strokeWidth=0))

    # 2. Cuadrícula horizontal y etiquetas eje Y exactas en múltiplos de d
    px_per_step = ph / float(max(1, 2 * n_pasos))
    tick_fs = 6.4 if px_per_step >= 9.0 else 5.6
    draw_all_labels = px_per_step >= 6.4
    for k_idx, yt in enumerate(ticks):
        k_signed = k_idx - n_pasos
        yy = _my(yt)
        if k_signed == 0:
            d.add(Line(px0, yy, px1, yy, strokeColor=col_zero, strokeWidth=0.75))
        else:
            d.add(Line(px0, yy, px1, yy, strokeColor=col_grid, strokeWidth=0.6))
        d.add(Line(px0 - 2.5, yy, px0, yy, strokeColor=col_axis, strokeWidth=0.6))
        if draw_all_labels or abs(k_signed) in (0, n_pasos) or (n_pasos - abs(k_signed)) % 2 == 0:
            lbl_y = _fmt_tick_y(yt, div_e, signed=True)
            d.add(
                String(
                    px0 - 4.5,
                    yy - 2.1,
                    lbl_y,
                    fontName=FONT_REGULAR,
                    fontSize=tick_fs,
                    fillColor=col_lbl,
                    textAnchor="end",
                )
            )

    # Contornos ±EMT encima de cuadrícula tenue (con saltos verticales reales)
    if upper_pts and lower_pts:
        u_flat = [coord for pt in upper_pts for coord in pt]
        l_flat = [coord for pt in lower_pts for coord in pt]
        d.add(PolyLine(u_flat, strokeColor=col_emt_line, strokeWidth=0.95, strokeDashArray=[3, 2]))
        d.add(PolyLine(l_flat, strokeColor=col_emt_line, strokeWidth=0.95, strokeDashArray=[3, 2]))

    # Ejes principales X / Y
    d.add(Line(px0, py0, px0, py1, strokeColor=col_axis, strokeWidth=0.8))
    d.add(Line(px0, py0, px1, py0, strokeColor=col_axis, strokeWidth=0.8))

    # Ticks eje X evitando solapamientos (0 + cargas medidas)
    x_cands = [0.0] + sorted(set(xs_all))
    last_lbl_x = -999.0
    lbl_x_y = (py0 - 9.0) if modo_pico_acotado else (py0 - 10.0)
    for xv in x_cands:
        xx = _mx(xv)
        d.add(Line(xx, py0 - 2.5, xx, py0, strokeColor=col_axis, strokeWidth=0.6))
        d.add(Line(xx, py0, xx, py1, strokeColor=col_grid, strokeWidth=0.4))
        is_last = abs(xv - x_cands[-1]) < 1e-9
        if is_last or (xx - last_lbl_x >= 34.0 and (px1 - xx >= 24.0 or is_last)):
            if is_last and xx - last_lbl_x < 26.0 and last_lbl_x > px0:
                pass
            else:
                lbl_x = _fmt_num(xv, sep_miles=True)
                d.add(
                    String(
                        xx,
                        lbl_x_y,
                        lbl_x,
                        fontName=FONT_REGULAR,
                        fontSize=6.6,
                        fillColor=col_lbl,
                        textAnchor="middle",
                    )
                )
                last_lbl_x = xx

    if usa_sustitucion:
        # Serie única Error encontrado (Cargas de sustitución): polilínea sólida rojo #C8102E + círculos rellenos
        if len(pts_sust) >= 2:
            sust_flat = [coord for xv, yv in pts_sust for coord in (_mx(xv), _my(yv))]
            d.add(PolyLine(sust_flat, strokeColor=col_red, strokeWidth=1.7))
        for xv, yv in pts_sust:
            cx_p, cy_p = _mx(xv), _my(yv)
            d.add(Circle(cx_p, cy_p, 2.7, fillColor=col_red, strokeColor=colors.white, strokeWidth=0.45))
    else:
        # 3. Serie Lectura Inicial (Antes, Rojo #C8102E): polilínea recortada al marco + cuadrados huecos / indicadores ▲▼
        if len(pts_ini) >= 2:
            ini_flat = [coord for xv, yv in pts_ini for coord in (_mx(xv), _my(yv))]
            d.add(PolyLine(ini_flat, strokeColor=col_lect_ini, strokeWidth=1.3, strokeDashArray=[4, 2]))

        placed_top: List[Tuple[float, float]] = []
        placed_bot: List[Tuple[float, float]] = []
        for xv, yv in pts_ini:
            cx_p = _mx(xv)
            if not modo_pico_acotado or abs(yv) <= y_max + 1e-12:
                cy_p = _my(yv)
                d.add(Rect(cx_p - 2.9, cy_p - 2.9, 5.8, 5.8, fillColor=colors.white, strokeColor=col_lect_ini, strokeWidth=1.0))
            else:
                is_up = yv > 0.0
                tip_y = (py1 - 0.6) if is_up else (py0 + 0.6)
                _add_vector_triangle(
                    d,
                    cx_p,
                    tip_y,
                    up=is_up,
                    half_w=3.2,
                    height=4.8,
                    fill_color=col_lect_ini,
                    stroke_color=colors.white,
                    stroke_width=0.45,
                )
                peak_lbl = _fmt_tick_y(yv, div_e, signed=True)
                lbl_w = pdfmetrics.stringWidth(peak_lbl, FONT_BOLD, 6.4)
                lx = max(px0 + lbl_w / 2.0 + 3.0, min(px1 - lbl_w / 2.0 - 3.0, cx_p))

                target_list = placed_top if is_up else placed_bot
                # Si otro rótulo cercano en nivel 0 colisiona horizontalmente, escalonar al nivel 1
                collide_l0 = any(
                    lvl == 0 and abs(lx - px_prev) < (lbl_w + pw_prev) / 2.0 + 5.5
                    for px_prev, pw_prev, lvl in target_list
                )
                lvl = 1 if collide_l0 else 0
                target_list.append((lx, lbl_w, lvl))

                if is_up:
                    ly = (py1 - 13.5) if lvl == 0 else (py1 - 22.8)
                else:
                    ly = (py0 + 8.0) if lvl == 0 else (py0 + 17.2)

                d.add(
                    Rect(
                        lx - lbl_w / 2.0 - 2.2,
                        ly - 1.5,
                        lbl_w + 4.4,
                        8.4,
                        fillColor=colors.white,
                        strokeColor=col_axis,
                        strokeWidth=0.35,
                    )
                )
                d.add(
                    String(
                        lx,
                        ly,
                        peak_lbl,
                        fontName=FONT_BOLD,
                        fontSize=6.4,
                        fillColor=col_lect_ini,
                        textAnchor="middle",
                    )
                )

        # 4. Serie Lectura Final (Después, Verde #16A34A): polilínea sólida + círculos rellenos siempre visibles encima
        if len(pts_fin) >= 2:
            fin_flat = [coord for xv, yv in pts_fin for coord in (_mx(xv), _my(yv))]
            d.add(PolyLine(fin_flat, strokeColor=col_lect_fin, strokeWidth=1.7))
        for xv, yv in pts_fin:
            cx_p, cy_p = _mx(xv), _my(yv)
            d.add(Circle(cx_p, cy_p, 2.6, fillColor=col_lect_fin, strokeColor=colors.white, strokeWidth=0.45))

    # 5. Nota discreta cuando existe acotación de picos iniciales extremos
    if not usa_sustitucion and modo_pico_acotado:
        note_fs = 6.5
        t_pre = f"Escala ajustada a d = {d_fmt} {u_lbl} ("
        t_mid = "/"
        t_suf = " indica lectura inicial fuera de escala)"
        w_pre = pdfmetrics.stringWidth(t_pre, FONT_REGULAR, note_fs)
        w_mid = pdfmetrics.stringWidth(t_mid, FONT_REGULAR, note_fs)
        w_suf = pdfmetrics.stringWidth(t_suf, FONT_REGULAR, note_fs)
        tri_slot = 6.0
        tot_note_w = w_pre + tri_slot + w_mid + tri_slot + w_suf
        x_note = max(px0, px1 - tot_note_w)
        y_note = 2.6
        d.add(String(x_note, y_note, t_pre, fontName=FONT_REGULAR, fontSize=note_fs, fillColor=TEXT_LABEL))
        x_cur = x_note + w_pre
        _add_vector_triangle(d, x_cur + tri_slot / 2.0, y_note + 4.5, up=True, half_w=2.1, height=4.0, fill_color=col_lect_ini, stroke_color=None, stroke_width=0)
        x_cur += tri_slot
        d.add(String(x_cur, y_note, t_mid, fontName=FONT_REGULAR, fontSize=note_fs, fillColor=TEXT_LABEL))
        x_cur += w_mid
        _add_vector_triangle(d, x_cur + tri_slot / 2.0, y_note + 0.5, up=False, half_w=2.1, height=4.0, fill_color=col_lect_ini, stroke_color=None, stroke_width=0)
        x_cur += tri_slot
        d.add(String(x_cur, y_note, t_suf, fontName=FONT_REGULAR, fontSize=note_fs, fillColor=TEXT_LABEL))

    renderPDF.draw(d, c, x, y - box_h)
    return y - box_h


def generar_pdf_informe_ajuste(datos: Dict[str, Any], output_path: Optional[str] = None) -> bytes:
    """Genera el PDF corporativo de 2 páginas del Informe de Servicio (Ajuste).

    Si se indica `output_path`, también escribe el archivo en disco.
    Siempre retorna los bytes del PDF generado.
    """
    buffer = io.BytesIO()
    w, h = letter
    margin = 14 * mm
    usable_w = w - 2 * margin
    c = canvas.Canvas(buffer, pagesize=letter)
    c.setTitle(_clean_pdf_txt(f"Informe de Ajuste {datos.get('numero_informe', '')}", "Informe de Ajuste"))

    es_ent = bool(datos.get("es_entrenamiento")) or str(datos.get("numero_informe") or "").startswith("ENT-")

    # Normalizar clasificación NOM-010 y evaluación (siempre recalcular tramos continuos)
    unidad_med = _clean_pdf_txt(datos.get("unidad_medida") or "kg", "kg")
    raw_ivs = datos.get("intervalos") if datos.get("intervalos") is not None else datos.get("intervalos_json")
    parsed_iv = parse_intervalos_lista(raw_ivs)
    es_mi = bool(datos.get("es_multi_intervalo")) and len(parsed_iv) >= 2
    cap_max = (parsed_iv[-1]["hasta"] if (es_mi and parsed_iv) else None) or datos.get("capacidad_maxima") or 0
    div_e = (parsed_iv[0]["d"] if (es_mi and parsed_iv) else None) or datos.get("division_e") or datos.get("division_minima") or 1
    nom_info = clasificar_instrumento_nom010(
        capacidad_maxima=cap_max,
        division_e=div_e,
        unidad_capacidad=unidad_med,
        unidad_division=unidad_med,
        clase_forzada=datos.get("clase_exactitud"),
        es_multi_intervalo=es_mi,
        intervalos=parsed_iv if es_mi else None,
    )
    clase = nom_info["clase"]
    tramos = nom_info["tramos"]
    es_mi = bool(nom_info.get("es_multi_intervalo"))
    parsed_iv = list(nom_info.get("intervalos") or [])

    def _d_para_pt(pt: Optional[Dict[str, Any]]) -> Any:
        if es_mi and parsed_iv and isinstance(pt, dict):
            c_pt = pt.get("carga_conocida") if pt.get("carga_conocida") is not None else pt.get("agua_pesas")
            return obtener_d_para_carga(c_pt, parsed_iv, div_e)
        return div_e

    mediciones_raw = filtrar_puntos_linealidad_medidos(datos.get("mediciones") or [])
    eval_res = evaluar_mediciones_nom010(
        clase=clase,
        division_e=div_e,
        puntos=mediciones_raw,
        unidad_carga=unidad_med,
        unidad_division=unidad_med,
        es_multi_intervalo=es_mi,
        intervalos=parsed_iv if es_mi else None,
    )
    puntos = eval_res["puntos"]
    usa_sust = es_linealidad_sustitucion(datos, mediciones_raw) or any(
        bool(p.get("es_sustitucion")) for p in puntos
    )

    est_raw = str(datos.get("estado") or "").strip().upper()
    tiene_firma_rev = bool(str(datos.get("reviso_firma_b64") or "").strip())
    esta_aprobado = (
        est_raw in ("APROBADO", "REVISADO Y FIRMADO", "ENVIADO")
        or (not est_raw and tiene_firma_rev)
    )

    # ==================== PÁGINA 1 ====================
    c.setFillColor(colors.white)
    c.rect(0, 0, w, h, stroke=0, fill=1)
    y = _draw_header(c, w, h, margin, datos)

    patrones = datos.get("patrones_utilizados") or datos.get("patrones_snapshot") or []
    pat_src = list(patrones) if patrones else [{
        "numero_certificado": "Sin patrón asignado",
        "identificador": "-",
        "descripcion": "Seleccione al menos un juego de pesas patrón",
        "piezas": "-",
        "clase_exactitud": "M1 / F1",
        "material": "",
    }]
    n_pat = len(pat_src)
    n_tramos = max(1, len(tramos))
    compact_p1 = n_pat >= 4 or n_tramos >= 7
    sec_bar_h = 13.5 if n_tramos >= 10 else (14.5 if compact_p1 else 15.0)
    sec_bar_after = 2.2 if n_tramos >= 10 else (2.8 if compact_p1 else 3.2)
    sec_gap = 4.2 if n_tramos >= 10 else (6.0 if compact_p1 else 7.5)
    kv_v_pad = 2.6 if n_tramos >= 10 else (3.0 if compact_p1 else 3.5)
    kv_min_h = 21.5 if n_tramos >= 10 else (23.5 if compact_p1 else 25.5)
    kv_lead = 9.0 if n_tramos >= 10 else (9.6 if compact_p1 else 10.4)
    emt_hdr_h = 12.0 if n_tramos >= 10 else (13.8 if compact_p1 else 15.0)
    emt_row_h = max(8.8, min(14.5, 165.0 / float(n_tramos))) if n_tramos > 4 else (14.5 if compact_p1 else 15.5)
    emt_hdr_fs = 6.6 if n_tramos >= 12 else (7.1 if compact_p1 else FONT_TABLE_HEADER[1])
    emt_cell_fs = 6.4 if n_tramos >= 12 else (7.1 if n_tramos >= 7 else FONT_TABLE_CELL[1])

    # Sección 1: Cliente y Servicio
    y = _draw_section_bar(c, margin, y, usable_w, "1. DATOS DEL CLIENTE Y SERVICIO", bar_h=sec_bar_h, after_gap=sec_bar_after)
    prox_raw = _clean_pdf_txt(datos.get("fecha_proximo_servicio") or "", "")
    fila2_sec1: List[Tuple[str, str, Optional[float]]] = [
        ("Dirección / Planta / Sucursal", _clean_pdf_txt(datos.get("cliente_direccion") or datos.get("sucursal_nombre")), None),
        ("Fecha de Servicio", _fmt_fecha(datos.get("fecha_servicio")), 0.24 if prox_raw else 0.30),
    ]
    if prox_raw:
        fila2_sec1.append(("Próximo Servicio", _fmt_fecha(prox_raw), 0.22))
    y = _draw_kv_grid_wrapped(
        c,
        margin,
        y,
        usable_w,
        [
            [
                ("Cliente / Razón Social", _clean_pdf_txt(datos.get("cliente_nombre")), 0.70),
                ("Folio OS Asociada", _clean_pdf_txt(datos.get("folio_os")), 0.30),
            ],
            fila2_sec1,
        ],
        min_row_h=kv_min_h,
        v_pad_pt=kv_v_pad,
        after_gap_pt=sec_gap,
        val_leading=kv_lead,
    )

    # Sección 2: Instrumento
    y = _draw_section_bar(c, margin, y, usable_w, "2. IDENTIFICACIÓN DEL INSTRUMENTO BAJO SERVICIO", bar_h=sec_bar_h, after_gap=sec_bar_after)
    y = _draw_kv_grid_wrapped(
        c,
        margin,
        y,
        usable_w,
        [
            [
                ("Marca", _clean_pdf_txt(datos.get("marca")), None),
                ("Modelo", _clean_pdf_txt(datos.get("modelo")), None),
                ("No. de Serie", _clean_pdf_txt(datos.get("numero_serie")), None),
            ],
            [
                ("ID / Tag", _clean_pdf_txt(datos.get("id_instrumento")), None),
                ("Ubicación", _clean_pdf_txt(datos.get("ubicacion")), None),
                ("Tipo de Instrumento", _clean_pdf_txt(_resolver_tipo_instrumento_limpio(datos)), None),
            ],
            [
                ("Capacidad Máxima (Máx)", f"{_fmt_num(nom_info['capacidad_maxima'], unidad_med)} (Multi-intervalo)" if es_mi else _fmt_num(cap_max, unidad_med), 0.30 if es_mi else None),
                ("Intervalos de Verificación (e1..ek)" if es_mi else "División de Verificación (e)", formatear_resumen_intervalos(parsed_iv, unidad=unidad_med, compacto=False) if es_mi else _fmt_num(div_e, unidad_med), 0.44 if es_mi else None),
                ("Clase de Exactitud (NOM-010)", _clean_pdf_txt(nom_info["clase_etiqueta"]), 0.26 if es_mi else None),
            ],
        ],
        min_row_h=kv_min_h,
        v_pad_pt=kv_v_pad,
        after_gap_pt=sec_gap,
        val_leading=kv_lead,
    )

    # Sección 3: EMT en Servicio NOM-010-SCFI-1994 (3 columnas uniformes)
    y = _draw_section_bar(
        c, margin, y, usable_w,
        "3. ERRORES MÁXIMOS TOLERADOS (EMT) EN SERVICIO - NOM-010-SCFI-1994",
        bar_h=sec_bar_h,
        after_gap=sec_bar_after,
    )
    c.setFillColor(FONT_NOTE_SMALL[2])
    c.setFont(FONT_NOTE_SMALL[0], FONT_NOTE_SMALL[1])
    if es_mi:
        c.drawString(
            margin + 3.0,
            y - 7.5,
            f"En servicio se aplica el doble de verificación inicial (Tabla 4, NOM-010-SCFI-1994) para Clase {nom_info['clase_etiqueta']} por intervalo (e1..e{len(parsed_iv)}).",
        )
        y -= 11.0
        emt_cols = [0.14 * usable_w, 0.40 * usable_w, 0.20 * usable_w, 0.26 * usable_w]
        emt_headers = ["Intervalo", "Rango de Carga", "EMT (± e)", "EMT Equivalente"]
        emt_rows_tbl = [
            [
                (_clean_pdf_txt(tr.get("intervalo_label_pdf") or tr.get("intervalo_label") or f"e{tr.get('intervalo_idx', 1)}"), FONT_TABLE_CELL[2], FONT_BOLD),
                (_clean_pdf_txt(tr.get("rango_carga")), FONT_TABLE_CELL[2], FONT_REGULAR),
                (_clean_pdf_txt(tr.get("emt_label_pdf") or tr.get("emt_label")), FONT_TABLE_CELL[2], FONT_REGULAR),
                (_clean_pdf_txt(tr.get("emt_texto")), FONT_TABLE_CELL[2], FONT_REGULAR),
            ]
            for tr in tramos
        ]
        y = _draw_table_block(
            c, margin, y, emt_cols, emt_headers, emt_rows_tbl,
            hdr_h=emt_hdr_h,
            row_h=emt_row_h,
            hdr_font_size=emt_hdr_fs,
            cell_font_size=emt_cell_fs,
        )
    else:
        c.drawString(
            margin + 3.0,
            y - 7.5,
            f"En servicio se aplica el doble de verificación inicial (Tabla 4, NOM-010-SCFI-1994) para Clase {nom_info['clase_etiqueta']}: ±1 e, ±2 e y ±3 e.",
        )
        y -= 12.0

        emt_cols = [0.44 * usable_w, 0.24 * usable_w, 0.32 * usable_w]
        emt_headers = ["Rango de Carga", "EMT (± e)", "EMT Equivalente"]
        emt_rows_tbl = [
            [
                (_clean_pdf_txt(tr.get("rango_carga")), FONT_TABLE_CELL[2], FONT_REGULAR),
                (_clean_pdf_txt(tr.get("emt_label")), FONT_TABLE_CELL[2], FONT_REGULAR),
                (_clean_pdf_txt(tr.get("emt_texto")), FONT_TABLE_CELL[2], FONT_REGULAR),
            ]
            for tr in tramos[:3]
        ]
        y = _draw_table_block(
            c, margin, y, emt_cols, emt_headers, emt_rows_tbl,
            hdr_h=emt_hdr_h,
            row_h=emt_row_h,
            hdr_font_size=FONT_TABLE_HEADER[1],
            cell_font_size=FONT_TABLE_CELL[1],
        )
    y -= sec_gap

    # Sección 4: Patrones de Referencia y Trazabilidad (multi-patrón con wrapping real y densidad adaptativa)
    y = _draw_section_bar(
        c, margin, y, usable_w,
        "4. PATRONES DE REFERENCIA UTILIZADOS Y TRAZABILIDAD",
        bar_h=sec_bar_h,
        after_gap=sec_bar_after,
    )
    pat_cols = [0.15 * usable_w, 0.16 * usable_w, 0.35 * usable_w, 0.09 * usable_w, 0.25 * usable_w]
    pat_headers = ["No. Certificado", "Identificador", "Descripción / Capacidad", "Piezas", "Clase / Material"]
    trazabilidad = _clean_pdf_txt(
        datos.get("trazabilidad_nota")
        or "Trazabilidad metrológica garantizada mediante certificados de calibración vigentes con referencia al CENAM conforme a NOM-EM-020-SE-2020."
    )

    if n_pat <= 2:
        sig_target_top = 132.0
        chart_target_h = 174.0
    elif n_pat == 3:
        sig_target_top = 130.0
        chart_target_h = 145.0
    elif n_pat <= 6:
        sig_target_top = 126.0
        chart_target_h = 120.0
    else:
        sig_target_top = 118.0
        chart_target_h = 88.0

    # Perfiles: (p_fs, p_lead, hdr_fs, hdr_h_pt, v_pad_pt, tr_fs, tr_lead, s_gap_mm, s_img_mm, reserve_below_pt)
    pat_profiles = [
        (FONT_TABLE_CELL[1], 9.4, FONT_TABLE_HEADER[1], 16.0, 5.2, FONT_NOTE_SMALL[1], 9.8, 17.0, 14.0, 302.0),
        (FONT_TABLE_CELL[1], 9.0, FONT_TABLE_HEADER[1], 14.5, 3.8, FONT_NOTE_SMALL[1], 9.2, 16.0, 13.5, 278.0),
        (7.0, 8.2, 7.0, 13.5, 3.0, 7.0, 8.5, 14.5, 12.5, 245.0),
        (5.5, 6.5, 6.0, 11.5, 2.0, 6.2, 7.2, 12.5, 10.0, 195.0),
        (4.8, 5.7, 5.4, 10.0, 1.4, 5.5, 6.4, 11.5, 9.0, 178.0),
    ]

    chosen_layout = None
    for prof in pat_profiles:
        p_fs, p_lead, p_hdr_fs, hdr_h_p, v_pad, tr_fs, tr_lead, s_gap_mm, s_img_mm, reserve_below_pt = prof
        measured_rows: List[Tuple[float, List[Paragraph]]] = []
        tot_rows_h = 0.0
        for pt in pat_src:
            clase_mat = f"{pt.get('clase_exactitud', '')} {pt.get('material', '')}".strip()
            vals = [
                _clean_pdf_txt(pt.get("numero_certificado") or pt.get("certificado")),
                _clean_pdf_txt(pt.get("identificador")),
                _clean_pdf_txt(pt.get("descripcion")),
                _clean_pdf_txt(pt.get("piezas") or pt.get("numero_piezas")),
                _clean_pdf_txt(clase_mat),
            ]
            row_pars: List[Paragraph] = []
            max_ph = 0.0
            for col_i, (cw, vtxt) in enumerate(zip(pat_cols, vals)):
                st_cell = ParagraphStyle(
                    name=f"_pat_c_{col_i}_{p_fs}",
                    fontName=FONT_REGULAR,
                    fontSize=p_fs,
                    leading=p_lead,
                    textColor=FONT_TABLE_CELL[2],
                    alignment=TA_LEFT if col_i == 2 else TA_CENTER,
                )
                par = Paragraph(_xml_escape(vtxt).replace("\n", "<br/>"), st_cell)
                _, ph = par.wrapOn(c, max(8.0, cw - 6.8), 100 * mm)
                if ph > max_ph:
                    max_ph = ph
                row_pars.append(par)
            row_h = max(p_lead + v_pad, max_ph + v_pad)
            tot_rows_h += row_h
            measured_rows.append((row_h, row_pars))

        st_traz = ParagraphStyle(
            name=f"_traz_p_{tr_fs}",
            fontName=FONT_REGULAR,
            fontSize=tr_fs,
            leading=tr_lead,
            textColor=TEXT_SUMMARY_LBL,
            alignment=TA_LEFT,
        )
        par_traz = Paragraph(_xml_escape(trazabilidad).replace("\n", "<br/>"), st_traz)
        _, traz_ph = par_traz.wrapOn(c, max(16.0, usable_w - 6.0), 40 * mm)
        total_needed = hdr_h_p + tot_rows_h + 4.5 + traz_ph + 8.0
        chosen_layout = (
            prof, hdr_h_p, p_hdr_fs, measured_rows, par_traz, traz_ph,
            s_gap_mm, s_img_mm,
        )
        if y - total_needed >= reserve_below_pt:
            break

    assert chosen_layout is not None
    (
        (p_fs, _p_lead, _p_hdr_fs, _hdr_h_pt, _v_pad_pt, _tr_fs, _tr_lead, s_gap_mm, s_img_mm, _res_b),
        hdr_h_p,
        p_hdr_fs,
        measured_rows,
        par_traz,
        traz_ph,
        s_gap_mm,
        s_img_mm,
    ) = chosen_layout

    cx = margin
    for cw, htxt in zip(pat_cols, pat_headers):
        c.setFillColor(BG_SUBTLE)
        c.setStrokeColor(BORDER_GRAY)
        c.setLineWidth(0.5)
        c.rect(cx, y - hdr_h_p, cw, hdr_h_p, stroke=1, fill=1)
        c.setFillColor(FONT_TABLE_HEADER[2])
        c.setFont(FONT_TABLE_HEADER[0], p_hdr_fs)
        c.drawCentredString(cx + cw / 2.0, y - hdr_h_p + (hdr_h_p - p_hdr_fs) * 0.42 + 0.3, htxt)
        cx += cw
    y -= hdr_h_p

    for idx_p, (row_h, row_pars) in enumerate(measured_rows):
        fill_c = BG_SUBTLE if idx_p % 2 == 1 else colors.white
        cx = margin
        for cw, par in zip(pat_cols, row_pars):
            c.setFillColor(fill_c)
            c.setStrokeColor(BORDER_GRAY)
            c.setLineWidth(0.45)
            c.rect(cx, y - row_h, cw, row_h, stroke=1, fill=1)
            _, ph = par.wrapOn(c, max(8.0, cw - 6.8), 100 * mm)
            dy = (y - row_h) + max(0.0, (row_h - ph) / 2.0)
            par.drawOn(c, cx + 3.4, dy)
            cx += cw
        y -= row_h

    y -= 4.0
    par_traz.drawOn(c, margin + 3.0, y - traz_ph)
    y -= (traz_ph + (5.5 if compact_p1 else 7.0))

    # Gráfica vectorial de Error de Linealidad (Antes vs. Después vs. ±EMT) entre Patrones y Firmas
    avail_chart = max(56.0, y - sig_target_top - 8.0)
    if n_pat <= 2:
        eff_chart_h = max(145.0 if avail_chart >= 145.0 else avail_chart, min(180.0, max(chart_target_h, avail_chart - 4.0)))
    elif n_pat == 3:
        eff_chart_h = min(150.0, max(120.0 if avail_chart >= 120.0 else avail_chart, chart_target_h))
    else:
        eff_chart_h = min(125.0, chart_target_h)
    eff_chart_h = max(56.0, min(avail_chart, eff_chart_h))

    y_after_chart = _draw_grafica_error_linealidad(
        c,
        margin,
        y,
        usable_w,
        eff_chart_h,
        puntos=puntos,
        clase=clase,
        div_e=div_e,
        e_en_unidad_carga=float(nom_info.get("e_en_unidad_carga") or _parse_real_num(div_e) or 1.0),
        unidad_med=unidad_med,
        usa_sustitucion=usa_sust,
        tramos_emt=tramos,
        es_multi_intervalo=es_mi,
    )

    # Sección 5: Firmas abiertas minimalistas (SIN contornos ni textos duplicados)
    if y_after_chart - sig_target_top > 24.0:
        sig_top = min(y_after_chart - 10.0, min(sig_target_top + 22.0, y_after_chart - 16.0))
    else:
        sig_top = min(y_after_chart - 6.0, sig_target_top)
    sig_bar_bottom = _draw_section_bar(
        c, margin, sig_top, usable_w,
        "5. FIRMAS DE RESPONSABILIDAD",
        bar_h=sec_bar_h,
        after_gap=sec_bar_after,
    )
    col_gap = 16 * mm
    col_w = (usable_w - col_gap) / 2.0
    line_len = min(65 * mm, col_w - 10 * mm)
    min_line_y = 24.0 * mm
    eff_sig_gap = max(8.5 * mm, min(s_gap_mm * mm, sig_bar_bottom - min_line_y))
    line_y = sig_bar_bottom - eff_sig_gap
    sig_img_h = min(s_img_mm * mm, max(6.5 * mm, eff_sig_gap - 2.2 * mm))

    def _draw_centered_sig_caption(
        cx: float,
        top_y: float,
        max_w: float,
        nombre: str,
        puesto: str,
        *,
        pending_text: Optional[str] = None,
    ) -> None:
        if pending_text:
            st = ParagraphStyle(
                name="_sig_pending_cap",
                fontName=FONT_OBLIQUE,
                fontSize=FONT_FIELD_VALUE[1],
                leading=10.5,
                textColor=TEXT_LABEL,
                alignment=TA_CENTER,
            )
            par = Paragraph(_xml_escape(pending_text), st)
        else:
            markup = f"<b>{_xml_escape(nombre)}</b> - {_xml_escape(puesto)}"
            st = ParagraphStyle(
                name="_sig_cap_85",
                fontName=FONT_REGULAR,
                fontSize=FONT_FIELD_VALUE[1],
                leading=10.5,
                textColor=TEXT_DARK,
                alignment=TA_CENTER,
            )
            par = Paragraph(markup, st)
            _, ph_test = par.wrapOn(c, max_w, 18 * mm)
            if ph_test > 12.5 * mm:
                st = ParagraphStyle(
                    name="_sig_cap_75",
                    fontName=FONT_REGULAR,
                    fontSize=7.5,
                    leading=9.0,
                    textColor=TEXT_DARK,
                    alignment=TA_CENTER,
                )
                par = Paragraph(markup, st)
        _, ph = par.wrapOn(c, max_w, 18 * mm)
        draw_y = max(16.0 * mm, top_y - ph)
        par.drawOn(c, cx - max_w / 2.0, draw_y)

    # Columna izquierda: Técnico
    left_cx = margin + col_w / 2.0
    firma_tec_raw = datos.get("firma_tecnico_b64") or datos.get("firma_tecnico_base64") or ""
    tec_img = _decode_b64_image(firma_tec_raw)
    if tec_img:
        try:
            c.drawImage(
                tec_img,
                left_cx - 24 * mm,
                line_y + 1.2 * mm,
                width=48 * mm,
                height=sig_img_h,
                preserveAspectRatio=True,
                mask="auto",
            )
        except Exception:
            pass
    c.setStrokeColor(TEXT_DARK)
    c.setLineWidth(0.7)
    c.line(left_cx - line_len / 2.0, line_y, left_cx + line_len / 2.0, line_y)
    tec_nom = _clean_pdf_txt(datos.get("tecnico_nombre") or "Técnico Responsable")
    tec_puesto = _clean_pdf_txt(
        datos.get("tecnico_puesto") or datos.get("puesto_tecnico") or "Técnico de Servicio",
        "Técnico de Servicio",
    )
    _draw_centered_sig_caption(left_cx, line_y - 1.6 * mm, col_w - 2.0 * mm, tec_nom, tec_puesto)

    # Columna derecha: Revisor / Autorizador
    right_cx = margin + col_w + col_gap + col_w / 2.0
    firma_rev_raw = datos.get("reviso_firma_b64") or datos.get("firma_revisor_base64") or ""
    rev_img = _decode_b64_image(firma_rev_raw) if esta_aprobado else None
    if esta_aprobado and rev_img:
        try:
            c.drawImage(
                rev_img,
                right_cx - 24 * mm,
                line_y + 1.2 * mm,
                width=48 * mm,
                height=sig_img_h,
                preserveAspectRatio=True,
                mask="auto",
            )
        except Exception:
            pass

    c.setStrokeColor(TEXT_DARK)
    c.setLineWidth(0.7)
    c.line(right_cx - line_len / 2.0, line_y, right_cx + line_len / 2.0, line_y)
    if esta_aprobado:
        rev_nom = _clean_pdf_txt(datos.get("reviso_nombre") or "Jefe de Servicio")
        rev_puesto = _clean_pdf_txt(datos.get("reviso_puesto") or "Jefe de Servicio", "Jefe de Servicio")
        _draw_centered_sig_caption(right_cx, line_y - 1.6 * mm, col_w - 2.0 * mm, rev_nom, rev_puesto)
    else:
        _draw_centered_sig_caption(
            right_cx,
            line_y - 1.6 * mm,
            col_w - 2.0 * mm,
            "",
            "",
            pending_text="Pendiente de aprobación",
        )

    if es_ent:
        _draw_training_watermark(c, w, h)
    elif not esta_aprobado:
        _draw_review_watermark(c, w, h)
    _draw_footer(c, w, margin, 1, 2)
    c.showPage()

    # ==================== PÁGINA 2 ====================
    c.setFillColor(colors.white)
    c.rect(0, 0, w, h, stroke=0, fill=1)
    y = _draw_header(c, w, h, margin, datos)

    inst_desc = f"{_clean_pdf_txt(datos.get('marca'), '')} {_clean_pdf_txt(datos.get('modelo'), '')}".strip()
    serie_txt = _clean_pdf_txt(datos.get("numero_serie"), "-")
    inst_full = f"{inst_desc} | S/N {serie_txt}".strip(" |") if inst_desc else f"S/N {serie_txt}"
    y = _draw_kv_grid_wrapped(
        c,
        margin,
        y,
        usable_w,
        [[
            ("Cliente", _clean_pdf_txt(datos.get("cliente_nombre")), 0.38),
            ("Instrumento / Serie", inst_full, 0.34),
            ("Clase NOM-010 / División e", f"{nom_info['clase_etiqueta']}  |  Multi-intervalo ({len(parsed_iv)})" if es_mi else f"{nom_info['clase_etiqueta']}  |  e = {_fmt_num(div_e, unidad_med)}", 0.28),
        ]],
        min_row_h=24.5,
        v_pad_pt=3.4,
        after_gap_pt=7.0,
        val_leading=10.2,
    )

    # Preparar datos de Repetibilidad, Excentricidad y Linealidad
    rep_pts, rep_stats = _evaluar_lista_subprueba(
        datos.get("repetibilidad") or [], clase, div_e, unidad_med,
        es_repetibilidad=True, es_multi_intervalo=es_mi, intervalos=parsed_iv if es_mi else None,
    )
    exc_raw = datos.get("excentricidad") or []
    aplica_exc_flag = datos.get("aplica_excentricidad")
    if aplica_exc_flag is None:
        aplica_exc = not (_es_instrumento_sin_excentricidad_explicito(datos) and not exc_raw)
    else:
        aplica_exc = _parse_bool(aplica_exc_flag, default=True)
        if aplica_exc and not exc_raw and _es_instrumento_sin_excentricidad_explicito(datos):
            aplica_exc = False

    exc_pts, exc_stats = _evaluar_lista_subprueba(
        exc_raw if aplica_exc else [], clase, div_e, unidad_med,
        es_repetibilidad=False, es_multi_intervalo=es_mi, intervalos=parsed_iv if es_mi else None,
    )

    # Precalcular altura real de Observaciones y calcular altura de filas conservando 7.5/7.8 pt
    footer_top_limit = 18.5 * mm
    obs_txt = _clean_pdf_txt(
        datos.get("observaciones")
        or "Se realiza ajuste de peso dejando el instrumento operando dentro de los Errores Máximos Tolerados (EMT) en servicio conforme a la NOM-010-SCFI-1994."
    )
    obs_st_measure = ParagraphStyle(
        name="_obs_m",
        fontName=FONT_FIELD_VALUE[0],
        fontSize=FONT_FIELD_VALUE[1],
        leading=FONT_FIELD_VALUE[3],
        textColor=FONT_FIELD_VALUE[2],
        alignment=TA_LEFT,
    )
    obs_par_measure = Paragraph(_xml_escape(obs_txt).replace("\n", "<br/>"), obs_st_measure)
    _, obs_ph_measure = obs_par_measure.wrapOn(c, max(20.0, usable_w - 14.0), 140.0)
    est_obs_box = max(42.0, min(92.0, obs_ph_measure + 18.0))

    n_rep_rows = max(1, min(6, len(rep_pts)))
    n_exc_rows = max(1, min(8, len(exc_pts))) if aplica_exc else 0
    n_lin_rows = max(1, min(18, len(puntos)))
    tot_tbl_rows = n_rep_rows + n_exc_rows + n_lin_rows
    cargas_rep = sorted({float(r["carga_conocida"]) for r in rep_pts if r.get("carga_conocida") is not None})
    has_rep_subtitle = len(cargas_rep) == 1

    # Descontar bloques fijos desde y actual hasta footer_top_limit
    sec2_bar_h = 15.5
    sec2_bar_after = 3.5
    hdr_rh = 14.5
    fixed_p2 = (
        (sec2_bar_h + sec2_bar_after) * 4.0  # Secciones 6, 7, 8, 9
        + hdr_rh * (3.0 if aplica_exc else 2.0)  # Encabezados de tablas
        + (11.5 if has_rep_subtitle else 0.0)  # Subtitulo carga uniforme Repetibilidad
        + (90.5 if aplica_exc else 128.0)  # 3 barras resumen + gaps (o tarjeta No Aplica)
        + est_obs_box
    )
    avail_tbl_pt = max(120.0, (y - footer_top_limit) - fixed_p2)
    dyn_rh = max(10.2, min(16.0, avail_tbl_pt / max(1, tot_tbl_rows)))
    hdr_fs = FONT_TABLE_HEADER[1]
    cell_fs = FONT_TABLE_CELL[1]

    # ------------------------------------------------------------------
    # SECCIÓN 6: PRUEBA DE REPETIBILIDAD
    # ------------------------------------------------------------------
    y = _draw_section_bar(
        c, margin, y, usable_w, "6. PRUEBA DE REPETIBILIDAD",
        bar_h=sec2_bar_h, after_gap=sec2_bar_after,
    )
    if has_rep_subtitle:
        c.setFillColor(FONT_NOTE_SMALL[2])
        c.setFont(FONT_NOTE_SMALL[0], FONT_NOTE_SMALL[1])
        c.drawString(margin + 3.0, y - 6.8, f"Carga de prueba uniforme: {_fmt_num(cargas_rep[0], unidad_med)}")
        y -= 11.2

    rep_cols = [
        0.10 * usable_w, 0.14 * usable_w, 0.16 * usable_w, 0.14 * usable_w,
        0.16 * usable_w, 0.14 * usable_w, 0.16 * usable_w,
    ]
    rep_headers = ["Lectura", f"Carga ({unidad_med})", "Ind. Inicial", "Err. Inicial", "Ind. Final", "Err. Final", "EMT Servicio"]
    if rep_pts:
        rep_tbl_rows: List[List[Tuple[str, Any, str]]] = []
        for idx_r, pt in enumerate(rep_pts[:6], start=1):
            d_pt = _d_para_pt(pt)
            emt_t = f"±{_fmt_d(pt.get('emt_valor'), d_pt, unidad_med)}" if pt.get("emt_valor") is not None else "-"
            rep_tbl_rows.append([
                (str(pt.get("punto") or idx_r), FONT_TABLE_CELL[2], FONT_REGULAR),
                (_fmt_num(pt.get("carga_conocida"), sep_miles=True), FONT_TABLE_CELL[2], FONT_REGULAR),
                (_fmt_d(pt.get("indicacion_inicial"), d_pt, sep_miles=True), FONT_TABLE_CELL[2], FONT_REGULAR),
                (_fmt_d(pt.get("error_inicial"), d_pt), FONT_TABLE_CELL[2], FONT_REGULAR),
                (_fmt_d(pt.get("indicacion_final"), d_pt, sep_miles=True), FONT_TABLE_CELL[2], FONT_REGULAR),
                (_fmt_d(pt.get("error_final"), d_pt), FONT_TABLE_CELL[2], FONT_REGULAR),
                (emt_t, FONT_TABLE_CELL[2], FONT_REGULAR),
            ])
        y = _draw_table_block(
            c, margin, y, rep_cols, rep_headers, rep_tbl_rows,
            hdr_h=hdr_rh, row_h=dyn_rh, hdr_font_size=hdr_fs, cell_font_size=cell_fs,
        )
    else:
        y = _draw_table_block(
            c, margin, y, [usable_w], ["Lectura / Mediciones de Repetibilidad"],
            [[("Sin lecturas de repetibilidad registradas en la orden.", TEXT_LABEL, FONT_OBLIQUE)]],
            hdr_h=hdr_rh, row_h=dyn_rh, hdr_font_size=hdr_fs, cell_font_size=cell_fs,
        )

    y -= 2.5
    d_rep_sum = _d_para_pt(rep_pts[0]) if rep_pts else div_e
    y = _draw_summary_bar(
        c,
        margin,
        y,
        usable_w,
        [
            ("Error máx. inicial", _fmt_d(rep_stats["max_err_inicial"], d_rep_sum, unidad_med)),
            ("Error máx. final", _fmt_d(rep_stats["max_err_final"], d_rep_sum, unidad_med)),
            ("Diferencia máx. entre lecturas (repetibilidad)", _fmt_d(rep_stats["max_diff"], d_rep_sum, unidad_med)),
        ],
        pad_v=5.0,
        pad_h=8.0,
        after_gap=6.5,
    )

    # ------------------------------------------------------------------
    # SECCIÓN 7: PRUEBA DE EXCENTRICIDAD (Dinámica Aplica / No Aplica)
    # ------------------------------------------------------------------
    y = _draw_section_bar(
        c, margin, y, usable_w, "7. PRUEBA DE EXCENTRICIDAD",
        bar_h=sec2_bar_h, after_gap=sec2_bar_after,
    )
    if aplica_exc:
        gap_exc = 3.2 * mm
        left_w = usable_w * 0.71 - gap_exc / 2.0
        right_w = usable_w - left_w - gap_exc
        right_x = margin + left_w + gap_exc

        exc_cols = [
            0.185 * left_w, 0.115 * left_w, 0.145 * left_w, 0.125 * left_w,
            0.145 * left_w, 0.125 * left_w, 0.160 * left_w,
        ]
        exc_headers = ["Posición", "Carga", "Ind. Inicial", "Err. Inicial", "Ind. Final", "Err. Final", "EMT Servicio"]
        if exc_pts:
            exc_tbl_rows: List[List[Tuple[str, Any, str]]] = []
            for idx_e, pt in enumerate(exc_pts[:8], start=1):
                d_pt = _d_para_pt(pt)
                emt_t = f"±{_fmt_d(pt.get('emt_valor'), d_pt)}" if pt.get("emt_valor") is not None else "-"
                exc_tbl_rows.append([
                    (_clean_pdf_txt(pt.get("posicion") or pt.get("punto") or idx_e), FONT_TABLE_CELL[2], FONT_REGULAR),
                    (_fmt_num(pt.get("carga_conocida"), sep_miles=True), FONT_TABLE_CELL[2], FONT_REGULAR),
                    (_fmt_d(pt.get("indicacion_inicial"), d_pt, sep_miles=True), FONT_TABLE_CELL[2], FONT_REGULAR),
                    (_fmt_d(pt.get("error_inicial"), d_pt), FONT_TABLE_CELL[2], FONT_REGULAR),
                    (_fmt_d(pt.get("indicacion_final"), d_pt, sep_miles=True), FONT_TABLE_CELL[2], FONT_REGULAR),
                    (_fmt_d(pt.get("error_final"), d_pt), FONT_TABLE_CELL[2], FONT_REGULAR),
                    (emt_t, FONT_TABLE_CELL[2], FONT_REGULAR),
                ])
            end_left_y = _draw_table_block(
                c, margin, y, exc_cols, exc_headers, exc_tbl_rows,
                hdr_h=hdr_rh, row_h=dyn_rh, hdr_font_size=hdr_fs, cell_font_size=cell_fs,
            )
        else:
            end_left_y = _draw_table_block(
                c, margin, y, [left_w], ["Posiciones de Excentricidad"],
                [[("Sin lecturas de excentricidad registradas.", TEXT_LABEL, FONT_OBLIQUE)]],
                hdr_h=hdr_rh, row_h=dyn_rh, hdr_font_size=hdr_fs, cell_font_size=cell_fs,
            )

        end_left_y -= 2.5
        d_exc_sum = _d_para_pt(exc_pts[0]) if exc_pts else div_e
        end_left_y = _draw_summary_bar(
            c,
            margin,
            end_left_y,
            left_w,
            [
                ("Error máx. inicial", _fmt_d(exc_stats["max_err_inicial"], d_exc_sum, unidad_med)),
                ("Error máx. final", _fmt_d(exc_stats["max_err_final"], d_exc_sum, unidad_med)),
            ],
            pad_v=5.0,
            pad_h=8.0,
            after_gap=0.0,
        )

        block_h = max(25 * mm, y - end_left_y)
        forma_key, forma_etiq = _inferir_forma_excentricidad(datos, exc_pts)
        _num_pos_diag = len(exc_pts) or _int_opt(
            datos.get("excentricidad_secciones") or datos.get("num_secciones") or datos.get("secciones_camionera")
        ) or 5
        _draw_receptor_diagram(
            c,
            right_x,
            y - block_h,
            right_w,
            block_h,
            forma_key,
            forma_etiq,
            num_pos=_num_pos_diag,
        )
        y = min(end_left_y, y - block_h) - 6.5
    else:
        tipo_key, tipo_etiq, tipo_desc = _inferir_tipo_no_aplica_informe(datos)
        if tipo_key == "otro":
            card_h = 18.0 * mm
            c.setFillColor(SUMMARY_BG)
            c.setStrokeColor(SUMMARY_BORDER)
            c.setLineWidth(0.6)
            c.roundRect(margin, y - card_h, usable_w, card_h, 1.8 * mm, stroke=1, fill=1)
            c.setFillColor(PESA_RED)
            c.rect(margin, y - card_h, 1.8 * mm, card_h, stroke=0, fill=1)

            c.setFillColor(PESA_RED)
            c.setFont(FONT_SECTION_TITLE[0], FONT_SECTION_TITLE[1])
            c.drawCentredString(margin + usable_w / 2.0, y - 6.8 * mm, "NO APLICA PRUEBA DE EXCENTRICIDAD")

            st_otro = ParagraphStyle(
                name="_no_exc_otro",
                fontName=FONT_FIELD_VALUE[0],
                fontSize=FONT_FIELD_VALUE[1],
                leading=FONT_FIELD_VALUE[3],
                textColor=FONT_FIELD_VALUE[2],
                alignment=TA_CENTER,
            )
            p_otro = Paragraph(_xml_escape(LEYENDA_NO_EXC_OTRO), st_otro)
            _, ph_o = p_otro.wrapOn(c, usable_w - 16 * mm, card_h - 8 * mm)
            p_otro.drawOn(c, margin + 8 * mm, max(y - card_h + 2.2 * mm, (y - 9.0 * mm) - ph_o))
            y -= (card_h + 6.5)
        else:
            card_h = 20.5 * mm
            c.setFillColor(SUMMARY_BG)
            c.setStrokeColor(SUMMARY_BORDER)
            c.setLineWidth(0.6)
            c.roundRect(margin, y - card_h, usable_w, card_h, 1.8 * mm, stroke=1, fill=1)
            # Barra de acento lateral sutil
            c.setFillColor(PESA_RED)
            c.rect(margin, y - card_h, 1.8 * mm, card_h, stroke=0, fill=1)

            # Gráfico vectorial izquierdo del tipo de instrumento
            icon_zone_w = 34 * mm
            _draw_no_aplica_instrument_icon(c, margin + 2 * mm + icon_zone_w / 2.0, y - card_h / 2.0, tipo_key)
            c.setStrokeColor(LINE_GRAY)
            c.setLineWidth(0.6)
            c.line(margin + 2 * mm + icon_zone_w, y - 2.5 * mm, margin + 2 * mm + icon_zone_w, y - card_h + 2.5 * mm)

            # Texto derecho centrado verticalmente
            txt_x = margin + icon_zone_w + 6 * mm
            txt_w = usable_w - icon_zone_w - 10 * mm
            c.setFillColor(PESA_RED)
            c.setFont(FONT_SECTION_TITLE[0], FONT_SECTION_TITLE[1])
            c.drawString(txt_x, y - 7.5 * mm, "NO APLICA PRUEBA DE EXCENTRICIDAD")
            _draw_paragraph_box(
                c,
                f"Instrumento tipo: {tipo_desc}. No requiere evaluación de excentricidad de carga.",
                txt_x,
                y - card_h + 2.5 * mm,
                txt_w,
                9.5 * mm,
                font_name=FONT_FIELD_VALUE[0],
                font_size=FONT_FIELD_VALUE[1],
                leading=FONT_FIELD_VALUE[3],
                color=FONT_FIELD_VALUE[2],
                valign="top",
            )
            y -= (card_h + 6.5)

    # ------------------------------------------------------------------
    # SECCIÓN 8: LINEALIDAD (Estándar o Cargas de Sustitución)
    # ------------------------------------------------------------------
    if usa_sust:
        y = _draw_section_bar(
            c, margin, y, usable_w, "8. LINEALIDAD - CARGAS DE SUSTITUCIÓN",
            bar_h=sec2_bar_h, after_gap=sec2_bar_after,
        )
        sust_cols = [
            0.07 * usable_w, 0.12 * usable_w, 0.12 * usable_w, 0.14 * usable_w,
            0.14 * usable_w, 0.13 * usable_w, 0.12 * usable_w, 0.16 * usable_w,
        ]
        sust_headers = ["N", "Pesas", "Agua", "Agua+Pesas", "Indicación", "Regreso", "Error", "EMT Servicio"]
        if puntos:
            sust_rows: List[List[Tuple[str, Any, str]]] = []
            for idx_s, pt in enumerate(puntos[:18], start=1):
                d_pt = _d_para_pt(pt)
                emt_t = f"±{_fmt_d(pt.get('emt_valor'), d_pt, unidad_med)}" if pt.get("emt_valor") is not None else "-"
                err_cell_s = (
                    pt.get("error_final")
                    if pt.get("error_final") is not None
                    else (pt.get("error") if pt.get("error") is not None else pt.get("error_inicial"))
                )
                sust_rows.append([
                    (str(pt.get("punto") or idx_s), FONT_TABLE_CELL[2], FONT_REGULAR),
                    (_fmt_num(pt.get("pesas") if pt.get("pesas") is not None else pt.get("carga_conocida")), FONT_TABLE_CELL[2], FONT_REGULAR),
                    (_fmt_num(pt.get("agua")), FONT_TABLE_CELL[2], FONT_REGULAR),
                    (_fmt_num(pt.get("agua_pesas") if pt.get("agua_pesas") is not None else pt.get("carga_conocida")), FONT_TABLE_CELL[2], FONT_REGULAR),
                    (_fmt_d(pt.get("indicacion_final"), d_pt), FONT_TABLE_CELL[2], FONT_REGULAR),
                    (_fmt_d(pt.get("regreso"), d_pt), FONT_TABLE_CELL[2], FONT_REGULAR),
                    (_fmt_d(err_cell_s, d_pt), FONT_TABLE_CELL[2], FONT_REGULAR),
                    (emt_t, FONT_TABLE_CELL[2], FONT_REGULAR),
                ])
            y = _draw_table_block(
                c, margin, y, sust_cols, sust_headers, sust_rows,
                hdr_h=hdr_rh, row_h=dyn_rh, hdr_font_size=hdr_fs, cell_font_size=cell_fs,
            )
        else:
            y = _draw_table_block(
                c, margin, y, [usable_w], ["Puntos de Linealidad - Cargas de Sustitución"],
                [[("Sin puntos de linealidad registrados en la orden.", TEXT_LABEL, FONT_OBLIQUE)]],
                hdr_h=hdr_rh, row_h=dyn_rh, hdr_font_size=hdr_fs, cell_font_size=cell_fs,
            )
    else:
        y = _draw_section_bar(
            c, margin, y, usable_w, "8. LINEALIDAD (ANTES VS. DESPUÉS)",
            bar_h=sec2_bar_h, after_gap=sec2_bar_after,
        )
        lin_cols = [
            0.08 * usable_w, 0.14 * usable_w, 0.16 * usable_w, 0.14 * usable_w,
            0.16 * usable_w, 0.14 * usable_w, 0.18 * usable_w,
        ]
        lin_headers = ["Punto", f"Carga ({unidad_med})", "Ind. Inicial", "Err. Inicial", "Ind. Final", "Err. Final", "EMT Servicio"]
        if puntos:
            lin_rows: List[List[Tuple[str, Any, str]]] = []
            for idx_pt, pt in enumerate(puntos[:18], start=1):
                d_pt = _d_para_pt(pt)
                emt_t = f"±{_fmt_d(pt.get('emt_valor'), d_pt, unidad_med)}" if pt.get("emt_valor") is not None else "-"
                lin_rows.append([
                    (str(pt.get("punto") or idx_pt), FONT_TABLE_CELL[2], FONT_REGULAR),
                    (_fmt_num(pt.get("carga_conocida")), FONT_TABLE_CELL[2], FONT_REGULAR),
                    (_fmt_d(pt.get("indicacion_inicial"), d_pt), FONT_TABLE_CELL[2], FONT_REGULAR),
                    (_fmt_d(pt.get("error_inicial"), d_pt), FONT_TABLE_CELL[2], FONT_REGULAR),
                    (_fmt_d(pt.get("indicacion_final"), d_pt), FONT_TABLE_CELL[2], FONT_REGULAR),
                    (_fmt_d(pt.get("error_final"), d_pt), FONT_TABLE_CELL[2], FONT_REGULAR),
                    (emt_t, FONT_TABLE_CELL[2], FONT_REGULAR),
                ])
            y = _draw_table_block(
                c, margin, y, lin_cols, lin_headers, lin_rows,
                hdr_h=hdr_rh, row_h=dyn_rh, hdr_font_size=hdr_fs, cell_font_size=cell_fs,
            )
        else:
            y = _draw_table_block(
                c, margin, y, [usable_w], ["Puntos de Linealidad (Antes vs. Después)"],
                [[("Sin puntos de linealidad registrados en la orden.", TEXT_LABEL, FONT_OBLIQUE)]],
                hdr_h=hdr_rh, row_h=dyn_rh, hdr_font_size=hdr_fs, cell_font_size=cell_fs,
            )

    # Barra resumen global homogénea con Secciones 6 y 7
    y -= 2.5
    if usa_sust:
        err_mags_sust: List[float] = []
        d_sust_sum = div_e
        max_sust_seen = -1.0
        for pt in puntos:
            err_pt = _parse_real_num(pt.get("error_final"))
            if err_pt is None:
                err_pt = _parse_real_num(
                    pt.get("error") if pt.get("error") is not None else pt.get("error_inicial")
                )
            if err_pt is not None:
                err_mags_sust.append(abs(err_pt))
                if abs(err_pt) >= max_sust_seen:
                    max_sust_seen = abs(err_pt)
                    d_sust_sum = _d_para_pt(pt)
        max_err_sust = max(
            err_mags_sust,
            default=float(eval_res.get("max_error_final") or eval_res.get("max_error_inicial") or 0.0),
        )
        lin_summary_items = [
            ("Error máximo encontrado", _fmt_d(max_err_sust, d_sust_sum, unidad_med)),
            ("Referencia normativa", "Errores Máximos Tolerados de acuerdo a la NOM-010-SCFI-1994"),
        ]
    else:
        d_ini_sum = div_e
        d_fin_sum = div_e
        if puntos:
            max_i_abs = -1.0
            max_f_abs = -1.0
            for pt in puntos:
                ei_v = _parse_real_num(pt.get("error_inicial"))
                ef_v = _parse_real_num(pt.get("error_final"))
                if ei_v is not None and abs(ei_v) >= max_i_abs:
                    max_i_abs = abs(ei_v)
                    d_ini_sum = _d_para_pt(pt)
                if ef_v is not None and abs(ef_v) >= max_f_abs:
                    max_f_abs = abs(ef_v)
                    d_fin_sum = _d_para_pt(pt)
        lin_summary_items = [
            ("Error máx. inicial (antes)", _fmt_d(eval_res["max_error_inicial"], d_ini_sum, unidad_med)),
            ("Error máx. final (después)", _fmt_d(eval_res["max_error_final"], d_fin_sum, unidad_med)),
            ("Referencia normativa", "Errores Máximos Tolerados de acuerdo a la NOM-010-SCFI-1994"),
        ]
    y = _draw_summary_bar(
        c,
        margin,
        y,
        usable_w,
        lin_summary_items,
        pad_v=5.0,
        pad_h=8.0,
        after_gap=6.5,
    )

    # ------------------------------------------------------------------
    # SECCIÓN 9: OBSERVACIONES TÉCNICAS (ajusta proporcionalmente en Hoja 2)
    # ------------------------------------------------------------------
    if y - 22.0 > footer_top_limit:
        y = _draw_section_bar(
            c, margin, y, usable_w, "9. OBSERVACIONES TÉCNICAS Y CONCLUSIONES",
            bar_h=sec2_bar_h, after_gap=sec2_bar_after,
        )
        max_avail_obs = max(24.0, y - footer_top_limit)
        obs_fs = FONT_FIELD_VALUE[1]
        obs_lead = FONT_FIELD_VALUE[3]
        for try_fs, try_lead in ((FONT_FIELD_VALUE[1], FONT_FIELD_VALUE[3]), (7.8, 9.5), (7.0, 8.4)):
            st_try = ParagraphStyle(
                name=f"_obs_fit_{try_fs}",
                fontName=FONT_REGULAR,
                fontSize=try_fs,
                leading=try_lead,
                textColor=FONT_FIELD_VALUE[2],
                alignment=TA_LEFT,
            )
            p_try = Paragraph(_xml_escape(obs_txt).replace("\n", "<br/>"), st_try)
            _, ph_try = p_try.wrapOn(c, max(20.0, usable_w - 14.0), 160.0)
            obs_fs, obs_lead = try_fs, try_lead
            if ph_try + 10.0 <= max_avail_obs:
                break

        obs_h = max(30.0, min(max_avail_obs, max(obs_ph_measure + 18.0, 62.0)))
        obs_h = min(obs_h, max_avail_obs)
        c.setStrokeColor(BORDER_GRAY)
        c.setFillColor(colors.white)
        c.setLineWidth(0.5)
        c.rect(margin, y - obs_h, usable_w, obs_h, stroke=1, fill=1)
        _draw_paragraph_box(
            c,
            obs_txt,
            margin + 7.0,
            y - obs_h + 5.0,
            usable_w - 14.0,
            obs_h - 10.0,
            font_name=FONT_REGULAR,
            font_size=obs_fs,
            leading=obs_lead,
            color=FONT_FIELD_VALUE[2],
            valign="top",
        )

    if es_ent:
        _draw_training_watermark(c, w, h)
    elif not esta_aprobado:
        _draw_review_watermark(c, w, h)
    _draw_footer(c, w, margin, 2, 2)
    c.showPage()
    c.save()

    pdf_bytes = buffer.getvalue()
    buffer.close()
    if output_path:
        os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
        with open(output_path, "wb") as f:
            f.write(pdf_bytes)
    return pdf_bytes


_PDF_RENDER_LOCK = threading.Lock()


def render_pdf_pages_to_qimages(pdf_bytes: bytes, scale: float = 1.6) -> List[Any]:
    """Renderiza bytes de PDF en una lista de QImage independientes (thread-safe).

    Prioriza `pypdfium2` si está instalado y utiliza `pymupdf` (`fitz`) como respaldo
    nativo ya empaquetado en la distribución Windows. PDFium no es reentrante entre
    hilos nativos, por lo que todas las llamadas se serializan mediante `_PDF_RENDER_LOCK`.
    """
    if not pdf_bytes:
        return []
    from PyQt6.QtGui import QImage

    eff_scale = max(0.5, min(3.0, float(scale or 1.6)))
    images: List[Any] = []

    with _PDF_RENDER_LOCK:
        try:
            import pypdfium2 as pdfium  # type: ignore
            doc = pdfium.PdfDocument(pdf_bytes)
            try:
                for idx in range(len(doc)):
                    page = doc[idx]
                    bitmap = page.render(scale=eff_scale)
                    pil_img = bitmap.to_pil().convert("RGBA")
                    raw = pil_img.tobytes("raw", "RGBA")
                    qimg = QImage(
                        raw, pil_img.width, pil_img.height,
                        pil_img.width * 4, QImage.Format.Format_RGBA8888,
                    ).copy()
                    images.append(qimg)
            finally:
                try:
                    doc.close()
                except Exception:
                    pass
            return images
        except ImportError:
            pass

        try:
            import pymupdf as fitz  # type: ignore
        except ImportError:
            import fitz  # type: ignore

        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        try:
            mat = fitz.Matrix(eff_scale, eff_scale)
            for page in doc:
                pix = page.get_pixmap(matrix=mat, alpha=False)
                qimg = QImage(
                    pix.samples, pix.width, pix.height, pix.stride,
                    QImage.Format.Format_RGB888,
                ).copy()
                images.append(qimg)
        finally:
            doc.close()
        return images
