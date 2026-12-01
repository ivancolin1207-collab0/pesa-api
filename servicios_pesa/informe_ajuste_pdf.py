# -*- coding: utf-8 -*-
"""Generador de Informe de Servicio (Ajuste Metrológico) de 2 páginas en ReportLab.

Genera el documento PDF corporativo de Básculas PESA S.A. de C.V. con fondo blanco
puro (#FFFFFF), tipografía Helvetica, acento PESA Red (#C8102E) y dos hojas
estructuradas con encabezado, numeración "Pág. 1 de 2" / "Pág. 2 de 2" y
marca de agua en Modo Entrenamiento.
"""
from __future__ import annotations

import base64
import io
import os
import sys
from datetime import datetime
from typing import Any, Dict, List, Optional

from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from nom010_engine import clasificar_instrumento_nom010, evaluar_mediciones_nom010

# Colores corporativos estrictamente claros (blindado contra Dark Mode)
PESA_RED = colors.HexColor("#C8102E")
TEXT_DARK = colors.HexColor("#1D1D1F")
TEXT_MUTED = colors.HexColor("#5C5C62")
BORDER_GRAY = colors.HexColor("#D2D2D7")
BG_SUBTLE = colors.HexColor("#F5F5F7")
BG_TINT_RED = colors.HexColor("#FDF2F4")
GREEN_OK = colors.HexColor("#15803D")
RED_FAIL = colors.HexColor("#B91C1C")
WATERMARK_COLOR = colors.Color(0.78, 0.06, 0.18, alpha=0.14)
REVIEW_WATERMARK_COLOR = colors.Color(0.42, 0.08, 0.14, alpha=0.10)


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
        return ImageReader(io.BytesIO(data))
    except Exception:
        return None


def _fmt_num(val: Any, unit: str = "") -> str:
    if val is None or val == "":
        return "—"
    try:
        f = float(val)
        txt = f"{int(round(f))}" if abs(f - round(f)) < 1e-9 else f"{f:.4f}".rstrip("0").rstrip(".")
    except Exception:
        txt = str(val)
    return f"{txt} {unit}".strip() if unit else txt


def _fmt_fecha(val: Any) -> str:
    if not val:
        return datetime.now().strftime("%d/%m/%Y")
    s = str(val).strip()
    for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(s[:len(fmt)], fmt).strftime("%d/%m/%Y")
        except Exception:
            pass
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        return f"{s[8:10]}/{s[5:7]}/{s[0:4]}"
    return s


def _wrap_text(c: canvas.Canvas, text: str, max_w: float, font: str = "Helvetica", size: float = 8.5) -> List[str]:
    if not text:
        return []
    words = str(text).replace("\r", "").split()
    lines: List[str] = []
    curr = ""
    for w in words:
        trial = f"{curr} {w}".strip()
        if c.stringWidth(trial, font, size) <= max_w:
            curr = trial
        else:
            if curr:
                lines.append(curr)
            curr = w
    if curr:
        lines.append(curr)
    return lines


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
    """Dibuja el encabezado corporativo PESA en la parte superior y devuelve el cursor Y."""
    top_y = h - 14 * mm
    logo_path = _resolver_recurso_img("logo_pesa.png")
    if logo_path:
        try:
            c.drawImage(logo_path, margin, top_y - 12 * mm, width=42 * mm, height=13 * mm, preserveAspectRatio=True, mask="auto")
        except Exception:
            pass

    title_x = margin + 45 * mm
    c.setFillColor(TEXT_DARK)
    c.setFont("Helvetica-Bold", 12)
    c.drawString(title_x, top_y - 2 * mm, "BÁSCULAS PESA S.A. DE C.V.")
    c.setFillColor(PESA_RED)
    c.setFont("Helvetica-Bold", 9.5)
    c.drawString(title_x, top_y - 7 * mm, "INFORME DE SERVICIO — AJUSTE METROLÓGICO")
    c.setFillColor(TEXT_MUTED)
    c.setFont("Helvetica", 7.5)
    c.drawString(title_x, top_y - 11.5 * mm, "Conformidad metrológica conforme a NOM-010-SCFI-1994 (EMT en servicio)")

    # Caja derecha con número de informe y folio OS
    box_w = 54 * mm
    box_h = 16 * mm
    box_x = w - margin - box_w
    box_y = top_y - box_h + 1 * mm
    c.setStrokeColor(PESA_RED)
    c.setLineWidth(1.0)
    c.setFillColor(BG_TINT_RED)
    c.roundRect(box_x, box_y, box_w, box_h, 2 * mm, stroke=1, fill=1)

    num_inf = str(data.get("numero_informe") or "P2935")
    folio_os = str(data.get("folio_os") or "—")
    fecha_emision = _fmt_fecha(data.get("fecha_emision") or data.get("fecha_servicio"))

    c.setFillColor(PESA_RED)
    c.setFont("Helvetica-Bold", 7)
    c.drawCentredString(box_x + box_w / 2.0, box_y + box_h - 4 * mm, "NÚMERO DE INFORME")
    c.setFillColor(TEXT_DARK)
    c.setFont("Helvetica-Bold", 11)
    c.drawCentredString(box_x + box_w / 2.0, box_y + box_h - 8.8 * mm, num_inf)
    c.setFillColor(TEXT_MUTED)
    c.setFont("Helvetica", 7)
    c.drawCentredString(box_x + box_w / 2.0, box_y + 2.2 * mm, f"OS: {folio_os}  |  {fecha_emision}")

    line_y = box_y - 3.5 * mm
    c.setStrokeColor(PESA_RED)
    c.setLineWidth(1.2)
    c.line(margin, line_y, w - margin, line_y)
    return line_y - 4.5 * mm


def _draw_footer(c: canvas.Canvas, w: float, margin: float, page_num: int, total_pages: int = 2) -> None:
    fy = 13 * mm
    c.setStrokeColor(BORDER_GRAY)
    c.setLineWidth(0.7)
    c.line(margin, fy + 4 * mm, w - margin, fy + 4 * mm)
    c.setFillColor(TEXT_MUTED)
    c.setFont("Helvetica", 7.2)
    c.drawString(
        margin,
        fy,
        "Básculas PESA S.A. de C.V. — Servicio Técnico y Metrología | Informe de Ajuste conforme a NOM-010-SCFI-1994",
    )
    c.setFont("Helvetica-Bold", 7.8)
    c.setFillColor(TEXT_DARK)
    c.drawRightString(w - margin, fy, f"Pág. {page_num} de {total_pages}")


def _draw_section_bar(c: canvas.Canvas, x: float, y: float, width: float, title: str) -> float:
    bar_h = 6 * mm
    c.setFillColor(BG_SUBTLE)
    c.setStrokeColor(BORDER_GRAY)
    c.setLineWidth(0.6)
    c.rect(x, y - bar_h, width, bar_h, stroke=1, fill=1)
    c.setFillColor(PESA_RED)
    c.rect(x, y - bar_h, 2.2 * mm, bar_h, stroke=0, fill=1)
    c.setFillColor(TEXT_DARK)
    c.setFont("Helvetica-Bold", 8.5)
    c.drawString(x + 4.5 * mm, y - bar_h + 1.8 * mm, title)
    return y - bar_h - 1.5 * mm


def _draw_kv_grid(
    c: canvas.Canvas,
    x: float,
    y: float,
    width: float,
    rows: List[List[tuple[str, str]]],
    row_h: float = 6.2 * mm,
) -> float:
    curr_y = y
    c.setLineWidth(0.5)
    for row in rows:
        cols = len(row)
        col_w = width / max(cols, 1)
        for i, (label, val) in enumerate(row):
            cx = x + i * col_w
            c.setStrokeColor(BORDER_GRAY)
            c.setFillColor(colors.white)
            c.rect(cx, curr_y - row_h, col_w, row_h, stroke=1, fill=1)
            c.setFillColor(TEXT_MUTED)
            c.setFont("Helvetica-Bold", 6.5)
            c.drawString(cx + 2 * mm, curr_y - 2.3 * mm, label.upper())
            c.setFillColor(TEXT_DARK)
            c.setFont("Helvetica", 8.0)
            txt = str(val or "—")
            while c.stringWidth(txt, "Helvetica", 8.0) > col_w - 4 * mm and len(txt) > 3:
                txt = txt[:-4] + "..."
            c.drawString(cx + 2 * mm, curr_y - 5.1 * mm, txt)
        curr_y -= row_h
    return curr_y - 3.0 * mm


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
    c.setTitle(f"Informe de Ajuste {datos.get('numero_informe', '')}".strip())

    es_ent = bool(datos.get("es_entrenamiento")) or str(datos.get("numero_informe") or "").startswith("ENT-")

    # Normalizar clasificación NOM-010 y evaluación
    unidad_med = str(datos.get("unidad_medida") or "kg").strip() or "kg"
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
    tramos = datos.get("tramos_emt") or nom_info["tramos"]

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
    prox_raw = str(datos.get("fecha_proximo_servicio") or "").strip()
    fila2_sec1 = [
        ("Dirección / Planta / Sucursal", str(datos.get("cliente_direccion") or datos.get("sucursal_nombre") or "—")),
        ("Fecha de Servicio", _fmt_fecha(datos.get("fecha_servicio"))),
    ]
    if prox_raw:
        fila2_sec1.append(("Próximo Servicio", _fmt_fecha(prox_raw)))
    y = _draw_kv_grid(
        c,
        margin,
        y,
        usable_w,
        [
            [("Cliente / Razón Social", str(datos.get("cliente_nombre") or "—")), ("Folio OS Asociada", str(datos.get("folio_os") or "—"))],
            fila2_sec1,
        ],
    )

    # Sección 2: Instrumento
    y = _draw_section_bar(c, margin, y, usable_w, "2. IDENTIFICACIÓN DEL INSTRUMENTO BAJO SERVICIO")
    y = _draw_kv_grid(
        c,
        margin,
        y,
        usable_w,
        [
            [("Marca", str(datos.get("marca") or "—")), ("Modelo", str(datos.get("modelo") or "—")), ("No. de Serie", str(datos.get("numero_serie") or "—"))],
            [("ID / Tag", str(datos.get("id_instrumento") or "—")), ("Ubicación", str(datos.get("ubicacion") or "—")), ("Tipo de Instrumento", str(datos.get("tipo_instrumento") or "Báscula electrónica"))],
            [("Capacidad Máxima (Máx)", _fmt_num(cap_max, unidad_med)), ("División de Verificación (e)", _fmt_num(div_e, unidad_med)), ("Clase de Exactitud (NOM-010)", nom_info["clase_etiqueta"])],
        ],
    )

    # Sección 3: EMT en Servicio NOM-010-SCFI-1994
    y = _draw_section_bar(c, margin, y, usable_w, "3. ERRORES MÁXIMOS TOLERADOS (EMT) EN SERVICIO — NOM-010-SCFI-1994")
    c.setFillColor(TEXT_MUTED)
    c.setFont("Helvetica", 7.4)
    c.drawString(
        margin + 1 * mm,
        y - 3 * mm,
        f"En servicio se aplica el doble de verificación inicial (Tabla 4, NOM-010-SCFI-1994) para Clase {nom_info['clase_etiqueta']}: ±1.0 e, ±2.0 e y ±3.0 e.",
    )
    y -= 5 * mm

    emt_cols = [0.14 * usable_w, 0.24 * usable_w, 0.26 * usable_w, 0.18 * usable_w, 0.18 * usable_w]
    emt_headers = ["Tramo", "Rango en e", "Rango de Carga", "EMT (± e)", "EMT Equivalente"]
    hdr_h = 5.5 * mm
    cx = margin
    for cw, htxt in zip(emt_cols, emt_headers):
        c.setFillColor(BG_SUBTLE)
        c.setStrokeColor(BORDER_GRAY)
        c.rect(cx, y - hdr_h, cw, hdr_h, stroke=1, fill=1)
        c.setFillColor(TEXT_DARK)
        c.setFont("Helvetica-Bold", 7.2)
        c.drawCentredString(cx + cw / 2.0, y - hdr_h + 1.8 * mm, htxt)
        cx += cw
    y -= hdr_h

    row_h = 5.4 * mm
    for tr in tramos[:3]:
        vals = [
            f"Tramo {tr.get('tramo', '')}",
            str(tr.get("rango_e") or ""),
            str(tr.get("rango_carga") or ""),
            str(tr.get("emt_label") or ""),
            str(tr.get("emt_texto") or ""),
        ]
        cx = margin
        for cw, vtxt in zip(emt_cols, vals):
            c.setFillColor(colors.white)
            c.setStrokeColor(BORDER_GRAY)
            c.rect(cx, y - row_h, cw, row_h, stroke=1, fill=1)
            c.setFillColor(TEXT_DARK)
            c.setFont("Helvetica", 7.3)
            c.drawCentredString(cx + cw / 2.0, y - row_h + 1.6 * mm, vtxt)
            cx += cw
        y -= row_h
    y -= 3.5 * mm

    # Sección 4: Patrones de Referencia y Trazabilidad
    y = _draw_section_bar(c, margin, y, usable_w, "4. PATRONES DE REFERENCIA UTILIZADOS Y TRAZABILIDAD")
    patrones = datos.get("patrones_utilizados") or []
    pat_cols = [0.18 * usable_w, 0.17 * usable_w, 0.35 * usable_w, 0.13 * usable_w, 0.17 * usable_w]
    pat_headers = ["No. Certificado", "Identificador", "Descripción / Capacidad", "Piezas", "Clase / Material"]
    cx = margin
    for cw, htxt in zip(pat_cols, pat_headers):
        c.setFillColor(BG_SUBTLE)
        c.setStrokeColor(BORDER_GRAY)
        c.rect(cx, y - hdr_h, cw, hdr_h, stroke=1, fill=1)
        c.setFillColor(TEXT_DARK)
        c.setFont("Helvetica-Bold", 7.0)
        c.drawCentredString(cx + cw / 2.0, y - hdr_h + 1.8 * mm, htxt)
        cx += cw
    y -= hdr_h

    pat_rows = patrones[:6] if patrones else [{
        "numero_certificado": "Sin patrón asignado",
        "identificador": "—",
        "descripcion": "Seleccione al menos un juego de pesas patrón",
        "piezas": "—",
        "clase_exactitud": "M1 / F1",
        "material": "",
    }]
    pat_rh = 5.4 * mm
    for idx_p, pt in enumerate(pat_rows):
        fill_c = BG_SUBTLE if idx_p % 2 == 1 else colors.white
        clase_mat = f"{pt.get('clase_exactitud', '')} {pt.get('material', '')}".strip()
        vals = [
            str(pt.get("numero_certificado") or pt.get("certificado") or "—"),
            str(pt.get("identificador") or "—"),
            str(pt.get("descripcion") or "—"),
            str(pt.get("piezas") or pt.get("numero_piezas") or "—"),
            clase_mat or "—",
        ]
        cx = margin
        for col_i, (cw, vtxt) in enumerate(zip(pat_cols, vals)):
            c.setFillColor(fill_c)
            c.setStrokeColor(BORDER_GRAY)
            c.rect(cx, y - pat_rh, cw, pat_rh, stroke=1, fill=1)
            c.setFillColor(TEXT_DARK)
            c.setFont("Helvetica-Bold" if col_i == 0 else "Helvetica", 6.8)
            txt = vtxt
            while c.stringWidth(txt, "Helvetica", 6.8) > cw - 3 * mm and len(txt) > 3:
                txt = txt[:-4] + "..."
            if col_i == 2:
                c.drawString(cx + 1.5 * mm, y - pat_rh + 1.6 * mm, txt)
            else:
                c.drawCentredString(cx + cw / 2.0, y - pat_rh + 1.6 * mm, txt)
            cx += cw
        y -= pat_rh

    trazabilidad = str(
        datos.get("trazabilidad_nota")
        or "Trazabilidad metrológica garantizada mediante certificados de calibración vigentes con referencia al CENAM conforme a NOM-EM-020-SE-2020."
    )
    c.setFillColor(TEXT_MUTED)
    c.setFont("Helvetica", 7.0)
    for tline in _wrap_text(c, trazabilidad, usable_w - 2 * mm, "Helvetica", 7.0)[:2]:
        y -= 3.4 * mm
        c.drawString(margin + 1 * mm, y, tline)
    y -= 4.0 * mm

    # Sección 5: Firmas en Página 1 (ancladas en la parte inferior de la hoja 1)
    sig_top = min(y, 64 * mm)
    sig_top = _draw_section_bar(c, margin, sig_top, usable_w, "5. FIRMAS DE RESPONSABILIDAD")
    sig_box_h = 33 * mm
    gap = 6 * mm
    sig_w = (usable_w - gap) / 2.0

    # Izquierda: Técnico
    c.setStrokeColor(BORDER_GRAY)
    c.setFillColor(colors.white)
    c.rect(margin, sig_top - sig_box_h, sig_w, sig_box_h, stroke=1, fill=1)
    c.setFillColor(TEXT_MUTED)
    c.setFont("Helvetica-Bold", 7.0)
    c.drawCentredString(margin + sig_w / 2.0, sig_top - 4 * mm, "ELABORÓ / TÉCNICO DE SERVICIO")
    tec_img = _decode_b64_image(datos.get("firma_tecnico_b64"))
    if tec_img:
        try:
            c.drawImage(tec_img, margin + 12 * mm, sig_top - 22 * mm, width=sig_w - 24 * mm, height=16 * mm, preserveAspectRatio=True, mask="auto")
        except Exception:
            pass
    c.setStrokeColor(TEXT_DARK)
    c.line(margin + 10 * mm, sig_top - 23.5 * mm, margin + sig_w - 10 * mm, sig_top - 23.5 * mm)
    c.setFillColor(TEXT_DARK)
    c.setFont("Helvetica-Bold", 8.0)
    c.drawCentredString(margin + sig_w / 2.0, sig_top - 27.5 * mm, str(datos.get("tecnico_nombre") or "Técnico Responsable"))
    c.setFillColor(TEXT_MUTED)
    c.setFont("Helvetica", 6.8)
    c.drawCentredString(margin + sig_w / 2.0, sig_top - 31 * mm, "Técnico Metrólogo — Básculas PESA")

    # Derecha: Revisó y Autorizó
    rx = margin + sig_w + gap
    c.setStrokeColor(BORDER_GRAY)
    c.setFillColor(colors.white)
    c.rect(rx, sig_top - sig_box_h, sig_w, sig_box_h, stroke=1, fill=1)
    c.setFillColor(TEXT_MUTED)
    c.setFont("Helvetica-Bold", 7.0)
    c.drawCentredString(rx + sig_w / 2.0, sig_top - 4 * mm, "REVISÓ Y AUTORIZÓ (CONTROL DE CALIDAD)")
    rev_img = _decode_b64_image(datos.get("reviso_firma_b64")) if esta_aprobado else None
    if esta_aprobado and rev_img:
        try:
            c.drawImage(rev_img, rx + 12 * mm, sig_top - 22 * mm, width=sig_w - 24 * mm, height=16 * mm, preserveAspectRatio=True, mask="auto")
        except Exception:
            pass
    else:
        c.setFillColor(TEXT_MUTED)
        c.setFont("Helvetica-Oblique", 7.2)
        c.drawCentredString(rx + sig_w / 2.0, sig_top - 14.5 * mm, "Pendiente de revisión y aprobación")

    c.setStrokeColor(TEXT_DARK)
    c.line(rx + 10 * mm, sig_top - 23.5 * mm, rx + sig_w - 10 * mm, sig_top - 23.5 * mm)
    c.setFillColor(TEXT_DARK)
    c.setFont("Helvetica-Bold", 8.0)
    rev_nom = str(datos.get("reviso_nombre") or "Pendiente de Revisión") if esta_aprobado else "Pendiente de revisión y aprobación"
    c.drawCentredString(rx + sig_w / 2.0, sig_top - 27.5 * mm, rev_nom)
    c.setFillColor(TEXT_MUTED)
    c.setFont("Helvetica", 6.8)
    rev_puesto = str(datos.get("reviso_puesto") or "Logística / Recepción / Admin") if esta_aprobado else "Admin / Recepción / Logística"
    rev_fecha = _fmt_fecha(datos.get("reviso_fecha")) if (esta_aprobado and datos.get("reviso_fecha")) else ""
    sub_rev = f"{rev_puesto} · {rev_fecha}".strip(" ·") if rev_fecha else rev_puesto
    c.drawCentredString(rx + sig_w / 2.0, sig_top - 31 * mm, sub_rev)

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

    y = _draw_kv_grid(
        c,
        margin,
        y,
        usable_w,
        [[
            ("Cliente", str(datos.get("cliente_nombre") or "—")),
            ("Instrumento / Serie", f"{datos.get('marca', '')} {datos.get('modelo', '')} · S/N {datos.get('numero_serie', '—')}".strip()),
            ("Clase NOM-010 / División e", f"{nom_info['clase_etiqueta']}  |  e = {_fmt_num(div_e, unidad_med)}"),
        ]],
        row_h=6.0 * mm,
    )

    y = _draw_section_bar(c, margin, y, usable_w, "6. RESULTADOS DEL AJUSTE (ANTES VS. DESPUÉS) Y CUMPLIMIENTO EMT")
    res_cols = [
        0.07 * usable_w,
        0.13 * usable_w,
        0.14 * usable_w,
        0.12 * usable_w,
        0.14 * usable_w,
        0.12 * usable_w,
        0.15 * usable_w,
        0.13 * usable_w,
    ]
    res_headers = [
        "Punto",
        f"Carga ({unidad_med})",
        "Ind. Inicial",
        "Err. Inicial",
        "Ind. Final",
        "Err. Final",
        "EMT Servicio",
        "Cumplimiento",
    ]
    cx = margin
    for cw, htxt in zip(res_cols, res_headers):
        c.setFillColor(BG_SUBTLE)
        c.setStrokeColor(BORDER_GRAY)
        c.rect(cx, y - hdr_h, cw, hdr_h, stroke=1, fill=1)
        c.setFillColor(TEXT_DARK)
        c.setFont("Helvetica-Bold", 6.8)
        c.drawCentredString(cx + cw / 2.0, y - hdr_h + 1.8 * mm, htxt)
        cx += cw
    y -= hdr_h

    if not puntos:
        puntos = [{
            "punto": 1,
            "carga_conocida": 0,
            "indicacion_inicial": None,
            "error_inicial": None,
            "indicacion_final": None,
            "error_final": None,
            "emt_valor": 0,
            "cumple": None,
        }]

    pt_rh = 4.7 * mm if len(puntos) > 12 else 5.6 * mm
    for idx_pt, pt in enumerate(puntos[:22]):
        fill_c = BG_SUBTLE if idx_pt % 2 == 1 else colors.white
        cumple = pt.get("cumple")
        cumple_txt = "CUMPLE" if cumple is True else ("NO CUMPLE" if cumple is False else "—")
        emt_txt = f"±{_fmt_num(pt.get('emt_valor'), unidad_med)}" if pt.get("emt_valor") is not None else "—"
        vals = [
            str(pt.get("punto") or idx_pt + 1),
            _fmt_num(pt.get("carga_conocida")),
            _fmt_num(pt.get("indicacion_inicial")),
            _fmt_num(pt.get("error_inicial")),
            _fmt_num(pt.get("indicacion_final")),
            _fmt_num(pt.get("error_final")),
            emt_txt,
            cumple_txt,
        ]
        cx = margin
        for col_i, (cw, vtxt) in enumerate(zip(res_cols, vals)):
            c.setFillColor(fill_c)
            c.setStrokeColor(BORDER_GRAY)
            c.rect(cx, y - pt_rh, cw, pt_rh, stroke=1, fill=1)
            if col_i == 7 and cumple is True:
                c.setFillColor(GREEN_OK)
                c.setFont("Helvetica-Bold", 7.0)
            elif col_i == 7 and cumple is False:
                c.setFillColor(RED_FAIL)
                c.setFont("Helvetica-Bold", 7.0)
            else:
                c.setFillColor(TEXT_DARK)
                c.setFont("Helvetica-Bold" if col_i in (5, 7) else "Helvetica", 7.3)
            c.drawCentredString(cx + cw / 2.0, y - pt_rh + 1.5 * mm, vtxt)
            cx += cw
        y -= pt_rh

    # Resumen de errores máximos, Repetibilidad / Excentricidad y dictamen global
    y -= 2.0 * mm
    dictamen = datos.get("dictamen")
    if not dictamen:
        if eval_res["todos_cumplen"] is True:
            dictamen = "CUMPLE CON EMT EN SERVICIO (NOM-010-SCFI-1994)"
        elif eval_res["todos_cumplen"] is False:
            dictamen = "NO CUMPLE CON EMT EN SERVICIO"
        else:
            dictamen = "PENDIENTE DE EVALUACIÓN"

    rep_rows = datos.get("repetibilidad") or []
    exc_rows = datos.get("excentricidad") or []
    aplica_exc = datos.get("aplica_excentricidad")
    kv_resumen = [[
        ("Error Máximo Inicial (Antes)", _fmt_num(eval_res["max_error_inicial"], unidad_med)),
        ("Error Máximo Final (Después)", _fmt_num(eval_res["max_error_final"], unidad_med)),
        ("Dictamen Metrológico", str(dictamen)),
    ]]
    if rep_rows or exc_rows or aplica_exc is False:
        rep_txt = "Sin registros"
        if rep_rows:
            max_r = max(
                (abs(float(r.get("error_final"))) for r in rep_rows if r.get("error_final") is not None),
                default=0.0,
            )
            rep_txt = f"{len(rep_rows)} lecturas · Err. máx final: {_fmt_num(max_r, unidad_med)}"
        if aplica_exc is False:
            exc_txt = "No aplica para este instrumento"
        elif exc_rows:
            max_e = max(
                (abs(float(r.get("error_final"))) for r in exc_rows if r.get("error_final") is not None),
                default=0.0,
            )
            exc_txt = f"{len(exc_rows)} puntos · Err. máx final: {_fmt_num(max_e, unidad_med)}"
        else:
            exc_txt = "Sin registros"
        kv_resumen.append([
            ("Repetibilidad", rep_txt),
            ("Excentricidad", exc_txt),
        ])

    y = _draw_kv_grid(
        c,
        margin,
        y,
        usable_w,
        kv_resumen,
        row_h=6.2 * mm,
    )

    # Sección 7: Observaciones Técnicas
    y = _draw_section_bar(c, margin, y, usable_w, "7. OBSERVACIONES TÉCNICAS Y CONCLUSIONES DEL AJUSTE")
    obs_h = max(20 * mm, min(38 * mm, y - 24 * mm))
    c.setStrokeColor(BORDER_GRAY)
    c.setFillColor(colors.white)
    c.rect(margin, y - obs_h, usable_w, obs_h, stroke=1, fill=1)
    obs_txt = str(datos.get("observaciones") or "Se realiza ajuste de peso dejando el instrumento operando dentro de los Errores Máximos Tolerados (EMT) en servicio conforme a la NOM-010-SCFI-1994.")
    c.setFillColor(TEXT_DARK)
    c.setFont("Helvetica", 8.2)
    text_y = y - 5 * mm
    for line in _wrap_text(c, obs_txt, usable_w - 6 * mm, "Helvetica", 8.2):
        if text_y < y - obs_h + 4 * mm:
            break
        c.drawString(margin + 3 * mm, text_y, line)
        text_y -= 4.2 * mm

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
