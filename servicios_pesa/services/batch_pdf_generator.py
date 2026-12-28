"""
Generador de PDF por Lote — Impresión Calca (Original + Copia).
Para cada folio en el lote genera dos páginas idénticas marcadas
"ORIGINAL" y "COPIA" respectivamente, aptas para papel carbón/calca.

Soporta tipos: OS, RE, RMA.
"""
import logging
import os
from datetime import date, datetime
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# [FIX colors] import top-level garantizado
from reportlab.lib import colors
from reportlab.lib.colors import HexColor

try:
    from reportlab.lib.pagesizes import letter
    from reportlab.lib import colors
    from reportlab.pdfgen import canvas as rl_canvas
    from reportlab.lib.colors import Color
    _RL_OK = True
except ImportError:
    _RL_OK = False

# ─── Colores ──────────────────────────────────────────────────────────────────
_RED      = colors.HexColor("#CC1F1F")
_DARK     = colors.HexColor("#1C1C1C")
_GRAY     = colors.HexColor("#CCCCCC")
_GRAY_DK  = colors.HexColor("#888888")
_BLACK    = colors.black
_WHITE    = colors.white

# Marcas de agua semitransparentes
_WM_ORIG = Color(0.1, 0.6, 0.1, alpha=0.08)    # verde muy tenue
_WM_COPY = Color(0.0, 0.3, 0.8, alpha=0.08)    # azul muy tenue


class BatchPdfGenerator:
    """
    Genera un único PDF multi-página para impresión por lote en papel calca.
    Estructura: (Original pág 1)(Copia pág 1)(Original pág 2)(Copia pág 2)...
    """

    W = 612; H = 792
    ML = 36; MR = 36; MT = 36; MB = 36

    @property
    def CW(self): return self.W - self.ML - self.MR

    # ── API Pública ───────────────────────────────────────────────────────────

    def generate_lote(
        self,
        tipo:          str,           # 'OS' | 'RE' | 'RMA'
        folios:        list[str],     # ['OS-26-10', 'OS-26-11', ...]
        cliente_nombre: str,
        cliente_direccion: str,
        tecnico_nombre: str,
        fecha:         date,
        output_path:   Optional[str] = None,
    ) -> str:
        """
        Genera el PDF por lote.

        Args:
            tipo:           Tipo de documento (OS, RE, RMA).
            folios:         Lista de folios consecutivos ya reservados.
            cliente_nombre: Nombre del cliente a imprimir en el encabezado.
            cliente_direccion: Dirección del cliente.
            tecnico_nombre: Nombre del técnico responsable.
            fecha:          Fecha a imprimir en los formatos.
            output_path:    Ruta de salida. Si None → temp dir.

        Returns:
            Ruta absoluta del PDF generado.
        """
        if not _RL_OK:
            raise RuntimeError("ReportLab no instalado: pip install reportlab")
            
        valores_omitir = ["sin asignar", "none", "null", "— selecciona técnico —", "selecciona técnico", ""]
        if str(tecnico_nombre).strip().lower() in valores_omitir:
            tecnico_nombre = ""
        else:
            tecnico_nombre = str(tecnico_nombre).strip()

        if output_path is None:
            import tempfile
            from services.folio_2027_service import sanitizar_folio_archivo
            fn = f"LOTE_{tipo}_{sanitizar_folio_archivo(folios[0])}_al_{sanitizar_folio_archivo(folios[-1])}.pdf"
            output_path = str(Path(tempfile.gettempdir()) / fn)

        c = rl_canvas.Canvas(output_path, pagesize=letter)
        c.setTitle(f"Lote {tipo} — {folios[0]} al {folios[-1]}")
        c.setAuthor("Servicios PESA")

        draw_fn = {
            "OS":    self._draw_os_page,
            "RE":    self._draw_re_page,
            "RMA":   self._draw_rma_page,
            "OSOB":  self._draw_osob_page,
            "OSOCC": self._draw_osocc_page,
            "OSOI":  self._draw_osoi_page,
            "OSOCS": self._draw_osocs_page,
        }.get(tipo.upper(), self._draw_os_page)

        from services.entrenamiento_utils import dibujar_marca_agua_entrenamiento
        total = len(folios)
        for idx, folio in enumerate(folios, start=1):
            # ── Página ORIGINAL (Calca 1) ─────────────────────────────────────
            draw_fn(c, folio, cliente_nombre, cliente_direccion, tecnico_nombre, fecha)
            self._draw_page_counter(c, idx, total, "")
            self._draw_footer(c)
            dibujar_marca_agua_entrenamiento(c, folio, width=self.W, height=self.H)
            c.showPage()

            # ── Página COPIA (Calca 2) ────────────────────────────────────────
            draw_fn(c, folio, cliente_nombre, cliente_direccion, tecnico_nombre, fecha)
            self._draw_page_counter(c, idx, total, "")
            self._draw_footer(c)
            dibujar_marca_agua_entrenamiento(c, folio, width=self.W, height=self.H)
            c.showPage()

        c.save()
        logger.info(f"PDF lote generado ({total} folios × 2 páginas): {output_path}")
        return output_path

    # ── Marca de agua / Sello ─────────────────────────────────────────────────


    def _draw_page_counter(self, c, idx: int, total: int, copy_type: str) -> None:
        """Paginación en esquina inferior derecha."""
        c.setFillColor(_GRAY_DK)
        c.setFont("Helvetica", 7)
        texto = f"Formato {idx} de {total}"
        if copy_type:
            texto += f" — {copy_type}"
        c.drawRightString(self.ML + self.CW, self.MB - 12, texto)

    def _draw_footer(self, c) -> None:
        bar_h = 22
        c.setFillColor(_DARK)
        c.rect(0, 0, self.W, bar_h, fill=1, stroke=0)
        c.setFillColor(_WHITE); c.setFont("Helvetica-Bold", 8)
        c.drawString(self.ML, 7, "📞  438 154 8258")
        c.drawCentredString(self.W / 2, 7, "🌐  www.basculaspesa.com.mx")
        c.drawRightString(self.ML + self.CW, 7, "📍  Querétaro, México")

    # ── Plantilla OS ──────────────────────────────────────────────────────────

    def _draw_osob_page(
        self, c, folio: str, cliente: str, direccion: str,
        tecnico: str, fecha: date
    ) -> None:
        from services.os_pdf_generator import osob_pdf_generator
        osob_pdf_generator.draw_on_canvas(
            c,
            {
                "folio_os": folio,
                "cliente": cliente,
                "planta": direccion,
                "tecnico_nombre": tecnico,
                "fecha": fecha,
                "modalidad": "FISICO",
            },
            digital=False,
        )

    def _draw_osocc_page(
        self, c, folio: str, cliente: str, direccion: str,
        tecnico: str, fecha: date
    ) -> None:
        from services.os_pdf_generator import osocc_pdf_generator
        osocc_pdf_generator.draw_on_canvas(
            c,
            {
                "folio_os": folio,
                "cliente": cliente,
                "planta": direccion,
                "tecnico_nombre": tecnico,
                "fecha": fecha,
                "modalidad": "FISICO",
            },
            digital=False,
        )

    def _draw_osoi_page(
        self, c, folio: str, cliente: str, direccion: str,
        tecnico: str, fecha: date
    ) -> None:
        from services.osoi_pdf_generator import osoi_pdf_generator
        osoi_pdf_generator._draw_blank_template(
            c,
            {
                "folio_os": folio,
                "cliente": cliente,
                "planta": direccion,
                "tecnico_nombre": tecnico,
                "fecha": fecha,
                "modalidad": "FISICO",
            },
            finish_page=False,
        )

    def _draw_osocs_page(
        self, c, folio: str, cliente: str, direccion: str,
        tecnico: str, fecha: date
    ) -> None:
        from services.osocs_pdf_generator import osocs_pdf_generator
        osocs_pdf_generator._draw_blank_template(
            c,
            {
                "folio_os": folio,
                "cliente": cliente,
                "planta": direccion,
                "tecnico_nombre": tecnico,
                "fecha": fecha,
                "modalidad": "FISICO",
            },
            finish_page=False,
        )

    def _draw_os_page(
        self, c, folio: str, cliente: str, direccion: str,
        tecnico: str, fecha: date
    ) -> None:
        top = self.H - self.MT

        # ── Header logos ─────────────────────────────────────────────────────
        c.setFillColor(_RED)
        c.rect(self.ML, top - 34, 40, 34, fill=1, stroke=0)
        c.setFillColor(_WHITE); c.setFont("Helvetica-Bold", 18)
        c.drawCentredString(self.ML + 20, top - 22, "BP")
        c.setFillColor(_BLACK)
        c.setFont("Helvetica-Bold", 13)
        c.drawString(self.ML + 46, top - 12, "BÁSCULAS PESA")
        c.setFont("Helvetica", 7)
        c.drawString(self.ML + 46, top - 22, "UNA EMPRESA QUE PESA ®")

        # Rice Lake derecha
        rl_x = self.ML + self.CW - 140
        c.setFont("Helvetica", 7); c.setFillColor(_GRAY_DK)
        c.drawString(rl_x, top - 8, "Authorized Distributor")
        c.setFont("Helvetica-Bold", 14); c.setFillColor(_BLACK)
        c.drawString(rl_x, top - 20, "RICE LAKE")
        c.setFont("Helvetica-BoldOblique", 7); c.setFillColor(_RED)
        c.drawString(rl_x, top - 28, "WEIGHING SYSTEMS")

        c.setStrokeColor(_GRAY); c.setLineWidth(0.5)
        c.line(self.ML, top - 42, self.ML + self.CW, top - 42)

        # ── Título + Folio (Área central limpia) ─────────────────────────────
        ty = top - 46

        # Caja folio
        fx = self.ML + self.CW - 148
        c.setStrokeColor(_RED); c.setLineWidth(1.5)
        c.rect(fx, ty - 50, 148, 48, fill=0, stroke=1)
        c.setFillColor(_RED)
        c.rect(fx, ty - 18, 148, 16, fill=1, stroke=0)
        c.setFillColor(_WHITE); c.setFont("Helvetica-Bold", 8)
        c.drawCentredString(fx + 74, ty - 13, "FOLIO / OS")
        fsz_folio = 18.0
        while fsz_folio > 8.5 and c.stringWidth(str(folio), "Helvetica-Bold", fsz_folio) > 138:
            fsz_folio -= 0.5
        c.setFillColor(_RED); c.setFont("Helvetica-Bold", fsz_folio)
        c.drawCentredString(fx + 74, ty - 34 - fsz_folio / 4, str(folio))

        y = ty - 58

        # ── Fecha / Cliente / Técnico ─────────────────────────────────────────
        c.setFillColor(_BLACK); c.setFont("Helvetica-Bold", 8)
        c.drawString(self.ML, y, f"FECHA:  {fecha.strftime('%d / %m / %Y')}")
        y -= 14

        for lbl, val in [("CLIENTE", cliente), ("TÉCNICO", tecnico)]:
            c.setFillColor(_DARK)
            c.rect(self.ML, y - 18, self.CW, 18, fill=1, stroke=0)
            c.setFillColor(_WHITE); c.setFont("Helvetica-Bold", 8)
            c.drawString(self.ML + 4, y - 12, lbl + ":")
            c.setFont("Helvetica", 8)
            c.drawString(self.ML + 60, y - 12, str(val or "")[:80])
            c.setStrokeColor(_GRAY); c.setLineWidth(0.3)
            c.rect(self.ML, y - 18, self.CW, 18, fill=0, stroke=1)
            y -= 18

        y -= 6

        # ── Sección Datos del Equipo ──────────────────────────────────────────
        y = self._draw_section_hdr(c, y, "DATOS DEL EQUIPO")

        fields_row1 = [("MARCA", 120), ("MODELO", 130), ("N/S", 130), ("UBICACIÓN", 140)]
        fields_row2 = [("ALCANCE MÁX.", 110), ("DIV. MÍNIMA", 110),
                       ("DIV. VERIFICACIÓN", 120), ("ID EQUIPO", 140)]
        fields_row3 = [("TIPO DE INSTRUMENTO", 200), ("NÚMERO CCA", 150),
                       ("HOLOGRAMA ANTERIOR", 160)]

        for row_fields in [fields_row1, fields_row2, fields_row3]:
            y = self._draw_blank_fields_row(c, y, row_fields)

        y -= 4

        # ── Tablas metrológicas ───────────────────────────────────────────────
        y = self._draw_section_hdr(c, y, "PRUEBAS METROLÓGICAS")
        left_x  = self.ML
        left_w  = self.CW * 0.44
        right_x = self.ML + left_w + 8
        right_w = self.CW - left_w - 8

        y_l = self._draw_blank_metrol_table(c, left_x, y, left_w, "REPETIBILIDAD",     3)
        y_l = self._draw_blank_metrol_table(c, left_x, y_l - 4, left_w, "EXCENTRICIDAD", 6)
        y_r = self._draw_blank_metrol_table(c, right_x, y, right_w, "EXACTITUD (10 puntos)", 10,
                                            cols=["N", "VALOR NOMINAL", "LECTURA INICIAL", "LECTURA FINAL"])
        y = min(y_l, y_r) - 4

        # ── Observaciones ─────────────────────────────────────────────────────
        y = self._draw_section_hdr(c, y, "OBSERVACIONES")
        for _ in range(3):
            c.setStrokeColor(_GRAY); c.setLineWidth(0.3)
            c.line(self.ML, y - 2, self.ML + self.CW, y - 2)
            y -= 14

    # ── Plantilla RE ──────────────────────────────────────────────────────────

    def _draw_re_page(
        self, c, folio: str, cliente: str, direccion: str,
        tecnico: str, fecha: date
    ) -> None:
        top = self.H - self.MT

        # Header compacto
        c.setFillColor(_RED)
        c.rect(self.ML, top - 34, 40, 34, fill=1, stroke=0)
        c.setFillColor(_WHITE); c.setFont("Helvetica-Bold", 18)
        c.drawCentredString(self.ML + 20, top - 22, "BP")
        c.setFillColor(_BLACK); c.setFont("Helvetica-Bold", 12)
        c.drawString(self.ML + 46, top - 12, "BÁSCULAS PESA")

        # Caja folio RE (verde)
        fx = self.ML + self.CW - 148
        c.setStrokeColor(colors.HexColor("#2EA043")); c.setLineWidth(1.5)
        c.rect(fx, top - 50, 148, 48, fill=0, stroke=1)
        c.setFillColor(colors.HexColor("#2EA043"))
        c.rect(fx, top - 18, 148, 16, fill=1, stroke=0)
        c.setFillColor(_WHITE); c.setFont("Helvetica-Bold", 8)
        c.drawCentredString(fx + 74, top - 13, "FOLIO / RE")
        c.setFillColor(colors.HexColor("#2EA043")); c.setFont("Helvetica-Bold", 18)
        c.drawCentredString(fx + 74, top - 40, folio)

        c.setStrokeColor(_GRAY); c.setLineWidth(0.5)
        c.line(self.ML, top - 42, self.ML + self.CW, top - 42)

        ty = top - 48
        c.setFillColor(_BLACK); c.setFont("Helvetica-Bold", 20)
        c.drawString(self.ML, ty - 20, "REPORTE DE REVISIÓN DE BÁSCULAS")
        c.setFont("Helvetica", 9); c.setFillColor(_GRAY_DK)
        c.drawString(self.ML, ty - 30, "PESAJE SISTEMAS Y AUTOMATIZACIÓN")

        y = ty - 40
        c.setFillColor(_BLACK); c.setFont("Helvetica-Bold", 8)
        c.drawString(self.ML, y, f"FECHA: {fecha.strftime('%d / %m / %Y')}     TÉCNICO: {tecnico:.35s}")
        y -= 10

        # Sección 1
        y = self._draw_section_hdr_numbered(c, 1, "DATOS DEL CLIENTE", y)
        for lbl, w in [("RAZÓN SOCIAL / CLIENTE", self.CW), ("DIRECCIÓN", self.CW),
                       ("TELÉFONO", self.CW * 0.4), ("CORREO", self.CW * 0.55)]:
            c.setFillColor(_GRAY_DK); c.setFont("Helvetica-Bold", 6.5)
            c.drawString(self.ML + 1, y - 4, lbl + ":")
            if lbl == "RAZÓN SOCIAL / CLIENTE":
                c.setFillColor(_BLACK); c.setFont("Helvetica", 8)
                c.drawString(self.ML + 1, y - 13, cliente[:90])
            elif lbl == "DIRECCIÓN":
                c.setFillColor(_BLACK); c.setFont("Helvetica", 8)
                c.drawString(self.ML + 1, y - 13, direccion[:90])
            c.setStrokeColor(_GRAY); c.setLineWidth(0.3)
            c.line(self.ML, y - 16, self.ML + w, y - 16)
            y -= 18

        # Sección 2 compacta
        y = self._draw_section_hdr_numbered(c, 2, "DATOS DEL EQUIPO", y)
        for r in [
            [("MARCA", 120), ("MODELO", 130), ("N/S", 130), ("ALCANCE MÁX.", 120)],
            [("TIPO", 160), ("DIV. MÍNIMA", 100), ("DIV. VER.", 100), ("# CCA", 130)],
        ]:
            y = self._draw_blank_fields_row(c, y, r)

        # Sección 3 - Inspección resumida
        y = self._draw_section_hdr_numbered(c, 3, "INSPECCIÓN VISUAL Y FUNCIONAL", y)
        puntos = [
            "Estado físico general del equipo",
            "Estado de la plataforma / estructura",
            "Estado de celdas de carga",
            "Estado de cableado y conexiones",
            "Caja sumadora / Conectores",
            "Indicador de peso / Display",
            "Teclado / Botones",
            "Nivelación del equipo",
            "Limpieza general",
        ]
        rh = 13
        for i, p in enumerate(puntos):
            bg = colors.HexColor("#F5F5F5") if i % 2 == 0 else _WHITE
            c.setFillColor(bg)
            c.rect(self.ML, y - rh, self.CW, rh, fill=1, stroke=0)
            c.setFillColor(_RED); c.setFont("Helvetica-Bold", 7)
            c.drawString(self.ML + 2, y - rh + 4, str(i + 1) + ".")
            c.setFillColor(_BLACK); c.setFont("Helvetica", 7)
            c.drawString(self.ML + 14, y - rh + 4, p)
            # Checkboxes
            for cx, lbl in [(self.ML + 300, "CUMPLE"), (self.ML + 360, "NO CUMPLE")]:
                c.setStrokeColor(_GRAY_DK); c.setFillColor(_WHITE); c.setLineWidth(0.5)
                c.rect(cx, y - rh + 3, 8, 8, fill=1, stroke=1)
                c.setFillColor(_GRAY_DK); c.setFont("Helvetica", 6)
                c.drawString(cx + 10, y - rh + 4, lbl)
            c.setStrokeColor(_GRAY); c.setLineWidth(0.2)
            c.rect(self.ML, y - rh, self.CW, rh, fill=0, stroke=1)
            y -= rh

        # Sección 4 — Ohms encabezado simplificado (sin datos)
        y = self._draw_section_hdr_numbered(c, 4, "LECTURAS SIN CARGA — OHMS", y - 4)
        ohm_rows = ["Exc⁺/Exc⁻", "Sig⁺/Sig⁻", "Sig⁺/Exc⁺", "Sig⁻/Exc⁻",
                    "Res. Entrada Ω", "Res. Salida Ω"]
        hdr_h = 13
        c.setFillColor(_DARK)
        c.rect(self.ML, y - hdr_h, self.CW, hdr_h, fill=1, stroke=0)
        c.setFillColor(_WHITE); c.setFont("Helvetica-Bold", 7)
        c.drawString(self.ML + 4, y - hdr_h + 4, "MEDICIÓN")
        for i in range(4):
            c.drawCentredString(self.ML + 120 + i * 100, y - hdr_h + 4, f"Celda {i+1}")
        y -= hdr_h
        for j, rl in enumerate(ohm_rows):
            bg = colors.HexColor("#F5F5F5") if j % 2 == 0 else _WHITE
            c.setFillColor(bg)
            c.rect(self.ML, y - 13, self.CW, 13, fill=1, stroke=0)
            c.setFillColor(_RED); c.setFont("Helvetica-Bold", 6.5)
            c.drawString(self.ML + 3, y - 13 + 4, rl)
            c.setStrokeColor(_GRAY); c.setLineWidth(0.2)
            c.rect(self.ML, y - 13, self.CW, 13, fill=0, stroke=1)
            y -= 13

        # Observaciones + firma
        y -= 6
        c.setStrokeColor(_BLACK); c.setLineWidth(0.5)
        fw = self.CW * 0.4
        c.line(self.ML, y, self.ML + fw, y)
        c.line(self.ML + self.CW - fw, y, self.ML + self.CW, y)
        c.setFont("Helvetica-Bold", 7); c.setFillColor(_BLACK)
        c.drawCentredString(self.ML + fw / 2, y + 2, "TÉCNICO — " + tecnico[:25])
        c.drawCentredString(self.ML + self.CW - fw / 2, y + 2, "CLIENTE")

    # ── Plantilla RMA ─────────────────────────────────────────────────────────

    def _draw_rma_page(
        self, c, folio: str, cliente: str, direccion: str,
        tecnico: str, fecha: date,
        partidas: Optional[list] = None,
        observaciones: str = "",
        rma_data: Optional[dict] = None,
    ) -> None:
        from reportlab.lib.utils import simpleSplit
        try:
            from services.rma_utils import normalizar_datos_rma
            norm_rma = normalizar_datos_rma({
                **(rma_data or {}),
                **({"partidas": partidas} if partidas else {}),
                **({"observaciones": observaciones} if observaciones else {}),
            })
        except Exception:
            norm_rma = {"partidas": partidas or [], "observaciones": observaciones or ""}

        items_list = norm_rma.get("partidas") or []
        obs_txt = str(norm_rma.get("observaciones") or "").strip()

        top = self.H - self.MT

        # Header
        c.setFillColor(_RED)
        c.rect(self.ML, top - 34, 40, 34, fill=1, stroke=0)
        c.setFillColor(_WHITE); c.setFont("Helvetica-Bold", 18)
        c.drawCentredString(self.ML + 20, top - 22, "BP")
        c.setFillColor(_BLACK); c.setFont("Helvetica-Bold", 13)
        c.drawString(self.ML + 46, top - 12, "BÁSCULAS PESA")

        # Caja folio
        fx = self.ML + self.CW - 148
        folio_clr = _RED
        c.setStrokeColor(folio_clr); c.setLineWidth(1.5)
        c.rect(fx, top - 50, 148, 48, fill=0, stroke=1)
        c.setFillColor(folio_clr)
        c.rect(fx, top - 18, 148, 16, fill=1, stroke=0)
        c.setFillColor(_WHITE); c.setFont("Helvetica-Bold", 8)
        c.drawCentredString(fx + 74, top - 13, "FOLIO / RMA")
        fol_str = str(folio or "")
        fol_fs = 16.0
        while fol_fs > 8.0 and c.stringWidth(fol_str, "Helvetica-Bold", fol_fs) > 138.0:
            fol_fs -= 0.5
        c.setFillColor(folio_clr); c.setFont("Helvetica-Bold", fol_fs)
        c.drawCentredString(fx + 74, top - 40, fol_str)

        c.setStrokeColor(_GRAY); c.setLineWidth(0.5)
        c.line(self.ML, top - 42, self.ML + self.CW, top - 42)

        ty = top - 48
        c.setFillColor(_BLACK); c.setFont("Helvetica-Bold", 24)
        c.drawString(self.ML, ty - 22, "REMISIÓN DE MATERIAL")
        c.setFont("Helvetica", 9); c.setFillColor(_GRAY_DK)
        c.drawString(self.ML, ty - 32, "PESAJE SISTEMAS Y AUTOMATIZACIÓN")

        y = ty - 42

        # Datos
        fecha_fmt = fecha.strftime('%d / %m / %Y') if hasattr(fecha, 'strftime') else str(fecha or '')
        c.setFont("Helvetica-Bold", 8); c.setFillColor(_BLACK)
        c.drawString(self.ML, y, f"FECHA: {fecha_fmt}     TÉCNICO: {str(tecnico or '')[:35]}")
        y -= 14

        for lbl, val in [("CLIENTE", cliente), ("DIRECCIÓN", direccion)]:
            c.setFillColor(_DARK)
            c.rect(self.ML, y - 18, self.CW, 18, fill=1, stroke=0)
            c.setFillColor(_WHITE); c.setFont("Helvetica-Bold", 8)
            c.drawString(self.ML + 4, y - 12, lbl + ":")
            if val:
                c.setFont("Helvetica", 8)
                c.drawString(self.ML + 70, y - 12, str(val)[:80])
            c.setStrokeColor(_GRAY); c.setLineWidth(0.3)
            c.rect(self.ML, y - 18, self.CW, 18, fill=0, stroke=1)
            y -= 18

        y -= 6

        # Sección: Tabla de ítems
        y = self._draw_section_hdr(c, y, "ÍTEMS / MATERIALES REMISIONADOS")
        col_ws = [52, 90, 228, 170]
        col_labels = ["CANTIDAD", "NÚMERO DE PARTE", "DESCRIPCIÓN", "NÚMERO DE SERIE"]
        total_w = sum(col_ws)

        # Encabezado de tabla
        c.setFillColor(_DARK)
        c.rect(self.ML, y - 16, total_w, 16, fill=1, stroke=0)
        c.setFillColor(_WHITE); c.setFont("Helvetica-Bold", 7)
        x = self.ML
        for lbl, cw in zip(col_labels, col_ws):
            c.drawCentredString(x + cw / 2, y - 11, lbl)
            x += cw
        y -= 16

        n_rows = max(12, min(16, len(items_list)))
        for i in range(n_rows):
            rh = 18
            bg = colors.HexColor("#F5F5F5") if i % 2 == 0 else _WHITE
            c.setFillColor(bg)
            c.rect(self.ML, y - rh, total_w, rh, fill=1, stroke=0)
            if i < len(items_list):
                it = items_list[i]
                cant_v = str(it.get("cantidad") or "").strip()
                uni_v = str(it.get("unidad") or "").strip()
                cant_lbl = f"{cant_v} {uni_v}".strip() if cant_v else ""
                parte_lbl = str(it.get("no_parte") or it.get("parte") or "").strip()
                desc_lbl = str(it.get("descripcion") or "").strip()
                serie_lbl = str(it.get("serie") or it.get("num_serie") or it.get("no_serie") or "").strip()
                vals_row = [cant_lbl[:14], parte_lbl[:22], desc_lbl[:52], serie_lbl[:38]]
                c.setFillColor(_BLACK); c.setFont("Helvetica", 7.2)
                xc = self.ML
                for idx_c, (cw, txt_c) in enumerate(zip(col_ws, vals_row)):
                    if txt_c:
                        if idx_c == 0:
                            c.drawCentredString(xc + cw / 2, y - rh + 6, txt_c)
                        else:
                            c.drawString(xc + 4, y - rh + 6, txt_c)
                    xc += cw
            x = self.ML
            for cw in col_ws:
                c.setStrokeColor(_GRAY); c.setLineWidth(0.2)
                c.rect(x, y - rh, cw, rh, fill=0, stroke=1)
                x += cw
            y -= rh

        # Observaciones (con texto prellenado si existe o líneas en blanco)
        y -= 8
        c.setFillColor(_RED); c.setFont("Helvetica-Bold", 7)
        c.drawString(self.ML, y, "OBSERVACIONES:")
        y -= 10
        if obs_txt:
            obs_lines = []
            for p_line in obs_txt.splitlines():
                if p_line.strip():
                    obs_lines.extend(simpleSplit(p_line.strip(), "Helvetica", 7.8, self.CW - 8))
                else:
                    obs_lines.append("")
            c.setFillColor(_BLACK); c.setFont("Helvetica", 7.8)
            for ol in obs_lines[:5]:
                c.drawString(self.ML + 4, y, ol)
                y -= 11
            y -= 4
        else:
            for _ in range(3):
                c.setStrokeColor(_GRAY); c.setLineWidth(0.3)
                c.line(self.ML, y, self.ML + self.CW, y)
                y -= 15

        # Firmas
        y_firma = min(y - 8, self.MB + 62)
        c.setStrokeColor(_BLACK); c.setLineWidth(0.5)
        fw = self.CW * 0.4
        c.line(self.ML, y_firma, self.ML + fw, y_firma)
        c.line(self.ML + self.CW - fw, y_firma, self.ML + self.CW, y_firma)
        c.setFont("Helvetica-Bold", 7); c.setFillColor(_BLACK)
        c.drawCentredString(self.ML + fw / 2, y_firma + 2, "ENTREGÓ — TÉCNICO")
        c.drawCentredString(self.ML + self.CW - fw / 2, y_firma + 2, "RECIBIÓ — CLIENTE")
        c.setFont("Helvetica", 7); c.setFillColor(_GRAY_DK)
        c.drawCentredString(self.ML + fw / 2, y_firma - 10, str(tecnico or "")[:30])
        c.drawCentredString(self.ML + self.CW - fw / 2, y_firma - 10, "NOMBRE Y FIRMA")

    # ── Helpers de dibujo ─────────────────────────────────────────────────────

    def _draw_section_hdr(self, c, y: float, title: str, gap: int = 6) -> float:
        y -= gap
        c.setFillColor(_RED); c.setFont("Helvetica-Bold", 8)
        c.drawString(self.ML, y, f"⬛  {title}")
        y -= 3
        c.setStrokeColor(_RED); c.setLineWidth(0.8)
        c.line(self.ML, y, self.ML + self.CW, y)
        return y - 8

    def _draw_section_hdr_numbered(self, c, num: int, title: str, y: float, gap: int = 4) -> float:
        y -= gap
        hdr_h = 20
        c.setFillColor(_DARK)
        c.rect(self.ML, y - hdr_h, self.CW, hdr_h, fill=1, stroke=0)
        c.setFillColor(_RED)
        c.circle(self.ML + 12, y - hdr_h / 2, 7, fill=1, stroke=0)
        c.setFillColor(_WHITE); c.setFont("Helvetica-Bold", 8)
        c.drawCentredString(self.ML + 12, y - hdr_h / 2 - 2.5, str(num))
        c.setFont("Helvetica-Bold", 8)
        c.drawString(self.ML + 24, y - hdr_h + 7, title.upper())
        return y - hdr_h - 3

    def _draw_blank_fields_row(self, c, y: float, fields: list[tuple]) -> float:
        """Dibuja una fila de campos en blanco con líneas de relleno."""
        fh = 20; x = self.ML
        for label, w in fields:
            c.setFillColor(_GRAY_DK); c.setFont("Helvetica-Bold", 6.5)
            c.drawString(x + 1, y - 5, label + ":")
            c.setStrokeColor(_GRAY); c.setLineWidth(0.3)
            c.line(x, y - 16, x + w, y - 16)
            x += w + 4
        return y - fh

    def _draw_blank_metrol_table(
        self, c, x: float, y: float, w: float,
        title: str, n_rows: int,
        cols: list[str] = None
    ) -> float:
        """Tabla metrológica en blanco con N filas."""
        if cols is None:
            cols = ["POSICIÓN", "LECTURA INICIAL", "LECTURA FINAL"]
        col_w = w / len(cols)
        row_h = 13
        hdr_h = 14

        # Encabezado título
        c.setFillColor(_DARK)
        c.rect(x, y - hdr_h, w, hdr_h, fill=1, stroke=0)
        c.setFillColor(_WHITE); c.setFont("Helvetica-Bold", 8)
        c.drawString(x + 3, y - hdr_h + 4, title)
        y -= hdr_h

        # Encabezados columnas
        c.setFillColor(_RED)
        c.rect(x, y - row_h, w, row_h, fill=1, stroke=0)
        c.setFillColor(_WHITE); c.setFont("Helvetica-Bold", 6.5)
        for i, col in enumerate(cols):
            c.drawCentredString(x + col_w * i + col_w / 2, y - row_h + 4, col)
        y -= row_h

        # Filas en blanco
        for i in range(n_rows):
            bg = colors.HexColor("#F5F5F5") if i % 2 == 0 else _WHITE
            c.setFillColor(bg)
            c.rect(x, y - row_h, w, row_h, fill=1, stroke=0)
            c.setFillColor(_BLACK); c.setFont("Helvetica", 7)
            c.drawCentredString(x + col_w / 2, y - row_h + 4, str(i + 1))
            c.setStrokeColor(_GRAY); c.setLineWidth(0.2)
            c.rect(x, y - row_h, w, row_h, fill=0, stroke=1)
            y -= row_h

        # Fila Error máximo
        c.setFillColor(_WHITE)
        c.rect(x, y - row_h, w, row_h, fill=1, stroke=1)
        c.setFillColor(_BLACK); c.setFont("Helvetica-Bold", 6.5)
        c.drawString(x + 3, y - row_h + 4, "ERROR MÁXIMO ENCONTRADO:")
        y -= row_h

        return y

    def generate_lote_mixto(
        self,
        ordenes_items: list[dict],
        output_path: Optional[str] = None,
        calca: bool = False,
    ) -> str:
        """
        Genera un PDF combinado para un Lote Mixto (ej. OS + RMA + OSOI) concatenando
        las páginas oficiales de cada documento en orden de lote (`orden_en_lote` /
        `DOC_PREFIX_ORDER`) mediante pypdf/fitz sin hojas en blanco ni duplicado en LP.
        """
        if not _RL_OK:
            raise RuntimeError("ReportLab no instalado. Ejecutar: pip install reportlab")

        import tempfile
        from pypdf import PdfReader, PdfWriter
        from services.lote_format import extraer_prefijo_folio, ordenar_folios_lote
        from services.rma_utils import normalizar_datos_rma

        items_sorted = ordenar_folios_lote(ordenes_items or [])
        if not items_sorted:
            raise ValueError("No hay documentos para generar el PDF de Lote Mixto.")

        if output_path is None:
            from services.folio_2027_service import sanitizar_folio_archivo
            f0 = sanitizar_folio_archivo(items_sorted[0].get("folio_os") or items_sorted[0].get("folio") or "LOTE_MIXTO") or "LOTE_MIXTO"
            output_path = str(Path(tempfile.gettempdir()) / f"LOTE_MIXTO_{f0}.pdf")

        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        writer = PdfWriter()

        with tempfile.TemporaryDirectory(prefix="pesa_lote_mixto_") as tmpdir:
            for idx_item, raw_item in enumerate(items_sorted):
                item = dict(raw_item or {})
                folio = str(
                    item.get("folio_os") or item.get("folio") or item.get("folio_rma") or f"DOC-{idx_item + 1}"
                ).strip()
                pref_raw = str(item.get("tipo_documento") or "").strip().upper()
                if not pref_raw or pref_raw not in ("OS", "RMA", "RE", "LP", "LV", "OSOB", "OSOCC", "OSOI", "OSOCS"):
                    pref_raw, _ent, _anio, _num = extraer_prefijo_folio(folio)
                pref = pref_raw or "OS"

                fecha_val = item.get("fecha")
                if not fecha_val:
                    fecha_obj_d = date.today()
                elif isinstance(fecha_val, str):
                    try:
                        fecha_obj_d = date.fromisoformat(fecha_val.strip()[:10])
                    except Exception:
                        fecha_obj_d = date.today()
                else:
                    fecha_obj_d = fecha_val
                item.setdefault("folio_os", folio)
                item.setdefault("folio_rma", folio)
                item.setdefault("folio_re", folio)
                item["fecha"] = fecha_obj_d if pref in ("LP", "LV") else (fecha_obj_d.isoformat() if hasattr(fecha_obj_d, "isoformat") else str(fecha_obj_d))
                item.setdefault("cliente", item.get("cliente") or item.get("empresa") or "—")
                dir_eff = (
                    item.get("direccion")
                    or item.get("sucursal_direccion")
                    or item.get("cliente_direccion")
                    or item.get("sucursal")
                    or ""
                )
                item.setdefault("direccion", dir_eff)
                item.setdefault("sucursal_direccion", dir_eff)
                item.setdefault("sucursal", dir_eff)
                tec_nom = str(item.get("tecnico_nombre") or item.get("tecnico") or "").strip()
                item.setdefault("tecnico_nombre", tec_nom)

                from services.folio_2027_service import sanitizar_folio_archivo
                tmp_i = str(Path(tmpdir) / f"{idx_item:03d}_{sanitizar_folio_archivo(folio)}.pdf")

                if pref == "RMA":
                    from services.rma_pdf_generator import rma_pdf_generator
                    rma_norm = normalizar_datos_rma(item)
                    rma_payload = {
                        **item,
                        "folio_rma": folio,
                        "observaciones": rma_norm.get("observaciones", ""),
                        "partidas": rma_norm.get("partidas", []),
                        "refacciones": rma_norm.get("refacciones", []),
                        "items": rma_norm.get("items", []),
                        "datos_tecnicos_json": rma_norm.get("datos_tecnicos_json", {}),
                    }
                    # LP nunca calca; en RMA respetar flag calca
                    rma_pdf_generator.generate(
                        rma_data=rma_payload,
                        output_path=tmp_i,
                        calca=bool(calca),
                        force=True,
                    )
                elif pref == "LP":
                    from services.lp_pdf_generator import LPPdfGenerator
                    LPPdfGenerator().generate(os_data=item, output_path=tmp_i, force=True)
                elif pref == "LV":
                    from services.lv_pdf_generator import LvPdfGenerator
                    LvPdfGenerator().generate(os_data=item, output_path=tmp_i, force=True)
                elif pref == "RE":
                    from services.re_pdf_generator import RePdfGenerator
                    RePdfGenerator().generate(os_data=item, output_path=tmp_i, force=True, digital=False)
                elif pref == "OSOB":
                    from services.os_pdf_generator import osob_pdf_generator
                    osob_pdf_generator.generate(os_data=item, output_path=tmp_i, calca=bool(calca), force=True, digital=False)
                elif pref == "OSOCC":
                    from services.os_pdf_generator import osocc_pdf_generator
                    osocc_pdf_generator.generate(os_data=item, output_path=tmp_i, calca=bool(calca), force=True)
                elif pref == "OSOI":
                    from services.osoi_pdf_generator import osoi_pdf_generator
                    osoi_pdf_generator.generate(os_data=item, output_path=tmp_i, force=True, digital=False)
                elif pref == "OSOCS":
                    from services.osocs_pdf_generator import osocs_pdf_generator
                    osocs_pdf_generator.generate(os_data=item, output_path=tmp_i, force=True, digital=False)
                else:
                    from services.os_pdf_generator import os_pdf_generator
                    os_pdf_generator.generate_os_pdf(
                        os_data=item,
                        output_path=tmp_i,
                        tecnico_nombre=tec_nom or None,
                        force=True,
                    )

                if os.path.exists(tmp_i):
                    reader = PdfReader(tmp_i)
                    for p_obj in reader.pages:
                        writer.add_page(p_obj)
                    if bool(calca) and pref in ("RE", "OS", "OSOI", "OSOCS", "LV"):
                        # Segunda copia calca para tipos que no la duplican internamente (LP nunca se duplica)
                        for p_obj in PdfReader(tmp_i).pages:
                            writer.add_page(p_obj)

        if len(writer.pages) == 0:
            raise RuntimeError("El PDF combinado de Lote Mixto no generó páginas.")

        with open(output_path, "wb") as fh_out:
            writer.write(fh_out)

        logger.info("PDF Lote Mixto generado (%d docs, %d páginas): %s", len(items_sorted), len(writer.pages), output_path)
        return output_path


batch_pdf_generator = BatchPdfGenerator()
