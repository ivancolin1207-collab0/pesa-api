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
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
from xml.sax.saxutils import escape as _xml_escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas
from reportlab.platypus import Paragraph

from nom010_engine import clasificar_instrumento_nom010, evaluar_mediciones_nom010, formatear_lectura_d

# Colores corporativos estrictamente claros (blindado contra Dark Mode)
PESA_RED = colors.HexColor("#C8102E")
TEXT_DARK = colors.HexColor("#1D1D1F")
TEXT_MUTED = colors.HexColor("#5C5C62")
TEXT_LIGHT_HINT = colors.HexColor("#86868B")
BORDER_GRAY = colors.HexColor("#D2D2D7")
LINE_GRAY = colors.HexColor("#E5E5EA")
BG_SUBTLE = colors.HexColor("#F5F5F7")
BG_CARD = colors.HexColor("#FAFAFC")
BG_TINT_RED = colors.HexColor("#FDF2F4")
GREEN_OK = colors.HexColor("#15803D")
RED_FAIL = colors.HexColor("#B91C1C")
WATERMARK_COLOR = colors.Color(0.78, 0.06, 0.18, alpha=0.14)
REVIEW_WATERMARK_COLOR = colors.Color(0.42, 0.08, 0.14, alpha=0.10)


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
    c.setFillColor(TEXT_MUTED)
    c.setFont("Helvetica", 7.1)
    c.drawString(
        margin,
        fy,
        "Pesaje Sistemas y Automatización - Servicio Técnico y Metrología | Informe de Ajuste conforme a NOM-010-SCFI-1994",
    )
    c.setFont("Helvetica-Bold", 7.8)
    c.setFillColor(TEXT_DARK)
    c.drawRightString(w - margin, fy, f"Pág. {page_num} de {total_pages}")


def _draw_section_bar(c: canvas.Canvas, x: float, y: float, width: float, title: str, bar_h: float = 5.4 * mm) -> float:
    c.setFillColor(BG_SUBTLE)
    c.setStrokeColor(BORDER_GRAY)
    c.setLineWidth(0.55)
    c.rect(x, y - bar_h, width, bar_h, stroke=1, fill=1)
    c.setFillColor(PESA_RED)
    c.rect(x, y - bar_h, 2.0 * mm, bar_h, stroke=0, fill=1)
    c.setFillColor(TEXT_DARK)
    c.setFont("Helvetica-Bold", 8.1)
    c.drawString(x + 4.0 * mm, y - bar_h + 1.6 * mm, _clean_pdf_txt(title))
    return y - bar_h - 1.3 * mm


def _draw_kv_grid_wrapped(
    c: canvas.Canvas,
    x: float,
    y: float,
    width: float,
    rows: List[List[Tuple[str, str, Optional[float]]]],
    min_row_h: float = 7.2 * mm,
) -> float:
    """Cuadrícula KV con envoltura de texto real (cero truncamientos '...')."""
    curr_y = y
    c.setLineWidth(0.5)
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
                fontName="Helvetica",
                fontSize=7.7,
                leading=9.2,
                textColor=TEXT_DARK,
                alignment=TA_LEFT,
            )
            p = Paragraph(_xml_escape(clean_val), style)
            _, ph = p.wrapOn(c, max(12.0, cw - 3.6 * mm), 80 * mm)
            needed_h = max(min_row_h, ph + 4.3 * mm)
            if needed_h > max_h:
                max_h = needed_h
            rendered_cells.append((label, p, cw))

        cx = x
        for label, p, cw in rendered_cells:
            c.setStrokeColor(BORDER_GRAY)
            c.setFillColor(colors.white)
            c.rect(cx, curr_y - max_h, cw, max_h, stroke=1, fill=1)
            c.setFillColor(TEXT_MUTED)
            c.setFont("Helvetica-Bold", 6.2)
            c.drawString(cx + 1.8 * mm, curr_y - 2.4 * mm, _clean_pdf_txt(label).upper())
            _, ph = p.wrapOn(c, max(12.0, cw - 3.6 * mm), max_h)
            p.drawOn(c, cx + 1.8 * mm, curr_y - 3.2 * mm - ph)
            cx += cw
        curr_y -= max_h
    return curr_y - 2.4 * mm


# -----------------------------------------------------------------------------
# Helpers de inferencia y gráficos vectoriales para Hoja 2 (Excentricidad)
# -----------------------------------------------------------------------------
_NO_APLICA_META: Dict[str, Tuple[str, str]] = {
    "tolva": ("Tolva", "Tolva - pesaje de carga estática"),
    "tanque": ("Tanque", "Tanque - pesaje de carga estática"),
    "silo": ("Silo", "Silo - pesaje de carga estática"),
    "grua": ("Grúa / Colgante", "Grúa / Colgante - pesaje de carga suspendida"),
    "patin": ("Patín / Transpaleta", "Patín / Transpaleta - pesaje móvil de carga"),
}


def _inferir_tipo_no_aplica_informe(datos: Dict[str, Any]) -> Tuple[str, str, str]:
    """Determina `(clave, etiqueta, descripcion)` cuando no aplica excentricidad."""
    candidates = [
        str(datos.get("motivo_no_excentricidad") or ""),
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

    etiq, desc = _NO_APLICA_META["tolva"]
    return ("tolva", etiq, desc)


def _es_instrumento_sin_excentricidad_explicito(datos: Dict[str, Any]) -> bool:
    """True si el tipo/motivo explícito corresponde a Tolva, Tanque, Silo, Grúa o Patín."""
    txt = f"{datos.get('motivo_no_excentricidad') or ''} {datos.get('tipo_instrumento') or ''}".lower()
    return any(k in txt for k in ("tolva", "tanque", "silo", "grua", "grúa", "gancho", "colgante", "patin", "patín", "transpaleta"))


def _inferir_forma_excentricidad(datos: Dict[str, Any], exc_rows: List[Dict[str, Any]]) -> Tuple[str, str]:
    """Devuelve `(forma_key, etiqueta)` en ('rectangular', 'circular', 'camionera')."""
    raw = " ".join([
        str(datos.get("forma_excentricidad") or ""),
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
    c.setFillColor(TEXT_MUTED)
    c.setFont("Helvetica-Bold", 6.3)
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
        font_name="Helvetica",
        font_size=6.3,
        leading=7.4,
        color=TEXT_MUTED,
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
    hdr_h: float = 4.9 * mm,
    row_h: float = 4.6 * mm,
    hdr_font_size: float = 6.5,
    cell_font_size: float = 7.0,
) -> float:
    """Dibuja una tabla estructurada minimalista y devuelve el cursor Y resultante."""
    cx = x
    for cw, htxt in zip(col_widths, headers):
        c.setFillColor(BG_SUBTLE)
        c.setStrokeColor(BORDER_GRAY)
        c.setLineWidth(0.5)
        c.rect(cx, y - hdr_h, cw, hdr_h, stroke=1, fill=1)
        c.setFillColor(TEXT_DARK)
        c.setFont("Helvetica-Bold", hdr_font_size)
        c.drawCentredString(cx + cw / 2.0, y - hdr_h + (hdr_h - hdr_font_size) * 0.45, _clean_pdf_txt(htxt))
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
            c.drawCentredString(cx + cw / 2.0, curr_y - row_h + (row_h - cell_font_size) * 0.42, _clean_pdf_txt(vtxt))
            cx += cw
        curr_y -= row_h
    return curr_y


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
    cap_max = datos.get("capacidad_maxima") or 0
    div_e = datos.get("division_e") or datos.get("division_minima") or 1
    nom_info = clasificar_instrumento_nom010(
        capacidad_maxima=cap_max,
        division_e=div_e,
        unidad_capacidad=unidad_med,
        unidad_division=unidad_med,
        clase_forzada=datos.get("clase_exactitud"),
    )
    clase = nom_info["clase"]
    tramos = nom_info["tramos"]

    mediciones_raw = datos.get("mediciones") or []
    eval_res = evaluar_mediciones_nom010(
        clase=clase,
        division_e=div_e,
        puntos=mediciones_raw,
        unidad_carga=unidad_med,
        unidad_division=unidad_med,
    )
    puntos = eval_res["puntos"]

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

    # Sección 1: Cliente y Servicio
    y = _draw_section_bar(c, margin, y, usable_w, "1. DATOS DEL CLIENTE Y SERVICIO")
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
    )

    # Sección 2: Instrumento
    y = _draw_section_bar(c, margin, y, usable_w, "2. IDENTIFICACIÓN DEL INSTRUMENTO BAJO SERVICIO")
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
                ("Tipo de Instrumento", _clean_pdf_txt(datos.get("tipo_instrumento") or "Báscula electrónica"), None),
            ],
            [
                ("Capacidad Máxima (Máx)", _fmt_num(cap_max, unidad_med), None),
                ("División de Verificación (e)", _fmt_num(div_e, unidad_med), None),
                ("Clase de Exactitud (NOM-010)", _clean_pdf_txt(nom_info["clase_etiqueta"]), None),
            ],
        ],
    )

    # Sección 3: EMT en Servicio NOM-010-SCFI-1994 (3 columnas equilibradas)
    y = _draw_section_bar(c, margin, y, usable_w, "3. ERRORES MÁXIMOS TOLERADOS (EMT) EN SERVICIO - NOM-010-SCFI-1994")
    c.setFillColor(TEXT_MUTED)
    c.setFont("Helvetica", 7.3)
    c.drawString(
        margin + 1 * mm,
        y - 2.8 * mm,
        f"En servicio se aplica el doble de verificación inicial (Tabla 4, NOM-010-SCFI-1994) para Clase {nom_info['clase_etiqueta']}: ±1 e, ±2 e y ±3 e.",
    )
    y -= 4.6 * mm

    emt_cols = [0.44 * usable_w, 0.24 * usable_w, 0.32 * usable_w]
    emt_headers = ["Rango de Carga", "EMT (± e)", "EMT Equivalente"]
    emt_rows_tbl = [
        [
            (_clean_pdf_txt(tr.get("rango_carga")), TEXT_DARK, "Helvetica"),
            (_clean_pdf_txt(tr.get("emt_label")), TEXT_DARK, "Helvetica-Bold"),
            (_clean_pdf_txt(tr.get("emt_texto")), TEXT_DARK, "Helvetica"),
        ]
        for tr in tramos[:3]
    ]
    y = _draw_table_block(c, margin, y, emt_cols, emt_headers, emt_rows_tbl, hdr_h=5.2 * mm, row_h=5.2 * mm)
    y -= 3.0 * mm

    # Sección 4: Patrones de Referencia y Trazabilidad (multi-patrón con wrapping real y densidad adaptativa)
    y = _draw_section_bar(c, margin, y, usable_w, "4. PATRONES DE REFERENCIA UTILIZADOS Y TRAZABILIDAD")
    patrones = datos.get("patrones_utilizados") or datos.get("patrones_snapshot") or []
    pat_cols = [0.15 * usable_w, 0.16 * usable_w, 0.35 * usable_w, 0.09 * usable_w, 0.25 * usable_w]
    pat_headers = ["No. Certificado", "Identificador", "Descripción / Capacidad", "Piezas", "Clase / Material"]
    pat_src = list(patrones) if patrones else [{
        "numero_certificado": "Sin patrón asignado",
        "identificador": "-",
        "descripcion": "Seleccione al menos un juego de pesas patrón",
        "piezas": "-",
        "clase_exactitud": "M1 / F1",
        "material": "",
    }]
    trazabilidad = _clean_pdf_txt(
        datos.get("trazabilidad_nota")
        or "Trazabilidad metrológica garantizada mediante certificados de calibración vigentes con referencia al CENAM conforme a NOM-EM-020-SE-2020."
    )

    # Perfiles: (font_size, leading, hdr_h_mm, v_pad_mm, traz_fs, traz_lead, sig_gap_above_mm, sig_img_h_mm, sig_sub_drop_mm, min_sig_top_mm)
    pat_profiles = [
        (6.8, 8.2, 5.2, 1.8, 6.9, 8.2, 20.0, 16.0, 7.5, 52.0),
        (6.4, 7.6, 4.8, 1.3, 6.6, 7.8, 17.5, 14.0, 7.2, 49.0),
        (5.9, 7.0, 4.4, 1.0, 6.3, 7.4, 15.0, 12.0, 6.8, 46.0),
        (5.3, 6.3, 4.0, 0.7, 5.9, 6.9, 13.0, 10.5, 6.5, 43.5),
    ]

    chosen_layout = None
    for prof in pat_profiles:
        p_fs, p_lead, hdr_h_mm, v_pad_mm, tr_fs, tr_lead, s_gap_mm, s_img_mm, s_drop_mm, min_sig_mm = prof
        hdr_h_p = hdr_h_mm * mm
        v_pad = v_pad_mm * mm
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
                    fontName="Helvetica-Bold" if col_i == 0 else "Helvetica",
                    fontSize=p_fs,
                    leading=p_lead,
                    textColor=TEXT_DARK,
                    alignment=TA_LEFT if col_i == 2 else TA_CENTER,
                )
                par = Paragraph(_xml_escape(vtxt).replace("\n", "<br/>"), st_cell)
                _, ph = par.wrapOn(c, max(8.0, cw - 2.4 * mm), 100 * mm)
                if ph > max_ph:
                    max_ph = ph
                row_pars.append(par)
            row_h = max(p_lead + v_pad, max_ph + v_pad)
            tot_rows_h += row_h
            measured_rows.append((row_h, row_pars))

        st_traz = ParagraphStyle(
            name=f"_traz_p_{tr_fs}",
            fontName="Helvetica",
            fontSize=tr_fs,
            leading=tr_lead,
            textColor=TEXT_MUTED,
            alignment=TA_LEFT,
        )
        par_traz = Paragraph(_xml_escape(trazabilidad).replace("\n", "<br/>"), st_traz)
        _, traz_ph = par_traz.wrapOn(c, max(16.0, usable_w - 2.0 * mm), 40 * mm)
        total_needed = hdr_h_p + tot_rows_h + 1.5 * mm + traz_ph + 2.5 * mm
        chosen_layout = (
            prof, hdr_h_p, measured_rows, par_traz, traz_ph,
            s_gap_mm, s_img_mm, s_drop_mm, min_sig_mm,
        )
        if y - total_needed >= min_sig_mm * mm:
            break

    assert chosen_layout is not None
    (
        (p_fs, _p_lead, hdr_h_mm, _v_pad_mm, _tr_fs, _tr_lead, s_gap_mm, s_img_mm, s_drop_mm, _min_sig_mm),
        hdr_h_p,
        measured_rows,
        par_traz,
        traz_ph,
        s_gap_mm,
        s_img_mm,
        s_drop_mm,
        _min_sig_mm,
    ) = chosen_layout

    hdr_fs = max(5.6, min(6.9, p_fs + 0.1))
    cx = margin
    for cw, htxt in zip(pat_cols, pat_headers):
        c.setFillColor(BG_SUBTLE)
        c.setStrokeColor(BORDER_GRAY)
        c.setLineWidth(0.5)
        c.rect(cx, y - hdr_h_p, cw, hdr_h_p, stroke=1, fill=1)
        c.setFillColor(TEXT_DARK)
        c.setFont("Helvetica-Bold", hdr_fs)
        c.drawCentredString(cx + cw / 2.0, y - hdr_h_p + (hdr_h_p - hdr_fs) * 0.42, htxt)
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
            _, ph = par.wrapOn(c, max(8.0, cw - 2.4 * mm), 100 * mm)
            dy = (y - row_h) + max(0.0, (row_h - ph) / 2.0)
            par.drawOn(c, cx + 1.2 * mm, dy)
            cx += cw
        y -= row_h

    y -= 1.5 * mm
    par_traz.drawOn(c, margin + 1.0 * mm, y - traz_ph)
    y -= (traz_ph + 2.5 * mm)

    # Sección 5: Firmas abiertas minimalistas (SIN contornos ni textos duplicados)
    sig_top = min(y - 1.0 * mm, 55.0 * mm)
    sig_bar_bottom = _draw_section_bar(c, margin, sig_top, usable_w, "5. FIRMAS DE RESPONSABILIDAD")
    col_gap = 16 * mm
    col_w = (usable_w - col_gap) / 2.0
    line_len = min(65 * mm, col_w - 10 * mm)
    min_line_y = 24.5 * mm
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
                fontName="Helvetica-Oblique",
                fontSize=8.0,
                leading=9.8,
                textColor=TEXT_MUTED,
                alignment=TA_CENTER,
            )
            par = Paragraph(_xml_escape(pending_text), st)
        else:
            markup = f"<b>{_xml_escape(nombre)}</b> - {_xml_escape(puesto)}"
            st = ParagraphStyle(
                name="_sig_cap_80",
                fontName="Helvetica",
                fontSize=8.0,
                leading=9.8,
                textColor=TEXT_DARK,
                alignment=TA_CENTER,
            )
            par = Paragraph(markup, st)
            _, ph_test = par.wrapOn(c, max_w, 18 * mm)
            if ph_test > 12.0 * mm:
                st = ParagraphStyle(
                    name="_sig_cap_72",
                    fontName="Helvetica",
                    fontSize=7.2,
                    leading=8.6,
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
            ("Clase NOM-010 / División e", f"{nom_info['clase_etiqueta']}  |  e = {_fmt_num(div_e, unidad_med)}", 0.28),
        ]],
        min_row_h=6.8 * mm,
    )

    # Preparar datos de Repetibilidad, Excentricidad y Linealidad
    rep_pts, rep_stats = _evaluar_lista_subprueba(
        datos.get("repetibilidad") or [], clase, div_e, unidad_med, es_repetibilidad=True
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
        exc_raw if aplica_exc else [], clase, div_e, unidad_med, es_repetibilidad=False
    )
    usa_sust = bool(datos.get("aplica_cargas_sustitucion")) or any(bool(p.get("es_sustitucion")) for p in puntos)

    # Ajuste dinámico de altura de filas para garantizar estrictamente 2 páginas
    n_rep_rows = max(1, min(6, len(rep_pts)))
    n_exc_rows = max(1, min(8, len(exc_pts))) if aplica_exc else 0
    n_lin_rows = max(1, min(18, len(puntos)))
    tot_tbl_rows = n_rep_rows + n_exc_rows + n_lin_rows
    fixed_mm = 112.0 if not aplica_exc else 102.0
    avail_tbl_mm = max(36.0, 218.0 - fixed_mm)
    dyn_rh = max(3.65 * mm, min(4.95 * mm, (avail_tbl_mm * mm) / max(1, tot_tbl_rows)))
    hdr_rh = 4.6 * mm
    cell_fs = 6.5 if dyn_rh < 4.2 * mm else 6.9

    # ------------------------------------------------------------------
    # SECCIÓN 6: PRUEBA DE REPETIBILIDAD
    # ------------------------------------------------------------------
    y = _draw_section_bar(c, margin, y, usable_w, "6. PRUEBA DE REPETIBILIDAD")
    cargas_rep = sorted({float(r["carga_conocida"]) for r in rep_pts if r.get("carga_conocida") is not None})
    if len(cargas_rep) == 1:
        c.setFillColor(TEXT_MUTED)
        c.setFont("Helvetica", 7.1)
        c.drawString(margin + 1 * mm, y - 2.2 * mm, f"Carga de prueba uniforme: {_fmt_num(cargas_rep[0], unidad_med)}")
        y -= 3.6 * mm

    rep_cols = [
        0.10 * usable_w, 0.14 * usable_w, 0.16 * usable_w, 0.14 * usable_w,
        0.16 * usable_w, 0.14 * usable_w, 0.16 * usable_w,
    ]
    rep_headers = ["Lectura", f"Carga ({unidad_med})", "Ind. Inicial", "Err. Inicial", "Ind. Final", "Err. Final", "EMT Servicio"]
    if rep_pts:
        rep_tbl_rows: List[List[Tuple[str, Any, str]]] = []
        for idx_r, pt in enumerate(rep_pts[:6], start=1):
            emt_t = f"±{_fmt_d(pt.get('emt_valor'), div_e, unidad_med)}" if pt.get("emt_valor") is not None else "-"
            rep_tbl_rows.append([
                (str(pt.get("punto") or idx_r), TEXT_DARK, "Helvetica"),
                (_fmt_num(pt.get("carga_conocida"), sep_miles=True), TEXT_DARK, "Helvetica"),
                (_fmt_d(pt.get("indicacion_inicial"), div_e, sep_miles=True), TEXT_DARK, "Helvetica"),
                (_fmt_d(pt.get("error_inicial"), div_e), TEXT_DARK, "Helvetica"),
                (_fmt_d(pt.get("indicacion_final"), div_e, sep_miles=True), TEXT_DARK, "Helvetica"),
                (_fmt_d(pt.get("error_final"), div_e), TEXT_DARK, "Helvetica-Bold"),
                (emt_t, TEXT_DARK, "Helvetica"),
            ])
        y = _draw_table_block(c, margin, y, rep_cols, rep_headers, rep_tbl_rows, hdr_h=hdr_rh, row_h=dyn_rh, cell_font_size=cell_fs)
    else:
        y = _draw_table_block(
            c, margin, y, [usable_w], ["Lectura / Mediciones de Repetibilidad"],
            [[("Sin lecturas de repetibilidad registradas en la orden.", TEXT_MUTED, "Helvetica-Oblique")]],
            hdr_h=hdr_rh, row_h=dyn_rh, cell_font_size=cell_fs,
        )

    # Resumen compacto repetibilidad
    sum_bar_h = 4.6 * mm
    c.setFillColor(BG_CARD)
    c.setStrokeColor(BORDER_GRAY)
    c.setLineWidth(0.45)
    c.rect(margin, y - sum_bar_h, usable_w, sum_bar_h, stroke=1, fill=1)
    rep_res_str = (
        f"Error máx. inicial: {_fmt_d(rep_stats['max_err_inicial'], div_e, unidad_med)}  |  "
        f"Error máx. final: {_fmt_d(rep_stats['max_err_final'], div_e, unidad_med)}  |  "
        f"Diferencia máx. entre lecturas (repetibilidad): {_fmt_d(rep_stats['max_diff'], div_e, unidad_med)}"
    )
    c.setFillColor(TEXT_DARK)
    c.setFont("Helvetica-Bold", 6.6)
    c.drawString(margin + 2.0 * mm, y - sum_bar_h + 1.4 * mm, rep_res_str)
    y -= (sum_bar_h + 2.2 * mm)

    # ------------------------------------------------------------------
    # SECCIÓN 7: PRUEBA DE EXCENTRICIDAD (Dinámica Aplica / No Aplica)
    # ------------------------------------------------------------------
    y = _draw_section_bar(c, margin, y, usable_w, "7. PRUEBA DE EXCENTRICIDAD")
    if aplica_exc:
        gap_exc = 3.5 * mm
        left_w = usable_w * 0.68 - gap_exc / 2.0
        right_w = usable_w - left_w - gap_exc
        right_x = margin + left_w + gap_exc

        exc_cols = [
            0.16 * left_w, 0.13 * left_w, 0.15 * left_w, 0.13 * left_w,
            0.15 * left_w, 0.13 * left_w, 0.15 * left_w,
        ]
        exc_headers = ["Posición", "Carga", "Ind. Inicial", "Err. Inicial", "Ind. Final", "Err. Final", "EMT Servicio"]
        if exc_pts:
            exc_tbl_rows: List[List[Tuple[str, Any, str]]] = []
            for idx_e, pt in enumerate(exc_pts[:8], start=1):
                emt_t = f"±{_fmt_d(pt.get('emt_valor'), div_e)}" if pt.get("emt_valor") is not None else "-"
                exc_tbl_rows.append([
                    (_clean_pdf_txt(pt.get("posicion") or pt.get("punto") or idx_e), TEXT_DARK, "Helvetica"),
                    (_fmt_num(pt.get("carga_conocida"), sep_miles=True), TEXT_DARK, "Helvetica"),
                    (_fmt_d(pt.get("indicacion_inicial"), div_e, sep_miles=True), TEXT_DARK, "Helvetica"),
                    (_fmt_d(pt.get("error_inicial"), div_e), TEXT_DARK, "Helvetica"),
                    (_fmt_d(pt.get("indicacion_final"), div_e, sep_miles=True), TEXT_DARK, "Helvetica"),
                    (_fmt_d(pt.get("error_final"), div_e), TEXT_DARK, "Helvetica-Bold"),
                    (emt_t, TEXT_DARK, "Helvetica"),
                ])
            end_left_y = _draw_table_block(
                c, margin, y, exc_cols, exc_headers, exc_tbl_rows,
                hdr_h=hdr_rh, row_h=dyn_rh, hdr_font_size=6.1, cell_font_size=max(6.2, cell_fs - 0.3),
            )
        else:
            end_left_y = _draw_table_block(
                c, margin, y, [left_w], ["Posiciones de Excentricidad"],
                [[("Sin lecturas de excentricidad registradas.", TEXT_MUTED, "Helvetica-Oblique")]],
                hdr_h=hdr_rh, row_h=dyn_rh, hdr_font_size=6.2, cell_font_size=cell_fs,
            )

        # Pie compacto excentricidad izquierda
        c.setFillColor(BG_CARD)
        c.setStrokeColor(BORDER_GRAY)
        c.setLineWidth(0.45)
        c.rect(margin, end_left_y - sum_bar_h, left_w, sum_bar_h, stroke=1, fill=1)
        c.setFillColor(TEXT_DARK)
        c.setFont("Helvetica-Bold", 6.4)
        c.drawString(
            margin + 1.8 * mm,
            end_left_y - sum_bar_h + 1.4 * mm,
            f"Error máx. inicial: {_fmt_d(exc_stats['max_err_inicial'], div_e, unidad_med)}  |  "
            f"Error máx. final: {_fmt_d(exc_stats['max_err_final'], div_e, unidad_med)}",
        )
        end_left_y -= sum_bar_h

        block_h = max(28 * mm, y - end_left_y)
        forma_key, forma_etiq = _inferir_forma_excentricidad(datos, exc_pts)
        _draw_receptor_diagram(
            c,
            right_x,
            y - block_h,
            right_w,
            block_h,
            forma_key,
            forma_etiq,
            num_pos=len(exc_pts) or 5,
        )
        y = min(end_left_y, y - block_h) - 2.2 * mm
    else:
        tipo_key, tipo_etiq, tipo_desc = _inferir_tipo_no_aplica_informe(datos)
        card_h = 20.5 * mm
        c.setFillColor(BG_CARD)
        c.setStrokeColor(BORDER_GRAY)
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
        c.setFont("Helvetica-Bold", 8.6)
        c.drawString(txt_x, y - 7.5 * mm, "NO APLICA PRUEBA DE EXCENTRICIDAD")
        _draw_paragraph_box(
            c,
            f"Instrumento tipo: {tipo_desc}. No requiere evaluación de excentricidad de carga.",
            txt_x,
            y - card_h + 2.5 * mm,
            txt_w,
            9.5 * mm,
            font_name="Helvetica",
            font_size=7.6,
            leading=9.2,
            color=TEXT_DARK,
            valign="top",
        )
        y -= (card_h + 2.4 * mm)

    # ------------------------------------------------------------------
    # SECCIÓN 8: LINEALIDAD (Estándar o Cargas de Sustitución)
    # ------------------------------------------------------------------
    if usa_sust:
        y = _draw_section_bar(c, margin, y, usable_w, "8. LINEALIDAD - CARGAS DE SUSTITUCIÓN")
        sust_cols = [
            0.07 * usable_w, 0.12 * usable_w, 0.12 * usable_w, 0.14 * usable_w,
            0.14 * usable_w, 0.13 * usable_w, 0.12 * usable_w, 0.16 * usable_w,
        ]
        sust_headers = ["N", "Pesas", "Agua", "Agua+Pesas", "Indicación", "Regreso", "Error", "EMT Servicio"]
        lin_src = puntos[:18] if puntos else [{}]
        sust_rows: List[List[Tuple[str, Any, str]]] = []
        for idx_s, pt in enumerate(lin_src, start=1):
            emt_t = f"±{_fmt_d(pt.get('emt_valor'), div_e, unidad_med)}" if pt.get("emt_valor") is not None else "-"
            sust_rows.append([
                (str(pt.get("punto") or idx_s), TEXT_DARK, "Helvetica"),
                (_fmt_num(pt.get("pesas") if pt.get("pesas") is not None else pt.get("carga_conocida")), TEXT_DARK, "Helvetica"),
                (_fmt_num(pt.get("agua")), TEXT_DARK, "Helvetica"),
                (_fmt_num(pt.get("agua_pesas") if pt.get("agua_pesas") is not None else pt.get("carga_conocida")), TEXT_DARK, "Helvetica"),
                (_fmt_d(pt.get("indicacion_final"), div_e), TEXT_DARK, "Helvetica"),
                (_fmt_d(pt.get("regreso"), div_e), TEXT_DARK, "Helvetica"),
                (_fmt_d(pt.get("error_final"), div_e), TEXT_DARK, "Helvetica-Bold"),
                (emt_t, TEXT_DARK, "Helvetica"),
            ])
        y = _draw_table_block(c, margin, y, sust_cols, sust_headers, sust_rows, hdr_h=hdr_rh, row_h=dyn_rh, hdr_font_size=6.1, cell_font_size=max(6.2, cell_fs - 0.2))
    else:
        y = _draw_section_bar(c, margin, y, usable_w, "8. LINEALIDAD (ANTES VS. DESPUÉS)")
        lin_cols = [
            0.08 * usable_w, 0.14 * usable_w, 0.16 * usable_w, 0.14 * usable_w,
            0.16 * usable_w, 0.14 * usable_w, 0.18 * usable_w,
        ]
        lin_headers = ["Punto", f"Carga ({unidad_med})", "Ind. Inicial", "Err. Inicial", "Ind. Final", "Err. Final", "EMT Servicio"]
        lin_src = puntos[:18] if puntos else [{
            "punto": 1, "carga_conocida": 0, "indicacion_inicial": None, "error_inicial": None,
            "indicacion_final": None, "error_final": None, "emt_valor": 0,
        }]
        lin_rows: List[List[Tuple[str, Any, str]]] = []
        for idx_pt, pt in enumerate(lin_src, start=1):
            emt_t = f"±{_fmt_d(pt.get('emt_valor'), div_e, unidad_med)}" if pt.get("emt_valor") is not None else "-"
            lin_rows.append([
                (str(pt.get("punto") or idx_pt), TEXT_DARK, "Helvetica"),
                (_fmt_num(pt.get("carga_conocida")), TEXT_DARK, "Helvetica"),
                (_fmt_d(pt.get("indicacion_inicial"), div_e), TEXT_DARK, "Helvetica"),
                (_fmt_d(pt.get("error_inicial"), div_e), TEXT_DARK, "Helvetica"),
                (_fmt_d(pt.get("indicacion_final"), div_e), TEXT_DARK, "Helvetica"),
                (_fmt_d(pt.get("error_final"), div_e), TEXT_DARK, "Helvetica-Bold"),
                (emt_t, TEXT_DARK, "Helvetica"),
            ])
        y = _draw_table_block(c, margin, y, lin_cols, lin_headers, lin_rows, hdr_h=hdr_rh, row_h=dyn_rh, cell_font_size=cell_fs)

    # Barra resumen global (referencia normativa sin dictamen ni truncamientos)
    y -= 1.8 * mm
    y = _draw_kv_grid_wrapped(
        c,
        margin,
        y,
        usable_w,
        [[
            ("Error Máx. Inicial (Antes)", _fmt_d(eval_res["max_error_inicial"], div_e, unidad_med), 0.24),
            ("Error Máx. Final (Después)", _fmt_d(eval_res["max_error_final"], div_e, unidad_med), 0.24),
            ("Referencia Normativa", "Errores Máximos Tolerados de acuerdo a la NOM-010-SCFI-1994", 0.52),
        ]],
        min_row_h=7.4 * mm,
    )

    # ------------------------------------------------------------------
    # SECCIÓN 9: OBSERVACIONES TÉCNICAS (ajusta proporcionalmente en Hoja 2)
    # ------------------------------------------------------------------
    footer_top_limit = 18.5 * mm
    if y - 6 * mm > footer_top_limit:
        y = _draw_section_bar(c, margin, y, usable_w, "9. OBSERVACIONES TÉCNICAS Y CONCLUSIONES")
        obs_h = max(11 * mm, min(26 * mm, y - footer_top_limit))
        c.setStrokeColor(BORDER_GRAY)
        c.setFillColor(colors.white)
        c.setLineWidth(0.5)
        c.rect(margin, y - obs_h, usable_w, obs_h, stroke=1, fill=1)
        obs_txt = _clean_pdf_txt(
            datos.get("observaciones")
            or "Se realiza ajuste de peso dejando el instrumento operando dentro de los Errores Máximos Tolerados (EMT) en servicio conforme a la NOM-010-SCFI-1994."
        )
        _draw_paragraph_box(
            c,
            obs_txt,
            margin + 2.5 * mm,
            y - obs_h + 1.5 * mm,
            usable_w - 5 * mm,
            obs_h - 3 * mm,
            font_name="Helvetica",
            font_size=7.6,
            leading=9.2,
            color=TEXT_DARK,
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


def render_pdf_pages_to_qimages(pdf_bytes: bytes, scale: float = 1.6) -> List[Any]:
    """Renderiza bytes de PDF en una lista de QImage independientes (thread-safe).

    Prioriza `pypdfium2` si está instalado y utiliza `pymupdf` (`fitz`) como respaldo
    nativo ya empaquetado en la distribución Windows.
    """
    if not pdf_bytes:
        return []
    from PyQt6.QtGui import QImage

    eff_scale = max(0.5, min(3.0, float(scale or 1.6)))
    images: List[Any] = []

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
