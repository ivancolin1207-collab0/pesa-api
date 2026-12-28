"""
osoi_pdf_generator.py — Generador Oficial de PDF para OSOI (Revisión de Indicador(es)).

Soporta:
  - Modalidad Física / Híbrida (plantilla limpia en blanco lista para llenar en campo).
  - Modalidad Digital (1 a N indicadores con inspección física, pruebas eléctricas/funcionales,
    dictamen semántico individual, observaciones generales, firmas digitales y paginación limpia).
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
    OSOI_DICTAMENES,
    OSOI_GABINETES,
    OSOI_INSPECCION_FISICA_ITEMS,
    normalizar_osoi_payload,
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
_BLACK = colors.black if _RL_OK else None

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


class OsoiPdfGenerator:
    """Generador oficial del formato OSOI — Revisión de Indicador(es)."""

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
        if any(k in up for k in ("REPAR", "REFACC")):
            return _AMBER_FG, _AMBER_BG, _AMBER_BD
        return _GREEN_FG, _GREEN_BG, _GREEN_BD

    @staticmethod
    def _estado_color(est: str):
        up = str(est or "").upper()
        if any(k in up for k in ("DAÑ", "DAN", "FALLA", "INEST", "SIN RESP", "HUMED", "SULFAT", "COMPONENTE", "BAJA")):
            return _RED
        if "N/A" in up:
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

    def _draw_header(self, c, d: dict, total_ind: int, compact: bool = False, digital: bool = False) -> float:
        cw = self.CW
        y = self.H - self.MT
        from services.control_recepcion_service import resolver_doble_fecha_pdf
        _df_oi = resolver_doble_fecha_pdf(d, digital=digital)
        folio = str(d.get("folio_os") or d.get("folio") or "OSOI-26-001").strip()
        fecha_str = _df_oi["servicio_iso"] or _fmt_fecha(d.get("fecha_servicio") or d.get("fecha"))
        conc_str = _df_oi["conclusion_iso"] if digital else "____/____/____"
        origen_tipo, origen_dest = resolver_origen_texto(d)
        suc = str(d.get("sucursal_nombre") or d.get("sucursal") or d.get("planta") or d.get("direccion") or "").strip()
        tec = str(d.get("tecnico_nombre") or d.get("tecnico") or "").strip()
        ref = str(d.get("referencia") or d.get("orden_referencia") or "").strip()

        if compact:
            c.setFillColor(_DARK)
            c.setFont("Helvetica-Bold", 8.5)
            c.drawString(self.ML, y - 10, "REVISIÓN DE INDICADOR(ES)  ·  FORMATO OFICIAL OSOI")
            c.setFillColor(_GRAY_DARK)
            c.setFont("Helvetica", 6.6)
            c.drawRightString(self.ML + cw, y - 10, f"Folio: {folio}  |  {total_ind} Indicador(es)")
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
        c.drawCentredString(cx, y - 18, "REVISIÓN DE INDICADOR(ES)")
        c.setFillColor(_GRAY_DARK)
        c.setFont("Helvetica", 6.4)
        c.drawCentredString(cx, y - 28, "INSPECCIÓN FÍSICA, PRUEBAS ELÉCTRICAS Y DICTAMEN TÉCNICO  ·  OSOI")
        c.setFillColor(_RED)
        c.setFont("Helvetica-Bold", 7.0)
        c.drawCentredString(cx, y - 40, f"FOLIO: {folio}  |  SERVICIO: {fecha_str}  |  CONCLUSIÓN: {conc_str}  |  EQUIPOS: {total_ind}")

        y -= hdr_h + 4.0

        # Franja de datos generales
        info_h = 30.0
        c.setFillColor(_CREAM)
        c.setStrokeColor(_GRAY_MED)
        c.setLineWidth(0.45)
        c.rect(self.ML, y - info_h, cw, info_h, fill=1, stroke=1)
        c.line(self.ML, y - 15.0, self.ML + cw, y - 15.0)
        c.line(self.ML + cw * 0.56, y - info_h, self.ML + cw * 0.56, y)

        # Origen checkboxes arriba izquierda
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
        c.drawString(self.ML, 12, "BÁSCULAS PESA - Pesaje, Sistemas y Automatización  |  Formato Oficial OSOI (Revisión de Indicador(es))")
        c.drawRightString(self.ML + self.CW, 12, f"Página {page_num} de {total_pages}")
        c.showPage()

    def _draw_blank_template(self, c, d: dict, copy_label: str = "", finish_page: bool = True) -> None:
        cw = self.CW
        y = self._draw_header(c, d, 1, compact=False, digital=False)
        if copy_label:
            c.setFillColor(_RED if copy_label == "ORIGINAL" else _GRAY_DARK)
            c.setFont("Helvetica-Bold", 6.5)
            c.drawRightString(self.ML + cw, self.H - self.MT + 2, copy_label)

        # 1. Identificación del indicador
        y = self._draw_sec_hdr(c, y, "1. IDENTIFICACIÓN DEL INDICADOR")
        row_h = 18.0
        cols = [("MARCA", 0.23), ("MODELO", 0.23), ("N° DE SERIE", 0.26), ("TAG / BÁSCULA ASOCIADA", 0.28)]
        cx = self.ML
        for lbl, frac in cols:
            w = cw * frac
            c.setFillColor(_WHITE)
            c.setStrokeColor(_GRAY_MED)
            c.rect(cx, y - row_h, w, row_h, fill=1, stroke=1)
            c.setFillColor(_GRAY_DARK)
            c.setFont("Helvetica-Bold", 5.4)
            c.drawString(cx + 4, y - 6.5, lbl)
            cx += w
        y -= row_h
        # Gabinete row
        c.setFillColor(_CREAM)
        c.setStrokeColor(_GRAY_MED)
        c.rect(self.ML, y - 16.0, cw, 16.0, fill=1, stroke=1)
        c.setFillColor(_GRAY_DARK)
        c.setFont("Helvetica-Bold", 5.8)
        c.drawString(self.ML + 5, y - 10.5, "GABINETE:")
        gx = self.ML + 56.0
        for g_opt in OSOI_GABINETES:
            self._checkbox(c, gx, y - 11.5, 6.2, False)
            c.setFillColor(_DARK)
            c.setFont("Helvetica", 6.3)
            c.drawString(gx + 9, y - 10.3, g_opt)
            gx += 76.0
        y -= 22.0

        # 2. Inspección Física
        y = self._draw_sec_hdr(c, y, "2. INSPECCIÓN FÍSICA", right_label="Marque [X] el estado físico encontrado")
        rh2 = 17.5
        c.setFillColor(_SLATE)
        c.rect(self.ML, y - 14.0, cw, 14.0, fill=1, stroke=1)
        c.setFillColor(_WHITE)
        c.setFont("Helvetica-Bold", 6.0)
        c.drawString(self.ML + 6, y - 9.5, "COMPONENTE / REVISIÓN")
        c.drawCentredString(self.ML + cw * 0.56, y - 9.5, "OK")
        c.drawCentredString(self.ML + cw * 0.70, y - 9.5, "DAÑO / FALLA")
        c.drawCentredString(self.ML + cw * 0.86, y - 9.5, "N/A")
        y -= 14.0
        for idx, (_, label) in enumerate(OSOI_INSPECCION_FISICA_ITEMS):
            c.setFillColor(_GRAY_ROW if idx % 2 == 0 else _WHITE)
            c.setStrokeColor(_GRAY_MED)
            c.rect(self.ML, y - rh2, cw, rh2, fill=1, stroke=1)
            c.setFillColor(_DARK)
            c.setFont("Helvetica-Bold", 6.3)
            c.drawString(self.ML + 6, y - 11.2, f"{idx + 1}. {label}")
            for frac in (0.56, 0.70, 0.86):
                self._checkbox(c, self.ML + cw * frac - 3.2, y - 12.0, 6.5, False)
            y -= rh2
        y -= 6.0

        # 3. Pruebas Eléctricas y Funcionales
        y = self._draw_sec_hdr(c, y, "3. PRUEBAS ELÉCTRICAS Y FUNCIONALES")
        elec_rows = [
            ("Alimentación medida (VAC / VDC):", "Estado de batería:  [ ] OK   [ ] Baja   [ ] Dañada   [ ] N/A"),
            ("Voltaje de excitación (+EXC/-EXC):", "Simulador mV:  [ ] Estable   [ ] Inestable / Deriva   [ ] Sin resp.   [ ] N/A"),
            ("Revisión de PCB / Electrónica:", "[ ] Limpia / OK    [ ] Humedad / Sulfatación    [ ] Componente dañado    [ ] N/A"),
            ("Puertos (RS-232/485/Eth/4-20mA):", "[ ] OK    [ ] Falla    [ ] N/A     Especifique puerto(s): ______________________"),
        ]
        rh3 = 19.0
        for idx, (lbl_l, lbl_r) in enumerate(elec_rows):
            c.setFillColor(_GRAY_ROW if idx % 2 == 0 else _WHITE)
            c.setStrokeColor(_GRAY_MED)
            c.rect(self.ML, y - rh3, cw, rh3, fill=1, stroke=1)
            c.setFillColor(_DARK)
            c.setFont("Helvetica-Bold", 6.1)
            c.drawString(self.ML + 6, y - 12.0, lbl_l)
            c.setFont("Helvetica", 6.1)
            c.drawString(self.ML + cw * 0.42, y - 12.0, lbl_r)
            y -= rh3
        y -= 6.0

        # 4. Dictamen, Falla y Refacciones
        y = self._draw_sec_hdr(c, y, "4. DICTAMEN INDIVIDUAL Y OBSERVACIONES TÉCNICAS")
        c.setFillColor(_CREAM)
        c.setStrokeColor(_GRAY_MED)
        c.rect(self.ML, y - 22.0, cw, 22.0, fill=1, stroke=1)
        c.setFillColor(_DARK)
        c.setFont("Helvetica-Bold", 6.1)
        c.drawString(self.ML + 6, y - 13.5, "DICTAMEN:")
        dx = self.ML + 60.0
        for d_opt in OSOI_DICTAMENES:
            self._checkbox(c, dx, y - 14.5, 6.5, False)
            c.setFont("Helvetica-Bold", 6.1)
            c.drawString(dx + 9, y - 13.5, d_opt)
            dx += 165.0
        y -= 22.0

        for fld in ("Falla / Observación del indicador:", "Refacciones requeridas:", "Observaciones Generales:"):
            bh = 48.0 if "Generales" in fld else 34.0
            c.setFillColor(_WHITE)
            c.setStrokeColor(_GRAY_MED)
            c.rect(self.ML, y - bh, cw, bh, fill=1, stroke=1)
            c.setFillColor(_GRAY_DARK)
            c.setFont("Helvetica-Bold", 6.0)
            c.drawString(self.ML + 6, y - 9.5, fld)
            c.setStrokeColor(colors.HexColor("#E5E7EB"))
            ly = y - 20.0
            while ly > y - bh + 4.0:
                c.line(self.ML + 6, ly, self.ML + cw - 6, ly)
                ly -= 12.0
            y -= bh + 4.0

        # 5. Firmas
        y = self._draw_sec_hdr(c, y, "5. FIRMAS DE RESPONSABILIDAD")
        self._draw_firmas_block(c, y, d, digital=False)
        if finish_page:
            self._finish_page(c, d, 1, 1)

    def _draw_firmas_block(self, c, y: float, d: dict, digital: bool) -> float:
        cw = self.CW
        box_h = 62.0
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
            c.setFont("Helvetica-Bold", 6.3)
            c.drawString(bx + 8, y - 10.0, title)

            line_y = y - 42.0
            if digital and sig:
                _draw_sig(c, sig, bx + (half_w - 110.0) / 2.0, line_y + 2.0, 110.0, 26.0)
            elif preview_sf and bx == rx:
                c.setFillColor(_GRAY_DARK)
                c.setFont("Helvetica-Oblique", 6.0)
                c.drawCentredString(bx + half_w / 2.0, line_y + 8.0, "Pendiente de firma del cliente")

            c.setStrokeColor(_GRAY_DARK)
            c.setLineWidth(0.45)
            c.line(bx + 14, line_y, bx + half_w - 14, line_y)
            c.setFillColor(_DARK)
            c.setFont("Helvetica-Bold", 6.2)
            c.drawCentredString(bx + half_w / 2.0, line_y - 10.0, nom[:44] if nom else "Nombre y Firma")
            if bx == rx and digital and sig and not preview_sf:
                from services.control_recepcion_service import resolver_doble_fecha_pdf
                _st_oi = resolver_doble_fecha_pdf(d, digital=True).get("conclusion_stamp")
                if _st_oi:
                    c.setFillColor(_GRAY_DARK)
                    c.setFont("Helvetica", 5.5)
                    c.drawCentredString(bx + half_w / 2.0, line_y - 17.5, _st_oi)

        return y - box_h

    def _measure_indicator_block(self, ind: dict[str, Any]) -> float:
        cw = self.CW
        falla = str(ind.get("falla_observacion") or "").strip() or "Sin fallas reportadas."
        refac = str(ind.get("refacciones_requeridas") or "").strip() or "Ninguna."
        f_lines = simpleSplit(falla, "Helvetica", 6.1, cw - 92.0) or ["-"]
        r_lines = simpleSplit(refac, "Helvetica", 6.1, cw - 92.0) or ["-"]
        # hdr(16) + id_row(20) + insp_hdr(12) + 3*row(12.5) + elec_hdr(12) + 3*row(13) + notes
        notes_h = 12.0 + (len(f_lines) + len(r_lines)) * 8.5 + 10.0
        return 16.0 + 20.0 + 12.0 + 3 * 12.5 + 12.0 + 3 * 13.0 + notes_h + 8.0

    def _render_digital_pass(self, c, d: dict, indicadores: list[dict[str, Any]], total_pages: int) -> int:
        cw = self.CW
        page_num = 1
        y = self._draw_header(c, d, len(indicadores), compact=False, digital=True)

        def _ensure(need_h: float) -> float:
            nonlocal page_num, y
            if y - need_h < self.MB + 6.0:
                self._finish_page(c, d, page_num, total_pages)
                page_num += 1
                y = self._draw_header(c, d, len(indicadores), compact=True, digital=True)
            return y

        for idx, ind in enumerate(indicadores, start=1):
            bh = self._measure_indicator_block(ind)
            y = _ensure(bh)

            # Barra superior del indicador + Pill Dictamen semántico
            hdr_h = 16.0
            c.setFillColor(_SLATE)
            c.rect(self.ML, y - hdr_h, cw, hdr_h, fill=1, stroke=0)
            c.setFillColor(_RED)
            c.rect(self.ML, y - hdr_h, 3.5, hdr_h, fill=1, stroke=0)
            c.setFillColor(_WHITE)
            c.setFont("Helvetica-Bold", 7.0)
            c.drawString(self.ML + 8, y - 10.8, f"INDICADOR #{idx} DE {len(indicadores)}")

            dict_val = str(ind.get("estado_dictamen") or "APTO / OPERATIVO")
            fg_c, bg_c, bd_c = self._dictamen_colors(dict_val)
            pill_w = 136.0
            pill_x = self.ML + cw - pill_w - 4.0
            c.setFillColor(bg_c)
            c.setStrokeColor(bd_c)
            c.setLineWidth(0.5)
            c.roundRect(pill_x, y - 13.5, pill_w, 11.0, 3.0, fill=1, stroke=1)
            c.setFillColor(fg_c)
            c.setFont("Helvetica-Bold", 5.9)
            c.drawCentredString(pill_x + pill_w / 2.0, y - 10.0, dict_val[:26])
            y -= hdr_h

            # Fila identificación
            id_h = 20.0
            cols_id = [
                ("MARCA", ind.get("marca") or "—", 0.21),
                ("MODELO", ind.get("modelo") or "—", 0.21),
                ("N° SERIE", ind.get("serie") or "—", 0.22),
                ("TAG / BÁSCULA", ind.get("tag_bascula") or "—", 0.20),
                ("GABINETE", ind.get("gabinete") or "—", 0.16),
            ]
            cx = self.ML
            for lbl, val, frac in cols_id:
                w = cw * frac
                c.setFillColor(_WHITE)
                c.setStrokeColor(_GRAY_MED)
                c.setLineWidth(0.35)
                c.rect(cx, y - id_h, w, id_h, fill=1, stroke=1)
                c.setFillColor(_GRAY_DARK)
                c.setFont("Helvetica-Bold", 5.0)
                c.drawString(cx + 4, y - 6.5, lbl)
                c.setFillColor(_DARK)
                c.setFont("Helvetica-Bold", 6.3)
                c.drawString(cx + 4, y - 16.0, str(val)[:max(8, int((w - 8) / 3.8))])
                cx += w
            y -= id_h

            # Subtítulo Inspección Física (2 columnas x 3 filas)
            sh = 12.0
            c.setFillColor(_CREAM)
            c.setStrokeColor(_GRAY_MED)
            c.rect(self.ML, y - sh, cw, sh, fill=1, stroke=1)
            c.setFillColor(_DARK)
            c.setFont("Helvetica-Bold", 5.8)
            c.drawString(self.ML + 5, y - 8.5, "INSPECCIÓN FÍSICA (OK / Daño / N/A)")
            y -= sh

            insp = ind.get("inspeccion_fisica") or {}
            half = cw / 2.0
            rh_i = 12.5
            for r_idx in range(3):
                c.setFillColor(_GRAY_ROW if r_idx % 2 == 0 else _WHITE)
                c.setStrokeColor(_GRAY_MED)
                c.rect(self.ML, y - rh_i, cw, rh_i, fill=1, stroke=1)
                c.line(self.ML + half, y - rh_i, self.ML + half, y)
                for col_i in range(2):
                    item_idx = r_idx * 2 + col_i
                    k_i, lbl_i = OSOI_INSPECCION_FISICA_ITEMS[item_idx]
                    v_i = str(insp.get(k_i) or "OK")
                    x0 = self.ML + col_i * half
                    c.setFillColor(_DARK)
                    c.setFont("Helvetica", 6.0)
                    c.drawString(x0 + 6, y - 8.8, f"{lbl_i}:")
                    c.setFillColor(self._estado_color(v_i))
                    c.setFont("Helvetica-Bold", 6.0)
                    c.drawRightString(x0 + half - 8, y - 8.8, v_i)
                y -= rh_i

            # Subtítulo Pruebas Eléctricas y Funcionales
            c.setFillColor(_CREAM)
            c.setStrokeColor(_GRAY_MED)
            c.rect(self.ML, y - sh, cw, sh, fill=1, stroke=1)
            c.setFillColor(_DARK)
            c.setFont("Helvetica-Bold", 5.8)
            c.drawString(self.ML + 5, y - 8.5, "PRUEBAS ELÉCTRICAS Y FUNCIONALES")
            y -= sh

            elec_pairs = [
                (("Alimentación Medida", ind.get("alimentacion_medida") or "—"), ("Estado de Batería", ind.get("estado_bateria") or "N/A")),
                (("Voltaje de Excitación", ind.get("voltaje_excitacion") or "—"), ("Prueba Simulador mV", ind.get("prueba_simulador_mv") or "Estable")),
                (("Revisión de PCB", ind.get("revision_pcb") or "Limpia / OK"), ("Comunicación / Puertos", ind.get("comunicacion_puertos") or "N/A")),
            ]
            rh_e = 13.0
            for r_idx, (left_p, right_p) in enumerate(elec_pairs):
                c.setFillColor(_WHITE if r_idx % 2 == 0 else _GRAY_ROW)
                c.setStrokeColor(_GRAY_MED)
                c.rect(self.ML, y - rh_e, cw, rh_e, fill=1, stroke=1)
                c.line(self.ML + half, y - rh_e, self.ML + half, y)
                for col_i, (k_lbl, v_txt) in enumerate((left_p, right_p)):
                    x0 = self.ML + col_i * half
                    c.setFillColor(_GRAY_DARK)
                    c.setFont("Helvetica", 5.9)
                    c.drawString(x0 + 6, y - 9.0, f"{k_lbl}:")
                    is_stat = k_lbl in ("Estado de Batería", "Prueba Simulador mV", "Revisión de PCB", "Comunicación / Puertos")
                    c.setFillColor(self._estado_color(v_txt) if is_stat else _DARK)
                    c.setFont("Helvetica-Bold", 6.1)
                    c.drawRightString(x0 + half - 8, y - 9.0, str(v_txt)[:28])
                y -= rh_e

            # Falla y Refacciones
            falla = str(ind.get("falla_observacion") or "").strip() or "Sin fallas reportadas."
            refac = str(ind.get("refacciones_requeridas") or "").strip() or "Ninguna."
            f_lines = simpleSplit(falla, "Helvetica", 6.1, cw - 92.0) or ["-"]
            r_lines = simpleSplit(refac, "Helvetica", 6.1, cw - 92.0) or ["-"]
            notes_h = 12.0 + (len(f_lines) + len(r_lines)) * 8.5 + 10.0

            c.setFillColor(_WHITE)
            c.setStrokeColor(_GRAY_MED)
            c.rect(self.ML, y - notes_h, cw, notes_h, fill=1, stroke=1)
            cur_y = y - 10.0
            c.setFillColor(_DARK)
            c.setFont("Helvetica-Bold", 6.0)
            c.drawString(self.ML + 6, cur_y, "Falla / Observación:")
            c.setFont("Helvetica", 6.1)
            for ln in f_lines:
                c.drawString(self.ML + 84, cur_y, ln)
                cur_y -= 8.5
            cur_y -= 2.0
            c.setFont("Helvetica-Bold", 6.0)
            c.drawString(self.ML + 6, cur_y, "Refacciones:")
            c.setFont("Helvetica", 6.1)
            for ln in r_lines:
                c.drawString(self.ML + 84, cur_y, ln)
                cur_y -= 8.5
            y -= notes_h + 8.0

        # Observaciones Generales + Firmas
        obs_gen = str(d.get("observaciones_generales") or d.get("observaciones") or "").strip() or "Sin observaciones adicionales."
        obs_lines = simpleSplit(obs_gen, "Helvetica", 6.3, cw - 14.0) or ["-"]
        obs_h = max(32.0, 14.0 + len(obs_lines) * 9.0 + 4.0)
        y = _ensure(14.0 + obs_h + 68.0)

        y = self._draw_sec_hdr(c, y, "OBSERVACIONES GENERALES Y FIRMAS DE CONFORMIDAD")
        y -= 2.0
        c.setFillColor(_WHITE)
        c.setStrokeColor(_GRAY_MED)
        c.rect(self.ML, y - obs_h, cw, obs_h, fill=1, stroke=1)
        c.setFillColor(_DARK)
        c.setFont("Helvetica-Bold", 6.0)
        c.drawString(self.ML + 6, y - 9.5, "Observaciones Generales:")
        c.setFont("Helvetica", 6.3)
        for i, ln in enumerate(obs_lines):
            c.drawString(self.ML + 6, y - 19.5 - i * 9.0, ln)
        y -= obs_h + 6.0

        self._draw_firmas_block(c, y, d, digital=True)
        self._finish_page(c, d, page_num, total_pages)
        return page_num

    def draw_on_canvas(self, c, os_data: dict, digital: bool = False) -> None:
        d = _unpack(os_data)
        _, indicadores = normalizar_osoi_payload(d)
        if not digital:
            self._draw_blank_template(c, d)
        else:
            dummy = rl_canvas.Canvas(io.BytesIO(), pagesize=letter)
            tp = self._render_digital_pass(dummy, d, indicadores, total_pages=1)
            self._render_digital_pass(c, d, indicadores, total_pages=max(1, tp))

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
        folio = str(d.get("folio_os") or d.get("folio") or "OSOI-26-001").strip()
        if folio.upper().startswith("ENT-"):
            d["es_entrenamiento"] = True

        n_ind, indicadores = normalizar_osoi_payload(d)

        if digital is None:
            mod = str(d.get("modalidad") or "").strip().upper().replace("Í", "I")
            est = str(d.get("estado") or "").strip().upper()
            has_cap = bool(
                d.get("osoi_digital")
                or d.get("indicadores")
                and any(i.get("marca") or i.get("modelo") or i.get("serie") or i.get("falla_observacion") for i in indicadores)
                or d.get("firma_cliente")
                or d.get("firma_cliente_b64")
                or d.get("firma_cliente_base64")
                or est in ("CERRADA", "CERRADO", "COMPLETADA", "FINALIZADA")
            )
            digital = (not calca) and ((mod == "DIGITAL" and has_cap) or has_cap)

        if output_path is None:
            from services.folio_2027_service import sanitizar_folio_archivo
            folio_fs = sanitizar_folio_archivo(folio) or "OSOI"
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
        c.setTitle(f"Revisión de Indicador(es) - {folio}")
        c.setAuthor("Servicios PESA - Básculas PESA")
        c.setSubject("FORMATO OFICIAL DE REVISIÓN DE INDICADOR(ES) OSOI")

        try:
            if calca and not digital:
                for lbl in ("ORIGINAL", "COPIA"):
                    self._draw_blank_template(c, d, copy_label=lbl)
            elif not digital:
                self._draw_blank_template(c, d)
            else:
                dummy = rl_canvas.Canvas(io.BytesIO(), pagesize=letter)
                tp = self._render_digital_pass(dummy, d, indicadores, total_pages=1)
                self._render_digital_pass(c, d, indicadores, total_pages=max(1, tp))
            c.save()
            _os.replace(tmp_path, output_path)
        except Exception:
            try:
                Path(tmp_path).unlink()
            except OSError:
                pass
            raise

        logger.info("PDF OSOI generado (%d indicador(es)): %s", n_ind, output_path)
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
            raise ValueError("Lista de folios vacía para lote OSOI.")
        if output_path is None:
            import tempfile
            from services.folio_2027_service import sanitizar_folio_archivo
            f0_s = sanitizar_folio_archivo(folios[0])
            f1_s = sanitizar_folio_archivo(folios[-1])
            fn = f"LOTE_OSOI_{f0_s}_al_{f1_s}.pdf" if len(folios) > 1 else f"{f0_s}.pdf"
            output_path = str(Path(tempfile.gettempdir()) / fn)
        else:
            Path(output_path).parent.mkdir(parents=True, exist_ok=True)

        c = rl_canvas.Canvas(output_path, pagesize=letter)
        c.setTitle(f"Lote OSOI - {folios[0]} al {folios[-1]}")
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


osoi_pdf_generator = OsoiPdfGenerator()


def generar_pdf_osoi(os_data: dict, output_path: Optional[str] = None, **kwargs) -> str:
    return osoi_pdf_generator.generate(os_data=os_data, output_path=output_path, **kwargs)
