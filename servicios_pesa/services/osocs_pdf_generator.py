"""
osocs_pdf_generator.py — Generador Oficial de PDF para OSOCS (Revisión de Caja Sumadora(s)).

Soporta:
  - Modalidad Física / Híbrida (plantilla limpia en blanco lista para campo con 8 canales).
  - Modalidad Digital (1 a N cajas sumadoras con tabla dinámica de canales 1..K,
    inspección física/hermeticidad, pruebas eléctricas, mantenimiento, dictamen semántico,
    observaciones generales, firmas embebidas y paginación limpia).
"""
from __future__ import annotations

import copy
import io
import json
import logging
import os as _os
from datetime import datetime as _dt
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

try:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.utils import simpleSplit
    from reportlab.pdfgen import canvas as rl_canvas
    _RL_OK = True
except ImportError:
    _RL_OK = False
    colors = None  # type: ignore
    letter = (612.0, 792.0)  # type: ignore
    simpleSplit = None  # type: ignore
    rl_canvas = None  # type: ignore

from services.observaciones_equipos_utils import (
    OSOCS_DICTAMENES,
    OSOCS_GABINETES,
    OSOCS_INSPECCION_FISICA_ITEMS,
    OSOCS_MANTENIMIENTO_TAGS,
    OSOCS_TIPO_AJUSTE_OPTS,
    normalizar_osocs_payload,
    resolver_origen_texto,
)

_RED = colors.HexColor("#C8102E") if _RL_OK else None
_DARK = colors.HexColor("#111827") if _RL_OK else None
_SLATE = colors.HexColor("#2B3548") if _RL_OK else None
_GRAY_DARK = colors.HexColor("#4B5563") if _RL_OK else None
_GRAY_MED = colors.HexColor("#D1D5DB") if _RL_OK else None
_GRAY_ROW = colors.HexColor("#F8FAFC") if _RL_OK else None
_CREAM = colors.HexColor("#F9FAFB") if _RL_OK else None
_WHITE = colors.white if _RL_OK else None

_GREEN_FG = colors.HexColor("#15803D") if _RL_OK else None
_GREEN_BG = colors.HexColor("#ECFDF5") if _RL_OK else None
_GREEN_BD = colors.HexColor("#86EFAC") if _RL_OK else None
_AMBER_FG = colors.HexColor("#B45309") if _RL_OK else None
_AMBER_BG = colors.HexColor("#FFFBEB") if _RL_OK else None
_AMBER_BD = colors.HexColor("#FCD34D") if _RL_OK else None
_RED_BG = colors.HexColor("#FEF2F2") if _RL_OK else None
_RED_BD = colors.HexColor("#FCA5A5") if _RL_OK else None


def _fmt_fecha(raw: Any) -> str:
    s = str(raw or "").strip()
    if not s:
        return _dt.now().strftime("%d / %m / %Y")
    for fmt_in in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return _dt.strptime(s[:19], fmt_in).strftime("%d / %m / %Y")
        except ValueError:
            continue
    return s[:16]


def _unpack(raw: Optional[dict]) -> dict[str, Any]:
    data = dict(raw or {})
    dt_raw = data.get("datos_tecnicos_json")
    if dt_raw:
        try:
            dt = json.loads(dt_raw) if isinstance(dt_raw, str) else dt_raw
            if isinstance(dt, dict):
                merged = dict(dt)
                for k, v in data.items():
                    if v not in (None, "", [], {}):
                        merged[k] = v
                data = merged
        except Exception:
            pass
    return data


def _find_logos() -> tuple[Optional[str], Optional[str]]:
    from services.os_pdf_generator import _find_asset
    bp = _find_asset("logo_bp.png", "bp_logo.png", "logo_pesa.png", "basculas_pesa.png", "logo.png")
    rl = _find_asset("logo_ricelake.png", "ricelake_logo.png", "rice_lake.png", "ricelake.png")
    return bp, rl


def _firma_perfil_tec(d: dict) -> Optional[str]:
    try:
        from services.os_pdf_generator import _firma_perfil_tecnico
        return _firma_perfil_tecnico(d)
    except Exception:
        return None


def _draw_sig(c, b64_str: Optional[str], x: float, y: float, w: float, h: float) -> None:
    try:
        from services.os_pdf_generator import OsobPdfGenerator
        OsobPdfGenerator._draw_sig_b64(c, b64_str or "", x, y, w, h)
    except Exception:
        pass


class OsocsPdfGenerator:
    """Generador oficial del formato OSOCS — Revisión de Caja Sumadora(s)."""

    W, H = 612.0, 792.0
    ML = 20.0
    MR = 20.0
    MT = 16.0
    MB = 28.0

    @property
    def CW(self) -> float:
        return self.W - self.ML - self.MR

    @staticmethod
    def _dictamen_colors(dictamen: str):
        up = str(dictamen or "").upper()
        if any(k in up for k in ("DAÑAD", "DANAD", "REEMPLAZ")):
            return _RED, _RED_BG, _RED_BD
        if any(k in up for k in ("MANTEN", "AJUST", "REPAR")):
            return _AMBER_FG, _AMBER_BG, _AMBER_BD
        return _GREEN_FG, _GREEN_BG, _GREEN_BD

    @staticmethod
    def _estado_color(est: str):
        up = str(est or "").upper()
        if any(k in up for k in ("DAÑ", "DAN", "FALLA", "CORTO", "FUGA", "DESAJUST")):
            return _RED
        if any(k in up for k in ("N/A", "SIN USO")):
            return _GRAY_DARK
        return _GREEN_FG

    @staticmethod
    def _checkbox(c, x: float, y: float, size: float = 6.5, checked: bool = False) -> None:
        c.setStrokeColor(_DARK)
        c.setFillColor(_RED if checked else _WHITE)
        c.setLineWidth(0.55)
        c.rect(x, y, size, size, fill=1, stroke=1)
        if checked:
            c.setStrokeColor(_WHITE)
            c.setLineWidth(1.0)
            c.line(x + 1.4, y + size * 0.45, x + size * 0.42, y + 1.5)
            c.line(x + size * 0.42, y + 1.5, x + size - 1.2, y + size - 1.5)

    def _draw_sec_hdr(self, c, y: float, title: str, right_label: str = "") -> float:
        bar_h = 13.5
        c.setFillColor(_DARK)
        c.rect(self.ML, y - bar_h, self.CW, bar_h, fill=1, stroke=0)
        c.setFillColor(_RED)
        c.rect(self.ML, y - bar_h, 3.8, bar_h, fill=1, stroke=0)
        c.setFillColor(_WHITE)
        c.setFont("Helvetica-Bold", 7.0)
        c.drawString(self.ML + 8, y - bar_h + 4.0, title)
        if right_label:
            c.setFillColor(colors.HexColor("#D1D5DB"))
            c.setFont("Helvetica", 6.0)
            c.drawRightString(self.ML + self.CW - 6, y - bar_h + 4.1, right_label)
        return y - bar_h

    def _draw_header(self, c, d: dict, total_cajas: int, compact: bool = False, digital: bool = False) -> float:
        cw = self.CW
        y = self.H - self.MT
        from services.control_recepcion_service import resolver_doble_fecha_pdf
        _df_cs = resolver_doble_fecha_pdf(d, digital=digital)
        folio = str(d.get("folio_os") or d.get("folio") or "OSOCS-26-001").strip()
        fecha_str = _df_cs["servicio_iso"] or _fmt_fecha(d.get("fecha_servicio") or d.get("fecha"))
        conc_str = _df_cs["conclusion_iso"] if digital else "____/____/____"
        origen_tipo, origen_dest = resolver_origen_texto(d)
        suc = str(d.get("sucursal_nombre") or d.get("sucursal") or d.get("planta") or d.get("direccion") or "").strip()
        tec = str(d.get("tecnico_nombre") or d.get("tecnico") or "").strip()
        ref = str(d.get("referencia") or d.get("orden_referencia") or "").strip()

        if compact:
            c.setFillColor(_DARK)
            c.setFont("Helvetica-Bold", 8.5)
            c.drawString(self.ML, y - 10, "REVISIÓN DE CAJA SUMADORA(S)  ·  FORMATO OFICIAL OSOCS")
            c.setFillColor(_GRAY_DARK)
            c.setFont("Helvetica", 6.6)
            c.drawRightString(self.ML + cw, y - 10, f"Folio: {folio}  |  {total_cajas} Caja(s)")
            c.setStrokeColor(_GRAY_MED)
            c.setLineWidth(0.5)
            c.line(self.ML, y - 14, self.ML + cw, y - 14)
            return y - 22.0

        hdr_h = 52.0
        c.setFillColor(_WHITE)
        c.setStrokeColor(_GRAY_MED)
        c.setLineWidth(0.6)
        c.rect(self.ML, y - hdr_h, cw, hdr_h, fill=1, stroke=1)
        c.setFillColor(_RED)
        c.rect(self.ML, y - 3.0, cw, 3.0, fill=1, stroke=0)

        bp_logo, rl_logo = _find_logos()
        if bp_logo:
            try:
                c.drawImage(bp_logo, self.ML + 6, y - 35, width=102, height=26, preserveAspectRatio=True, mask="auto")
            except Exception:
                pass
        else:
            c.setFillColor(_RED)
            c.setFont("Helvetica-Bold", 10.5)
            c.drawString(self.ML + 8, y - 21, "BÁSCULAS PESA")

        if rl_logo:
            try:
                c.drawImage(rl_logo, self.ML + cw - 108, y - 35, width=100, height=24, preserveAspectRatio=True, mask="auto")
            except Exception:
                pass

        cx = self.ML + cw / 2.0
        c.setFillColor(_DARK)
        c.setFont("Helvetica-Bold", 10.2)
        c.drawCentredString(cx, y - 18, "REVISIÓN DE CAJA SUMADORA(S)")
        c.setFillColor(_GRAY_DARK)
        c.setFont("Helvetica", 6.4)
        c.drawCentredString(cx, y - 28, "HERMETICIDAD, CANALES, POTENCIÓMETROS Y DICTAMEN  ·  OSOCS")
        c.setFillColor(_RED)
        c.setFont("Helvetica-Bold", 7.0)
        c.drawCentredString(cx, y - 40, f"FOLIO: {folio}  |  SERVICIO: {fecha_str}  |  CONCLUSIÓN: {conc_str}  |  CAJAS: {total_cajas}")

        y -= hdr_h + 4.0

        info_h = 30.0
        c.setFillColor(_CREAM)
        c.setStrokeColor(_GRAY_MED)
        c.setLineWidth(0.45)
        c.rect(self.ML, y - info_h, cw, info_h, fill=1, stroke=1)
        c.line(self.ML, y - 15.0, self.ML + cw, y - 15.0)
        c.line(self.ML + cw * 0.56, y - info_h, self.ML + cw * 0.56, y)

        c.setFillColor(_GRAY_DARK)
        c.setFont("Helvetica-Bold", 5.8)
        c.drawString(self.ML + 6, y - 10.0, "ORIGEN:")
        self._checkbox(c, self.ML + 40, y - 11.2, 6.2, checked=(digital or bool(d.get("origen"))) and origen_tipo == "CLIENTE")
        c.setFillColor(_DARK)
        c.setFont("Helvetica-Bold", 6.2)
        c.drawString(self.ML + 49, y - 10.0, "Cliente")
        self._checkbox(c, self.ML + 86, y - 11.2, 6.2, checked=(digital or bool(d.get("origen"))) and origen_tipo == "STOCK")
        c.drawString(self.ML + 95, y - 10.0, "Stock / Laboratorio")

        c.setFillColor(_GRAY_DARK)
        c.setFont("Helvetica-Bold", 5.8)
        c.drawString(self.ML + 170, y - 10.0, "CLIENTE / DESTINO:")
        c.setFillColor(_DARK)
        c.setFont("Helvetica-Bold", 6.3)
        c.drawString(self.ML + 238, y - 10.0, (origen_dest if (digital or origen_tipo == "CLIENTE") else "")[:26])

        c.setFillColor(_GRAY_DARK)
        c.setFont("Helvetica-Bold", 5.8)
        c.drawString(self.ML + cw * 0.56 + 6, y - 10.0, "TÉCNICO:")
        c.setFillColor(_DARK)
        c.setFont("Helvetica", 6.3)
        c.drawString(self.ML + cw * 0.56 + 44, y - 10.0, tec[:36])

        c.setFillColor(_GRAY_DARK)
        c.setFont("Helvetica-Bold", 5.8)
        c.drawString(self.ML + 6, y - 24.5, "SUCURSAL / PLANTA:")
        c.setFillColor(_DARK)
        c.setFont("Helvetica", 6.2)
        c.drawString(self.ML + 78, y - 24.5, (suc or ("" if not digital else "—"))[:44])

        c.setFillColor(_GRAY_DARK)
        c.setFont("Helvetica-Bold", 5.8)
        c.drawString(self.ML + cw * 0.56 + 6, y - 24.5, "REF. / ORDEN:")
        c.setFillColor(_DARK)
        c.setFont("Helvetica", 6.2)
        c.drawString(self.ML + cw * 0.56 + 56, y - 24.5, ref[:34])

        return y - info_h - 6.0

    def _finish_page(self, c, d: dict, page_num: int, total_pages: int) -> None:
        from services.entrenamiento_utils import dibujar_marca_agua_entrenamiento
        dibujar_marca_agua_entrenamiento(c, d)
        c.setFillColor(_GRAY_DARK)
        c.setFont("Helvetica", 5.8)
        c.drawString(self.ML, 12, "BÁSCULAS PESA - Pesaje, Sistemas y Automatización  |  Formato Oficial OSOCS (Revisión de Caja Sumadora(s))")
        c.drawRightString(self.ML + self.CW, 12, f"Página {page_num} de {total_pages}")
        c.showPage()

    def _draw_firmas_block(self, c, y: float, d: dict, digital: bool) -> float:
        cw = self.CW
        box_h = 58.0
        half_w = (cw - 14.0) / 2.0
        lx, rx = self.ML, self.ML + half_w + 14.0

        tec_nom = str(d.get("tecnico_nombre") or d.get("tecnico") or "").strip()
        cli_nom = str(d.get("nombre_cliente_firma") or d.get("nombre_ing") or d.get("firma_cliente_nombre") or "").strip() if digital else ""
        preview_sf = bool(d.get("modo_preview_sin_firma"))
        firma_tec = d.get("firma_tecnico_base64") or d.get("firma_tecnico") or d.get("firma_tecnico_b64") or _firma_perfil_tec(d)
        firma_cli = None if preview_sf else (d.get("firma_cliente_base64") or d.get("firma_cliente") or d.get("firma_cliente_b64"))

        for bx, title, nom, sig in (
            (lx, "Técnico Responsable", tec_nom, firma_tec),
            (rx, "Cliente / Recibe de Conformidad", cli_nom, firma_cli),
        ):
            c.setFillColor(_WHITE)
            c.setStrokeColor(_GRAY_MED)
            c.setLineWidth(0.45)
            c.rect(bx, y - box_h, half_w, box_h, fill=1, stroke=1)
            c.setFillColor(_DARK)
            c.setFont("Helvetica-Bold", 6.2)
            c.drawString(bx + 8, y - 9.5, title)

            line_y = y - 39.0
            if digital and sig:
                _draw_sig(c, sig, bx + (half_w - 110.0) / 2.0, line_y + 2.0, 110.0, 24.0)
            elif preview_sf and bx == rx:
                c.setFillColor(_GRAY_DARK)
                c.setFont("Helvetica-Oblique", 6.0)
                c.drawCentredString(bx + half_w / 2.0, line_y + 7.0, "Pendiente de firma del cliente")

            c.setStrokeColor(_GRAY_DARK)
            c.setLineWidth(0.45)
            c.line(bx + 14, line_y, bx + half_w - 14, line_y)
            c.setFillColor(_DARK)
            c.setFont("Helvetica-Bold", 6.1)
            c.drawCentredString(bx + half_w / 2.0, line_y - 10.0, nom[:44] if nom else "Nombre y Firma")
            if bx == rx and digital and sig and not preview_sf:
                from services.control_recepcion_service import resolver_doble_fecha_pdf
                _st_cs = resolver_doble_fecha_pdf(d, digital=True).get("conclusion_stamp")
                if _st_cs:
                    c.setFillColor(_GRAY_DARK)
                    c.setFont("Helvetica", 5.5)
                    c.drawCentredString(bx + half_w / 2.0, line_y - 17.5, _st_cs)

        return y - box_h

    def _draw_blank_template(self, c, d: dict, copy_label: str = "", finish_page: bool = True) -> None:
        cw = self.CW
        y = self._draw_header(c, d, 1, compact=False, digital=False)
        if copy_label:
            c.setFillColor(_RED if copy_label == "ORIGINAL" else _GRAY_DARK)
            c.setFont("Helvetica-Bold", 6.5)
            c.drawRightString(self.ML + cw, self.H - self.MT + 2, copy_label)

        # 1. Identificación
        y = self._draw_sec_hdr(c, y, "1. IDENTIFICACIÓN DE LA CAJA SUMADORA")
        row_h = 17.0
        cx = self.ML
        for lbl, frac in (("MARCA", 0.30), ("MODELO", 0.30), ("SERIE / ID", 0.40)):
            w = cw * frac
            c.setFillColor(_WHITE)
            c.setStrokeColor(_GRAY_MED)
            c.rect(cx, y - row_h, w, row_h, fill=1, stroke=1)
            c.setFillColor(_GRAY_DARK)
            c.setFont("Helvetica-Bold", 5.3)
            c.drawString(cx + 4, y - 6.0, lbl)
            cx += w
        y -= row_h

        c.setFillColor(_CREAM)
        c.setStrokeColor(_GRAY_MED)
        c.rect(self.ML, y - 16.0, cw, 16.0, fill=1, stroke=1)
        c.setFillColor(_DARK)
        c.setFont("Helvetica-Bold", 5.6)
        c.drawString(self.ML + 5, y - 10.2, "CANALES:")
        px = self.ML + 44.0
        for opt in ("4", "6", "8", "10", "Otro"):
            self._checkbox(c, px, y - 11.2, 5.8, False)
            c.setFont("Helvetica", 5.9)
            c.drawString(px + 8, y - 10.2, opt)
            px += 26.0
        px = self.ML + 205.0
        c.setFont("Helvetica-Bold", 5.6)
        c.drawString(px, y - 10.2, "AJUSTE:")
        px += 34.0
        for opt in OSOCS_TIPO_AJUSTE_OPTS:
            self._checkbox(c, px, y - 11.2, 5.8, False)
            c.setFont("Helvetica", 5.8)
            c.drawString(px + 8, y - 10.2, opt)
            px += 68.0 if "Digital" in opt else 52.0
        y -= 16.0

        c.setFillColor(_WHITE)
        c.setStrokeColor(_GRAY_MED)
        c.rect(self.ML, y - 15.0, cw, 15.0, fill=1, stroke=1)
        c.setFillColor(_DARK)
        c.setFont("Helvetica-Bold", 5.6)
        c.drawString(self.ML + 5, y - 9.8, "GABINETE:")
        gx = self.ML + 52.0
        for g_opt in OSOCS_GABINETES:
            self._checkbox(c, gx, y - 10.8, 5.8, False)
            c.setFont("Helvetica", 5.9)
            c.drawString(gx + 8, y - 9.8, g_opt)
            gx += 96.0
        y -= 20.0

        # 2. Inspección Física y Hermeticidad
        y = self._draw_sec_hdr(c, y, "2. INSPECCIÓN FÍSICA Y HERMETICIDAD", right_label="Marque [X] el estado encontrado")
        rh2 = 13.5
        for idx, (_, label) in enumerate(OSOCS_INSPECCION_FISICA_ITEMS):
            c.setFillColor(_GRAY_ROW if idx % 2 == 0 else _WHITE)
            c.setStrokeColor(_GRAY_MED)
            c.rect(self.ML, y - rh2, cw, rh2, fill=1, stroke=1)
            c.setFillColor(_DARK)
            c.setFont("Helvetica-Bold", 6.0)
            c.drawString(self.ML + 6, y - 9.5, f"{idx + 1}. {label}")
            for frac, txt in ((0.56, "OK"), (0.70, "Daño / Falla"), (0.88, "N/A")):
                bx = self.ML + cw * frac
                self._checkbox(c, bx, y - 10.2, 5.8, False)
                c.setFont("Helvetica", 5.8)
                c.drawString(bx + 8, y - 9.5, txt)
            y -= rh2
        y -= 5.0

        # 3. Pruebas Eléctricas y Revisión de Canales
        y = self._draw_sec_hdr(c, y, "3. PRUEBAS ELÉCTRICAS Y REVISIÓN DE CANALES (1..8)")
        c.setFillColor(_CREAM)
        c.setStrokeColor(_GRAY_MED)
        c.rect(self.ML, y - 16.0, cw, 16.0, fill=1, stroke=1)
        c.setFillColor(_DARK)
        c.setFont("Helvetica-Bold", 5.8)
        c.drawString(self.ML + 6, y - 10.2, "Excitación Entrada: _________ VDC    |    Aislamiento/Blindaje: [ ]OK [ ]Corto/Fuga [ ]N/A    |    Potenciómetros: [ ]OK [ ]Desaj. [ ]Dañ. [ ]N/A")
        y -= 16.0

        # 8 canales en 2 columnas x 4 filas para plantilla compacta de 1 hoja
        half = cw / 2.0
        ch_h = 14.5
        for r in range(4):
            c.setFillColor(_GRAY_ROW if r % 2 == 0 else _WHITE)
            c.setStrokeColor(_GRAY_MED)
            c.rect(self.ML, y - ch_h, cw, ch_h, fill=1, stroke=1)
            c.line(self.ML + half, y - ch_h, self.ML + half, y)
            for col in range(2):
                ch_n = r + 1 + col * 4
                x0 = self.ML + col * half
                c.setFillColor(_DARK)
                c.setFont("Helvetica-Bold", 6.0)
                c.drawString(x0 + 6, y - 10.0, f"Canal {ch_n}:")
                self._checkbox(c, x0 + 46, y - 10.8, 5.5, False)
                c.setFont("Helvetica", 5.5)
                c.drawString(x0 + 53, y - 10.0, "OK")
                self._checkbox(c, x0 + 69, y - 10.8, 5.5, False)
                c.drawString(x0 + 76, y - 10.0, "Falla")
                self._checkbox(c, x0 + 96, y - 10.8, 5.5, False)
                c.drawString(x0 + 103, y - 10.0, "S/U")
                c.setFillColor(_GRAY_DARK)
                c.drawString(x0 + 124, y - 10.0, "Nota: ________________________")
            y -= ch_h

        c.setFillColor(_WHITE)
        c.setStrokeColor(_GRAY_MED)
        c.rect(self.ML, y - 16.0, cw, 16.0, fill=1, stroke=1)
        c.setFillColor(_DARK)
        c.setFont("Helvetica-Bold", 5.8)
        c.drawString(self.ML + 6, y - 10.2, "MANTENIMIENTO:")
        mx = self.ML + 72.0
        for m_tag in OSOCS_MANTENIMIENTO_TAGS:
            self._checkbox(c, mx, y - 11.0, 5.8, False)
            c.setFont("Helvetica", 5.8)
            c.drawString(mx + 8, y - 10.2, m_tag)
            mx += 82.0 if "Ajuste" in m_tag else 66.0
        y -= 20.0

        # 4. Dictamen, falla, refacciones y observaciones
        y = self._draw_sec_hdr(c, y, "4. DICTAMEN INDIVIDUAL Y OBSERVACIONES")
        c.setFillColor(_CREAM)
        c.setStrokeColor(_GRAY_MED)
        c.rect(self.ML, y - 19.0, cw, 19.0, fill=1, stroke=1)
        c.setFillColor(_DARK)
        c.setFont("Helvetica-Bold", 5.9)
        c.drawString(self.ML + 6, y - 12.0, "DICTAMEN:")
        dx = self.ML + 58.0
        for d_opt in OSOCS_DICTAMENES:
            self._checkbox(c, dx, y - 13.0, 6.0, False)
            c.drawString(dx + 8, y - 12.0, d_opt)
            dx += 168.0
        y -= 19.0

        for fld, bh in (("Falla / Observación:", 28.0), ("Refacciones requeridas:", 26.0), ("Observaciones Generales:", 42.0)):
            c.setFillColor(_WHITE)
            c.setStrokeColor(_GRAY_MED)
            c.rect(self.ML, y - bh, cw, bh, fill=1, stroke=1)
            c.setFillColor(_GRAY_DARK)
            c.setFont("Helvetica-Bold", 5.8)
            c.drawString(self.ML + 6, y - 9.0, fld)
            c.setStrokeColor(colors.HexColor("#E5E7EB"))
            ly = y - 18.0
            while ly > y - bh + 4.0:
                c.line(self.ML + 6, ly, self.ML + cw - 6, ly)
                ly -= 11.0
            y -= bh + 3.0

        y = self._draw_sec_hdr(c, y, "5. FIRMAS DE RESPONSABILIDAD")
        self._draw_firmas_block(c, y, d, digital=False)
        if finish_page:
            self._finish_page(c, d, 1, 1)

    def _measure_caja_block(self, caja: dict[str, Any]) -> float:
        cw = self.CW
        canales = caja.get("revision_canales") or []
        ch_rows = max(1, (len(canales) + 1) // 2)
        falla = str(caja.get("falla_observacion") or "").strip() or "Sin fallas reportadas."
        refac = str(caja.get("refacciones_requeridas") or "").strip() or "Ninguna."
        mant = str(caja.get("mantenimiento_realizado") or "").strip() or "Ninguno."
        m_lines = simpleSplit(mant, "Helvetica", 6.0, cw - 110.0) or ["-"]
        f_lines = simpleSplit(falla, "Helvetica", 6.0, cw - 110.0) or ["-"]
        r_lines = simpleSplit(refac, "Helvetica", 6.0, cw - 110.0) or ["-"]
        notes_h = 10.0 + (len(m_lines) + len(f_lines) + len(r_lines)) * 8.4 + 10.0
        # hdr(16) + id_row(20) + insp_hdr(12) + 3*12 + elec_row(16) + ch_hdr(12) + ch_rows*12.5 + notes
        return 16.0 + 20.0 + 12.0 + 36.0 + 16.0 + 12.0 + ch_rows * 12.5 + notes_h + 8.0

    def _render_digital_pass(self, c, d: dict, cajas: list[dict[str, Any]], total_pages: int) -> int:
        cw = self.CW
        page_num = 1
        y = self._draw_header(c, d, len(cajas), compact=False, digital=True)

        def _ensure(need_h: float) -> float:
            nonlocal page_num, y
            if y - need_h < self.MB + 6.0:
                self._finish_page(c, d, page_num, total_pages)
                page_num += 1
                y = self._draw_header(c, d, len(cajas), compact=True, digital=True)
            return y

        for idx, caja in enumerate(cajas, start=1):
            bh = self._measure_caja_block(caja)
            y = _ensure(bh)

            # Barra caja + pill dictamen
            hdr_h = 16.0
            c.setFillColor(_SLATE)
            c.rect(self.ML, y - hdr_h, cw, hdr_h, fill=1, stroke=0)
            c.setFillColor(_RED)
            c.rect(self.ML, y - hdr_h, 3.5, hdr_h, fill=1, stroke=0)
            c.setFillColor(_WHITE)
            c.setFont("Helvetica-Bold", 7.0)
            c.drawString(self.ML + 8, y - 10.8, f"CAJA SUMADORA #{idx} DE {len(cajas)}  ·  {caja.get('num_canales', 4)} CANALES")

            dict_val = str(caja.get("estado_dictamen") or "APTA / OPERATIVA")
            fg_c, bg_c, bd_c = self._dictamen_colors(dict_val)
            pill_w = 148.0
            pill_x = self.ML + cw - pill_w - 4.0
            c.setFillColor(bg_c)
            c.setStrokeColor(bd_c)
            c.setLineWidth(0.5)
            c.roundRect(pill_x, y - 13.5, pill_w, 11.0, 3.0, fill=1, stroke=1)
            c.setFillColor(fg_c)
            c.setFont("Helvetica-Bold", 5.8)
            c.drawCentredString(pill_x + pill_w / 2.0, y - 10.0, dict_val[:26])
            y -= hdr_h

            # Identificación
            id_h = 20.0
            cols_id = [
                ("MARCA", caja.get("marca") or "—", 0.19),
                ("MODELO", caja.get("modelo") or "—", 0.19),
                ("SERIE / ID", caja.get("serie_id") or "—", 0.20),
                ("CANALES", f"{caja.get('num_canales', 4)} ch", 0.10),
                ("TIPO AJUSTE", caja.get("tipo_ajuste") or "Señal", 0.16),
                ("GABINETE", caja.get("gabinete") or "Acero Inox", 0.16),
            ]
            cx = self.ML
            for lbl, val, frac in cols_id:
                w = cw * frac
                c.setFillColor(_WHITE)
                c.setStrokeColor(_GRAY_MED)
                c.setLineWidth(0.35)
                c.rect(cx, y - id_h, w, id_h, fill=1, stroke=1)
                c.setFillColor(_GRAY_DARK)
                c.setFont("Helvetica-Bold", 4.9)
                c.drawString(cx + 3.5, y - 6.5, lbl)
                c.setFillColor(_DARK)
                c.setFont("Helvetica-Bold", 6.1)
                c.drawString(cx + 3.5, y - 15.8, str(val)[:max(6, int((w - 6) / 3.8))])
                cx += w
            y -= id_h

            # Inspección física y hermeticidad
            sh = 12.0
            c.setFillColor(_CREAM)
            c.setStrokeColor(_GRAY_MED)
            c.rect(self.ML, y - sh, cw, sh, fill=1, stroke=1)
            c.setFillColor(_DARK)
            c.setFont("Helvetica-Bold", 5.8)
            c.drawString(self.ML + 5, y - 8.5, "INSPECCIÓN FÍSICA Y HERMETICIDAD")
            y -= sh

            insp = caja.get("inspeccion_fisica") or {}
            half = cw / 2.0
            for r_idx in range(3):
                c.setFillColor(_GRAY_ROW if r_idx % 2 == 0 else _WHITE)
                c.setStrokeColor(_GRAY_MED)
                c.rect(self.ML, y - 12.0, cw, 12.0, fill=1, stroke=1)
                c.line(self.ML + half, y - 12.0, self.ML + half, y)
                for col_i in range(2):
                    k_i, lbl_i = OSOCS_INSPECCION_FISICA_ITEMS[r_idx * 2 + col_i]
                    v_i = str(insp.get(k_i) or "OK")
                    x0 = self.ML + col_i * half
                    c.setFillColor(_DARK)
                    c.setFont("Helvetica", 5.9)
                    c.drawString(x0 + 6, y - 8.6, f"{lbl_i}:")
                    c.setFillColor(self._estado_color(v_i))
                    c.setFont("Helvetica-Bold", 5.9)
                    c.drawRightString(x0 + half - 8, y - 8.6, v_i)
                y -= 12.0

            # Pruebas eléctricas
            c.setFillColor(_WHITE)
            c.setStrokeColor(_GRAY_MED)
            c.rect(self.ML, y - 16.0, cw, 16.0, fill=1, stroke=1)
            c.setFillColor(_DARK)
            c.setFont("Helvetica-Bold", 5.8)
            vex = str(caja.get("voltaje_excitacion_entrada") or "—").strip() or "—"
            ais = str(caja.get("aislamiento_blindaje") or "OK").strip()
            pots = str(caja.get("estado_potenciometros") or "OK").strip()
            c.drawString(self.ML + 6, y - 10.5, f"Excitación entrada: {vex[:16]}")
            c.drawString(self.ML + cw * 0.34, y - 10.5, f"Aislamiento / Blindaje: {ais}")
            c.drawString(self.ML + cw * 0.68, y - 10.5, f"Potenciómetros: {pots}")
            y -= 16.0

            # Canales en 2 columnas limpias
            c.setFillColor(_CREAM)
            c.setStrokeColor(_GRAY_MED)
            c.rect(self.ML, y - sh, cw, sh, fill=1, stroke=1)
            c.setFillColor(_DARK)
            c.setFont("Helvetica-Bold", 5.8)
            c.drawString(self.ML + 5, y - 8.5, f"REVISIÓN POR CANAL ({len(caja.get('revision_canales') or [])} CANALES)")
            y -= sh

            canales = caja.get("revision_canales") or []
            n_rows = max(1, (len(canales) + 1) // 2)
            for r_i in range(n_rows):
                c.setFillColor(_GRAY_ROW if r_i % 2 == 0 else _WHITE)
                c.setStrokeColor(_GRAY_MED)
                c.rect(self.ML, y - 12.5, cw, 12.5, fill=1, stroke=1)
                c.line(self.ML + half, y - 12.5, self.ML + half, y)
                for col_i in range(2):
                    c_idx = r_i * 2 + col_i
                    if c_idx < len(canales):
                        ch = canales[c_idx]
                        x0 = self.ML + col_i * half
                        ch_num = ch.get("canal") or (c_idx + 1)
                        ch_est = str(ch.get("estado") or "OK")
                        ch_nota = str(ch.get("lectura_nota") or "").strip() or "—"
                        c.setFillColor(_DARK)
                        c.setFont("Helvetica-Bold", 5.9)
                        c.drawString(x0 + 6, y - 8.8, f"Ch {ch_num}:")
                        c.setFillColor(self._estado_color(ch_est))
                        c.drawString(x0 + 34, y - 8.8, ch_est)
                        c.setFillColor(_GRAY_DARK)
                        c.setFont("Helvetica", 5.8)
                        c.drawString(x0 + 78, y - 8.8, ch_nota[:34])
                y -= 12.5

            # Mantenimiento, falla, refacciones
            falla = str(caja.get("falla_observacion") or "").strip() or "Sin fallas reportadas."
            refac = str(caja.get("refacciones_requeridas") or "").strip() or "Ninguna."
            mant = str(caja.get("mantenimiento_realizado") or "").strip() or "Ninguno."
            m_lines = simpleSplit(mant, "Helvetica", 6.0, cw - 110.0) or ["-"]
            f_lines = simpleSplit(falla, "Helvetica", 6.0, cw - 110.0) or ["-"]
            r_lines = simpleSplit(refac, "Helvetica", 6.0, cw - 110.0) or ["-"]
            notes_h = 10.0 + (len(m_lines) + len(f_lines) + len(r_lines)) * 8.4 + 10.0

            c.setFillColor(_WHITE)
            c.setStrokeColor(_GRAY_MED)
            c.rect(self.ML, y - notes_h, cw, notes_h, fill=1, stroke=1)
            cur_y = y - 9.5
            for lbl, lines_list in (("Mantenimiento:", m_lines), ("Falla / Observación:", f_lines), ("Refacciones:", r_lines)):
                c.setFillColor(_DARK)
                c.setFont("Helvetica-Bold", 5.9)
                c.drawString(self.ML + 6, cur_y, lbl)
                c.setFont("Helvetica", 6.0)
                for ln in lines_list:
                    c.drawString(self.ML + 96, cur_y, ln)
                    cur_y -= 8.4
                cur_y -= 1.0
            y -= notes_h + 8.0

        # Observaciones Generales + Firmas
        obs_gen = str(d.get("observaciones_generales") or d.get("observaciones") or "").strip() or "Sin observaciones adicionales."
        obs_lines = simpleSplit(obs_gen, "Helvetica", 6.2, cw - 14.0) or ["-"]
        obs_h = max(30.0, 14.0 + len(obs_lines) * 9.0 + 4.0)
        y = _ensure(14.0 + obs_h + 64.0)

        y = self._draw_sec_hdr(c, y, "OBSERVACIONES GENERALES Y FIRMAS DE CONFORMIDAD")
        y -= 2.0
        c.setFillColor(_WHITE)
        c.setStrokeColor(_GRAY_MED)
        c.rect(self.ML, y - obs_h, cw, obs_h, fill=1, stroke=1)
        c.setFillColor(_DARK)
        c.setFont("Helvetica-Bold", 6.0)
        c.drawString(self.ML + 6, y - 9.5, "Observaciones Generales:")
        c.setFont("Helvetica", 6.2)
        for i, ln in enumerate(obs_lines):
            c.drawString(self.ML + 6, y - 19.0 - i * 9.0, ln)
        y -= obs_h + 6.0

        self._draw_firmas_block(c, y, d, digital=True)
        self._finish_page(c, d, page_num, total_pages)
        return page_num

    def draw_on_canvas(self, c, os_data: dict, digital: bool = False) -> None:
        d = _unpack(os_data)
        _, cajas = normalizar_osocs_payload(d)
        if not digital:
            self._draw_blank_template(c, d)
        else:
            dummy = rl_canvas.Canvas(io.BytesIO(), pagesize=letter)
            tp = self._render_digital_pass(dummy, d, cajas, total_pages=1)
            self._render_digital_pass(c, d, cajas, total_pages=max(1, tp))

    def generate(
        self,
        os_data: dict,
        output_path: Optional[str] = None,
        force: bool = True,
        calca: bool = False,
        digital: Optional[bool] = None,
        modo_preview_sin_firma: bool = False,
    ) -> str:
        if not _RL_OK:
            raise RuntimeError("ReportLab no está instalado.")

        d = _unpack(os_data)
        if modo_preview_sin_firma:
            d["modo_preview_sin_firma"] = True
        folio = str(d.get("folio_os") or d.get("folio") or "OSOCS-26-001").strip()
        if folio.upper().startswith("ENT-"):
            d["es_entrenamiento"] = True

        n_cajas, cajas = normalizar_osocs_payload(d)

        if digital is None:
            mod = str(d.get("modalidad") or "").strip().upper().replace("Í", "I")
            est = str(d.get("estado") or "").strip().upper()
            has_cap = bool(
                d.get("osocs_digital")
                or d.get("cajas_sumadoras")
                and any(
                    c_it.get("marca") or c_it.get("modelo") or c_it.get("serie_id") or c_it.get("falla_observacion")
                    for c_it in cajas
                )
                or d.get("firma_cliente")
                or d.get("firma_cliente_b64")
                or d.get("firma_cliente_base64")
                or est in ("CERRADA", "CERRADO", "COMPLETADA", "FINALIZADA")
            )
            digital = (not calca) and ((mod == "DIGITAL" and has_cap) or has_cap)

        if output_path is None:
            from services.folio_2027_service import sanitizar_folio_archivo
            folio_fs = sanitizar_folio_archivo(folio) or "OSOCS"
            try:
                from config import PDF_OS_DIR
                out_dir = Path(PDF_OS_DIR)
            except Exception:
                import tempfile
                out_dir = Path(tempfile.gettempdir()) / "Pesa_PDFs"
            out_dir.mkdir(parents=True, exist_ok=True)
            output_path = str(out_dir / f"{folio_fs}.pdf")
        else:
            Path(output_path).parent.mkdir(parents=True, exist_ok=True)

        if not force and Path(output_path).exists():
            return output_path

        tmp_path = f"{output_path}.tmp"
        c = rl_canvas.Canvas(tmp_path, pagesize=letter)
        c.setTitle(f"Revisión de Caja Sumadora(s) - {folio}")
        c.setAuthor("Servicios PESA - Básculas PESA")
        c.setSubject("FORMATO OFICIAL DE REVISIÓN DE CAJA SUMADORA(S) OSOCS")

        try:
            if calca and not digital:
                for lbl in ("ORIGINAL", "COPIA"):
                    self._draw_blank_template(c, d, copy_label=lbl)
            elif not digital:
                self._draw_blank_template(c, d)
            else:
                dummy = rl_canvas.Canvas(io.BytesIO(), pagesize=letter)
                tp = self._render_digital_pass(dummy, d, cajas, total_pages=1)
                self._render_digital_pass(c, d, cajas, total_pages=max(1, tp))
            c.save()
            _os.replace(tmp_path, output_path)
        except Exception:
            try:
                Path(tmp_path).unlink()
            except OSError:
                pass
            raise

        logger.info("PDF OSOCS generado (%d caja(s)): %s", n_cajas, output_path)
        return output_path

    def generate_lote(
        self,
        folios: list[str],
        base_data: dict,
        output_path: Optional[str] = None,
        calca: bool = True,
        equipos_por_folio: Optional[dict[str, dict]] = None,
    ) -> str:
        if not folios:
            raise ValueError("Lista de folios vacía para lote OSOCS.")
        if output_path is None:
            import tempfile
            from services.folio_2027_service import sanitizar_folio_archivo
            f0_s = sanitizar_folio_archivo(folios[0])
            f1_s = sanitizar_folio_archivo(folios[-1])
            fn = f"LOTE_OSOCS_{f0_s}_al_{f1_s}.pdf" if len(folios) > 1 else f"{f0_s}.pdf"
            output_path = str(Path(tempfile.gettempdir()) / fn)
        else:
            Path(output_path).parent.mkdir(parents=True, exist_ok=True)

        c = rl_canvas.Canvas(output_path, pagesize=letter)
        c.setTitle(f"Lote OSOCS - {folios[0]} al {folios[-1]}")
        c.setAuthor("Servicios PESA - Básculas PESA")
        copies = 2 if calca else 1
        for folio in folios:
            row = copy.deepcopy(base_data or {})
            row["folio_os"] = folio
            row["folio"] = folio
            if equipos_por_folio and folio in equipos_por_folio:
                row.update(equipos_por_folio[folio])
            if str(folio).strip().upper().startswith("ENT-"):
                row["es_entrenamiento"] = True
            for ci in range(copies):
                self._draw_blank_template(c, row, copy_label=("ORIGINAL" if (calca and ci == 0) else ("COPIA" if calca else "")))
        c.save()
        return output_path


osocs_pdf_generator = OsocsPdfGenerator()


def generar_pdf_osocs(os_data: dict, output_path: Optional[str] = None, **kwargs) -> str:
    return osocs_pdf_generator.generate(os_data=os_data, output_path=output_path, **kwargs)
